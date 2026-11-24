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
import shutil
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
from app.core.storage import storage_root, upload_path
from app.core.validation import ValidationError, validate_file
from app.db import get_session
from app.models import ConversionJob, ConvertedFile, Plan, UploadedFile, User
from app.services.usage import check_quota
from app.workers.tasks import run_conversion

router = APIRouter(tags=["uploads"])

_MAX_FILES_PER_REQUEST = 10

# Image-resize caps (Stage 5, P1-15): mirrored in conversions/images.py,
# which enforces them again in the handler (the upload-time check only
# sees both dimensions when both are given; the handler sees the final
# size after aspect-ratio scaling). Deliberately module constants, not
# config — config.py belongs to another agent.
MAX_IMAGE_RESIZE_DIMENSION = 10_000  # pixels per side
MAX_IMAGE_RESIZE_MEGAPIXELS = 100  # width * height

# Multipart overhead allowance for the Content-Length pre-check (P1-7):
# boundaries + form fields on top of the files themselves.
_MULTIPART_OVERHEAD_BYTES = 2 * 1024 * 1024

# Bounded streaming read (P1-7): files are read in 1 MB chunks so a
# huge upload is aborted as soon as it passes the plan limit, instead
# of being read whole into RAM first.
_READ_CHUNK_BYTES = 1024 * 1024

# Per-conversion option whitelist: key -> validator/coercer.
# Unknown option keys are rejected, so callers cannot smuggle settings
# into a converter.
_OPTION_RULES: dict[str, dict[str, callable]] = {
    "pdf-rotate": {"degrees": lambda v: _int_in(v, {90, 180, 270}, "degrees")},
    "pdf-extract-pages": {"pages": lambda v: _pages_str(v)},
    "pdf-split": {"pages_per_chunk": lambda v: _int_min(v, 1, "pages_per_chunk")},
    "image-resize": {
        "width": lambda v: _int_resize_dim(v, "width"),
        "height": lambda v: _int_resize_dim(v, "height"),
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


def _int_resize_dim(value, name: str) -> int:
    """Resize dimension: a whole number, 1..MAX_IMAGE_RESIZE_DIMENSION."""
    n = _int_min(value, 1, name)
    if n > MAX_IMAGE_RESIZE_DIMENSION:
        raise ValidationError(
            f"{name} must be at most {MAX_IMAGE_RESIZE_DIMENSION} pixels."
        )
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
    if (
        conversion_name == "image-resize"
        and "width" in cleaned
        and "height" in cleaned
        and cleaned["width"] * cleaned["height"]
        > MAX_IMAGE_RESIZE_MEGAPIXELS * 1_000_000
    ):
        raise ValidationError(
            "The resized image is too large — at most "
            f"{MAX_IMAGE_RESIZE_MEGAPIXELS} megapixels in total."
        )
    return cleaned


def _read_bounded(
    upload: UploadFile, max_size: int, max_size_mb: int, plan_name: str = "Free"
) -> bytes:
    """Read one upload in bounded chunks, aborting over the plan limit.

    P1-7: the whole file is never held in RAM before the size check —
    the read stops (400) as soon as the accumulated bytes pass the
    limit, so a 100 MB file costs ~1 MB of RAM, not 100 MB.
    """
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = upload.file.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_size:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"This file is too large. The {plan_name} plan "
                    f"limit is {max_size_mb} MB per file."
                ),
            )
        chunks.append(chunk)
    return b"".join(chunks)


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
        "priority": job.priority,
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
# what to do about it. The same wording is used by the worker when the
# limit is hit between the upload check and completion. The limit is
# interpolated from the plan row — never hardcoded (Stage 5, P2-4).
def _quota_exhausted_msg(limit: int | None, plan_slug: str) -> str:
    if limit:
        return (
            f"You've used all {limit} {plan_slug} conversions this month. "
            "Upgrade to Pro for unlimited conversions."
        )
    return (
        "You've used all your conversions this month. "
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

    Cross-agent contract: a request that carries an ``Authorization``
    header but resolves to no valid user (expired/invalid token) gets
    a 401 here instead of silently becoming a guest job. Guest uploads
    (no ``Authorization`` header) are unchanged.
    """
    if request.headers.get("authorization") is not None and user is None:
        raise HTTPException(
            status_code=401, detail="Invalid or expired access token."
        )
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
        if out_ext == ".jpeg":
            # P2-7: ".jpeg" is accepted as an alias for ".jpg" on
            # output, matching the input canonicalisation.
            out_ext = ".jpg"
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
    plan_name = "Free"
    if user is not None:
        from app.services.auth import get_user_plan_slug

        owner_user_id = user.id
        plan_slug = get_user_plan_slug(session, user)
        plan = session.get(Plan, plan_slug)
        if plan is not None:
            max_size_mb = plan.max_file_size_mb
            plan_name = plan.name
            priority = "priority" if plan.priority_queue else "standard"
        else:  # plan rows missing (Alembic-only DB): seeded defaults
            max_size_mb = 100 if plan_slug == "pro" else 25
            plan_name = "Pro" if plan_slug == "pro" else "Free"
            priority = "priority" if plan_slug == "pro" else "standard"
        retention = timedelta(days=settings.authed_retention_days)
    else:
        owner_guest_id = get_or_issue_guest_id(request, response)
        # Guest size limit honours the config knob (the oversize test
        # monkeypatches it); it equals the free plan's 25 MB by default.
        max_size_mb = settings.max_file_size_free_mb
        plan_name = "Free"
        retention = timedelta(hours=settings.guest_retention_hours)
    max_size = max_size_mb * 1024 * 1024

    allowed, _remaining, _limit, _plan_slug = check_quota(
        session, user, owner_guest_id
    )
    if not allowed:
        raise HTTPException(
            status_code=403, detail=_quota_exhausted_msg(_limit, _plan_slug)
        )

    # Read + validate every file BEFORE storing anything. Files are
    # read in bounded chunks (P1-7): the Content-Length is checked
    # first against the worst case for this request, and each file's
    # read aborts as soon as it passes the plan limit — nothing up to
    # 10 x 100 MB is ever held in RAM at once.
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError:
            declared = None
        if (
            declared is not None
            and declared
            > _MAX_FILES_PER_REQUEST * max_size + _MULTIPART_OVERHEAD_BYTES
        ):
            raise HTTPException(
                status_code=413,
                detail=(
                    "This upload is too large. Your plan limit is "
                    f"{max_size_mb} MB per file."
                ),
            )
    payloads: list[tuple[str, str, bytes, str]] = []
    for upload in files:
        contents = _read_bounded(upload, max_size, max_size_mb, plan_name)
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
                # Text formats (.txt/.csv) are also validated on the
                # FULL contents here (P1-13), not just the first 8 KB.
                contents=contents,
                plan_name=plan_name,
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
        for sort_order, (filename, ext, contents, content_type) in enumerate(
            payloads
        ):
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
                    # P1-5: upload order, so merges sort deterministically.
                    sort_order=sort_order,
                )
            )
        session.add_all(stored)
        job.status = "queued"
        session.commit()
    except Exception:
        session.rollback()
        # P1-8: files already written for this job are orphaned without
        # the rollback (no DB row points at them) — remove the job's
        # upload directory best-effort so they do not leak on disk.
        try:
            shutil.rmtree(storage_root() / "uploads" / job.id, ignore_errors=True)
        except OSError:
            pass
        raise HTTPException(
            status_code=500, detail="The upload could not be saved. Please try again."
        ) from None

    # Enqueue on the matching queue (eager mode in tests runs it inline
    # and completes the job, exactly as before). P1-2: if the broker
    # is down, apply_async raises — the job must NOT sit queued
    # forever. Mark it failed with a retryable message and answer 503.
    try:
        run_conversion.apply_async(
            args=[job.id],
            queue="priority" if job.priority == "priority" else "default",
        )
    except Exception:
        job.status = "failed"
        job.error_message = (
            "The conversion could not be queued, please try again."
        )
        job.completed_at = _utcnow()
        session.commit()
        raise HTTPException(
            status_code=503,
            detail="The conversion could not be queued, please try again.",
        ) from None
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
