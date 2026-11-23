"""Signed download endpoint (Stage 2).

``GET /api/downloads/{token}`` verifies the HMAC token (signature,
expiry), then checks the job is completed, its retention has not passed,
and the output file still exists. Every failure returns the same
generic 404 message — callers must not learn whether a token was
malformed, tampered, expired, or belongs to a deleted file. Nothing in
any response reveals a server filesystem path.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.signing import verify_download
from app.core.storage import friendly_output_filename, stored_file_path
from app.db import get_session
from app.models import ConversionJob, ConvertedFile

router = APIRouter(tags=["downloads"])

_NOT_FOUND = "This download link is invalid or has expired."


@router.get("/api/downloads/{token}")
def download_file(token: str, session: Session = Depends(get_session)):
    """Serve a converted file behind a signed, expiring token."""
    verified = verify_download(token)
    if verified is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    job_id, stored_filename, _expiry = verified

    job = session.get(ConversionJob, job_id)
    if job is None or job.status != "completed":
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    if job.expires_at and job.expires_at <= datetime.now(timezone.utc).replace(tzinfo=None):
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    converted = (
        session.query(ConvertedFile)
        .filter(
            ConvertedFile.job_id == job_id,
            ConvertedFile.stored_filename == stored_filename,
        )
        .first()
    )
    if converted is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    if converted.expires_at and converted.expires_at <= datetime.now(timezone.utc).replace(tzinfo=None):
        raise HTTPException(status_code=404, detail=_NOT_FOUND)

    try:
        path = stored_file_path("outputs", job_id, stored_filename)
    except ValueError:
        raise HTTPException(status_code=404, detail=_NOT_FOUND) from None
    if not path.exists():
        raise HTTPException(status_code=404, detail=_NOT_FOUND)

    download_name = job.output_filename or friendly_output_filename(
        job.original_filename or "converted", job.output_format
    )
    return FileResponse(
        path,
        media_type=converted.mime_type,
        filename=download_name,
    )
