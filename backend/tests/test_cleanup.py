"""Cleanup sweep tests (Stage 2).

Creates expired + fresh file rows with real files on disk, runs the
sweep, and proves the expired ones are gone (row + bytes) while the
fresh ones survive.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.storage import storage_root
from app.db import SessionLocal
from app.models import ConversionJob, ConvertedFile, UploadedFile
from app.workers.cleanup import sweep_expired


def _past() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)


def _future() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=23)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _seed_file(session: Session, job_id: str, kind: str, expires, name: str) -> Path:
    root = storage_root()
    directory = root / kind / job_id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_bytes(b"%PDF-1.4 fake content")
    if kind == "uploads":
        row = UploadedFile(
            job_id=job_id,
            stored_filename=path.name,
            original_filename="doc.pdf",
            mime_type="application/pdf",
            size_bytes=path.stat().st_size,
            expires_at=expires,
        )
    else:
        row = ConvertedFile(
            job_id=job_id,
            stored_filename=path.name,
            mime_type="application/pdf",
            size_bytes=path.stat().st_size,
            expires_at=expires,
        )
    session.add(row)
    return path


def test_sweep_removes_expired_files_and_rows(db_session: Session) -> None:
    job = ConversionJob(
        conversion_name="pdf-to-txt",
        input_format=".pdf",
        output_format=".txt",
        status="completed",
    )
    db_session.add(job)
    db_session.commit()

    expired_up = _seed_file(db_session, job.id, "uploads", _past(), "expired_up.pdf")
    expired_out = _seed_file(db_session, job.id, "outputs", _past(), "expired_out.pdf")
    fresh_up = _seed_file(db_session, job.id, "uploads", _future(), "fresh_up.pdf")
    db_session.commit()

    result = sweep_expired(db_session)
    assert result["rows_removed"] == 2
    assert not expired_up.exists()
    assert not expired_out.exists()
    assert fresh_up.exists()
    assert db_session.query(UploadedFile).count() == 1
    assert db_session.query(ConvertedFile).count() == 0


def test_sweep_keeps_unexpired_files(db_session: Session) -> None:
    job = ConversionJob(
        conversion_name="pdf-to-txt",
        input_format=".pdf",
        output_format=".txt",
        status="completed",
    )
    db_session.add(job)
    db_session.commit()
    fresh = _seed_file(db_session, job.id, "outputs", _future(), "fresh_out.pdf")
    db_session.commit()
    result = sweep_expired(db_session)
    assert result["rows_removed"] == 0
    assert fresh.exists()
    assert db_session.query(ConvertedFile).count() == 1


def test_sweep_removes_soft_deleted_users_files(db_session: Session) -> None:
    """Stage 3: a soft-deleted user's files are swept even though their
    retention timestamp has not passed yet; a live user's fresh files
    survive the same sweep."""
    from app.core.security import hash_password
    from app.models import User

    deleted_user = User(
        email="gone@example.com",
        password_hash=hash_password("password-123"),
        deleted_at=_utcnow(),
    )
    live_user = User(
        email="alive@example.com",
        password_hash=hash_password("password-123"),
    )
    db_session.add_all([deleted_user, live_user])
    db_session.commit()
    job_gone = ConversionJob(
        user_id=deleted_user.id,
        conversion_name="pdf-to-txt",
        input_format=".pdf",
        output_format=".txt",
        status="completed",
    )
    job_live = ConversionJob(
        user_id=live_user.id,
        conversion_name="pdf-to-txt",
        input_format=".pdf",
        output_format=".txt",
        status="completed",
    )
    db_session.add_all([job_gone, job_live])
    db_session.commit()
    gone_out = _seed_file(db_session, job_gone.id, "outputs", _future(), "gone.pdf")
    live_out = _seed_file(db_session, job_live.id, "outputs", _future(), "live.pdf")
    db_session.commit()

    result = sweep_expired(db_session)
    assert result["rows_removed"] == 1
    assert not gone_out.exists()
    assert live_out.exists()
    assert db_session.query(ConvertedFile).count() == 1
    # The job rows themselves are kept (history/audit).
    assert db_session.get(ConversionJob, job_gone.id) is not None


# ---------------------------------------------------------------------------
# Stale-job reaper (Stage 4 Phase 3, Step 7)
# ---------------------------------------------------------------------------


def test_sweep_fails_stale_processing_jobs(db_session: Session) -> None:
    old = ConversionJob(
        conversion_name="pdf-to-txt",
        input_format=".pdf",
        output_format=".txt",
        status="processing",
        created_at=_utcnow() - timedelta(minutes=31),
        # P1-6: the reaper keys on started_at, not created_at.
        started_at=_utcnow() - timedelta(minutes=31),
    )
    fresh = ConversionJob(
        conversion_name="pdf-to-txt",
        input_format=".pdf",
        output_format=".txt",
        status="processing",
        started_at=_utcnow() - timedelta(minutes=5),
    )
    db_session.add_all([old, fresh])
    db_session.commit()
    # A partial output left behind by the killed handler.
    out_dir = storage_root() / "outputs" / old.id
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "partial.txt").write_bytes(b"partial")
    result = sweep_expired(db_session)
    assert result["stale_jobs_failed"] == 1
    db_session.refresh(old)
    db_session.refresh(fresh)
    assert old.status == "failed"
    assert "interrupted" in old.error_message
    assert old.completed_at is not None
    assert fresh.status == "processing"
    assert not out_dir.exists()


def test_sweep_ignores_recent_processing_jobs(db_session: Session) -> None:
    job = ConversionJob(
        conversion_name="pdf-to-txt",
        input_format=".pdf",
        output_format=".txt",
        status="processing",
        created_at=_utcnow() - timedelta(minutes=5),
        started_at=_utcnow() - timedelta(minutes=5),
    )
    db_session.add(job)
    db_session.commit()
    result = sweep_expired(db_session)
    assert result["stale_jobs_failed"] == 0
    db_session.refresh(job)
    assert job.status == "processing"


def test_sweep_never_reaps_never_started_jobs(db_session: Session) -> None:
    """P1-6: a job in `processing` with no `started_at` (never claimed)
    is NOT reaped, however old its created_at is — it stays queued for
    a worker. And a job whose created_at is old but started_at is
    recent (long queue backlog, converting now) survives too."""
    never_started = ConversionJob(
        conversion_name="pdf-to-txt",
        input_format=".pdf",
        output_format=".txt",
        status="processing",
        created_at=_utcnow() - timedelta(hours=2),
        started_at=None,
    )
    backlogged = ConversionJob(
        conversion_name="pdf-to-txt",
        input_format=".pdf",
        output_format=".txt",
        status="processing",
        created_at=_utcnow() - timedelta(hours=2),
        started_at=_utcnow() - timedelta(minutes=5),
    )
    db_session.add_all([never_started, backlogged])
    db_session.commit()
    result = sweep_expired(db_session)
    assert result["stale_jobs_failed"] == 0
    db_session.refresh(never_started)
    db_session.refresh(backlogged)
    assert never_started.status == "processing"
    assert backlogged.status == "processing"


def test_sweep_purges_stale_auth_rows(db_session: Session) -> None:
    """P2-5: the hourly sweep deletes used/expired tokens, revoked or
    expired refresh sessions, and usage records older than 90 days —
    and keeps the live ones."""
    from app.models import AuthToken, Session as SessionRow, UsageRecord, User

    user = User(email="purge@example.com", password_hash="x")
    db_session.add(user)
    db_session.commit()
    now = _utcnow()
    db_session.add_all(
        [
            # Used token (still in date) and expired token: purged.
            AuthToken(
                user_id=user.id,
                purpose="verify_email",
                token_hash="a" * 64,
                expires_at=now + timedelta(hours=1),
                used_at=now,
            ),
            AuthToken(
                user_id=user.id,
                purpose="reset_password",
                token_hash="b" * 64,
                expires_at=now - timedelta(hours=1),
            ),
            # Live token: kept.
            AuthToken(
                user_id=user.id,
                purpose="verify_email",
                token_hash="c" * 64,
                expires_at=now + timedelta(hours=1),
            ),
            # Revoked session and expired session: purged.
            SessionRow(
                user_id=user.id,
                refresh_token_hash="d" * 64,
                expires_at=now + timedelta(days=1),
                revoked_at=now,
            ),
            SessionRow(
                user_id=user.id,
                refresh_token_hash="e" * 64,
                expires_at=now - timedelta(hours=1),
            ),
            # Live session: kept.
            SessionRow(
                user_id=user.id,
                refresh_token_hash="f" * 64,
                expires_at=now + timedelta(days=1),
            ),
            # Usage record from 100 days ago: purged.
            UsageRecord(
                user_id=user.id,
                period_start=now - timedelta(days=130),
                period_end=now - timedelta(days=100),
                conversions_used=3,
            ),
            # Current-month record: kept.
            UsageRecord(
                user_id=user.id,
                period_start=now - timedelta(days=1),
                period_end=now + timedelta(days=29),
                conversions_used=1,
            ),
        ]
    )
    db_session.commit()

    result = sweep_expired(db_session)
    assert result["auth_tokens_purged"] == 2
    assert result["sessions_purged"] == 2
    assert result["usage_records_purged"] == 1
    assert db_session.query(AuthToken).count() == 1
    assert db_session.query(SessionRow).count() == 1
    assert db_session.query(UsageRecord).count() == 1
