"""Celery tasks (Stage 2).

``run_conversion`` is the only conversion entry point: it loads the job,
atomically claims it, calls the registered converter, stores the
output record, and marks the job ``completed`` — or ``failed`` with a
user-safe message (never a stack trace or filesystem path). It opens its
own DB session: workers are separate processes from the API.

Stage 5 (P1-1 / P1-3 / P1-4 / P1-5 / P1-6 / P1-9):

- P1-1 atomic claim: the ``queued`` -> ``processing`` transition is a
  single conditional UPDATE (``WHERE id=:id AND status='queued'``).
  Two workers racing the same job: exactly one UPDATE matches a row;
  the loser returns without converting, so a job is never converted
  twice and quota is never double-charged.
- P1-9 ``acks_late=True``: a worker hard-killed before acking has its
  task redelivered. Redelivery is safe because of the atomic claim —
  but note the claim only accepts ``queued`` jobs, so a redelivery of
  a job already marked ``processing`` returns without converting; the
  stale-job reaper (``cleanup.py``, keyed on ``started_at``) fails it
  after 30 minutes and the user retries. ConversionError is never
  retried (user errors must not retry) — ``max_retries=0`` stands.
- P1-3 quota exactly-once: quota consumption, the ConvertedFile
  insert and the ``completed`` marking happen in ONE session/commit
  (``_consume_quota_in_session`` does the conditional UPDATE without
  committing — unlike ``services.usage.consume_quota_on_completion``,
  whose own commit is deliberately NOT used here). If that commit
  fails, the rollback undoes the quota increment too, so a failed job
  never leaves quota consumed.
- P1-4 partial outputs: any failure after the handler started deletes
  the (possibly partial) output file best-effort.
- P1-5 merge order: inputs sort by ``(sort_order, created_at)``.
- P1-6 ``started_at`` is stamped when the claim succeeds.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import update
from sqlalchemy.exc import OperationalError

from app.conversions import registry  # noqa: F401  (registers converters)
from app.conversions.registry import ConversionError
from app.core.config import settings
from app.core.storage import friendly_output_filename, output_path, stored_file_path
from app.db import SessionLocal
from app.models import ConversionJob, ConvertedFile, Plan, Subscription, UsageRecord
from app.services.usage import get_or_create_usage_record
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

_CLAIM_MAX_ATTEMPTS = 5


def _claim_job(session, job_id: str) -> bool:
    """Atomically claim a queued job (P1-1).

    One conditional UPDATE: ``SET status='processing',
    started_at=now WHERE id=:id AND status='queued'``. Returns True
    only when this caller won the claim (rowcount == 1). SQLite write
    contention between racing workers is retried with back-off.
    """
    for attempt in range(_CLAIM_MAX_ATTEMPTS):
        try:
            result = session.execute(
                update(ConversionJob)
                .where(
                    ConversionJob.id == job_id,
                    ConversionJob.status == "queued",
                )
                .values(status="processing", started_at=_utcnow())
            )
            session.commit()
            return result.rowcount == 1
        except OperationalError:
            session.rollback()
            time.sleep(0.05 * (attempt + 1))
    return False


def _plan_limit(session, plan_slug: str) -> int:
    """Monthly conversion limit for a plan slug (0 = unlimited).

    Mirrors ``services.usage._plan_limit`` (same fallback when the
    plan row is missing); kept here so the worker's single-commit
    quota path does not depend on usage.py's committing helper.
    """
    plan = session.get(Plan, plan_slug)
    if plan is not None:
        return int(plan.monthly_conversion_limit)
    return 0 if plan_slug == "pro" else 10


def _active_plan_slug_for_user_id(session, user_id: str) -> str:
    """Active subscription plan slug for a user id, else ``"free"``."""
    now = _utcnow()
    subscription = (
        session.query(Subscription)
        .filter(
            Subscription.user_id == user_id,
            Subscription.status == "active",
            Subscription.current_period_start <= now,
            Subscription.current_period_end > now,
        )
        .order_by(Subscription.current_period_start.desc())
        .first()
    )
    return subscription.plan_id if subscription is not None else "free"


def _consume_quota_in_session(session, job: ConversionJob) -> bool:
    """Consume one conversion for the job's owner — WITHOUT committing.

    Same conditional UPDATE as
    ``services.usage.consume_quota_on_completion`` (limited plans:
    ``... AND conversions_used < :limit``; unlimited: unconditional),
    but the increment stays inside the caller's transaction: the
    worker commits it together with the ConvertedFile insert and the
    ``completed`` marking (P1-3). Returns True only when the counter
    actually incremented. Legacy jobs (no owner) consume nothing.
    """
    if job.user_id is not None:
        plan_slug = _active_plan_slug_for_user_id(session, job.user_id)
        limit = _plan_limit(session, plan_slug)
        owner_kwargs = {"user_id": job.user_id}
    elif job.guest_id is not None:
        limit = _plan_limit(session, "free")
        owner_kwargs = {"guest_id": job.guest_id}
    else:
        return True  # legacy job: no owner to charge

    for attempt in range(_CLAIM_MAX_ATTEMPTS):
        try:
            record = get_or_create_usage_record(session, **owner_kwargs)
            if limit == 0:
                stmt = (
                    update(UsageRecord)
                    .where(UsageRecord.id == record.id)
                    .values(conversions_used=UsageRecord.conversions_used + 1)
                )
            else:
                stmt = (
                    update(UsageRecord)
                    .where(
                        UsageRecord.id == record.id,
                        UsageRecord.conversions_used < limit,
                    )
                    .values(conversions_used=UsageRecord.conversions_used + 1)
                )
            result = session.execute(stmt)
            session.flush()
            return result.rowcount == 1
        except OperationalError:
            # SQLite write contention; back off and retry the same
            # conditional UPDATE (idempotent in effect).
            session.rollback()
            time.sleep(0.05 * (attempt + 1))
    return False


def _original_stem(original_filename: str | None) -> str:
    """Sanitised stem of the original filename (for ZIP member names)."""
    stem = Path(original_filename).stem if original_filename else ""
    safe = "".join(c for c in stem if c.isalnum() or c in ("-", "_", " ")).strip()
    return safe.replace(" ", "_")


@celery_app.task(
    name="fileflow.run_conversion", bind=True, max_retries=0, acks_late=True
)
def run_conversion(self, job_id: str) -> str:
    """Convert one job's uploaded file(s) and record the output."""
    session = SessionLocal()
    out: Path | None = None
    try:
        job = session.get(ConversionJob, job_id)
        if job is None:
            return "missing-job"
        if job.status in ("completed", "failed", "cancelled"):
            return job.status
        if job.status != "queued":
            # Never enqueued ("uploaded") or already claimed by another
            # worker ("processing"): this delivery must not convert.
            return job.status
        if not _claim_job(session, job_id):
            # Lost the race (or the claim hit persistent contention):
            # another worker owns this job now. Re-read its status so
            # the return value reflects reality.
            session.refresh(job)
            return job.status
        session.refresh(job)

        conversion = registry.get(job.conversion_name)
        if conversion is None:
            raise ConversionError("This conversion is not available.")

        inputs = sorted(
            job.inputs,
            key=lambda f: (
                f.sort_order if f.sort_order is not None else 0,
                f.created_at,
            ),
        )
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
        # Original stem for ZIP member names (P2-3): handlers name
        # their ZIP members from this instead of the random UUID stem.
        stem = _original_stem(inputs[0].original_filename)
        if stem:
            options["original_stem"] = stem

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
        # The increment, the ConvertedFile insert and the completed
        # marking share ONE commit (P1-3): if it fails, the rollback
        # undoes the quota increment too.
        if not _consume_quota_in_session(session, job):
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
        # P1-4: a handler that wrote a partial output before failing
        # must not leave it on disk (it has no ConvertedFile row, so
        # the retention sweep would never remove it).
        if out is not None:
            try:
                out.unlink(missing_ok=True)
            except OSError:
                pass
        session.rollback()
        job = session.get(ConversionJob, job_id)
        if job is not None:
            job.status = "failed"
            job.error_message = exc.user_message
            job.completed_at = _utcnow()
            session.commit()
        return "failed"
    except Exception:
        if out is not None:
            try:
                out.unlink(missing_ok=True)
            except OSError:
                pass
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
