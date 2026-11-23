"""Monthly usage / quota service (Stage 3 part C).

Rules (see also ``services.auth.current_period_bounds`` and the plan
seed data — free 10/month, pro ``monthly_conversion_limit == 0`` which
is the UNLIMITED sentinel, not zero conversions):

- One ``UsageRecord`` per owner per calendar month. Exactly one of
  ``user_id`` / ``guest_id`` is set (DB CHECK constraint).
- Quota is CHECKED at upload time (403 when exhausted) and CONSUMED
  only when a conversion actually succeeds — failed conversions never
  consume quota (only the worker's success path calls
  ``consume_quota_on_completion``).
- Consumption is concurrency-safe: a single conditional ``UPDATE``
  (``SET conversions_used = conversions_used + 1 WHERE id = :id AND
  conversions_used < :limit``) executed + committed per call. The
  database, not application code, decides whether the increment
  happened, so N racing completions can never push usage past the
  limit — at most one of them wins the last slot. Unlimited plans
  increment unconditionally (same single UPDATE, no limit predicate).
  SQLite "database is locked" contention under concurrent writers is
  retried a few times with back-off.
- Guests are quota'd exactly like free users (10/month), keyed by
  their ``ff_guest`` cookie — best-effort, since a guest who clears
  cookies gets a fresh identity and a fresh quota.
- Legacy jobs (no owner at all) have nothing to charge: consumption
  for them is a no-op that returns True.
- Naive UTC datetimes everywhere, matching the rest of the codebase.
"""

from __future__ import annotations

import time
from datetime import datetime

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session as DBSession

from app.models import ConversionJob, Plan, Subscription, UsageRecord, User, _utcnow
from app.services.auth import current_period_bounds, get_user_plan_slug

# How many times a contended conditional UPDATE is retried on SQLite
# "database is locked" before giving up (returns False — the worker
# then fails the job with the quota error, it never over-counts).
_CONSUME_MAX_ATTEMPTS = 5


# ---------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------

def _plan_limit(session: DBSession, plan_slug: str) -> int:
    """Monthly conversion limit for a plan slug (0 = unlimited sentinel).

    Falls back to the seeded free/pro values when the plan row is
    missing (a DB created by Alembic alone has no plan rows until the
    app boots and seeds them).
    """
    plan = session.get(Plan, plan_slug)
    if plan is not None:
        return int(plan.monthly_conversion_limit)
    return 0 if plan_slug == "pro" else 10


def _active_plan_slug_for_user_id(session: DBSession, user_id: str) -> str:
    """Active subscription plan slug for a user id, else ``"free"``.

    Mirrors ``services.auth.get_user_plan_slug`` but takes an id, so
    the worker (which only has the job row) does not need a User object.
    """
    now = _utcnow()
    subscription = (
        session.query(Subscription)
        .filter(
            Subscription.user_id == user_id,
            Subscription.status == "active",
            Subscription.current_period_start <= now,
            Subscription.current_period_end > now,
        )
        .order_by(Subscription.current_period_start.desc())
        .first()
    )
    return subscription.plan_id if subscription is not None else "free"


# ---------------------------------------------------------------------------
# Usage records
# ---------------------------------------------------------------------------

def get_or_create_usage_record(
    session: DBSession,
    user_id: str | None = None,
    guest_id: str | None = None,
    period_start: datetime | None = None,
    period_end: datetime | None = None,
) -> UsageRecord:
    """Return the owner's UsageRecord for the period, creating it at 0.

    Exactly one of ``user_id`` / ``guest_id`` must be given (ValueError
    otherwise). ``period_start``/``period_end`` default to the current
    calendar month. The row is flushed (not committed) — callers that
    need it durable commit (the upload handler's commit; the consume
    path's own commit). A unique-violation race (two threads creating
    the same row) is resolved by re-reading the winner's row.
    """
    if (user_id is None) == (guest_id is None):
        raise ValueError("Exactly one of user_id / guest_id is required.")
    if period_start is None or period_end is None:
        period_start, period_end = current_period_bounds()
    if user_id is not None:
        existing = (
            session.query(UsageRecord)
            .filter(
                UsageRecord.user_id == user_id,
                UsageRecord.period_start == period_start,
            )
            .first()
        )
    else:
        existing = (
            session.query(UsageRecord)
            .filter(
                UsageRecord.guest_id == guest_id,
                UsageRecord.period_start == period_start,
            )
            .first()
        )
    if existing is not None:
        return existing
    record = UsageRecord(
        user_id=user_id,
        guest_id=guest_id,
        period_start=period_start,
        period_end=period_end,
        conversions_used=0,
    )
    session.add(record)
    try:
        session.flush()
    except IntegrityError:
        # Lost a creation race: the other writer's row is the record.
        session.rollback()
        return get_or_create_usage_record(
            session,
            user_id=user_id,
            guest_id=guest_id,
            period_start=period_start,
            period_end=period_end,
        )
    return record


# ---------------------------------------------------------------------------
# Quota check (upload time) + usage summary
# ---------------------------------------------------------------------------

def check_quota(
    session: DBSession, user: User | None, guest_id: str | None
) -> tuple[bool, int | None, int | None, str]:
    """Check whether the requester may start another conversion.

    Returns ``(allowed, remaining, limit, plan_slug)``. ``remaining``
    and ``limit`` are ``None`` for unlimited plans (pro, limit 0).
    ``allowed`` is False only when a limited plan is exhausted.
    Exactly one of ``user`` / ``guest_id`` must be given.
    """
    if (user is None) == (guest_id is None):
        raise ValueError("Exactly one of user / guest_id is required.")
    if user is not None:
        plan_slug = get_user_plan_slug(session, user)
        limit = _plan_limit(session, plan_slug)
        record = get_or_create_usage_record(session, user_id=user.id)
    else:
        plan_slug = "free"
        limit = _plan_limit(session, "free")
        record = get_or_create_usage_record(session, guest_id=guest_id)
    used = int(record.conversions_used)
    if limit == 0:
        return True, None, 0, plan_slug
    return used < limit, max(limit - used, 0), limit, plan_slug


def usage_for_period(
    session: DBSession,
    user: User | None = None,
    guest_id: str | None = None,
    period_start: datetime | None = None,
    period_end: datetime | None = None,
) -> dict:
    """Monthly usage summary for an owner.

    Returns ``{period_start, period_end, conversions_used,
    conversions_remaining}`` with ISO-8601 period strings and
    ``conversions_remaining`` ``None`` for unlimited plans. Exactly one
    of ``user`` / ``guest_id`` must be given.
    """
    if (user is None) == (guest_id is None):
        raise ValueError("Exactly one of user / guest_id is required.")
    if period_start is None or period_end is None:
        period_start, period_end = current_period_bounds()
    if user is not None:
        plan_slug = get_user_plan_slug(session, user)
        limit = _plan_limit(session, plan_slug)
        record = get_or_create_usage_record(
            session, user_id=user.id,
            period_start=period_start, period_end=period_end,
        )
    else:
        limit = _plan_limit(session, "free")
        record = get_or_create_usage_record(
            session, guest_id=guest_id,
            period_start=period_start, period_end=period_end,
        )
    used = int(record.conversions_used)
    return {
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "conversions_used": used,
        "conversions_remaining": None if limit == 0 else max(limit - used, 0),
    }


# ---------------------------------------------------------------------------
# Quota consumption (worker success path only)
# ---------------------------------------------------------------------------

def consume_quota_on_completion(session: DBSession, job: ConversionJob) -> bool:
    """Atomically consume one conversion for the job's owner.

    Returns True only when the counter actually incremented. For a
    limited plan the increment is a conditional UPDATE
    (``... AND conversions_used < :limit``), so a job that finishes
    after the limit was reached (race between the upload-time check
    and completion) returns False instead of over-counting — the
    worker then fails the job with the quota error. Unlimited plans
    increment unconditionally. Legacy jobs (no owner) consume nothing
    and return True. The UPDATE is committed inside this function so
    the row is durable (and the SQLite write lock released) before the
    worker goes on to mark the job completed.
    """
    # Resolve the owner + limit once; the record row itself is
    # re-resolved on every attempt, because a rollback after a locked
    # UPDATE would also undo a record this call had just created.
    if job.user_id is not None:
        plan_slug = _active_plan_slug_for_user_id(session, job.user_id)
        limit = _plan_limit(session, plan_slug)
        owner_kwargs = {"user_id": job.user_id}
    elif job.guest_id is not None:
        limit = _plan_limit(session, "free")
        owner_kwargs = {"guest_id": job.guest_id}
    else:
        return True  # legacy job: no owner to charge

    def _stmt(record_id: str):
        if limit == 0:
            return (
                update(UsageRecord)
                .where(UsageRecord.id == record_id)
                .values(conversions_used=UsageRecord.conversions_used + 1)
            )
        return (
            update(UsageRecord)
            .where(
                UsageRecord.id == record_id,
                UsageRecord.conversions_used < limit,
            )
            .values(conversions_used=UsageRecord.conversions_used + 1)
        )

    last_error: Exception | None = None
    for attempt in range(_CONSUME_MAX_ATTEMPTS):
        try:
            record = get_or_create_usage_record(session, **owner_kwargs)
            result = session.execute(_stmt(record.id))
            session.commit()
            return result.rowcount == 1
        except OperationalError as exc:
            # SQLite write contention between racing workers; back off
            # and retry the same conditional UPDATE (it is idempotent
            # in effect — at most one increment per call).
            last_error = exc
            session.rollback()
            time.sleep(0.05 * (attempt + 1))
    raise last_error  # pragma: no cover - only if SQLite stays locked
