"""Celery tasks (Stage 2).

``run_conversion`` is the only conversion entry point: it loads the job,
marks it ``processing``, calls the registered converter, stores the
output record, and marks the job ``completed`` — or ``failed`` with a
user-safe message (never a stack trace or filesystem path). It opens its
own DB session: workers are separate processes from the API.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from app.conversions import registry  # noqa: F401  (registers converters)
from app.conversions.registry import ConversionError
from app.core.config import settings
from app.core.storage import friendly_output_filename, output_path, stored_file_path
from app.db import SessionLocal
from app.models import ConversionJob, ConvertedFile
from app.services.usage import consume_quota_on_completion
from app.workers.celery_app import celery_app


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


_MIME_BY_EXT = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".zip": "application/zip",
}


@celery_app.task(name="fileflow.run_conversion", bind=True, max_retries=0)
def run_conversion(self, job_id: str) -> str:
    """Convert one job's uploaded file(s) and record the output."""
    session = SessionLocal()
    try:
        job = session.get(ConversionJob, job_id)
        if job is None:
            return "missing-job"
        if job.status in ("completed", "failed", "cancelled"):
            return job.status
        job.status = "processing"
        session.commit()

        conversion = registry.get(job.conversion_name)
        if conversion is None:
            raise ConversionError("This conversion is not available.")

        inputs = sorted(job.inputs, key=lambda f: f.created_at)
        if not inputs:
            raise ConversionError("The uploaded file is missing.")
        first = stored_file_path("uploads", job.id, inputs[0].stored_filename)
        try:
            options = json.loads(job.options_json or "{}")
        except json.JSONDecodeError:
            options = {}
        if not isinstance(options, dict):
            options = {}
        if len(inputs) > 1:
            options["extra_input_paths"] = [
                str(stored_file_path("uploads", job.id, f.stored_filename))
                for f in inputs[1:]
            ]

        out_ext = job.output_format
        out = output_path(job.id, out_ext)
        try:
            conversion.handler(first, out, dict(options))
        except ConversionError:
            raise
        except Exception:
            raise ConversionError(
                "The conversion failed. Please check the file and try again."
            ) from None

        size = out.stat().st_size
        # Global output-size cap (Stage 4 Phase 3, Step 7): a conversion
        # whose output exceeds the limit fails instead of completing —
        # this applies to every converter, including the pre-existing
        # ones (a huge pdf-split can now fail where it used to
        # complete). The output is deleted and no quota is consumed.
        max_output_bytes = settings.max_output_size_mb * 1024 * 1024
        if size > max_output_bytes:
            try:
                out.unlink(missing_ok=True)
            except OSError:
                pass
            job.status = "failed"
            job.error_message = (
                f"The converted file is too large "
                f"({size / 1024 / 1024:.1f} MB). The maximum output "
                f"size is {settings.max_output_size_mb} MB."
            )
            job.completed_at = _utcnow()
            session.commit()
            return "failed_output_too_large"
        # Quota is consumed ONLY on success, and only here — failed
        # conversions (the except paths below) never consume quota.
        # consume_quota_on_completion atomically increments the owner's
        # monthly counter (conditional UPDATE, so racing completions
        # cannot exceed the limit). False means the limit was reached
        # between the upload-time check and completion: drop the output
        # and fail the job with the quota error instead of completing it.
        if not consume_quota_on_completion(session, job):
            try:
                out.unlink(missing_ok=True)
            except OSError:
                pass
            job.status = "failed"
            job.error_message = (
                "The plan limit was reached before this conversion "
                "finished. Upgrade to Pro for unlimited conversions."
            )
            job.completed_at = _utcnow()
            session.commit()
            return "failed_quota"
        converted = ConvertedFile(
            job_id=job.id,
            stored_filename=out.name,
            mime_type=_MIME_BY_EXT.get(out_ext.lower(), "application/octet-stream"),
            size_bytes=size,
            expires_at=job.expires_at,
        )
        job.output_filename = friendly_output_filename(
            job.original_filename or "converted", out_ext
        )
        job.output_size_bytes = size
        job.status = "completed"
        job.completed_at = _utcnow()
        session.add(converted)
        session.commit()
        return "completed"
    except ConversionError as exc:
        session.rollback()
        job = session.get(ConversionJob, job_id)
        if job is not None:
            job.status = "failed"
            job.error_message = exc.user_message
            job.completed_at = _utcnow()
            session.commit()
        return "failed"
    except Exception:
        session.rollback()
        job = session.get(ConversionJob, job_id)
        if job is not None:
            job.status = "failed"
            job.error_message = "The conversion failed. Please try again."
            job.completed_at = _utcnow()
            session.commit()
        return "failed"
    finally:
        session.close()
