"""Upload + job-status API (Stage 2).

``POST /api/uploads`` — multipart upload, server-side validation, job
creation, then the conversion is enqueued on Celery (never run inside
the request handler in production; eager mode in tests runs it inline).
``GET /api/jobs/{job_id}`` — honest job status; while a job is
processing the UI shows an indeterminate indicator — this API never
invents a progress percentage.
``GET /api/conversions`` — the registry catalogue, so clients only ever
offer conversions the backend can actually perform.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.conversions import registry
from app.core.config import settings
from app.core.signing import sign_download
from app.core.storage import upload_path
from app.core.validation import ValidationError, validate_file
from app.db import get_session
from app.models import ConversionJob, ConvertedFile, UploadedFile
from app.workers.tasks import run_conversion

router = APIRouter(tags=["uploads"])

_MAX_FILES_PER_REQUEST = 10

# Per-conversion option whitelist: key -> validator/coercer.
# Unknown option keys are rejected, so callers cannot smuggle settings
# into a converter.
_OPTION_RULES: dict[str, dict[str, callable]] = {
    "pdf-rotate": {"degrees": lambda v: _int_in(v, {90, 180, 270}, "degrees")},
    "pdf-extract-pages": {"pages": lambda v: _pages_str(v)},
    "pdf-split": {"pages_per_chunk": lambda v: _int_min(v, 1, "pages_per_chunk")},
    "image-resize": {
        "width": lambda v: _int_min(v, 1, "width"),
        "height": lambda v: _int_min(v, 1, "height"),
    },
    "image-convert": {"quality": lambda v: _int_range(v, 1, 100, "quality")},
    "image-compress": {"quality": lambda v: _int_range(v, 1, 100, "quality")},
}


def _int_in(value, allowed: set[int], name: str) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{name} must be one of {sorted(allowed)}.") from None
    if n not in allowed:
        raise ValidationError(f"{name} must be one of {sorted(allowed)}.")
    return n


def _int_min(value, minimum: int, name: str) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{name} must be a whole number.") from None
    if n < minimum:
        raise ValidationError(f"{name} must be at least {minimum}.")
    return n


def _int_range(value, low: int, high: int, name: str) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{name} must be a whole number.") from None
    if not low <= n <= high:
        raise ValidationError(f"{name} must be between {low} and {high}.")
    return n


def _pages_str(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("Choose the pages to extract, e.g. 2-4.")
    return value.strip()


def _validate_options(conversion_name: str, raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        raise ValidationError("Conversion options are not valid JSON.") from None
    if not isinstance(parsed, dict):
        raise ValidationError("Conversion options must be an object.")
    rules = _OPTION_RULES.get(conversion_name, {})
    cleaned: dict = {}
    for key, value in parsed.items():
        rule = rules.get(key)
        if rule is None:
            raise ValidationError(f"Option '{key}' is not supported here.")
        cleaned[key] = rule(value)
    if conversion_name == "pdf-extract-pages" and "pages" not in cleaned:
        raise ValidationError("Choose the pages to extract, e.g. 2-4.")
    if conversion_name == "image-resize" and not cleaned:
        raise ValidationError("Enter a width, a height, or both to resize.")
    return cleaned


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def job_to_dict(job: ConversionJob, session: Session) -> dict:
    """Public job representation — never includes filesystem paths."""
    download_url = None
    if job.status == "completed":
        converted = (
            session.query(ConvertedFile)
            .filter(ConvertedFile.job_id == job.id)
            .order_by(ConvertedFile.created_at.desc())
            .first()
        )
        if converted is not None and job.expires_at and job.expires_at > _utcnow():
            token = sign_download(job.id, converted.stored_filename)
            download_url = f"/api/downloads/{token}"
    return {
        "job_id": job.id,
        "conversion": job.conversion_name,
        "status": job.status,
        "input_format": job.input_format,
        "output_format": job.output_format,
        "original_filename": job.original_filename,
        "output_filename": job.output_filename,
        "output_size_bytes": job.output_size_bytes,
        "error_message": job.error_message,
        "download_url": download_url,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
    }


@router.get("/api/conversions")
def list_conversions() -> dict:
    """Every conversion the backend can perform (mirrors the registry)."""
    return {
        "conversions": [
            {
                "name": c.name,
                "input_formats": sorted(c.input_exts),
                "output_formats": sorted(c.output_exts),
                "description": c.description,
                "limitations": c.limitations,
            }
            for c in registry.list_all()
        ]
    }


@router.post("/api/uploads", status_code=202)
def create_upload(
    files: list[UploadFile] = File(...),
    conversion: str = Form(...),
    output_format: str | None = Form(None),
    options: str | None = Form(None),
    session: Session = Depends(get_session),
) -> dict:
    """Upload file(s) and start a conversion. Returns the job (202)."""
    conv = registry.get(conversion)
    if conv is None:
        raise HTTPException(status_code=400, detail="Unknown conversion.")
    if not files:
        raise HTTPException(status_code=400, detail="No file was uploaded.")
    if len(files) > _MAX_FILES_PER_REQUEST:
        raise HTTPException(
            status_code=400,
            detail=f"At most {_MAX_FILES_PER_REQUEST} files per request.",
        )
    if conversion == "pdf-merge" and len(files) < 2:
        raise HTTPException(
            status_code=400, detail="Merging needs at least two PDF files."
        )
    if conversion != "pdf-merge" and len(files) != 1:
        raise HTTPException(
            status_code=400, detail="This conversion takes exactly one file."
        )

    # Resolve the output extension.
    if len(conv.output_exts) == 1:
        out_ext = next(iter(conv.output_exts))
    else:
        if not output_format:
            raise HTTPException(
                status_code=400, detail="Choose an output format."
            )
        out_ext = output_format.lower()
        if not out_ext.startswith("."):
            out_ext = f".{out_ext}"
        if out_ext not in conv.output_exts:
            raise HTTPException(
                status_code=400,
                detail=f"Output format {out_ext} is not supported here.",
            )

    try:
        clean_options = _validate_options(conversion, options)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    max_size = settings.max_file_size_free_mb * 1024 * 1024
    # Read + validate every file BEFORE storing anything.
    payloads: list[tuple[str, str, bytes, str]] = []
    for upload in files:
        contents = upload.file.read()
        filename = upload.filename or ""
        try:
            ext = validate_file(
                filename, contents[:8192], len(contents), set(conv.input_exts), max_size
            )
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        payloads.append(
            (filename, ext, contents, upload.content_type or "application/octet-stream")
        )

    expires_at = _utcnow() + timedelta(hours=settings.guest_retention_hours)
    job = ConversionJob(
        conversion_name=conversion,
        input_format=payloads[0][1],
        output_format=out_ext,
        options_json=json.dumps(clean_options),
        status="uploaded",
        original_filename=payloads[0][0],
        expires_at=expires_at,
    )
    session.add(job)
    session.flush()  # assigns job.id for the storage paths

    stored: list[UploadedFile] = []
    try:
        for filename, ext, contents, content_type in payloads:
            path = upload_path(job.id, ext)
            path.write_bytes(contents)
            stored.append(
                UploadedFile(
                    job_id=job.id,
                    stored_filename=path.name,
                    original_filename=filename,
                    mime_type=content_type,
                    size_bytes=len(contents),
                    expires_at=expires_at,
                )
            )
        session.add_all(stored)
        job.status = "queued"
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(
            status_code=500, detail="The upload could not be saved. Please try again."
        ) from None

    # Enqueue (eager mode in tests runs it inline and completes the job).
    run_conversion.delay(job.id)
    session.refresh(job)
    return job_to_dict(job, session)


@router.get("/api/jobs/{job_id}")
def get_job(job_id: str, session: Session = Depends(get_session)) -> dict:
    """Honest job status (no invented progress percentages)."""
    job = session.get(ConversionJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job_to_dict(job, session)
