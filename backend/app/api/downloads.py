"""Signed download endpoint (Stage 2, owner-bound in Stage 3).

``GET /api/downloads/{token}`` verifies the HMAC token (signature,
expiry), then checks the job is completed, its retention has not passed,
and the output file still exists. Every failure returns the same
generic 404 message — callers must not learn whether a token was
malformed, tampered, expired, or belongs to a deleted file. Nothing in
any response reveals a server filesystem path.

Stage 3 ownership binding (see ``core.signing.owner_key_for_job``):

- The token carries an owner key (``"u:<user_id>"`` | ``"g:<guest_id>"``
  | ``"legacy"``) and it must equal the job's actual owner key.
  A valid signature with the wrong owner key is refused — cross-owner
  token use fails even when the signature is genuine. Pre-Stage-3
  3-part tokens verify as ``"legacy"`` and only work for legacy jobs
  (both owner ids null).
- Guest-owned jobs additionally require the matching ``ff_guest``
  cookie: a guest's identity *is* that cookie, so a guest download
  link without it (or with another guest's cookie, or with a Bearer
  token) is refused. This makes guest links session-bound by design.
- User-owned jobs: downloading requires BOTH (a) a valid signed token
  (HMAC, unexpired, owner-bound) AND (b) an authenticated session whose
  Bearer token belongs to the job owner. Token possession alone never
  suffices: an anonymous request holding a genuine owner-bound token is
  refused with a generic 404, and so is any other identified user. A
  copied download URL can therefore never let an anonymous person
  download a user's file. (The frontend downloads via an authenticated
  fetch instead of a plain ``<a>`` link, so this does not break the
  dashboard.) A guest cookie alongside the owner's Bearer is ignored:
  the Bearer identity is authoritative, and login clears ``ff_guest``
  anyway.
- Legacy jobs (no owner) are downloadable by anyone holding a valid
  legacy token, exactly as in Stage 2. There is no owner to
  authenticate against, so the token remains the only credential —
  this is a deliberate, documented exception, not an oversight.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.guest import read_guest_id
from app.core.rate_limit import limit_download
from app.core.security import get_optional_user
from app.core.signing import owner_key_for_job, verify_download
from app.core.storage import friendly_output_filename, stored_file_path
from app.db import get_session
from app.models import ConversionJob, ConvertedFile, User

router = APIRouter(tags=["downloads"])

_NOT_FOUND = "This download link is invalid or has expired."


@router.get("/api/downloads/{token}")
def download_file(
    token: str,
    request: Request,
    session: Session = Depends(get_session),
    user: User | None = Depends(get_optional_user),
    _limited: None = Depends(limit_download),
):
    """Serve a converted file behind a signed, expiring, owner-bound token."""
    verified = verify_download(token)
    if verified is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    job_id, stored_filename, _expiry, owner_key = verified

    job = session.get(ConversionJob, job_id)
    if job is None or job.status != "completed":
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    # The token's owner key must be the job's actual owner key.
    if owner_key_for_job(job) != owner_key:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    # An explicitly identified requester who is not the owner is refused.
    if job.guest_id is not None:
        # Guest job: only the matching guest cookie may download it.
        if read_guest_id(request) != job.guest_id:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
    elif job.user_id is not None:
        # User job: BOTH a valid signed token (checked above) AND an
        # authenticated session belonging to the owner are required.
        # Token possession alone never suffices — an anonymous request
        # gets 404 even with a genuine owner-bound token, and so does
        # any other identified user. A guest cookie alongside the
        # owner's Bearer is ignored: the Bearer is authoritative.
        if user is None or user.id != job.user_id:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
    # Legacy job (both ids null): no owner exists to authenticate
    # against, so a valid legacy token remains the only credential
    # (deliberate, documented exception — see the module docstring).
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
