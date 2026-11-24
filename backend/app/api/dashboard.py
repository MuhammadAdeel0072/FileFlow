"""Dashboard + account API (Stage 3 part C) — all Bearer-protected.

- ``GET /api/dashboard/overview`` — plan, this month's usage, the
  user's 5 most recent jobs.
- ``GET /api/dashboard/history`` — the user's jobs, newest first,
  paginated, limited to the plan's ``history_days`` window.
- ``GET /api/account/me`` — profile + plan + this month's usage.
- ``PATCH /api/account/password`` — change password (current password
  verified with argon2; new password >= 8 chars). All OTHER refresh
  sessions are revoked (P1-2); the session behind the request's
  ``ff_refresh`` cookie is kept, so the user is not logged out
  mid-flow. A password *reset* (forgot-password flow) revokes every
  session.
- ``DELETE /api/account`` — soft delete, password-gated (P0-4): the
  request body must carry the current password, verified with argon2;
  the endpoint is rate-limited (10/hour per user, the change-password
  ceiling). ``deleted_at`` set, all refresh sessions revoked, email
  replaced with an anonymised ``deleted-<uuid>@deleted.invalid``
  address (which also frees the original address for re-registration),
  and ``password_hash`` replaced with the argon2 hash of an unknowable
  random value, so the account can never be logged into again. Jobs
  are KEPT, still pointing at the soft-deleted (anonymised) user row:
  nobody can ever authenticate as that user again, so the jobs are
  effectively ownerless and inaccessible — they are deliberately NOT
  nulled to ``user_id=None``, because that would reclassify them as
  legacy jobs and make their metadata world-readable via the legacy
  access rule (``GET /api/jobs/{id}`` allows anyone for legacy jobs).
  The user's stored files are deleted immediately at deletion time
  (P2-11) instead of waiting for the hourly sweep; the retention sweep
  remains as a backstop.

``monthly_conversion_limit`` is ``null`` in responses when the plan is
unlimited (pro, limit 0 sentinel); ``conversions_remaining`` is
likewise ``null`` for unlimited plans.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session as DBSession

from app.api.uploads import job_to_dict
from app.core.rate_limit import (
    limit_account_me,
    limit_change_password,
    limit_dashboard_history,
    limit_dashboard_overview,
    limit_delete_account,
)
from app.core.security import (
    get_access_token_issued_at,
    get_current_user,
    hash_password,
    hash_refresh_token,
    verify_password,
)
from app.core.storage import storage_root, stored_file_path
from app.db import get_session
from app.models import (
    ConversionJob,
    ConvertedFile,
    Plan,
    Session as SessionRow,
    UploadedFile,
    User,
)
from app.services import auth as auth_service
from app.services.usage import usage_for_period

router = APIRouter(tags=["dashboard", "account"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _plan(session: DBSession, user: User) -> Plan:
    """The user's active plan row (transient fallback if rows missing)."""
    slug = auth_service.get_user_plan_slug(session, user)
    plan = session.get(Plan, slug)
    if plan is not None:
        return plan
    # DB created by Alembic alone has no plan rows until the app boots
    # and seeds them — fall back to the seeded values, unpersisted.
    if slug == "pro":
        return Plan(
            id="pro", name="Pro", monthly_conversion_limit=0,
            max_file_size_mb=100, priority_queue=True, history_days=365,
        )
    return Plan(
        id="free", name="Free", monthly_conversion_limit=10,
        max_file_size_mb=25, priority_queue=False, history_days=30,
    )


def _plan_dict(plan: Plan) -> dict:
    return {
        "slug": plan.id,
        "name": plan.name,
        # 0 is the unlimited sentinel -> null in the API.
        "monthly_conversion_limit": (
            None if plan.monthly_conversion_limit == 0
            else plan.monthly_conversion_limit
        ),
        "max_file_size_mb": plan.max_file_size_mb,
        "history_days": plan.history_days,
    }


def _usage_dict(session: DBSession, user: User) -> dict:
    return usage_for_period(session, user=user)


def _user_jobs_query(session: DBSession, user: User):
    """The user's jobs, newest first (history scoping applied by callers)."""
    return (
        session.query(ConversionJob)
        .filter(ConversionJob.user_id == user.id)
        .order_by(ConversionJob.created_at.desc(), ConversionJob.id.desc())
    )


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@router.get("/api/dashboard/overview")
def dashboard_overview(
    user: User = Depends(get_current_user),
    session: DBSession = Depends(get_session),
    _limited: None = Depends(limit_dashboard_overview),
) -> dict:
    """Plan + this month's usage + the user's 5 most recent jobs."""
    plan = _plan(session, user)
    recent = _user_jobs_query(session, user).limit(5).all()
    return {
        "plan": _plan_dict(plan),
        "usage": _usage_dict(session, user),
        "recent_jobs": [job_to_dict(job, session) for job in recent],
    }


@router.get("/api/dashboard/history")
def dashboard_history(
    page: int = 1,
    per_page: int = 20,
    user: User = Depends(get_current_user),
    session: DBSession = Depends(get_session),
    _limited: None = Depends(limit_dashboard_history),
) -> dict:
    """Paginated job history, newest first.

    ``per_page`` is clamped to 1..100; ``page`` to >= 1. Jobs older
    than the plan's ``history_days`` are excluded from both the list
    and the total.
    """
    plan = _plan(session, user)
    page = max(page, 1)
    per_page = min(max(per_page, 1), 100)
    cutoff = _utcnow() - timedelta(days=plan.history_days)
    base = _user_jobs_query(session, user).filter(
        ConversionJob.created_at >= cutoff
    )
    total = base.count()
    jobs = base.offset((page - 1) * per_page).limit(per_page).all()
    return {
        "jobs": [job_to_dict(job, session) for job in jobs],
        "page": page,
        "per_page": per_page,
        "total": total,
    }


# ---------------------------------------------------------------------------
# Account
# ---------------------------------------------------------------------------

@router.get("/api/account/me")
def account_me(
    user: User = Depends(get_current_user),
    session: DBSession = Depends(get_session),
    _limited: None = Depends(limit_account_me),
) -> dict:
    """Profile + plan + this month's usage for the current user."""
    return {
        "id": user.id,
        "email": user.email,
        "email_verified": user.email_verified_at is not None,
        "plan": auth_service.get_user_plan_slug(session, user),
        "created_at": user.created_at,
        "usage": _usage_dict(session, user),
    }


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


@router.patch("/api/account/password")
def change_password(
    request: Request,
    body: ChangePasswordRequest,
    user: User = Depends(get_current_user),
    session: DBSession = Depends(get_session),
    _limited: None = Depends(limit_change_password),
) -> dict:
    """Change password: current password must verify (401 if not), the
    new password must be >= 8 characters (400 if not).

    P1-2: all OTHER refresh sessions are revoked — a password change
    from a live session logs out the user's other devices. The session
    behind this request (the current one) is kept, so the user is not
    logged out mid-flow. It is identified from the Bearer token's
    ``iat``: the access token is minted at the same instant as the
    refresh session row for that login (the ``ff_refresh`` cookie has
    path ``/api/auth`` and is not sent to ``/api/account/*``, so the
    cookie cannot identify it here; a cookie is still honoured if a
    client does send one). If no session can be matched (e.g. a
    Bearer-only client), all sessions are revoked; the access token
    still works for up to 30 minutes.
    """
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status_code=401, detail="Current password is incorrect.")
    try:
        auth_service.validate_password(body.new_password)
    except auth_service.AuthError as err:
        raise HTTPException(status_code=err.status_code, detail=err.detail) from None
    user.password_hash = hash_password(body.new_password)
    except_session_id: str | None = None
    raw_refresh = request.cookies.get("ff_refresh")
    if raw_refresh:
        current = (
            session.query(SessionRow)
            .filter(
                SessionRow.user_id == user.id,
                SessionRow.refresh_token_hash == hash_refresh_token(raw_refresh),
                SessionRow.revoked_at.is_(None),
            )
            .first()
        )
        if current is not None:
            except_session_id = current.id
    if except_session_id is None:
        # Identify the current session from the Bearer token's iat.
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            issued_at = get_access_token_issued_at(auth_header[7:].strip())
            if issued_at is not None:
                live = (
                    session.query(SessionRow)
                    .filter(
                        SessionRow.user_id == user.id,
                        SessionRow.revoked_at.is_(None),
                    )
                    .all()
                )
                if live:
                    nearest = min(
                        live,
                        key=lambda row: abs(
                            (row.created_at - issued_at).total_seconds()
                        ),
                    )
                    if abs((nearest.created_at - issued_at).total_seconds()) <= 10:
                        except_session_id = nearest.id
    auth_service.revoke_all_sessions(
        session, user.id, except_session_id=except_session_id
    )
    session.commit()
    return {"message": "Password changed successfully."}


class DeleteAccountRequest(BaseModel):
    current_password: str


def _delete_user_files(session: DBSession, user_id: str) -> None:
    """Best-effort immediate deletion of a user's stored files (P2-11).

    Reuses the same storage helpers as the retention sweep
    (``workers.cleanup``): files are resolved through
    ``stored_file_path`` (traversal-guarded) under ``storage_root``,
    unlinked, and their rows deleted; now-empty per-job directories
    are pruned. The job rows themselves are kept (see the module
    docstring). Failures are swallowed per file — a stuck file must
    never block account deletion; the hourly sweep remains a backstop
    for anything missed here.
    """
    root = storage_root()
    job_ids = [
        row[0]
        for row in session.query(ConversionJob.id)
        .filter(ConversionJob.user_id == user_id)
        .all()
    ]
    for job_id in job_ids:
        for model, kind in ((UploadedFile, "uploads"), (ConvertedFile, "outputs")):
            for row in (
                session.query(model).filter(model.job_id == job_id).all()
            ):
                try:
                    stored_file_path(kind, job_id, row.stored_filename).unlink(
                        missing_ok=True
                    )
                except (OSError, ValueError):
                    pass
                session.delete(row)
    session.flush()
    for kind in ("uploads", "outputs"):
        for job_id in job_ids:
            try:
                job_dir = root / kind / job_id
                if job_dir.is_dir() and not any(job_dir.iterdir()):
                    job_dir.rmdir()
            except OSError:
                pass


@router.delete("/api/account")
def delete_account(
    user: User = Depends(get_current_user),
    session: DBSession = Depends(get_session),
    body: DeleteAccountRequest | None = None,
    _limited: None = Depends(limit_delete_account),
) -> dict:
    """Soft-delete the account (see module docstring for the exact
    semantics). The current password is required in the JSON body
    (P0-4): a stolen Bearer token alone must not be enough to delete
    an account. Wrong password -> generic 401; a missing body is a
    422. Always 200 for the authenticated owner with the right
    password."""
    if body is None or not verify_password(
        body.current_password, user.password_hash
    ):
        raise HTTPException(status_code=401, detail="Current password is incorrect.")
    now = _utcnow()
    user.deleted_at = now
    # Anonymise: the original address is freed for re-registration and
    # the stored credential becomes the hash of an unknowable random
    # value, so the account can never be logged into again.
    user.email = f"deleted-{uuid.uuid4().hex}@deleted.invalid"
    user.password_hash = hash_password(secrets.token_urlsafe(32))
    # Revoke every refresh session (all devices signed out).
    session.query(SessionRow).filter(
        SessionRow.user_id == user.id,
        SessionRow.revoked_at.is_(None),
    ).update({SessionRow.revoked_at: now}, synchronize_session=False)
    # Delete the user's stored files immediately (P2-11); jobs are
    # kept (see module docstring).
    _delete_user_files(session, user.id)
    session.commit()
    return {"message": "Account deleted."}
