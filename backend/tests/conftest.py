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

import fakeredis  # noqa: E402

from app.core import rate_limit  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

# Rate limiting (Stage 4 Phase 1) stays ON in every test — the limiter
# runs against a fakeredis client with generous limits, so the 89
# pre-existing tests (which make many requests from one test-client IP)
# never trip a production limit. This is test isolation, not disabling:
# ``rate_limit_enabled`` stays True and the counting code runs on every
# limited request. test_rate_limit.py overrides the limits to tiny
# values and flushes the fake Redis to exercise the real behaviour.
rate_limit.set_client(fakeredis.FakeRedis(decode_responses=True))
for _name in (
    "login_ip",
    "login_email",
    "register_ip",
    "refresh_ip",
    "forgot_ip",
    "forgot_email",
    "reset_ip",
    "verify_ip",
    "upload_user",
    "upload_guest",
    "upload_ip",
    "download_user",
    "download_ip",
    "change_password_user",
):
    setattr(settings, f"rate_limit_{_name}", 100_000)


@pytest.fixture(autouse=True)
def _clean_db_and_storage():
    """Fresh tables + empty storage before every test."""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    if _TEST_STORAGE.exists():
        shutil.rmtree(_TEST_STORAGE)
    _TEST_STORAGE.mkdir(parents=True, exist_ok=True)
    rate_limit.get_client().flushall()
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
