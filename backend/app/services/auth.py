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
  after rotation. Re-presenting a rotated/revoked token is treated as
  reuse: the whole session family is revoked (P0-5).
- Email/reset tokens are single-use: ``used_at`` is set on first use and
  reused/expired tokens are rejected. Issuing a token invalidates all
  other live tokens of the same purpose for the user, and a successful
  consume invalidates the remaining live ones (P1-3). Consumption is a
  single conditional UPDATE so concurrent replays cannot double-use a
  token (P1-4).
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
import secrets
import time
from datetime import datetime, timedelta

from sqlalchemy import update
from sqlalchemy.exc import OperationalError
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
# Argon2 over a multi-MB password is a CPU DoS vector: cap the length.
_MAX_PASSWORD_LEN = 128

_REFRESH_COOKIE_DAYS = settings.refresh_token_expire_days

# Lazily-created argon2 hash of an unknowable random value, used as the
# dummy hash for unknown/deleted users at login (P1-12): the login path
# always pays for one argon2 verify, so timing does not leak whether
# the account exists.
_DUMMY_PASSWORD_HASH: str | None = None


def _dummy_password_hash() -> str:
    global _DUMMY_PASSWORD_HASH
    if _DUMMY_PASSWORD_HASH is None:
        _DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))
    return _DUMMY_PASSWORD_HASH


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
    """Passwords must be 8..128 characters. Raises AuthError (400).

    The 128-char cap bounds argon2 work: an unbounded password is a
    CPU DoS vector (P1-12)."""
    if not password or len(password) < _MIN_PASSWORD_LEN:
        raise AuthError(400, "Password must be at least 8 characters long.")
    if len(password) > _MAX_PASSWORD_LEN:
        raise AuthError(400, "Password must be at most 128 characters long.")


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
    """Insert plan rows that are missing; never touch existing rows.

    Earlier versions overwrote every field of existing plan rows on
    every call, silently reverting any operator DB tuning (P1-5).
    Insert-if-absent only: a missing row is created with the defaults,
    an existing row (even a customised one) is left exactly as-is.
    """
    for plan_def in _PLAN_DEFS:
        plan = session.get(Plan, plan_def["id"])
        if plan is None:
            session.add(Plan(**plan_def))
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
    """Plan slug of the user's active subscription, else "free".

    An otherwise-active subscription whose period has ended is rolled
    forward by whole calendar months instead of downgrading the user
    (P1-6): see ``_active_subscription``.
    """
    subscription = _active_subscription(session, user.id)
    return subscription.plan_id if subscription is not None else "free"


def get_user_plan_slug_by_id(session: DBSession, user_id: str) -> str:
    """``get_user_plan_slug`` for callers that only have a user id."""
    subscription = _active_subscription(session, user_id)
    return subscription.plan_id if subscription is not None else "free"


def _next_month_start(dt: datetime) -> datetime:
    """First day of the calendar month after ``dt`` (``dt`` is a 1st)."""
    if dt.month == 12:
        return datetime(dt.year + 1, 1, 1)
    return datetime(dt.year, dt.month + 1, 1)


def _active_subscription(
    session: DBSession, user_id: str
) -> Subscription | None:
    """The user's latest active subscription, rolling its period forward.

    P1-6: there is no billing/Stripe yet, so no real renewal exists.
    The honest minimal fix: when an otherwise-active subscription's
    period has ended, advance ``current_period_start``/``end`` by one
    calendar month at a time until the period covers now, instead of
    silently falling back to free limits. Real billing renewal is
    pending Stripe — when it lands, this roll-forward must be replaced
    by a payment-gated renewal (a lapsed payment must then downgrade,
    not roll forward).

    The roll-forward is flushed, not committed: it persists when the
    caller's transaction commits, and is recomputed idempotently on
    the next read if the transaction rolls back, so a read-only caller
    still sees the correct plan.
    """
    now = _utcnow()
    subscription = (
        session.query(Subscription)
        .filter(
            Subscription.user_id == user_id,
            Subscription.status == "active",
        )
        .order_by(Subscription.current_period_start.desc())
        .first()
    )
    if subscription is None:
        return None
    if subscription.current_period_start > now:
        # Period has not started yet: not active for this moment.
        return None
    if subscription.current_period_end <= now:
        while subscription.current_period_end <= now:
            subscription.current_period_start = subscription.current_period_end
            subscription.current_period_end = _next_month_start(
                subscription.current_period_end
            )
        session.flush()
    return subscription


# ---------------------------------------------------------------------------
# Email / reset token issuance (raw token returned once, hash stored)
# ---------------------------------------------------------------------------

def _invalidate_live_tokens(
    session: DBSession, user_id: str, purpose: str
) -> None:
    """Expire all live (unused, unexpired) tokens of ``purpose`` for a user.

    P1-3 sibling invalidation: only the newest token of a purpose stays
    usable. Expired (not ``used_at``) so the rows keep an honest audit
    trail — they were superseded, not consumed.
    """
    now = _utcnow()
    session.query(AuthToken).filter(
        AuthToken.user_id == user_id,
        AuthToken.purpose == purpose,
        AuthToken.used_at.is_(None),
        AuthToken.expires_at > now,
    ).update(
        {AuthToken.expires_at: now}, synchronize_session=False
    )


def _store_token(
    session: DBSession, user: User, purpose: str, ttl_seconds: int
) -> str:
    # P1-3: a newly issued token supersedes any live sibling tokens.
    _invalidate_live_tokens(session, user.id, purpose)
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

    401 (one generic message) for unknown email / wrong password /
    deleted account / unverified email. The unverified case used to
    return 403 "Please verify your email first", which proved the
    account exists AND the password was correct — that leak is fixed
    (P1-1): unverified logins are now indistinguishable from wrong
    credentials. An unverified user can still recover via the
    resend-verification endpoint. A dummy argon2 verify runs for
    unknown/deleted users so timing does not leak existence (P1-12).
    Creates a Session row.
    """
    cleaned_email = (email or "").strip().lower()
    user = session.query(User).filter(User.email == cleaned_email).first()
    if user is None or user.deleted_at is not None:
        # Dummy verify: same argon2 cost as a real check, so an
        # attacker cannot tell "no such account" from "wrong password"
        # by timing.
        verify_password(password, _dummy_password_hash())
        raise AuthError(401, "Invalid email or password.")
    if not verify_password(password, user.password_hash):
        raise AuthError(401, "Invalid email or password.")
    if user.email_verified_at is None:
        raise AuthError(401, "Invalid email or password.")
    raw_refresh, _row = _new_session_row(session, user)
    session.commit()
    return user, create_access_token(user.id), raw_refresh


def revoke_all_sessions(
    session: DBSession, user_id: str, except_session_id: str | None = None
) -> int:
    """Revoke every live refresh session for a user (P1-2).

    ``except_session_id`` keeps one session (the caller's current one,
    e.g. on password change) so the user is not logged out mid-flow.
    Flushes; the caller commits. Returns the number revoked.
    """
    now = _utcnow()
    query = session.query(Session).filter(
        Session.user_id == user_id,
        Session.revoked_at.is_(None),
    )
    if except_session_id is not None:
        query = query.filter(Session.id != except_session_id)
    return query.update(
        {Session.revoked_at: now}, synchronize_session=False
    )


def rotate_refresh_token(
    session: DBSession, raw_refresh: str
) -> tuple[User, str, str]:
    """Rotate a refresh token; return ``(user, new_access, new_raw)``.

    The old session row is revoked with a single conditional UPDATE
    (``revoked_at IS NULL AND expires_at > now``), so concurrent
    replays cannot both succeed (P1-4). Raises AuthError (401) for
    unknown/expired/revoked tokens. P0-5 reuse detection: if the
    presented token's hash matches a session row that exists but is
    revoked/expired — i.e. it was once valid and has been rotated —
    the whole session family is revoked (a stolen rotated token is
    evidence of compromise) and the caller still gets a plain 401.
    """
    token_hash = hash_refresh_token(raw_refresh)
    now = _utcnow()
    stmt = (
        update(Session)
        .where(
            Session.refresh_token_hash == token_hash,
            Session.revoked_at.is_(None),
            Session.expires_at > now,
        )
        .values(revoked_at=now)
        .returning(Session)
    )
    row = session.execute(stmt).scalar_one_or_none()
    if row is None:
        existing = (
            session.query(Session)
            .filter(Session.refresh_token_hash == token_hash)
            .first()
        )
        if existing is not None:
            # Reuse of a once-valid token: revoke the whole family.
            revoke_all_sessions(session, existing.user_id)
            session.commit()
        raise AuthError(401, "Invalid or expired refresh token.")
    user = session.get(User, row.user_id)
    if user is None or user.deleted_at is not None:
        raise AuthError(401, "Invalid or expired refresh token.")
    new_raw, _new_row = _new_session_row(session, user)
    session.commit()
    return user, create_access_token(user.id), new_raw


def logout(session: DBSession, raw_refresh: str | None) -> bool:
    """Revoke the session for ``raw_refresh`` (if any). Always safe to
    call; returns True when a live session was revoked."""
    if not raw_refresh:
        return False
    now = _utcnow()
    result = session.execute(
        update(Session)
        .where(
            Session.refresh_token_hash == hash_refresh_token(raw_refresh),
            Session.revoked_at.is_(None),
            Session.expires_at > now,
        )
        .values(revoked_at=now)
    )
    if result.rowcount == 0:
        return False
    session.commit()
    return True


def logout_all(session: DBSession, user: User) -> int:
    """Revoke ALL refresh sessions for the user (P1-2). Commits.

    Access tokens are short-lived (30 min) and are not revoked — they
    simply expire; the refresh family being dead means no new access
    token can be minted. Returns the number of sessions revoked.
    """
    count = revoke_all_sessions(session, user.id)
    session.commit()
    return count


# ---------------------------------------------------------------------------
# Email verification / password reset (single-use tokens)
# ---------------------------------------------------------------------------

def _consume_token(
    session: DBSession, raw_token: str, purpose: str
) -> AuthToken | None:
    """Validate a raw token against its stored row; mark it used.

    Returns the row or None (HMAC fail, no row, wrong purpose, expired,
    or already used — callers report one generic message for all cases).

    P1-4 atomicity: the consume is ONE conditional UPDATE
    (``used_at IS NULL AND expires_at > now``) with RETURNING, so two
    concurrent replays cannot both succeed — exactly one UPDATE wins
    the row. A transient SQLite lock is retried a few times.
    On success the remaining live sibling tokens of the same purpose
    are invalidated (P1-3).
    """
    verified = verify_token(raw_token, purpose)
    if verified is None:
        return None
    user_id, _expiry = verified
    now = _utcnow()
    stmt = (
        update(AuthToken)
        .where(
            AuthToken.token_hash == hash_auth_token(raw_token),
            AuthToken.user_id == user_id,
            AuthToken.purpose == purpose,
            AuthToken.used_at.is_(None),
            AuthToken.expires_at > now,
        )
        .values(used_at=now)
        .returning(AuthToken)
    )
    row: AuthToken | None = None
    last_error: Exception | None = None
    for _attempt in range(5):
        try:
            row = session.execute(stmt).scalar_one_or_none()
            break
        except OperationalError as exc:
            last_error = exc
            session.rollback()
            time.sleep(0.05 * (_attempt + 1))
    if row is None:
        if last_error is not None:
            raise last_error
        return None
    session.flush()
    # P1-3: consuming one token invalidates the remaining live ones.
    _invalidate_live_tokens(session, user_id, purpose)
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


def request_email_verification_resend(
    session: DBSession, email: str
) -> str | None:
    """Issue a fresh verification token for an unverified account (P0-2).

    Returns the raw token, or None when there is nothing to send: the
    address is malformed, no account exists, the account is deleted,
    or it is already verified. The caller always reports the same
    generic 200, so existence is never leaked. Issuing the new token
    invalidates prior live verification tokens (P1-3, via
    ``_store_token``).
    """
    try:
        cleaned_email = validate_email(email)
    except AuthError:
        return None
    user = session.query(User).filter(User.email == cleaned_email).first()
    if (
        user is None
        or user.deleted_at is not None
        or user.email_verified_at is not None
    ):
        return None
    raw = issue_email_verification_token(session, user)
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
    # Invalidate ALL refresh sessions: a reset logs other devices out.
    # (Verified in P1-2: this already revoked live sessions; it now
    # uses the shared helper. Access tokens live up to 30 min — that
    # residual window is accepted, no new access token can be minted.)
    revoke_all_sessions(session, user.id)
    session.commit()
    return user
