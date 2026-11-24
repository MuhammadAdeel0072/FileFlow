"""Migration regression tests (Stage 4 Phase 3 fix, 2026-11-24).

0002_stage3_auth used ``batch_alter_table(..., recreate="always")`` on
``conversion_jobs``. On PostgreSQL that rebuild drops the table's
primary key while ``uploaded_files`` / ``converted_files`` still
reference it, so the upgrade fails with ``DependentObjectsStillExist``
(and the suggested ``DROP ... CASCADE`` would destroy those FKs).
The fix uses plain ALTER TABLE on PostgreSQL and keeps the batch
rebuild SQLite-only.

These tests prove, on both dialects:
- the full chain runs from an empty database to head;
- a 0001-era job with its uploaded/converted rows survives the 0002
  upgrade with its data intact, ``priority`` defaulting to
  "standard", and the child FKs still present AND enforced;
- the new FK to users is enforced and honours ON DELETE SET NULL;
- downgrade to 0001 removes only the 0002 additions and preserves
  the data, and re-upgrading works (round-trip).

The SQLite tests always run. The PostgreSQL test runs only when
``FF_TEST_PG_DSN`` points at an EMPTY database (it skips otherwise,
so it can never touch a populated database).
"""

import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command as alembic_command
from alembic.config import Config
from sqlalchemy import text

from app.core.config import settings

BACKEND = Path(__file__).resolve().parents[1]

EXPECTED_TABLES = {
    "users",
    "sessions",
    "plans",
    "subscriptions",
    "usage_records",
    "auth_tokens",
    "conversion_jobs",
    "uploaded_files",
    "converted_files",
    "alembic_version",
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _alembic_config(db_url: str) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def _migrate(monkeypatch: pytest.MonkeyPatch, db_url: str, revision: str) -> None:
    """Run one alembic upgrade/downgrade against ``db_url``.

    Both the Config URL and ``settings.database_url`` are set: env.py
    reads settings at import time (first call in the process) and the
    Config URL thereafter, so both must agree.
    """
    monkeypatch.setattr(settings, "database_url", db_url)
    cfg = _alembic_config(db_url)
    if revision.startswith("-"):
        alembic_command.downgrade(cfg, revision[1:])
    else:
        alembic_command.upgrade(cfg, revision)


def _seed_0001_data(engine: sa.Engine) -> str:
    """Insert one 0001-era job with its child rows. Returns the job id."""
    job_id = str(uuid.uuid4())
    now = _utcnow()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO conversion_jobs "
                "(id, user_id, conversion_name, input_format, output_format, "
                " options_json, status, created_at) "
                "VALUES (:id, NULL, 'pdf-to-txt', '.pdf', '.txt', '{}', "
                "'completed', :now)"
            ),
            {"id": job_id, "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO uploaded_files "
                "(id, job_id, stored_filename, original_filename, mime_type, "
                " size_bytes, created_at) "
                "VALUES (:id, :job_id, 'up.pdf', 'up.pdf', "
                "'application/pdf', 123, :now)"
            ),
            {"id": str(uuid.uuid4()), "job_id": job_id, "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO converted_files "
                "(id, job_id, stored_filename, mime_type, size_bytes, "
                " created_at) "
                "VALUES (:id, :job_id, 'out.txt', 'text/plain', 45, :now)"
            ),
            {"id": str(uuid.uuid4()), "job_id": job_id, "now": now},
        )
    return job_id


def _table_names(engine: sa.Engine) -> set[str]:
    insp = sa.inspect(engine)
    return set(insp.get_table_names())


def _current_revision(engine: sa.Engine) -> str | None:
    with engine.connect() as conn:
        row = conn.execute(text("SELECT version_num FROM alembic_version")).first()
    return row[0] if row else None


# ---------------------------------------------------------------------------
# SQLite
# ---------------------------------------------------------------------------


def test_upgrade_head_from_empty_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_url = f"sqlite:///{tmp_path / 'mig.db'}"
    _migrate(monkeypatch, db_url, "head")
    engine = sa.create_engine(db_url)
    assert _current_revision(engine) == "0003_stage5_fixes"
    assert _table_names(engine) == EXPECTED_TABLES


def test_upgrade_0002_preserves_jobs_and_child_fks_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "mig.db"
    db_url = f"sqlite:///{db_path}"
    _migrate(monkeypatch, db_url, "0001_stage2_jobs")
    engine = sa.create_engine(db_url)
    job_id = _seed_0001_data(engine)

    _migrate(monkeypatch, db_url, "0002_stage3_auth")
    assert _current_revision(engine) == "0002_stage3_auth"
    with engine.connect() as conn:
        job = conn.execute(
            text("SELECT guest_id, priority FROM conversion_jobs WHERE id = :id"),
            {"id": job_id},
        ).first()
        assert job is not None
        assert job[0] is None  # guest_id
        assert job[1] == "standard"  # priority default filled existing rows
        assert conn.execute(
            text("SELECT COUNT(*) FROM uploaded_files WHERE job_id = :id"),
            {"id": job_id},
        ).scalar() == 1
        assert conn.execute(
            text("SELECT COUNT(*) FROM converted_files WHERE job_id = :id"),
            {"id": job_id},
        ).scalar() == 1
        # Child FKs survived the upgrade (SQLite batch rebuild).
        child_fks = {
            row["table"]
            for row in conn.execute(
                text("PRAGMA foreign_key_list(uploaded_files)")
            ).mappings()
        }
        assert "conversion_jobs" in child_fks
        # New FK to users, with ON DELETE SET NULL.
        job_fks = {
            (row["table"], row["on_delete"])
            for row in conn.execute(
                text("PRAGMA foreign_key_list(conversion_jobs)")
            ).mappings()
        }
        assert ("users", "SET NULL") in job_fks
    # Enforcement (separate connection with FK checks on): a child row
    # for a nonexistent job, and a job for a nonexistent user, fail.
    raw = sqlite3.connect(db_path)
    raw.execute("PRAGMA foreign_keys = ON")
    with pytest.raises(sqlite3.IntegrityError):
        raw.execute(
            "INSERT INTO uploaded_files (id, job_id, stored_filename, "
            "original_filename, mime_type, size_bytes, created_at) "
            "VALUES ('x', 'no-such-job', 'f', 'f', 'text/plain', 1, '2026-01-01')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        raw.execute(
            "INSERT INTO conversion_jobs (id, user_id, conversion_name, "
            "input_format, output_format, options_json, status, created_at) "
            "VALUES ('y', 'no-such-user', 'pdf-to-txt', '.pdf', '.txt', "
            "'{}', 'uploaded', '2026-01-01')"
        )
    raw.close()


def test_downgrade_to_0001_preserves_data_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_url = f"sqlite:///{tmp_path / 'mig.db'}"
    _migrate(monkeypatch, db_url, "0001_stage2_jobs")
    engine = sa.create_engine(db_url)
    job_id = _seed_0001_data(engine)
    _migrate(monkeypatch, db_url, "head")

    _migrate(monkeypatch, db_url, "-0001_stage2_jobs")
    assert _current_revision(engine) == "0001_stage2_jobs"
    insp = sa.inspect(engine)
    columns = {c["name"] for c in insp.get_columns("conversion_jobs")}
    assert "guest_id" not in columns
    assert "priority" not in columns
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT COUNT(*) FROM conversion_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar() == 1
        assert conn.execute(
            text("SELECT COUNT(*) FROM uploaded_files WHERE job_id = :id"),
            {"id": job_id},
        ).scalar() == 1
        assert conn.execute(
            text("SELECT COUNT(*) FROM converted_files WHERE job_id = :id"),
            {"id": job_id},
        ).scalar() == 1
        # The FK to users is gone; the child FKs are still there.
        assert list(
            conn.execute(
                text("PRAGMA foreign_key_list(conversion_jobs)")
            ).mappings()
        ) == []
        child_fks = {
            row["table"]
            for row in conn.execute(
                text("PRAGMA foreign_key_list(uploaded_files)")
            ).mappings()
        }
        assert "conversion_jobs" in child_fks
    # Round-trip: back to head, data still there, default re-applied.
    _migrate(monkeypatch, db_url, "head")
    assert _current_revision(engine) == "0003_stage5_fixes"
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT priority FROM conversion_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar() == "standard"


# ---------------------------------------------------------------------------
# PostgreSQL (gated: FF_TEST_PG_DSN names the server/database to derive
# per-test databases from; each test gets its own fresh empty database,
# created and dropped by the pg_dsn fixture, so the suite can run both
# PG tests in one process).
# ---------------------------------------------------------------------------

PG_DSN = os.environ.get("FF_TEST_PG_DSN", "")


def _pg_engine(dsn: str | None = None):
    return sa.create_engine(dsn or PG_DSN)


@pytest.fixture
def pg_dsn():
    """A fresh, empty PostgreSQL database for one test (Stage 5 fix).

    The two PG migration tests used to share the single FF_TEST_PG_DSN
    database, so whichever ran second failed its "database is not
    empty" guard. Each test now gets its own database on the same
    server (created via the ``postgres`` maintenance DB, dropped
    afterwards, with stray backends terminated first). Requires
    CREATEDB on the DSN role — the postgres superuser in dev/CI has it.
    """
    url = sa.engine.make_url(PG_DSN)
    assert url.database, "FF_TEST_PG_DSN must name a database"
    db_name = f"{url.database}_t{uuid.uuid4().hex[:12]}"
    maint_url = url.set(database="postgres")
    maint = sa.create_engine(maint_url, isolation_level="AUTOCOMMIT")
    with maint.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{db_name}"'))
    maint.dispose()
    try:
        yield str(url.set(database=db_name))
    finally:
        drop = sa.create_engine(maint_url, isolation_level="AUTOCOMMIT")
        with drop.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    f"WHERE datname = '{db_name}'"
                )
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
        drop.dispose()


@pytest.mark.skipif(not PG_DSN, reason="FF_TEST_PG_DSN not set")
def test_upgrade_0002_preserves_jobs_and_child_fks_postgres(
    monkeypatch: pytest.MonkeyPatch, pg_dsn: str
) -> None:
    dsn = pg_dsn
    engine = _pg_engine(dsn)
    # Safety: never run against a populated database.
    existing = _table_names(engine) - {"alembic_version"}
    assert not existing, f"FF_TEST_PG_DSN database is not empty: {existing}"
    if _table_names(engine) == {"alembic_version"}:
        # A previous interrupted run left only the version table.
        _migrate(monkeypatch, dsn, "-base")

    _migrate(monkeypatch, dsn, "0001_stage2_jobs")
    job_id = _seed_0001_data(engine)

    _migrate(monkeypatch, dsn, "head")
    assert _current_revision(engine) == "0003_stage5_fixes"
    with engine.connect() as conn:
        job = conn.execute(
            text("SELECT guest_id, priority FROM conversion_jobs WHERE id = :id"),
            {"id": job_id},
        ).first()
        assert job is not None and job[0] is None and job[1] == "standard"
        # Primary key intact, new FK present, child FKs present —
        # the exact objects the old batch rebuild destroyed.
        constraints = {
            row[0]: row[1]
            for row in conn.execute(
                text(
                    "SELECT conname, pg_get_constraintdef(oid) "
                    "FROM pg_constraint WHERE conrelid IN "
                    "('conversion_jobs'::regclass, 'uploaded_files'::regclass, "
                    "'converted_files'::regclass)"
                )
            )
        }
        assert "conversion_jobs_pkey" in constraints
        assert constraints["fk_conversion_jobs_user_id"].startswith(
            "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL"
        )
        assert "uploaded_files_job_id_fkey" in constraints
        assert "converted_files_job_id_fkey" in constraints
        # Enforcement: child row for a nonexistent job fails.
        with pytest.raises(sa.exc.IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO uploaded_files (id, job_id, stored_filename, "
                    "original_filename, mime_type, size_bytes, created_at) "
                    "VALUES ('x', 'no-such-job', 'f', 'f', 'text/plain', 1, "
                    "NOW())"
                )
            )
    # ON DELETE SET NULL: deleting a user nulls the job's user_id.
    user_id = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (id, email, password_hash, created_at, "
                "updated_at) VALUES (:id, 'mig@test.local', 'x', NOW(), NOW())"
            ),
            {"id": user_id},
        )
        conn.execute(
            text("UPDATE conversion_jobs SET user_id = :uid WHERE id = :id"),
            {"uid": user_id, "id": job_id},
        )
        conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
        assert conn.execute(
            text("SELECT user_id FROM conversion_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar() is None
    # Downgrade preserves the data and removes only the 0002 additions.
    _migrate(monkeypatch, dsn, "-0001_stage2_jobs")
    assert _current_revision(engine) == "0001_stage2_jobs"
    insp = sa.inspect(engine)
    columns = {c["name"] for c in insp.get_columns("conversion_jobs")}
    assert "guest_id" not in columns and "priority" not in columns
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT COUNT(*) FROM conversion_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar() == 1
        assert conn.execute(
            text("SELECT COUNT(*) FROM uploaded_files WHERE job_id = :id"),
            {"id": job_id},
        ).scalar() == 1
        fk_names = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = 'conversion_jobs'::regclass "
                    "AND contype = 'f'"
                )
            )
        }
        assert "fk_conversion_jobs_user_id" not in fk_names
    # Round-trip back to head.
    _migrate(monkeypatch, dsn, "head")
    assert _current_revision(engine) == "0003_stage5_fixes"


# ---------------------------------------------------------------------------
# 0003_stage5_fixes (Stage 5): uploaded_files.sort_order +
# conversion_jobs.started_at — plain add_column on both dialects.
# ---------------------------------------------------------------------------


def test_upgrade_0003_adds_columns_preserves_data_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_url = f"sqlite:///{tmp_path / 'mig.db'}"
    _migrate(monkeypatch, db_url, "0002_stage3_auth")
    engine = sa.create_engine(db_url)
    job_id = _seed_0001_data(engine)

    _migrate(monkeypatch, db_url, "0003_stage5_fixes")
    assert _current_revision(engine) == "0003_stage5_fixes"
    insp = sa.inspect(engine)
    assert "sort_order" in {
        c["name"] for c in insp.get_columns("uploaded_files")
    }
    assert "started_at" in {
        c["name"] for c in insp.get_columns("conversion_jobs")
    }
    with engine.connect() as conn:
        # Existing rows: sort_order defaults to 0, started_at is NULL;
        # the job and its child rows survive untouched.
        assert conn.execute(
            text("SELECT sort_order FROM uploaded_files WHERE job_id = :id"),
            {"id": job_id},
        ).scalar() == 0
        assert conn.execute(
            text("SELECT started_at FROM conversion_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar() is None
        assert conn.execute(
            text("SELECT COUNT(*) FROM conversion_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar() == 1
        assert conn.execute(
            text("SELECT COUNT(*) FROM uploaded_files WHERE job_id = :id"),
            {"id": job_id},
        ).scalar() == 1
        assert conn.execute(
            text("SELECT COUNT(*) FROM converted_files WHERE job_id = :id"),
            {"id": job_id},
        ).scalar() == 1
    # Downgrade to 0002 removes only the 0003 columns, data intact.
    _migrate(monkeypatch, db_url, "-0002_stage3_auth")
    assert _current_revision(engine) == "0002_stage3_auth"
    insp = sa.inspect(engine)
    assert "sort_order" not in {
        c["name"] for c in insp.get_columns("uploaded_files")
    }
    assert "started_at" not in {
        c["name"] for c in insp.get_columns("conversion_jobs")
    }
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT COUNT(*) FROM conversion_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar() == 1
    # Round-trip back to head.
    _migrate(monkeypatch, db_url, "head")
    assert _current_revision(engine) == "0003_stage5_fixes"


@pytest.mark.skipif(not PG_DSN, reason="FF_TEST_PG_DSN not set")
def test_upgrade_0003_preserves_data_postgres(
    monkeypatch: pytest.MonkeyPatch, pg_dsn: str
) -> None:
    dsn = pg_dsn
    engine = _pg_engine(dsn)
    existing = _table_names(engine) - {"alembic_version"}
    assert not existing, f"FF_TEST_PG_DSN database is not empty: {existing}"
    if _table_names(engine) == {"alembic_version"}:
        _migrate(monkeypatch, dsn, "-base")

    _migrate(monkeypatch, dsn, "0002_stage3_auth")
    job_id = _seed_0001_data(engine)

    _migrate(monkeypatch, dsn, "head")
    assert _current_revision(engine) == "0003_stage5_fixes"
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT sort_order FROM uploaded_files WHERE job_id = :id"),
            {"id": job_id},
        ).scalar() == 0
        assert conn.execute(
            text("SELECT started_at FROM conversion_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar() is None
        # PK + child FKs intact (plain add_column never touches them).
        constraints = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT conname FROM pg_constraint WHERE conrelid IN "
                    "('conversion_jobs'::regclass, 'uploaded_files'::regclass, "
                    "'converted_files'::regclass)"
                )
            )
        }
        assert "conversion_jobs_pkey" in constraints
        assert "uploaded_files_job_id_fkey" in constraints
        assert "converted_files_job_id_fkey" in constraints
    # Downgrade to 0002 removes only the 0003 columns, data intact.
    _migrate(monkeypatch, dsn, "-0002_stage3_auth")
    assert _current_revision(engine) == "0002_stage3_auth"
    insp = sa.inspect(engine)
    assert "sort_order" not in {
        c["name"] for c in insp.get_columns("uploaded_files")
    }
    assert "started_at" not in {
        c["name"] for c in insp.get_columns("conversion_jobs")
    }
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT COUNT(*) FROM conversion_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar() == 1
    _migrate(monkeypatch, dsn, "head")
    assert _current_revision(engine) == "0003_stage5_fixes"
