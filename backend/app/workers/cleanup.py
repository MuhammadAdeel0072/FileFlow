"""Retention cleanup sweep (Stage 2, extended in Stage 3).

Deletes uploaded/output files whose ``expires_at`` has passed, removes
their DB rows, and drops the now-empty per-job directories. Jobs
themselves are kept (history/audit), but their files are gone — the
download endpoint therefore refuses them as expired. A Celery task
wraps the sweep so it can run on a schedule (beat) in production; the
sweep function itself is plain and directly testable.

Stage 3: files belonging to soft-deleted users' jobs are treated as
expired — the sweep removes them even when their ``expires_at`` has
not passed yet (account deletion must not leave the user's files
lying around until retention lapses). The job rows themselves are
kept (they are history, owned by no one after deletion).
"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.storage import storage_root
from app.db import SessionLocal
from app.models import (
    AuthToken,
    ConversionJob,
    ConvertedFile,
    Session as SessionRow,
    UploadedFile,
    UsageRecord,
    User,
)
from app.workers.celery_app import celery_app

# Jobs stuck in `processing` longer than this are failed by the sweep
# (Stage 4 Phase 3, Step 7). No single conversion may run longer than
# the 180 s LibreOffice timeout / 240 s Celery soft limit, so 30 min
# means the worker died mid-conversion.
STALE_PROCESSING_MINUTES = 30


def reap_stale_jobs(
    session: Session,
    storage: Path | None = None,
    stale_minutes: int = STALE_PROCESSING_MINUTES,
) -> int:
    """Fail jobs stuck in `processing` longer than `stale_minutes`.

    A worker hard-killed mid-conversion (LibreOffice killed with its
    process group, a container restart, an OOM kill) leaves its job in
    `processing` forever — the API would show it as in progress and
    the user would never get an answer. The hourly beat sweep fails
    them with a clear message instead.

    The cutoff keys on `started_at` (Stage 5, P1-6) — the moment the
    worker's atomic claim succeeded — never on `created_at`: a job
    queued 30+ minutes under backlog must not be reaped while it is
    converting. Jobs that never started (`started_at` NULL) are NOT
    reaped at all — they stay queued for a worker to pick up.
    """
    root = storage or storage_root()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    cutoff = now - timedelta(minutes=stale_minutes)
    stale = (
        session.query(ConversionJob)
        .filter(
            ConversionJob.status == "processing",
            ConversionJob.started_at.isnot(None),
            ConversionJob.started_at <= cutoff,
        )
        .all()
    )
    for job in stale:
        job.status = "failed"
        job.error_message = (
            "This conversion was interrupted and could not be completed. "
            "Please try again."
        )
        job.completed_at = now
        # A killed handler may have left a partial output behind; it
        # has no ConvertedFile row, so the retention sweep would never
        # remove it. Drop the whole output directory.
        out_dir = root / "outputs" / job.id
        try:
            if out_dir.exists():
                shutil.rmtree(out_dir)
        except OSError:
            pass
    session.commit()
    return len(stale)


def purge_stale_auth_rows(
    session: Session, now: datetime | None = None
) -> dict[str, int]:
    """Delete auth rows that can never be used again (Stage 5, P2-5).

    Used or expired single-use tokens, revoked or expired refresh
    sessions, and usage records whose period ended over 90 days ago
    (the current and recent months are kept — quota checks read the
    current month's record). Without this, ``auth_tokens`` / ``sessions``
    / ``usage_records`` grow forever. Called from the hourly sweep.
    """
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    tokens = (
        session.query(AuthToken)
        .filter(
            (AuthToken.used_at.isnot(None)) | (AuthToken.expires_at <= now)
        )
        .delete(synchronize_session=False)
    )
    sessions = (
        session.query(SessionRow)
        .filter(
            (SessionRow.revoked_at.isnot(None))
            | (SessionRow.expires_at <= now)
        )
        .delete(synchronize_session=False)
    )
    cutoff = now - timedelta(days=90)
    usage = (
        session.query(UsageRecord)
        .filter(UsageRecord.period_end < cutoff)
        .delete(synchronize_session=False)
    )
    return {
        "auth_tokens_purged": tokens,
        "sessions_purged": sessions,
        "usage_records_purged": usage,
    }


def sweep_expired(session: Session, storage: Path | None = None) -> dict[str, int]:
    """Delete expired file rows + their on-disk files. Returns counts.

    A row is swept when its ``expires_at`` has passed OR its job
    belongs to a soft-deleted user (``users.deleted_at`` set) — the
    latter regardless of expiry (Stage 3 account deletion).
    """
    root = storage or storage_root()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    removed_files = 0
    removed_rows = 0
    for model, kind in ((UploadedFile, "uploads"), (ConvertedFile, "outputs")):
        expired = (
            session.query(model)
            .filter(model.expires_at.isnot(None), model.expires_at <= now)
            .all()
        )
        # Files of soft-deleted users' jobs: expired by policy, even
        # when their retention timestamp has not passed yet.
        deleted_owner = (
            session.query(model)
            .join(ConversionJob, model.job_id == ConversionJob.id)
            .join(User, ConversionJob.user_id == User.id)
            .filter(User.deleted_at.isnot(None))
            .all()
        )
        seen: set[str] = set()
        for row in expired + deleted_owner:
            if row.id in seen:
                continue
            seen.add(row.id)
            path = root / kind / row.job_id / row.stored_filename
            try:
                path.unlink(missing_ok=True)
                removed_files += 1
            except OSError:
                pass
            session.delete(row)
            removed_rows += 1
    purged = purge_stale_auth_rows(session, now=now)
    session.commit()
    # Prune empty per-job directories (best effort; failures are ignored).
    for kind in ("uploads", "outputs"):
        base = root / kind
        if base.exists():
            for job_dir in base.iterdir():
                try:
                    if job_dir.is_dir() and not any(job_dir.iterdir()):
                        job_dir.rmdir()
                except OSError:
                    pass
    stale_jobs_failed = reap_stale_jobs(session, storage=root)
    return {
        "files_removed": removed_files,
        "rows_removed": removed_rows,
        "stale_jobs_failed": stale_jobs_failed,
        **purged,
    }


@celery_app.task(name="fileflow.cleanup_expired")
def cleanup_expired() -> dict[str, int]:
    """Scheduled sweep (Celery beat in production)."""
    session = SessionLocal()
    try:
        return sweep_expired(session)
    finally:
        session.close()
