"""pytest bootstrap + isolated test environment (Stage 2).

Environment variables are set *before* any ``app.*`` import so the
settings singleton, the DB engine and the Celery app all see the test
values: a throwaway SQLite file, a throwaway storage directory, eager
Celery (tasks run in-process — no Redis needed), and a fixed test secret.
Nothing here touches the real Postgres/Redis or the staging storage.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

_TEST_DIR = Path(tempfile.mkdtemp(prefix="fileflow_test_"))
_TEST_DB = _TEST_DIR / "test.db"
_TEST_STORAGE = _TEST_DIR / "storage"

os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB}"
os.environ["STORAGE_PATH"] = str(_TEST_STORAGE)
os.environ["CELERY_TASK_ALWAYS_EAGER"] = "true"
os.environ["JWT_SECRET_KEY"] = "test-secret-for-stage2-only-not-production"
os.environ["MAX_FILE_SIZE_FREE_MB"] = "25"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_db_and_storage():
    """Fresh tables + empty storage before every test."""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    if _TEST_STORAGE.exists():
        shutil.rmtree(_TEST_STORAGE)
    _TEST_STORAGE.mkdir(parents=True, exist_ok=True)
    yield
    # Leave the tables in place; the next test resets them again.


@pytest.fixture()
def client():
    """TestClient with lifespan (runs init_db) active."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def db_session():
    """A raw DB session for asserting on rows directly."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def storage_dir() -> Path:
    return _TEST_STORAGE
