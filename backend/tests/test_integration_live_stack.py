"""Live-stack integration tests (Stage 4 Phase 2).

GATED — every test in this module SKIPS unless all of these hold:

- ``FF_TEST_LIVE_STACK=1`` (the operator explicitly asks for the live run),
- a real Redis answers at ``FF_TEST_REAL_REDIS_URL``
  (default ``redis://localhost:6379/0``),
- the backend answers at ``FF_TEST_LIVE_STACK_BASE_URL``
  (default ``http://localhost:8000``).

The full journey additionally needs Postgres at ``FF_TEST_PG_DSN``
(a SQLAlchemy URL, e.g. ``postgresql+psycopg://fileflow:<pw>@db:5432/fileflow``)
so the test can mark the registered user verified — Compose has no
SMTP, so no verification email is ever delivered. Without the DSN,
the journey test skips with a clear reason.

Run on the Windows Docker host (see the Phase 2 Windows commands):
    docker compose exec -e FF_TEST_LIVE_STACK=1 \
      -e FF_TEST_LIVE_STACK_BASE_URL=http://localhost:8000 \
      -e FF_TEST_REAL_REDIS_URL=redis://redis:6379/0 \
      -e FF_TEST_PG_DSN="postgresql+psycopg://fileflow:<pw>@db:5432/fileflow" \
      backend python -m pytest tests/test_integration_live_stack.py -v

In this VM (no Docker, no Redis) every test SKIPS — that is the
expected outcome here, not a failure. Nothing in this module imports
the in-process app: it drives the live stack over HTTP, so the real
Celery worker (eager mode OFF in Compose) does the conversion.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
import uuid

import pytest
import redis

BASE_URL = os.environ.get("FF_TEST_LIVE_STACK_BASE_URL", "http://localhost:8000")
REDIS_URL = os.environ.get("FF_TEST_REAL_REDIS_URL", "redis://localhost:6379/0")
PG_DSN = os.environ.get("FF_TEST_PG_DSN", "")


@pytest.fixture(scope="module", autouse=True)
def _live_stack_gate():
    """Skip the whole module unless a live stack is actually present."""
    if os.environ.get("FF_TEST_LIVE_STACK") != "1":
        pytest.skip("live-stack tests need FF_TEST_LIVE_STACK=1")
    try:
        client = redis.Redis.from_url(
            REDIS_URL, decode_responses=True, socket_connect_timeout=2, socket_timeout=2
        )
        client.ping()
    except (redis.ConnectionError, redis.TimeoutError):
        pytest.skip(f"no real Redis reachable at {REDIS_URL}")
    try:
        with urllib.request.urlopen(BASE_URL + "/api/health", timeout=5) as resp:
            assert resp.status == 200
    except Exception:
        pytest.skip(f"backend not reachable at {BASE_URL}")


def _req(method: str, path: str, body=None, headers=None, data=None, ctype=None):
    h = dict(headers or {})
    b = data
    if body is not None:
        b = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    elif ctype:
        h["Content-Type"] = ctype
    request = urllib.request.Request(BASE_URL + path, data=b, headers=h, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def _pg():
    """A psycopg connection to the live Postgres (skip without a DSN)."""
    if not PG_DSN:
        pytest.skip("live journey needs FF_TEST_PG_DSN (Postgres DSN)")
    from sqlalchemy import create_engine, text

    engine = create_engine(PG_DSN)
    conn = engine.connect()
    return conn, text


def _make_pdf_bytes() -> bytes:
    import pymupdf

    doc = pymupdf.open()
    for line in ("live stack alpha", "live stack beta"):
        page = doc.new_page()
        page.insert_text((72, 72), line)
    return doc.tobytes()


# ---------------------------------------------------------------------------
# Health + migrations
# ---------------------------------------------------------------------------


def test_live_health_endpoints() -> None:
    for path in ("/health", "/api/health"):
        status, body, _ = _req("GET", path)
        assert status == 200, (path, status, body)
        assert json.loads(body) == {"status": "ok"}


def test_live_migration_version_is_head() -> None:
    """alembic_version must be at head (0003_stage5_fixes).

    This is the in-test equivalent of the documented
    `docker compose exec backend alembic current` check.
    """
    conn, text = _pg()
    try:
        row = conn.execute(text("SELECT version_num FROM alembic_version")).fetchone()
    finally:
        conn.close()
    assert row is not None, "alembic_version table is empty — migrations never ran"
    assert row[0] == "0003_stage5_fixes", f"expected head 0003_stage5_fixes, got {row[0]}"


# ---------------------------------------------------------------------------
# Full journey through the real worker
# ---------------------------------------------------------------------------


def test_live_full_journey_real_worker() -> None:
    """Register -> verify (via DB) -> login -> upload -> worker converts
    -> poll job -> download real converted text."""
    email = f"live-{uuid.uuid4().hex[:8]}@live.test"
    status, body, _ = _req(
        "POST", "/api/auth/register", {"email": email, "password": "Password123"}
    )
    assert status == 201, (status, body)
    # Compose has no SMTP, so no verification email is delivered.
    # Mark the user verified directly in Postgres (test-only path).
    conn, text = _pg()
    try:
        conn.execute(
            text("UPDATE users SET email_verified_at = NOW() WHERE email = :email"),
            {"email": email},
        )
        conn.commit()
    finally:
        conn.close()
    status, body, _ = _req(
        "POST", "/api/auth/login", {"email": email, "password": "Password123"}
    )
    assert status == 200, (status, body)
    token = json.loads(body)["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    boundary = "----live" + uuid.uuid4().hex
    pdf = _make_pdf_bytes()
    payload = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; "
        f"filename=\"sample.pdf\"\r\nContent-Type: application/pdf\r\n\r\n".encode()
        + pdf
        + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"conversion\"\r\n\r\n"
        f"pdf-to-txt\r\n--{boundary}--\r\n".encode()
    )
    status, body, _ = _req(
        "POST",
        "/api/uploads",
        data=payload,
        ctype=f"multipart/form-data; boundary={boundary}",
        headers=headers,
    )
    assert status == 202, (status, body)
    upload = json.loads(body)
    job_id = upload["job_id"]
    # The real worker (eager mode OFF) picks the job up from Redis.
    # Poll until it completes; a stuck job fails the test loudly.
    deadline = time.time() + 90
    final = None
    while time.time() < deadline:
        status, body, _ = _req("GET", f"/api/jobs/{job_id}", headers=headers)
        assert status == 200, (status, body)
        final = json.loads(body)
        if final["status"] in ("completed", "failed"):
            break
        time.sleep(2)
    assert final is not None and final["status"] == "completed", final
    assert final["download_url"], "completed job has no download URL"
    status, body, _ = _req("GET", final["download_url"], headers=headers)
    assert status == 200, (status, body)
    text_out = body.decode()
    assert "live stack alpha" in text_out and "live stack beta" in text_out


# ---------------------------------------------------------------------------
# Real-Redis rate limiting (last: it consumes the shared IP bucket)
# ---------------------------------------------------------------------------


def test_live_real_redis_rate_limit() -> None:
    """Wrong-password logins against the live stack must end in a 429
    with Retry-After, and ff:rl:* keys must exist in the real Redis."""
    statuses = []
    for _ in range(15):
        status, _, headers = _req(
            "POST",
            "/api/auth/login",
            {"email": "nobody@live.test", "password": "WrongPass1"},
        )
        statuses.append(status)
        if status == 429:
            assert headers.get("Retry-After"), "429 without Retry-After"
            break
    assert 429 in statuses, f"no 429 within 15 attempts: {statuses}"
    assert 401 in statuses, f"expected 401s before the 429: {statuses}"
    client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    keys = client.keys("ff:rl:login_*")
    assert keys, "no ff:rl:login_* keys in the real Redis"
