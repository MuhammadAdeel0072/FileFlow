"""Rate-limit tests (Stage 4 Phase 1).

The limiter runs against the fakeredis client injected by conftest
(real counting code, generous limits). Each test here tightens the
limits it exercises with monkeypatch and flushes the fake Redis, so
the production limits are proven, not the test-friendly ones.

Covered: under-limit requests with headers, exceeded limits (429 +
Retry-After + generic body), window reset, authed vs guest buckets,
different-IP separation, X-Forwarded-For trust rules, 10-thread
concurrency, Redis-down fail-closed 503, and no account/scope
information leakage. The real-Redis integration test skips unless a
server is reachable (it runs in Phase 2's Docker environment).
"""

import asyncio
import hashlib
import io
import os
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
import redis
from fastapi import Request
from fastapi.testclient import TestClient

from app.core import rate_limit
from app.core.config import settings
from app.main import app
from app.services import auth as auth_service
from app.models import User
from tests.helpers import make_pdf_bytes

PASSWORD = "correct-horse-battery"
GENERIC_429 = {"detail": "Too many requests. Please try again later."}
UNAVAILABLE_503 = {"detail": "Service temporarily unavailable. Please try again shortly."}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _set_limits(monkeypatch, **overrides):
    """Set per-scope limits/windows, e.g. login_ip=3, login_ip_window=2.

    A ``*_window`` override maps to the ``*_window_seconds`` setting.
    """
    for name, value in overrides.items():
        if name.endswith("_window"):
            name = f"{name}_seconds"
        monkeypatch.setattr(settings, f"rate_limit_{name}", value)


def _register(client, email, password=PASSWORD):
    return client.post(
        "/api/auth/register", json={"email": email, "password": password}
    )


def _verify(client, db_session, email):
    db_session.expire_all()
    user = db_session.query(User).filter(User.email == email).first()
    raw = auth_service.issue_email_verification_token(db_session, user)
    db_session.commit()
    resp = client.post("/api/auth/verify-email", json={"token": raw})
    assert resp.status_code == 200, resp.text
    return user


def _login(client, email, password=PASSWORD):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def _authed_client(client, db_session, email):
    """Register + verify + login; return (access_token, user_id)."""
    assert _register(client, email).status_code == 201
    user = _verify(client, db_session, email)
    resp = _login(client, email)
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"], user.id


def _upload_pdf(client, headers=None):
    pdf = make_pdf_bytes(["rate limit check"])
    return client.post(
        "/api/uploads",
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        data={"conversion": "pdf-to-txt"},
        headers=headers or {},
    )


async def _async_post(peer_ip, path, json=None, headers=None):
    """One POST through the app as a chosen peer IP (TestClient always
    reports the peer as "testclient", so IP separation needs this).

    This httpx version's ASGITransport is async-only, hence
    ``asyncio.run``. The ``client`` fixture (TestClient) must already
    have run the lifespan in the same test, so the tables and seeded
    plans exist.
    """
    transport = httpx.ASGITransport(app=app, client=(peer_ip, 1234))
    async with httpx.AsyncClient(transport=transport,
                                 base_url="http://testserver") as aclient:
        return await aclient.post(path, json=json, headers=headers or {})


def _post_as(peer_ip, path, json=None, headers=None):
    return asyncio.run(_async_post(peer_ip, path, json=json, headers=headers))


# ---------------------------------------------------------------------------
# Under-limit behaviour + headers
# ---------------------------------------------------------------------------

def test_login_under_limit_returns_headers(client, db_session, monkeypatch):
    _set_limits(monkeypatch, login_ip=10, login_ip_window=900,
                login_email=5, login_email_window=900)
    _authed_client(client, db_session, "headers@rl.test")
    resp = _login(client, "headers@rl.test")
    assert resp.status_code == 200
    assert resp.headers["X-RateLimit-Limit"] == "5"  # tightest bucket wins
    assert resp.headers["X-RateLimit-Remaining"] == "3"  # 2nd login for this email
    assert int(resp.headers["X-RateLimit-Reset"]) > int(time.time())


def test_wrong_password_login_still_counts_but_is_allowed(client, monkeypatch):
    _set_limits(monkeypatch, login_ip=10, login_ip_window=900,
                login_email=5, login_email_window=900)
    resp = _login(client, "nobody@rl.test", password="wrong-password")
    assert resp.status_code == 401
    assert resp.headers["X-RateLimit-Limit"] == "5"
    assert resp.headers["X-RateLimit-Remaining"] == "4"


# ---------------------------------------------------------------------------
# Exceeded limits
# ---------------------------------------------------------------------------

def test_login_ip_limit_429(client, monkeypatch):
    _set_limits(monkeypatch, login_ip=3, login_ip_window=900,
                login_email=100, login_email_window=900)
    for _ in range(3):
        assert _login(client, "a@rl.test").status_code == 401
    resp = _login(client, "a@rl.test")
    assert resp.status_code == 429
    assert resp.json() == GENERIC_429
    assert resp.headers["Retry-After"].isdigit()
    assert int(resp.headers["Retry-After"]) >= 1
    assert resp.headers["X-RateLimit-Limit"] == "3"
    assert resp.headers["X-RateLimit-Remaining"] == "0"


def test_login_email_limit_independent_of_ip(client, monkeypatch):
    _set_limits(monkeypatch, login_ip=100, login_ip_window=900,
                login_email=2, login_email_window=900)
    for _ in range(2):
        assert _login(client, "same@rl.test").status_code == 401
    assert _login(client, "same@rl.test").status_code == 429
    # A different email from the same IP is unaffected.
    assert _login(client, "other@rl.test").status_code == 401


def test_register_ip_limit(client, monkeypatch):
    _set_limits(monkeypatch, register_ip=2, register_ip_window=3600)
    assert _register(client, "r1@rl.test").status_code == 201
    assert _register(client, "r2@rl.test").status_code == 201
    resp = _register(client, "r3@rl.test")
    assert resp.status_code == 429
    assert resp.json() == GENERIC_429


def test_refresh_ip_limit(client, monkeypatch):
    _set_limits(monkeypatch, refresh_ip=2, refresh_ip_window=3600)
    for _ in range(2):
        assert client.post("/api/auth/refresh").status_code == 401
    assert client.post("/api/auth/refresh").status_code == 429


def test_verify_email_ip_limit(client, monkeypatch):
    _set_limits(monkeypatch, verify_ip=2, verify_ip_window=3600)
    for _ in range(2):
        assert client.post(
            "/api/auth/verify-email", json={"token": "garbage"}
        ).status_code == 400
    assert client.post(
        "/api/auth/verify-email", json={"token": "garbage"}
    ).status_code == 429


def test_reset_password_ip_limit(client, monkeypatch):
    _set_limits(monkeypatch, reset_ip=2, reset_ip_window=3600)
    for _ in range(2):
        assert client.post(
            "/api/auth/reset-password",
            json={"token": "garbage", "new_password": "new-password-123"},
        ).status_code == 400
    assert client.post(
        "/api/auth/reset-password",
        json={"token": "garbage", "new_password": "new-password-123"},
    ).status_code == 429


def test_forgot_password_email_limit(client, monkeypatch):
    _set_limits(monkeypatch, forgot_ip=100, forgot_ip_window=3600,
                forgot_email=2, forgot_email_window=3600)
    for _ in range(2):
        assert client.post(
            "/api/auth/forgot-password", json={"email": "fp@rl.test"}
        ).status_code == 200
    assert client.post(
        "/api/auth/forgot-password", json={"email": "fp@rl.test"}
    ).status_code == 429
    # A different email from the same IP is unaffected.
    assert client.post(
        "/api/auth/forgot-password", json={"email": "fp2@rl.test"}
    ).status_code == 200


# ---------------------------------------------------------------------------
# Window reset
# ---------------------------------------------------------------------------

def test_window_resets_after_expiry(client, monkeypatch):
    # 5 s window (not 2 s): every login here pays ~0.5 s of argon2 —
    # a real verify for a known user, the dummy verify for an unknown
    # one (P1-12) — so three sequential logins take ~1.5 s and could
    # straddle a 2 s fixed window, making the 429 flaky. The 5.5 s
    # sleep is longer than the window, so the reset is still proven.
    _set_limits(monkeypatch, login_ip=2, login_ip_window=5,
                login_email=100, login_email_window=900)
    assert _login(client, "w@rl.test").status_code == 401
    assert _login(client, "w@rl.test").status_code == 401
    assert _login(client, "w@rl.test").status_code == 429
    time.sleep(5.5)
    assert _login(client, "w@rl.test").status_code == 401  # allowed again


# ---------------------------------------------------------------------------
# Upload + download buckets: authed vs guest, IP ceiling
# ---------------------------------------------------------------------------

def test_upload_guest_and_authed_buckets_separate(client, db_session, monkeypatch):
    _set_limits(monkeypatch, upload_guest=2, upload_guest_window=3600,
                upload_user=5, upload_user_window=3600,
                upload_ip=100, upload_ip_window=3600)
    assert _upload_pdf(client).status_code == 202
    assert _upload_pdf(client).status_code == 202
    assert _upload_pdf(client).status_code == 429  # guest bucket exhausted
    token, _uid = _authed_client(client, db_session, "up@rl.test")
    # The authed user has a fresh bucket despite the guest exhaustion.
    for _ in range(3):
        assert _upload_pdf(
            client, headers={"Authorization": f"Bearer {token}"}
        ).status_code == 202


def test_upload_ip_ceiling_applies_to_everyone(client, monkeypatch):
    _set_limits(monkeypatch, upload_guest=100, upload_guest_window=3600,
                upload_user=100, upload_user_window=3600,
                upload_ip=2, upload_ip_window=3600)
    assert _upload_pdf(client).status_code == 202
    assert _upload_pdf(client).status_code == 202
    assert _upload_pdf(client).status_code == 429  # ceiling, not guest bucket


def test_download_limits(client, db_session, monkeypatch):
    _set_limits(monkeypatch, upload_guest=100, upload_guest_window=3600,
                upload_user=100, upload_user_window=3600,
                upload_ip=100, upload_ip_window=3600,
                download_ip=2, download_ip_window=3600,
                download_user=100, download_user_window=3600)
    resp = _upload_pdf(client)
    assert resp.status_code == 202
    url = resp.json()["download_url"]
    assert client.get(url).status_code == 200
    assert client.get(url).status_code == 200
    limited = client.get(url)
    assert limited.status_code == 429
    assert limited.json() == GENERIC_429
    # An authed owner uses the per-user bucket, not the exhausted IP one.
    token, _uid = _authed_client(client, db_session, "dl@rl.test")
    own = _upload_pdf(client, headers={"Authorization": f"Bearer {token}"})
    assert own.status_code == 202
    own_url = own.json()["download_url"]
    got = client.get(own_url, headers={"Authorization": f"Bearer {token}"})
    assert got.status_code == 200
    assert got.content  # real file bytes, not an empty body


def test_change_password_limit(client, db_session, monkeypatch):
    token, _uid = _authed_client(client, db_session, "cp@rl.test")
    _set_limits(monkeypatch, change_password_user=2,
                change_password_user_window=3600)
    headers = {"Authorization": f"Bearer {token}"}
    body = {"current_password": PASSWORD, "new_password": "new-password-123"}
    assert client.patch("/api/account/password", json=body, headers=headers).status_code == 200
    # The password changed, so the second attempt uses the new password.
    body = {"current_password": "new-password-123", "new_password": "new-password-456"}
    assert client.patch("/api/account/password", json=body, headers=headers).status_code == 200
    body = {"current_password": "new-password-456", "new_password": "new-password-789"}
    assert client.patch("/api/account/password", json=body, headers=headers).status_code == 429


# ---------------------------------------------------------------------------
# IP identification: different IPs, X-Forwarded-For trust rules
# ---------------------------------------------------------------------------

def test_different_ips_have_separate_buckets(client, monkeypatch):
    _set_limits(monkeypatch, login_ip=2, login_ip_window=900,
                login_email=100, login_email_window=900)
    body = {"email": "a@rl.test", "password": "x"}
    assert _post_as("198.51.100.1", "/api/auth/login", body).status_code == 401
    assert _post_as("198.51.100.1", "/api/auth/login", body).status_code == 401
    assert _post_as("198.51.100.1", "/api/auth/login", body).status_code == 429
    # A different IP is unaffected.
    assert _post_as("198.51.100.2", "/api/auth/login", body).status_code == 401


def test_xff_ignored_without_trusted_proxy(client, monkeypatch):
    _set_limits(monkeypatch, login_ip=2, login_ip_window=900,
                login_email=100, login_email_window=900)
    # trusted_proxies stays empty (the default): the spoofed header
    # must not create a fresh bucket.
    body = {"email": "a@rl.test", "password": "x"}
    headers = {"X-Forwarded-For": "203.0.113.99"}
    for _ in range(2):
        assert _post_as("198.51.100.3", "/api/auth/login", body,
                        headers).status_code == 401
    assert _post_as("198.51.100.3", "/api/auth/login", body,
                    headers).status_code == 429


def test_xff_honoured_with_trusted_proxy(client, monkeypatch):
    _set_limits(monkeypatch, login_ip=2, login_ip_window=900,
                login_email=100, login_email_window=900)
    monkeypatch.setattr(settings, "trusted_proxies", ["198.51.100.0/24"])
    body = {"email": "a@rl.test", "password": "x"}
    headers = {"X-Forwarded-For": "203.0.113.99"}
    for _ in range(2):
        assert _post_as("198.51.100.4", "/api/auth/login", body,
                        headers).status_code == 401
    assert _post_as("198.51.100.4", "/api/auth/login", body,
                    headers).status_code == 429
    # Same peer, no forwarded header: the peer-IP bucket is fresh.
    assert _post_as("198.51.100.4", "/api/auth/login",
                    body).status_code == 401


def test_get_client_ip_unit(monkeypatch):
    def req(peer, xff=None):
        headers = [(b"x-forwarded-for", xff.encode())] if xff else []
        return Request({"type": "http", "client": (peer, 1234), "headers": headers})

    monkeypatch.setattr(settings, "trusted_proxies", [])
    assert rate_limit.get_client_ip(req("10.0.0.1", "203.0.113.7")) == "10.0.0.1"
    monkeypatch.setattr(settings, "trusted_proxies", ["10.0.0.0/24"])
    assert rate_limit.get_client_ip(req("10.0.0.1", "203.0.113.7")) == "203.0.113.7"
    # Leftmost entry wins when several proxies chained the request.
    assert rate_limit.get_client_ip(
        req("10.0.0.1", "203.0.113.7, 198.51.100.9")) == "203.0.113.7"
    # Untrusted peer: header ignored.
    assert rate_limit.get_client_ip(req("10.0.1.9", "203.0.113.7")) == "10.0.1.9"
    # No header: peer IP.
    assert rate_limit.get_client_ip(req("10.0.0.1")) == "10.0.0.1"


# ---------------------------------------------------------------------------
# Concurrency: the Lua increment is atomic
# ---------------------------------------------------------------------------

def test_concurrent_requests_share_one_counter():
    fake = rate_limit.get_client()
    fake.flushall()
    results = []

    def one_hit(_n):
        bucket = rate_limit._check_once("conc", "ip:127.0.0.1", 5, 3600)
        return bucket.count

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(one_hit, range(10)))
    assert sorted(results) == list(range(1, 11))
    assert sum(1 for c in results if c <= 5) == 5  # exactly 5 allowed
    assert sum(1 for c in results if c > 5) == 5   # exactly 5 over the limit


# ---------------------------------------------------------------------------
# Redis failure: fail closed, never a silent pass
# ---------------------------------------------------------------------------

def test_redis_down_returns_503(client):
    fake = rate_limit.get_client()
    # A port with (almost certainly) nothing listening: bind port 0,
    # take the assigned port, close it. The old hardcoded 6399 broke
    # whenever a throwaway Redis happened to run on that port.
    import socket

    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    dead_port = probe.getsockname()[1]
    probe.close()
    dead = redis.Redis(host="127.0.0.1", port=dead_port, decode_responses=True,
                       socket_connect_timeout=2, socket_timeout=2)
    rate_limit.set_client(dead)
    try:
        resp = _login(client, "down@rl.test")
        assert resp.status_code == 503
        assert resp.json() == UNAVAILABLE_503
        assert resp.headers["Retry-After"] == "30"
        # Uploads fail closed too, before any file is touched.
        assert _upload_pdf(client).status_code == 503
        # Health endpoints do not use the limiter and stay up.
        assert client.get("/health").status_code == 200
        assert client.get("/api/health").status_code == 200
    finally:
        rate_limit.set_client(fake)


# ---------------------------------------------------------------------------
# No information leakage
# ---------------------------------------------------------------------------

def test_no_leakage_between_existing_and_unknown_email(client, db_session, monkeypatch):
    _authed_client(client, db_session, "known@rl.test")
    # The setup login already counted once for this email — flush so the
    # counts below start clean.
    rate_limit.get_client().flushall()
    _set_limits(monkeypatch, login_ip=100, login_ip_window=900,
                login_email=2, login_email_window=900)
    for _ in range(2):
        assert _login(client, "known@rl.test", password="wrong").status_code == 401
        assert _login(client, "ghost@rl.test", password="wrong").status_code == 401
    known = _login(client, "known@rl.test", password="wrong")
    ghost = _login(client, "ghost@rl.test", password="wrong")
    assert known.status_code == 429 and ghost.status_code == 429
    assert known.json() == ghost.json() == GENERIC_429
    assert "known@rl.test" not in known.text and "ghost@rl.test" not in ghost.text
    # The plaintext address never appears in a Redis key; the hashed
    # email key does.
    fake = rate_limit.get_client()
    keys = fake.keys("ff:rl:*")
    assert not any("known@rl.test" in k for k in keys)
    assert not any("ghost@rl.test" in k for k in keys)
    hashed = hashlib.sha256(b"known@rl.test").hexdigest()
    assert any(hashed in k for k in keys)


# ---------------------------------------------------------------------------
# Real-Redis integration (skipped without a server; runs in Phase 2)
# ---------------------------------------------------------------------------

def test_real_redis_integration(client, monkeypatch):
    url = os.environ.get("FF_TEST_REAL_REDIS_URL", "redis://localhost:6379/0")
    real = redis.Redis.from_url(url, decode_responses=True,
                                socket_connect_timeout=2, socket_timeout=2)
    try:
        real.ping()
    except (redis.ConnectionError, redis.TimeoutError):
        pytest.skip("no real Redis reachable (set FF_TEST_REAL_REDIS_URL)")
    fake = rate_limit.get_client()
    rate_limit.set_client(real)
    try:
        _flush_prefix(real)
        _set_limits(monkeypatch, login_ip=2, login_ip_window=900,
                    login_email=100, login_email_window=900)
        assert _login(client, "real@rl.test").status_code == 401
        assert _login(client, "real@rl.test").status_code == 401
        assert _login(client, "real@rl.test").status_code == 429
    finally:
        _flush_prefix(real)
        rate_limit.set_client(fake)


def _flush_prefix(client):
    keys = client.keys("ff:rl:*")
    if keys:
        client.delete(*keys)


# ---------------------------------------------------------------------------
# P1-11: limiters on previously uncovered endpoints + RedisError 503
# ---------------------------------------------------------------------------

def test_me_limit(client, db_session, monkeypatch):
    token, _uid = _authed_client(client, db_session, "me@rl.test")
    _set_limits(monkeypatch, download_user=2, download_user_window=3600)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    resp = client.get("/api/auth/me", headers=headers)
    assert resp.status_code == 429
    assert resp.json() == GENERIC_429


def test_logout_limit(client, monkeypatch):
    _set_limits(monkeypatch, download_ip=2, download_ip_window=3600)
    assert client.post("/api/auth/logout").status_code == 200
    assert client.post("/api/auth/logout").status_code == 200
    assert client.post("/api/auth/logout").status_code == 429


def test_dashboard_overview_limit(client, db_session, monkeypatch):
    token, _uid = _authed_client(client, db_session, "dash@rl.test")
    _set_limits(monkeypatch, download_user=2, download_user_window=3600)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/dashboard/overview", headers=headers).status_code == 200
    assert client.get("/api/dashboard/overview", headers=headers).status_code == 200
    assert client.get("/api/dashboard/overview", headers=headers).status_code == 429
    # History has its own per-user bucket under the same ceiling.
    assert client.get("/api/dashboard/history", headers=headers).status_code == 200
    assert client.get("/api/dashboard/history", headers=headers).status_code == 200
    assert client.get("/api/dashboard/history", headers=headers).status_code == 429


def test_account_me_limit(client, db_session, monkeypatch):
    token, _uid = _authed_client(client, db_session, "acc@rl.test")
    _set_limits(monkeypatch, download_user=2, download_user_window=3600)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/account/me", headers=headers).status_code == 200
    assert client.get("/api/account/me", headers=headers).status_code == 200
    assert client.get("/api/account/me", headers=headers).status_code == 429


def test_delete_account_limit(client, db_session, monkeypatch):
    """DELETE /api/account is rate-limited (10/hour per user, the
    change-password ceiling): wrong-password attempts count, and the
    third attempt in a 2/hour test window is a 429, not a 401."""
    token, _uid = _authed_client(client, db_session, "del@rl.test")
    _set_limits(monkeypatch, change_password_user=2,
                change_password_user_window=3600)
    headers = {"Authorization": f"Bearer {token}"}
    for _ in range(2):
        resp = client.request(
            "DELETE", "/api/account",
            json={"current_password": "wrong-password"}, headers=headers,
        )
        assert resp.status_code == 401
    resp = client.request(
        "DELETE", "/api/account",
        json={"current_password": "wrong-password"}, headers=headers,
    )
    assert resp.status_code == 429
    assert resp.json() == GENERIC_429


def test_resend_verification_email_limit(client, monkeypatch):
    _set_limits(monkeypatch, forgot_ip=100, forgot_ip_window=3600,
                forgot_email=2, forgot_email_window=3600)
    for _ in range(2):
        assert client.post(
            "/api/auth/resend-verification", json={"email": "rs@rl.test"}
        ).status_code == 200
    assert client.post(
        "/api/auth/resend-verification", json={"email": "rs@rl.test"}
    ).status_code == 429
    # A different email from the same IP is unaffected.
    assert client.post(
        "/api/auth/resend-verification", json={"email": "rs2@rl.test"}
    ).status_code == 200


def test_redis_error_returns_503(client):
    """Any redis.RedisError — not just ConnectionError/TimeoutError —
    fails closed with 503 (P1-11)."""
    fake = rate_limit.get_client()

    class _BrokenRedis:
        def eval(self, *args, **kwargs):
            raise redis.RedisError("boom")

    rate_limit.set_client(_BrokenRedis())
    try:
        resp = _login(client, "err@rl.test")
        assert resp.status_code == 503
        assert resp.json() == UNAVAILABLE_503
        assert resp.headers["Retry-After"] == "30"
    finally:
        rate_limit.set_client(fake)
