"""Authentication primitives (Stage 3).

- Passwords: argon2 (argon2-cffi) — memory-hard, no 72-byte limit.
- Access tokens: JWT (python-jose, HS256, 30 min, ``sub`` = user id,
  ``type`` = ``"access"``). Short-lived; refresh via the opaque refresh
  token stored (SHA-256 hashed) in the ``sessions`` table.
- Refresh tokens: opaque random strings (``secrets.token_urlsafe(48)``);
  only the SHA-256 hash is ever stored or looked up.
- Email / password-reset tokens: HMAC-SHA256 over
  ``purpose:user_id:expiry_epoch:random`` with ``settings.jwt_secret_key``;
  the raw token is delivered to the user once, only its SHA-256 hash is
  stored in ``auth_tokens``. Verification is constant-time.

Naive UTC datetimes everywhere, matching the rest of the codebase.

``get_current_user``: Bearer auth. It rejects missing/invalid/expired
tokens and soft-deleted users with 401. It deliberately does NOT require
a verified email: login itself enforces verification, and once a user
has logged in (which requires verification) their Bearer token stays
usable — e.g. if verification state were ever re-checked here, a
legitimately logged-in session could be locked out by an admin action.
Unverified users can never obtain a token in the first place.
``get_optional_user`` never raises: it returns the user or ``None`` and
exists for owner/guest resolution in uploads (wired in by a later agent).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher as _Argon2Hasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy.orm import Session as DBSession

from app.core.config import settings
from app.db import get_session
from app.models import User

_ACCESS_TOKEN_TYPE = "access"

_ph = _Argon2Hasher()
_bearer = HTTPBearer(auto_error=False)


# ---------------------------------------------------------------------------
# Passwords (argon2)
# ---------------------------------------------------------------------------

def hash_password(password: str) -> str:
    """Hash a plaintext password with argon2."""
    return _ph.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Constant-ish argon2 verification; False on any mismatch/error."""
    try:
        return bool(_ph.verify(password_hash, password))
    except (VerifyMismatchError, Exception):
        return False


# ---------------------------------------------------------------------------
# JWT access tokens
# ---------------------------------------------------------------------------

def create_access_token(user_id: str) -> str:
    """Short-lived HS256 JWT: sub=user id, type="access", 30 min."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "type": _ACCESS_TOKEN_TYPE,
        "iat": int(now.timestamp()),
        "exp": int(
            (now + timedelta(minutes=settings.access_token_expire_minutes)).timestamp()
        ),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def _decode_access_token(token: str) -> str | None:
    """Return the user id from a valid access token, else None."""
    try:
        payload = jwt.decode(
            token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm]
        )
    except JWTError:
        return None
    if payload.get("type") != _ACCESS_TOKEN_TYPE:
        return None
    sub = payload.get("sub")
    return sub if isinstance(sub, str) and sub else None


def get_access_token_issued_at(token: str) -> datetime | None:
    """``iat`` of a valid access token as a naive UTC datetime, else None.

    The access token is minted at the same instant as the refresh
    session row for that login, so ``iat`` identifies which session a
    Bearer token belongs to (used by password change to keep the
    current session while revoking the others — the ``ff_refresh``
    cookie has path ``/api/auth`` and is not sent to
    ``/api/account/*``, so the cookie cannot identify it there).
    """
    try:
        payload = jwt.decode(
            token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm]
        )
    except JWTError:
        return None
    if payload.get("type") != _ACCESS_TOKEN_TYPE:
        return None
    iat = payload.get("iat")
    if not isinstance(iat, int):
        return None
    return datetime.fromtimestamp(iat, timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# Opaque refresh tokens (stored only as SHA-256)
# ---------------------------------------------------------------------------

def new_refresh_token() -> tuple[str, str]:
    """Return ``(raw_token, sha256_hex)`` for a fresh refresh token."""
    raw = secrets.token_urlsafe(48)
    return raw, hashlib.sha256(raw.encode("utf-8")).hexdigest()


def hash_refresh_token(raw_token: str) -> str:
    """SHA-256 hex of a raw refresh token (the lookup key in sessions)."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Email / password-reset tokens (HMAC, single-use, stored hashed)
# ---------------------------------------------------------------------------

def _token_secret() -> bytes:
    return settings.jwt_secret_key.encode("utf-8")


def issue_token(user_id: str, purpose: str, ttl_seconds: int) -> tuple[str, str]:
    """Issue a raw token and its storage hash.

    Raw token is ``base64url(purpose:user_id:expiry:random).hex-hmac``;
    the HMAC-SHA256 key is ``settings.jwt_secret_key``. Returns
    ``(raw_token, token_hash)`` where ``token_hash`` is the SHA-256 hex of
    the full raw token — that is what ``auth_tokens.token_hash`` stores.
    """
    expiry = int(time.time()) + int(ttl_seconds)
    random_part = secrets.token_urlsafe(32)
    payload = f"{purpose}:{user_id}:{expiry}:{random_part}"
    payload_b64 = base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")
    sig = hmac.new(_token_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    raw = f"{payload_b64}.{sig}"
    token_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return raw, token_hash


def verify_token(raw_token: str, purpose: str) -> tuple[str, int] | None:
    """Verify a raw token's HMAC + expiry + purpose.

    Returns ``(user_id, expiry_epoch)`` or ``None`` for malformed,
    tampered, expired, or wrong-purpose tokens. Callers must not
    distinguish the reason in their response. (Single-use / DB-row
    checks live in services.auth, which owns the auth_tokens rows.)
    """
    try:
        payload_b64, sig = raw_token.split(".", 1)
        payload = base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8")
        expected = hmac.new(
            _token_secret(), payload.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected, sig):
            return None
        token_purpose, user_id, expiry_s, _random = payload.split(":", 3)
        expiry = int(expiry_s)
    except (ValueError, UnicodeDecodeError):
        return None
    if token_purpose != purpose:
        return None
    if expiry < int(time.time()):
        return None
    if not user_id:
        return None
    return user_id, expiry


def hash_auth_token(raw_token: str) -> str:
    """SHA-256 hex of a raw email/reset token (the auth_tokens lookup)."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# FastAPI dependencies
# ---------------------------------------------------------------------------

def _user_from_bearer(
    credentials: HTTPAuthorizationCredentials | None, db: DBSession
) -> User | None:
    if credentials is None or credentials.scheme.lower() != "bearer":
        return None
    user_id = _decode_access_token(credentials.credentials)
    if user_id is None:
        return None
    user = db.get(User, user_id)
    if user is None or user.deleted_at is not None:
        return None
    return user


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: DBSession = Depends(get_session),
) -> User:
    """Bearer auth; 401 on missing/invalid/expired token or deleted user.

    Does NOT require a verified email (see module docstring: login
    enforces verification, so a Bearer token implies a verified login).
    """
    user = _user_from_bearer(credentials, db)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def get_optional_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: DBSession = Depends(get_session),
) -> User | None:
    """Bearer auth that never raises — returns the user or ``None``.

    Used by uploads for owner/guest resolution (wired in by a later
    agent); a missing, invalid, expired, or deleted-user token simply
    means "guest".
    """
    return _user_from_bearer(credentials, db)
