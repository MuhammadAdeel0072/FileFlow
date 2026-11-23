"""Signed, expiring download links (Stage 2).

A token is ``base64url(payload).hex-hmac`` where the payload is
``job_id:stored_filename:expiry_epoch`` and the HMAC-SHA256 key is the
server secret (``JWT_SECRET_KEY`` from the environment — never shipped to
clients). Verification checks the signature with a constant-time compare,
the expiry, and — in the download endpoint — that the job is completed,
its retention has not passed, and the file still exists on disk.

No token ever contains a filesystem path: only the job id and the
randomised stored filename.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time

from app.core.config import settings

_SEPARATOR = ":"


def _secret() -> bytes:
    return settings.jwt_secret_key.encode("utf-8")


def sign_download(job_id: str, stored_filename: str, ttl_minutes: int | None = None) -> str:
    """Create a signed download token valid for ``ttl_minutes`` (default 60)."""
    ttl = ttl_minutes if ttl_minutes is not None else settings.download_link_ttl_minutes
    expiry = int(time.time()) + int(ttl) * 60
    payload = f"{job_id}{_SEPARATOR}{stored_filename}{_SEPARATOR}{expiry}"
    payload_b64 = base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")
    sig = hmac.new(_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{sig}"


def verify_download(token: str) -> tuple[str, str, int] | None:
    """Verify a token; return ``(job_id, stored_filename, expiry)`` or None.

    Returns ``None`` for malformed, tampered, or expired tokens — callers
    must not distinguish the reason in their response.
    """
    try:
        payload_b64, sig = token.split(".", 1)
        payload = base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8")
        expected = hmac.new(_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            return None
        job_id, stored_filename, expiry_s = payload.split(_SEPARATOR, 2)
        expiry = int(expiry_s)
    except (ValueError, UnicodeDecodeError):
        return None
    if expiry < int(time.time()):
        return None
    if "/" in stored_filename or "\\" in stored_filename or ".." in stored_filename:
        return None
    return job_id, stored_filename, expiry
