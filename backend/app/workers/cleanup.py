"""Retention cleanup sweep (Stage 2).

Deletes uploaded/output files whose ``expires_at`` has passed, removes
their DB rows, and drops the now-empty per-job directories. Jobs
themselves are kept (history/audit), but their files are gone — the
download endpoint therefore refuses them as expired. A Celery task
wraps the sweep so it can run on a schedule (beat) in production; the
sweep function itself is plain and directly testable.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.storage import storage_root
from app.db import SessionLocal
from app.models import ConvertedFile, UploadedFile
from app.workers.celery_app import celery_app


def sweep_expired(session: Session, storage: Path | None = None) -> dict[str, int]:
    """Delete expired file rows + their on-disk files. Returns counts."""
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
        for row in expired:
            path = root / kind / row.job_id / row.stored_filename
            try:
                path.unlink(missing_ok=True)
                removed_files += 1
            except OSError:
                pass
            session.delete(row)
            removed_rows += 1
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
    return {"files_removed": removed_files, "rows_removed": removed_rows}


@celery_app.task(name="fileflow.cleanup_expired")
def cleanup_expired() -> dict[str, int]:
    """Scheduled sweep (Celery beat in production)."""
    session = SessionLocal()
    try:
        return sweep_expired(session)
    finally:
        session.close()
