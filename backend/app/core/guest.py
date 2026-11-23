"""Guest identity (Stage 3 part C).

Anonymous users are identified only by a cookie, ``ff_guest`` — a random
UUID4 hex value, HttpOnly, SameSite=Lax, Secure only in production,
path ``"/"``, 365-day lifetime. It is the guest's *only* identity: quota
records, job ownership and guest download access are all keyed off it,
so it is best-effort by design (a guest who clears cookies gets a new
identity and loses access to their old jobs — there is no account to
recover them with).

``read_guest_id`` never raises and returns ``None`` for a missing or
malformed cookie. ``get_or_issue_guest_id`` reuses a valid cookie and
only sets a new one when there is none (or it is invalid).
"""

from __future__ import annotations

import uuid

from fastapi import Request, Response

from app.core.config import settings

GUEST_COOKIE_NAME = "ff_guest"
GUEST_COOKIE_PATH = "/"
# 365 days, in seconds — matches the "guest cookie lives a year" rule.
GUEST_COOKIE_MAX_AGE = 365 * 24 * 3600


def _is_valid_guest_id(value: str | None) -> bool:
    """True when ``value`` parses as a UUID (uuid4 hex in practice)."""
    if not value or not isinstance(value, str):
        return False
    try:
        uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return False
    return True


def read_guest_id(request: Request | None) -> str | None:
    """Return the guest id from the ``ff_guest`` cookie, or ``None``.

    Never raises: a missing request, a missing cookie, or a malformed
    value all mean "no guest identity".
    """
    try:
        if request is None:
            return None
        value = request.cookies.get(GUEST_COOKIE_NAME)
    except Exception:
        return None
    if not _is_valid_guest_id(value):
        return None
    return value


def get_or_issue_guest_id(request: Request, response: Response) -> str:
    """Return the request's guest id, issuing + setting a cookie if needed.

    A valid existing cookie is reused (no new cookie is set); an absent
    or invalid cookie gets a fresh uuid4 hex and a ``Set-Cookie`` on the
    response (HttpOnly, SameSite=Lax, Secure iff production, path "/",
    max_age 365 days).
    """
    existing = read_guest_id(request)
    if existing is not None:
        return existing
    guest_id = uuid.uuid4().hex
    response.set_cookie(
        GUEST_COOKIE_NAME,
        guest_id,
        max_age=GUEST_COOKIE_MAX_AGE,
        path=GUEST_COOKIE_PATH,
        httponly=True,
        secure=settings.environment == "production",
        samesite="lax",
    )
    return guest_id
