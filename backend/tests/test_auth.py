"""Backend tests — Stage 3 part A: authentication.

Uses the shared conftest fixtures (throwaway SQLite, eager Celery,
TestClient with lifespan so init_db runs and plans are seeded).
Raw email/reset tokens are obtained by calling the service issuers
directly — that exercises the real token path (HMAC + stored hash)
without depending on the dev-logged email.
"""

import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.models import AuthToken, User, _utcnow  # noqa: E402
from app.core.security import hash_auth_token  # noqa: E402
from app.services import auth as auth_service  # noqa: E402

EMAIL = "alice@example.com"
PASSWORD = "correct-horse-battery"


def _register(client, email=EMAIL, password=PASSWORD):
    return client.post("/api/auth/register", json={"email": email, "password": password})


def _user(db_session, email=EMAIL):
    db_session.expire_all()
    return db_session.query(User).filter(User.email == email).first()


def _verify_via_service(client, db_session, email=EMAIL):
    """Register + verify through the real token path; return the user."""
    assert _register(client, email=email).status_code == 201
    user = _user(db_session, email)
    raw = auth_service.issue_email_verification_token(db_session, user)
    db_session.commit()
    resp = client.post("/api/auth/verify-email", json={"token": raw})
    assert resp.status_code == 200, resp.text
    return _user(db_session, email)


def _login(client, email=EMAIL, password=PASSWORD):
    return client.post("/api/auth/login", json={"email": email, "password": password})


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

def test_register_success(client, db_session) -> None:
    resp = _register(client)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["email"] == EMAIL
    assert body["email_verified"] is False
    assert body["message"] == "Check your email for a verification link"
    assert body["id"]
    user = _user(db_session)
    assert user is not None
    assert user.password_hash != PASSWORD  # hashed, never plaintext
    assert user.email_verified_at is None
    # Free subscription seeded for the current calendar month.
    assert auth_service.get_user_plan_slug(db_session, user) == "free"


def test_register_duplicate_400(client) -> None:
    assert _register(client).status_code == 201
    resp = _register(client)
    assert resp.status_code == 400
    assert resp.json()["detail"] == "An account with this email already exists."


def test_register_bad_email_400(client) -> None:
    for bad in ["not-an-email", "a@b", "@example.com", "a@.com", ""]:
        resp = _register(client, email=bad)
        assert resp.status_code == 400, (bad, resp.text)


def test_register_short_password_400(client) -> None:
    resp = _register(client, password="short7")
    assert resp.status_code == 400
    assert "at least 8 characters" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# Login gating on verification
# ---------------------------------------------------------------------------

def test_login_before_verification_403(client) -> None:
    assert _register(client).status_code == 201
    resp = _login(client)
    assert resp.status_code == 403
    assert resp.json()["detail"] == "Please verify your email first."


def test_login_wrong_password_401(client, db_session) -> None:
    _verify_via_service(client, db_session)
    resp = _login(client, password="wrong-password")
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Invalid email or password."


def test_login_unknown_email_401(client) -> None:
    resp = _login(client, email="nobody@example.com")
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Invalid email or password."


def test_login_after_verification_200_with_cookie(client, db_session) -> None:
    _verify_via_service(client, db_session)
    resp = _login(client)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]
    assert body["user"]["email"] == EMAIL
    assert body["user"]["email_verified"] is True
    # ff_refresh HttpOnly cookie set on the login response.
    assert "ff_refresh" in resp.cookies
    set_cookie = resp.headers.get("set-cookie", "")
    assert "httponly" in set_cookie.lower()
    assert "path=/api/auth" in set_cookie.lower()


# ---------------------------------------------------------------------------
# /me
# ---------------------------------------------------------------------------

def test_me_with_bearer_200(client, db_session) -> None:
    _verify_via_service(client, db_session)
    access = _login(client).json()["access_token"]
    resp = client.get("/api/auth/me", headers={"Authorization": f"Bearer {access}"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["email"] == EMAIL
    assert body["email_verified"] is True
    assert body["plan"] == "free"


def test_me_without_bearer_401(client) -> None:
    resp = client.get("/api/auth/me")
    assert resp.status_code == 401


def test_me_with_garbage_bearer_401(client) -> None:
    resp = client.get("/api/auth/me", headers={"Authorization": "Bearer garbage"})
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Verification tokens
# ---------------------------------------------------------------------------

def test_verify_reused_token_400(client, db_session) -> None:
    assert _register(client).status_code == 201
    user = _user(db_session)
    raw = auth_service.issue_email_verification_token(db_session, user)
    db_session.commit()
    assert client.post("/api/auth/verify-email", json={"token": raw}).status_code == 200
    resp = client.post("/api/auth/verify-email", json={"token": raw})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "This verification link is invalid or has expired."


def test_verify_expired_token_400(client, db_session) -> None:
    assert _register(client).status_code == 201
    user = _user(db_session)
    raw = auth_service.issue_email_verification_token(db_session, user)
    db_session.commit()
    # Register already issued one verification token; expire THIS one.
    row = (
        db_session.query(AuthToken)
        .filter(AuthToken.token_hash == hash_auth_token(raw))
        .first()
    )
    assert row is not None
    row.expires_at = _utcnow() - timedelta(seconds=1)
    db_session.commit()
    resp = client.post("/api/auth/verify-email", json={"token": raw})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "This verification link is invalid or has expired."


def test_verify_garbage_token_400(client) -> None:
    resp = client.post("/api/auth/verify-email", json={"token": "not-a-token"})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "This verification link is invalid or has expired."


# ---------------------------------------------------------------------------
# Refresh rotation + logout
# ---------------------------------------------------------------------------

def test_refresh_rotates_and_old_cookie_rejected(client, db_session) -> None:
    _verify_via_service(client, db_session)
    _login(client)
    old_cookie = client.cookies.get("ff_refresh")
    assert old_cookie
    resp = client.post("/api/auth/refresh")
    assert resp.status_code == 200, resp.text
    assert resp.json()["access_token"]
    assert resp.json()["token_type"] == "bearer"
    new_cookie = client.cookies.get("ff_refresh")
    assert new_cookie and new_cookie != old_cookie
    # Old cookie is rejected after rotation (fresh client, explicit cookie).
    with TestClient(app) as bare:
        resp = bare.post(
            "/api/auth/refresh", headers={"Cookie": f"ff_refresh={old_cookie}"}
        )
    assert resp.status_code == 401


def test_refresh_with_garbage_cookie_401(client) -> None:
    with TestClient(app) as bare:
        resp = bare.post(
            "/api/auth/refresh", headers={"Cookie": "ff_refresh=garbage"}
        )
    assert resp.status_code == 401


def test_refresh_without_cookie_401(client) -> None:
    with TestClient(app) as bare:
        resp = bare.post("/api/auth/refresh")
    assert resp.status_code == 401


def test_logout_revokes_refresh(client, db_session) -> None:
    _verify_via_service(client, db_session)
    _login(client)
    old_cookie = client.cookies.get("ff_refresh")
    resp = client.post("/api/auth/logout")
    assert resp.status_code == 200
    with TestClient(app) as bare:
        resp = bare.post(
            "/api/auth/refresh", headers={"Cookie": f"ff_refresh={old_cookie}"}
        )
    assert resp.status_code == 401


def test_logout_without_cookie_still_200(client) -> None:
    with TestClient(app) as bare:
        assert bare.post("/api/auth/logout").status_code == 200


# ---------------------------------------------------------------------------
# Forgot / reset password
# ---------------------------------------------------------------------------

def test_forgot_password_unknown_email_200_no_token_row(client, db_session) -> None:
    resp = client.post(
        "/api/auth/forgot-password", json={"email": "ghost@example.com"}
    )
    assert resp.status_code == 200
    assert resp.json()["message"] == (
        "If an account exists for this email, a reset link has been sent."
    )
    assert db_session.query(AuthToken).count() == 0


def test_forgot_password_verified_user_creates_token(client, db_session) -> None:
    _verify_via_service(client, db_session)
    resp = client.post("/api/auth/forgot-password", json={"email": EMAIL})
    assert resp.status_code == 200
    assert resp.json()["message"] == (
        "If an account exists for this email, a reset link has been sent."
    )
    rows = (
        db_session.query(AuthToken)
        .filter(AuthToken.purpose == "reset_password")
        .all()
    )
    assert len(rows) == 1


def test_forgot_password_unverified_user_no_token(client, db_session) -> None:
    assert _register(client).status_code == 201
    resp = client.post("/api/auth/forgot-password", json={"email": EMAIL})
    assert resp.status_code == 200
    # Registration issued a verify_email token; no reset token must exist.
    assert (
        db_session.query(AuthToken)
        .filter(AuthToken.purpose == "reset_password")
        .count()
        == 0
    )


def test_reset_password_happy_path(client, db_session) -> None:
    _verify_via_service(client, db_session)
    user = _user(db_session)
    raw = auth_service.issue_password_reset_token(db_session, user)
    db_session.commit()
    resp = client.post(
        "/api/auth/reset-password",
        json={"token": raw, "new_password": "brand-new-password-1"},
    )
    assert resp.status_code == 200, resp.text
    # New password works, old one does not.
    assert _login(client, password="brand-new-password-1").status_code == 200
    assert _login(client, password=PASSWORD).status_code == 401


def test_reset_password_reused_400(client, db_session) -> None:
    _verify_via_service(client, db_session)
    user = _user(db_session)
    raw = auth_service.issue_password_reset_token(db_session, user)
    db_session.commit()
    url = "/api/auth/reset-password"
    assert client.post(
        url, json={"token": raw, "new_password": "brand-new-password-1"}
    ).status_code == 200
    resp = client.post(
        url, json={"token": raw, "new_password": "another-new-password-1"}
    )
    assert resp.status_code == 400
    assert resp.json()["detail"] == "This reset link is invalid or has expired."


def test_reset_password_expired_400(client, db_session) -> None:
    _verify_via_service(client, db_session)
    user = _user(db_session)
    raw = auth_service.issue_password_reset_token(db_session, user)
    db_session.commit()
    row = (
        db_session.query(AuthToken)
        .filter(AuthToken.token_hash == hash_auth_token(raw))
        .first()
    )
    assert row is not None
    row.expires_at = _utcnow() - timedelta(seconds=1)
    db_session.commit()
    resp = client.post(
        "/api/auth/reset-password",
        json={"token": raw, "new_password": "brand-new-password-1"},
    )
    assert resp.status_code == 400
    assert resp.json()["detail"] == "This reset link is invalid or has expired."


# ---------------------------------------------------------------------------
# Frontend link paths (Stage 3 part C fix)
# ---------------------------------------------------------------------------

def test_auth_links_point_at_frontend_auth_pages() -> None:
    """Verification/reset links must hit the real frontend pages
    (``/auth/verify-email`` and ``/auth/reset-password``) — the earlier
    ``/verify-email`` / ``/reset-password`` paths never existed."""
    from app.core.config import settings

    verify = auth_service.verification_link("tok123")
    reset = auth_service.password_reset_link("tok123")
    assert verify == f"{settings.frontend_url}/auth/verify-email?token=tok123"
    assert reset == f"{settings.frontend_url}/auth/reset-password?token=tok123"
    assert "/auth/verify-email?token=" in verify
    assert "/auth/reset-password?token=" in reset
