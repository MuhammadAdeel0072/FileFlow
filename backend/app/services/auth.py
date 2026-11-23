"""Auth service (Stage 3): registration, login, sessions, tokens, plans.

Rules enforced here (the API layer only maps errors to HTTP statuses):

- Email: regex + length checks (no ``EmailStr`` — email-validator is not
  installed). Password: >= 8 characters.
- Registration duplicate -> 400 "An account with this email already
  exists". This *is* address enumeration, but registration is not login:
  the duplicate must be visible so a user who already has an account is
  told to sign in instead of silently "succeeding" and never receiving a
  verification email. Login and forgot-password stay generic.
- Login requires a verified email (403 "Please verify your email first").
  Wrong password / unknown email -> 401 with one generic message.
- Refresh rotation: verify the stored hash, check expiry/revocation,
  revoke the old session row, issue a new one. Old tokens are rejected
  after rotation.
- Email/reset tokens are single-use: ``used_at`` is set on first use and
  reused/expired tokens are rejected. Forgot-password always reports the
  same generic success and creates a token only if the account exists
  AND is verified — so no token row (and no email) ever leaks existence.
- Usage/quota periods are calendar months (see ``current_period_bounds``).

Plans are seeded idempotently by ``seed_plans``: free = 10 conversions /
month, 25 MB, no priority queue, 30 days history; pro = monthly limit 0
(the unlimited sentinel — 0 means "no numeric cap, subject to fair use",
NOT zero conversions), 100 MB, priority queue, 365 days history.
``init_db`` calls ``seed_plans`` so tests calling ``init_db`` get plans
too; the app lifespan relies on the same call.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from sqlalchemy.orm import Session as DBSession

from app.core.config import settings
from app.core.security import (
    create_access_token,
    hash_auth_token,
    hash_password,
    hash_refresh_token,
    issue_token,
    new_refresh_token,
    verify_password,
    verify_token,
)
from app.models import AuthToken, Plan, Session, Subscription, User, _utcnow

# RFC 5322-ish practical check (no email-validator installed): one @,
# non-empty local + domain parts, a dotted domain with a >= 2-char TLD.
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
_MAX_EMAIL_LEN = 254
_MAX_LOCAL_LEN = 64
_MIN_PASSWORD_LEN = 8

_REFRESH_COOKIE_DAYS = settings.refresh_token_expire_days


class AuthError(Exception):
    """Service-level auth failure; ``status_code`` maps to the HTTP one."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def validate_email(email: str) -> str:
    """Normalise (lowercase, strip) and validate an email address.

    Raises ``AuthError`` (400) on any failure. No EmailStr: email-validator
    is not installed.
    """
    cleaned = (email or "").strip().lower()
    if not cleaned or len(cleaned) > _MAX_EMAIL_LEN:
        raise AuthError(400, "Please enter a valid email address.")
    local, _, _domain = cleaned.partition("@")
    if not local or len(local) > _MAX_LOCAL_LEN or not _EMAIL_RE.match(cleaned):
        raise AuthError(400, "Please enter a valid email address.")
    return cleaned


def validate_password(password: str) -> None:
    """Passwords must be at least 8 characters. Raises AuthError (400)."""
    if not password or len(password) < _MIN_PASSWORD_LEN:
        raise AuthError(400, "Password must be at least 8 characters long.")


# ---------------------------------------------------------------------------
# Calendar-month usage periods
# ---------------------------------------------------------------------------

def current_period_bounds(now: datetime | None = None) -> tuple[datetime, datetime]:
    """(period_start, period_end) for the calendar month containing ``now``.

    Naive UTC; start = 1st of this month 00:00, end = 1st of next month.
    This is the usage/quota period rule for free subscriptions and
    UsageRecord rows.
    """
    now = now or _utcnow()
    start = datetime(now.year, now.month, 1)
    if now.month == 12:
        end = datetime(now.year + 1, 1, 1)
    else:
        end = datetime(now.year, now.month + 1, 1)
    return start, end


# ---------------------------------------------------------------------------
# Plans / subscriptions (seeding)
# ---------------------------------------------------------------------------

_PLAN_DEFS = (
    {
        "id": "free",
        "name": "Free",
        "monthly_conversion_limit": 10,
        "max_file_size_mb": 25,
        "priority_queue": False,
        "history_days": 30,
    },
    {
        "id": "pro",
        "name": "Pro",
        # 0 = unlimited sentinel (no numeric cap, subject to fair use).
        "monthly_conversion_limit": 0,
        "max_file_size_mb": 100,
        "priority_queue": True,
        "history_days": 365,
    },
)


def seed_plans(session: DBSession) -> None:
    """Idempotent upsert of the free/pro plan rows (safe to call twice)."""
    for plan_def in _PLAN_DEFS:
        plan = session.get(Plan, plan_def["id"])
        if plan is None:
            session.add(Plan(**plan_def))
        else:
            for key, value in plan_def.items():
                if key != "id":
                    setattr(plan, key, value)
    session.flush()


def seed_free_subscription(session: DBSession, user: User) -> Subscription:
    """Create the user's free Subscription for the current calendar month."""
    start, end = current_period_bounds()
    subscription = Subscription(
        user_id=user.id,
        plan_id="free",
        status="active",
        current_period_start=start,
        current_period_end=end,
    )
    session.add(subscription)
    session.flush()
    return subscription


def get_user_plan_slug(session: DBSession, user: User) -> str:
    """Plan slug of the user's active subscription, else "free"."""
    now = _utcnow()
    subscription = (
        session.query(Subscription)
        .filter(
            Subscription.user_id == user.id,
            Subscription.status == "active",
            Subscription.current_period_start <= now,
            Subscription.current_period_end > now,
        )
        .order_by(Subscription.current_period_start.desc())
        .first()
    )
    return subscription.plan_id if subscription is not None else "free"


# ---------------------------------------------------------------------------
# Email / reset token issuance (raw token returned once, hash stored)
# ---------------------------------------------------------------------------

def _store_token(
    session: DBSession, user: User, purpose: str, ttl_seconds: int
) -> str:
    raw, token_hash = issue_token(user.id, purpose, ttl_seconds)
    expires_at = _utcnow() + timedelta(seconds=ttl_seconds)
    session.add(
        AuthToken(
            user_id=user.id,
            purpose=purpose,
            token_hash=token_hash,
            expires_at=expires_at,
        )
    )
    session.flush()
    return raw


def issue_email_verification_token(session: DBSession, user: User) -> str:
    """Create a verify_email token row; return the raw token (once)."""
    return _store_token(
        session, user, "verify_email", settings.email_token_ttl_hours * 3600
    )


def issue_password_reset_token(session: DBSession, user: User) -> str:
    """Create a reset_password token row; return the raw token (once)."""
    return _store_token(
        session, user, "reset_password", settings.password_reset_token_ttl_minutes * 60
    )


def verification_link(raw_token: str) -> str:
    """Frontend link carrying the raw verification token.

    The page lives at ``/auth/verify-email`` (Stage 3 frontend); the
    earlier ``/verify-email`` path never existed — fixed in Stage 3 C.
    """
    return f"{settings.frontend_url}/auth/verify-email?token={raw_token}"


def password_reset_link(raw_token: str) -> str:
    """Frontend link carrying the raw password-reset token.

    The page lives at ``/auth/reset-password`` (Stage 3 frontend); the
    earlier ``/reset-password`` path never existed — fixed in Stage 3 C.
    """
    return f"{settings.frontend_url}/auth/reset-password?token={raw_token}"


# ---------------------------------------------------------------------------
# Registration / login / sessions
# ---------------------------------------------------------------------------

def register_user(session: DBSession, email: str, password: str) -> User:
    """Create a user + free subscription. Raises AuthError (400) on bad
    input or a duplicate email (message is explicit — see module docstring).
    """
    cleaned_email = validate_email(email)
    validate_password(password)
    existing = session.query(User).filter(User.email == cleaned_email).first()
    if existing is not None:
        raise AuthError(400, "An account with this email already exists.")
    user = User(email=cleaned_email, password_hash=hash_password(password))
    session.add(user)
    session.flush()
    seed_plans(session)
    seed_free_subscription(session, user)
    session.commit()
    return user


def _new_session_row(session: DBSession, user: User) -> tuple[str, Session]:
    raw_refresh, refresh_hash = new_refresh_token()
    row = Session(
        user_id=user.id,
        refresh_token_hash=refresh_hash,
        expires_at=_utcnow() + timedelta(days=_REFRESH_COOKIE_DAYS),
    )
    session.add(row)
    session.flush()
    return raw_refresh, row


def login_user(session: DBSession, email: str, password: str) -> tuple[User, str, str]:
    """Verify credentials; return ``(user, access_token, raw_refresh)``.

    401 (generic) for unknown email / wrong password / deleted account;
    403 when the email is not yet verified. Creates a Session row.
    """
    cleaned_email = (email or "").strip().lower()
    user = session.query(User).filter(User.email == cleaned_email).first()
    if user is None or user.deleted_at is not None:
        raise AuthError(401, "Invalid email or password.")
    if not verify_password(password, user.password_hash):
        raise AuthError(401, "Invalid email or password.")
    if user.email_verified_at is None:
        raise AuthError(403, "Please verify your email first.")
    raw_refresh, _row = _new_session_row(session, user)
    session.commit()
    return user, create_access_token(user.id), raw_refresh


def _find_live_session(session: DBSession, raw_refresh: str) -> Session | None:
    row = (
        session.query(Session)
        .filter(Session.refresh_token_hash == hash_refresh_token(raw_refresh))
        .first()
    )
    if row is None or row.revoked_at is not None:
        return None
    if row.expires_at <= _utcnow():
        return None
    return row


def rotate_refresh_token(
    session: DBSession, raw_refresh: str
) -> tuple[User, str, str]:
    """Rotate a refresh token; return ``(user, new_access, new_raw)``.

    The old session row is revoked, so the old cookie is rejected after
    rotation. Raises AuthError (401) for unknown/expired/revoked tokens.
    """
    row = _find_live_session(session, raw_refresh)
    if row is None:
        raise AuthError(401, "Invalid or expired refresh token.")
    user = session.get(User, row.user_id)
    if user is None or user.deleted_at is not None:
        raise AuthError(401, "Invalid or expired refresh token.")
    row.revoked_at = _utcnow()
    new_raw, _new_row = _new_session_row(session, user)
    session.commit()
    return user, create_access_token(user.id), new_raw


def logout(session: DBSession, raw_refresh: str | None) -> bool:
    """Revoke the session for ``raw_refresh`` (if any). Always safe to
    call; returns True when a live session was revoked."""
    if not raw_refresh:
        return False
    row = _find_live_session(session, raw_refresh)
    if row is None:
        return False
    row.revoked_at = _utcnow()
    session.commit()
    return True


# ---------------------------------------------------------------------------
# Email verification / password reset (single-use tokens)
# ---------------------------------------------------------------------------

def _consume_token(
    session: DBSession, raw_token: str, purpose: str
) -> AuthToken | None:
    """Validate a raw token against its stored row; mark it used.

    Returns the row or None (HMAC fail, no row, wrong purpose, expired,
    or already used — callers report one generic message for all cases).
    """
    verified = verify_token(raw_token, purpose)
    if verified is None:
        return None
    user_id, _expiry = verified
    row = (
        session.query(AuthToken)
        .filter(AuthToken.token_hash == hash_auth_token(raw_token))
        .first()
    )
    if row is None or row.user_id != user_id or row.purpose != purpose:
        return None
    if row.used_at is not None or row.expires_at <= _utcnow():
        return None
    row.used_at = _utcnow()
    session.flush()
    return row


def verify_email_token(session: DBSession, raw_token: str) -> User | None:
    """Consume a verify_email token; set email_verified_at. None on any
    invalid/expired/reused token."""
    row = _consume_token(session, raw_token, "verify_email")
    if row is None:
        return None
    user = session.get(User, row.user_id)
    if user is None or user.deleted_at is not None:
        return None
    if user.email_verified_at is None:
        user.email_verified_at = _utcnow()
    session.commit()
    return user


def request_password_reset(session: DBSession, email: str) -> str | None:
    """Create a reset token only if the account exists AND is verified.

    Returns the raw token, or None (caller reports the same generic
    success either way, so existence is never leaked). No token row is
    created for unknown/unverified emails.
    """
    cleaned_email = (email or "").strip().lower()
    user = session.query(User).filter(User.email == cleaned_email).first()
    if user is None or user.deleted_at is not None or user.email_verified_at is None:
        return None
    raw = issue_password_reset_token(session, user)
    session.commit()
    return raw


def reset_password(session: DBSession, raw_token: str, new_password: str) -> User | None:
    """Consume a reset_password token and set the new password.

    Returns the user, or None for any invalid/expired/reused token or a
    too-short password (callers report one generic message; a short
    password is indistinguishable from an invalid token to the client).
    """
    try:
        validate_password(new_password)
    except AuthError:
        return None
    row = _consume_token(session, raw_token, "reset_password")
    if row is None:
        return None
    user = session.get(User, row.user_id)
    if user is None or user.deleted_at is not None:
        return None
    user.password_hash = hash_password(new_password)
    # Invalidate all other live sessions: a reset logs other devices out.
    live = (
        session.query(Session)
        .filter(
            Session.user_id == user.id,
            Session.revoked_at.is_(None),
            Session.expires_at > _utcnow(),
        )
        .all()
    )
    for other in live:
        other.revoked_at = _utcnow()
    session.commit()
    return user
