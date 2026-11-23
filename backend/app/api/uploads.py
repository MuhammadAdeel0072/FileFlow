"""Upload + job-status API (Stage 2).

``POST /api/uploads`` — multipart upload, server-side validation, job
creation, then the conversion is enqueued on Celery (never run inside
the request handler in production; eager mode in tests runs it inline).
``GET /api/jobs/{job_id}`` — honest job status; while a job is
processing the UI shows an indeterminate indicator — this API never
invents a progress percentage.
``GET /api/conversions`` — the registry catalogue, so clients only ever
offer conversions the backend can actually perform.

Stage 3 (part C) — ownership + quotas: uploads resolve the requester
(``get_optional_user``) into an authed owner (``user_id``, plan limits,
priority queue for Pro, 7-day retention) or a guest (``guest_id`` from
the ``ff_guest`` cookie, issued on first upload, free limits, 24-hour
retention). Quota is checked BEFORE any file is stored (403 when the
month's conversions are used up); the job stores its owner, and the
conversion is enqueued on the matching queue. ``GET /api/jobs/{id}``
only answers the job's owner (or anyone, for pre-Stage-3 legacy jobs
with no owner at all); everyone else gets the same generic 404.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from sqlalchemy.orm import Session

from app.conversions import registry
from app.core.config import settings
from app.core.guest import get_or_issue_guest_id, read_guest_id
from app.core.rate_limit import limit_upload
from app.core.security import get_optional_user
from app.core.signing import owner_key_for_job, sign_download
from app.core.storage import upload_path
from app.core.validation import ValidationError, validate_file
from app.db import get_session
from app.models import ConversionJob, ConvertedFile, Plan, UploadedFile, User
from app.services.usage import check_quota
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
    # PDF -> images (Stage 4 Phase 3): render DPI, 72-300, and the image
    # format. The output file itself is a ZIP (like pdf-split); the
    # format is an option, not an output extension, so the download keeps
    # the correct application/zip MIME and .zip filename.
    "pdf-to-images": {
        "dpi": lambda v: _int_range(v, 72, 300, "dpi"),
        "image_format": lambda v: _str_in(v, {"jpg", "png"}, "image_format"),
    },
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


def _str_in(value, allowed: set[str], name: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{name} must be one of {sorted(allowed)}.")
    cleaned = value.strip().lower()
    if cleaned not in allowed:
        raise ValidationError(f"{name} must be one of {sorted(allowed)}.")
    return cleaned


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
            # Owner-bound token: only the job's owner key verifies (see
            # api.downloads). Legacy jobs mint a "legacy" token.
            token = sign_download(
                job.id, converted.stored_filename, owner_key_for_job(job)
            )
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


# Quota-exhausted uploads are refused with 403 (not 429): the limit is
# a plan rule, not a rate limit, and the message tells the user exactly
# what to do about it. The same message is used by the worker when the
# limit is hit between the upload check and completion.
_QUOTA_EXHAUSTED_MSG = (
    "You've used all 10 free conversions this month. "
    "Upgrade to Pro for unlimited conversions."
)


@router.post("/api/uploads", status_code=202)
def create_upload(
    request: Request,
    response: Response,
    files: list[UploadFile] = File(...),
    conversion: str = Form(...),
    output_format: str | None = Form(None),
    options: str | None = Form(None),
    session: Session = Depends(get_session),
    user: User | None = Depends(get_optional_user),
    _limited: None = Depends(limit_upload),
) -> dict:
    """Upload file(s) and start a conversion. Returns the job (202).

    Ownership: an authenticated user owns the job (plan size limit,
    priority queue for Pro); anyone else is a guest, identified by the
    ``ff_guest`` cookie (issued here on first upload). Quota is checked
    before any file is stored — an exhausted month is a 403.
    """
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

    # --- Ownership + quota (before any file is read or stored) --------
    # Authed: plan limits from the plan row (free 25 MB / pro 100 MB),
    # priority queue for Pro. Guest: free limits, 25 MB, standard queue.
    # The guest cookie is issued on the response when there is none.
    owner_user_id: str | None = None
    owner_guest_id: str | None = None
    priority = "standard"
    if user is not None:
        from app.services.auth import get_user_plan_slug

        owner_user_id = user.id
        plan_slug = get_user_plan_slug(session, user)
        plan = session.get(Plan, plan_slug)
        if plan is not None:
            max_size_mb = plan.max_file_size_mb
            priority = "priority" if plan.priority_queue else "standard"
        else:  # plan rows missing (Alembic-only DB): seeded defaults
            max_size_mb = 100 if plan_slug == "pro" else 25
            priority = "priority" if plan_slug == "pro" else "standard"
        retention = timedelta(days=settings.authed_retention_days)
    else:
        owner_guest_id = get_or_issue_guest_id(request, response)
        # Guest size limit honours the config knob (the oversize test
        # monkeypatches it); it equals the free plan's 25 MB by default.
        max_size_mb = settings.max_file_size_free_mb
        retention = timedelta(hours=settings.guest_retention_hours)
    max_size = max_size_mb * 1024 * 1024

    allowed, _remaining, _limit, _plan_slug = check_quota(
        session, user, owner_guest_id
    )
    if not allowed:
        raise HTTPException(status_code=403, detail=_QUOTA_EXHAUSTED_MSG)

    # Read + validate every file BEFORE storing anything.
    payloads: list[tuple[str, str, bytes, str]] = []
    for upload in files:
        contents = upload.file.read()
        filename = upload.filename or ""
        try:
            ext = validate_file(
                filename,
                contents[:8192],
                len(contents),
                set(conv.input_exts),
                max_size,
                # Full bytes: Office files (DOCX/PPTX/XLSX) are all ZIPs,
                # so only the full contents can tell them apart and catch
                # macro-enabled or renamed files (see validation.py).
                contents=contents,
            )
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        payloads.append(
            (filename, ext, contents, upload.content_type or "application/octet-stream")
        )

    expires_at = _utcnow() + retention
    job = ConversionJob(
        user_id=owner_user_id,
        guest_id=owner_guest_id,
        priority=priority,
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

    # Enqueue on the matching queue (eager mode in tests runs it inline
    # and completes the job, exactly as before).
    run_conversion.apply_async(
        args=[job.id],
        queue="priority" if job.priority == "priority" else "default",
    )
    session.refresh(job)
    return job_to_dict(job, session)


@router.get("/api/jobs/{job_id}")
def get_job(
    job_id: str,
    request: Request,
    session: Session = Depends(get_session),
    user: User | None = Depends(get_optional_user),
) -> dict:
    """Honest job status (no invented progress percentages).

    Access rule — the job answers only to its owner, and every denial
    is the same generic 404 (never a 403, so job existence is not
    leaked): the owning user (Bearer id matches ``user_id``), the
    owning guest (``ff_guest`` cookie matches ``guest_id``), or anyone
    for a legacy job (both ids null — pre-Stage-3 rows, which never had
    an owner). Unauthenticated + no matching guest cookie + non-legacy
    job -> 404.
    """
    job = session.get(ConversionJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.user_id is None and job.guest_id is None:
        return job_to_dict(job, session)  # legacy job: no owner to check
    if user is not None and job.user_id is not None and user.id == job.user_id:
        return job_to_dict(job, session)
    guest_id = read_guest_id(request)
    if guest_id is not None and job.guest_id is not None and guest_id == job.guest_id:
        return job_to_dict(job, session)
    raise HTTPException(status_code=404, detail="Job not found.")
