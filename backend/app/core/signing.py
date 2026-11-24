"""Signed, expiring download links (Stage 2).

A token is ``base64url(payload).hex-hmac`` where the payload is
``job_id:stored_filename:expiry_epoch:owner_key`` (Stage 3) and the
HMAC-SHA256 key is the server secret (``JWT_SECRET_KEY`` from the
environment — never shipped to clients). ``owner_key`` is
``"u:<user_id>"`` | ``"g:<guest_id>"`` | ``"legacy"``; pre-Stage-3
tokens with the 3-part payload (no owner key) still verify as
``"legacy"``. Verification checks the signature with a constant-time
compare, the expiry, and — in the download endpoint — that the token's
owner key matches the job's actual owner, that the job is completed,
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


def owner_key_for_job(job) -> str:
    """Owner key for a job: ``"u:<user_id>"`` | ``"g:<guest_id>"`` | ``"legacy"``.

    ``"legacy"`` is a job with neither owner set (pre-Stage-3 rows).
    The key is bound into the download token so a token minted for one
    owner can never download another owner's file, even with a valid
    signature (see ``api.downloads``).
    """
    user_id = getattr(job, "user_id", None)
    if user_id:
        return f"u:{user_id}"
    guest_id = getattr(job, "guest_id", None)
    if guest_id:
        return f"g:{guest_id}"
    return "legacy"


def sign_download(
    job_id: str,
    stored_filename: str,
    owner_key: str | None = None,
    ttl_minutes: int | None = None,
) -> str:
    """Create a signed download token valid for ``ttl_minutes`` (default 60).

    The payload is ``job_id:stored_filename:expiry:owner_key`` where
    ``owner_key`` defaults to ``"legacy"``. Tokens minted before Stage 3
    (3-part payload, no owner key) still verify — see ``verify_download``.
    """
    ttl = ttl_minutes if ttl_minutes is not None else settings.download_link_ttl_minutes
    expiry = int(time.time()) + int(ttl) * 60
    key = owner_key or "legacy"
    payload = f"{job_id}{_SEPARATOR}{stored_filename}{_SEPARATOR}{expiry}{_SEPARATOR}{key}"
    payload_b64 = base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")
    sig = hmac.new(_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{sig}"


def verify_download(token: str) -> tuple[str, str, int, str] | None:
    """Verify a token; return ``(job_id, stored_filename, expiry, owner_key)`` or None.

    Accepts BOTH payload shapes: 4-part (Stage 3, owner-bound) and
    3-part (pre-Stage-3, verified as owner ``"legacy"``). Returns
    ``None`` for malformed, tampered, or expired tokens — callers
    must not distinguish the reason in their response.
    """
    try:
        payload_b64, sig = token.split(".", 1)
        payload = base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8")
        expected = hmac.new(_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            return None
        parts = payload.split(_SEPARATOR, 3)
        if len(parts) == 3:
            job_id, stored_filename, expiry_s = parts
            owner_key = "legacy"
        elif len(parts) == 4:
            job_id, stored_filename, expiry_s, owner_key = parts
        else:
            return None
        expiry = int(expiry_s)
    except (ValueError, UnicodeDecodeError):
        return None
    if expiry < int(time.time()):
        return None
    if "/" in stored_filename or "\\" in stored_filename or ".." in stored_filename:
        return None
    if owner_key != "legacy" and (
        not owner_key.startswith(("u:", "g:"))
        or len(owner_key) <= 2
        or ":" in owner_key[2:]
    ):
        return None
    return job_id, stored_filename, expiry, owner_key
