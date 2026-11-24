"""Backend tests — Stage 3 part A: authentication.

Uses the shared conftest fixtures (throwaway SQLite, eager Celery,
TestClient with lifespan so init_db runs and plans are seeded).
Raw email/reset tokens are obtained by calling the service issuers
directly — that exercises the real token path (HMAC + stored hash)
without depending on the dev-logged email.
"""

import io
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.models import AuthToken, ConversionJob, ConvertedFile, Plan, Session as SessionRow, Subscription, UploadedFile, User, _utcnow  # noqa: E402
from app.core.security import hash_auth_token  # noqa: E402
from app.services import auth as auth_service  # noqa: E402
from app.services.mailer import DevLogMailer  # noqa: E402
from app.services.usage import check_quota  # noqa: E402
from tests.helpers import make_pdf_bytes  # noqa: E402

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

def test_login_before_verification_401_generic(client) -> None:
    """P1-1 (fixed behaviour): an unverified login is now a generic 401,
    identical to a wrong-password 401 — the old 403 ("Please verify
    your email first") proved the account exists AND the password was
    correct. This test was test_login_before_verification_403; it was
    updated deliberately because the old behaviour was the
    vulnerability, not because the test was weakened."""
    assert _register(client).status_code == 201
    resp = _login(client)
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Invalid email or password."
    # Identical body to a wrong-password login on a verified account.
    assert resp.json() == {"detail": "Invalid email or password."}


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


# ---------------------------------------------------------------------------
# P0-2: resend verification + resilient register
# ---------------------------------------------------------------------------

_RESEND_MSG = "If an account exists for this email, a verification link has been sent."


def test_register_mail_failure_still_201_with_resend_flag(client, db_session, monkeypatch) -> None:
    """If the verification email cannot be sent, registration still
    succeeds (201) and says so — the account is not stranded."""

    class _BoomMailer:
        def send_verification_email(self, email, link):
            raise RuntimeError("SMTP down")

        def send_password_reset_email(self, email, link):
            raise RuntimeError("SMTP down")

    monkeypatch.setattr("app.api.auth.get_mailer", lambda: _BoomMailer())
    resp = _register(client)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["email"] == EMAIL
    assert body["verification_email_sent"] is False
    assert "resend" in body["message"].lower()
    assert _user(db_session) is not None
    # And a successful register reports the flag as True.
    monkeypatch.undo()
    resp = _register(client, email="ok@example.com")
    assert resp.status_code == 201
    assert resp.json()["verification_email_sent"] is True
    assert resp.json()["message"] == "Check your email for a verification link"


def test_resend_verification_unknown_email_generic_200(client, db_session) -> None:
    resp = client.post(
        "/api/auth/resend-verification", json={"email": "ghost@example.com"}
    )
    assert resp.status_code == 200
    assert resp.json()["message"] == _RESEND_MSG
    assert db_session.query(AuthToken).count() == 0


def test_resend_verification_unverified_invalidates_prior_token(client, db_session) -> None:
    assert _register(client).status_code == 201
    user = _user(db_session)
    raw_a = auth_service.issue_email_verification_token(db_session, user)
    db_session.commit()
    resp = client.post("/api/auth/resend-verification", json={"email": EMAIL})
    assert resp.status_code == 200
    assert resp.json()["message"] == _RESEND_MSG
    # The resend created a third verification token (register + raw_a
    # + resend) and invalidated raw_a.
    assert (
        db_session.query(AuthToken)
        .filter(AuthToken.purpose == "verify_email")
        .count()
        == 3
    )
    resp = client.post("/api/auth/verify-email", json={"token": raw_a})
    assert resp.status_code == 400


def test_resend_verification_verified_user_creates_no_token(client, db_session) -> None:
    _verify_via_service(client, db_session)
    before = (
        db_session.query(AuthToken)
        .filter(AuthToken.purpose == "verify_email")
        .count()
    )
    resp = client.post("/api/auth/resend-verification", json={"email": EMAIL})
    assert resp.status_code == 200
    assert resp.json()["message"] == _RESEND_MSG
    assert (
        db_session.query(AuthToken)
        .filter(AuthToken.purpose == "verify_email")
        .count()
        == before
    )


# ---------------------------------------------------------------------------
# P0-5: refresh reuse detection revokes the whole family
# ---------------------------------------------------------------------------

def test_refresh_reuse_revokes_whole_family(client, db_session) -> None:
    _verify_via_service(client, db_session)
    _login(client)
    old_cookie = client.cookies.get("ff_refresh")
    assert old_cookie
    resp = client.post("/api/auth/refresh")
    assert resp.status_code == 200, resp.text
    new_cookie = client.cookies.get("ff_refresh")
    assert new_cookie and new_cookie != old_cookie
    # Replaying the rotated (old) token is reuse: 401 AND the derived
    # session dies with the family.
    with TestClient(app) as bare:
        resp = bare.post(
            "/api/auth/refresh", headers={"Cookie": f"ff_refresh={old_cookie}"}
        )
        assert resp.status_code == 401
        resp = bare.post(
            "/api/auth/refresh", headers={"Cookie": f"ff_refresh={new_cookie}"}
        )
        assert resp.status_code == 401
    # The user can still log in fresh (a new family).
    assert _login(client).status_code == 200


# ---------------------------------------------------------------------------
# P1-3: sibling tokens
# ---------------------------------------------------------------------------

def test_sibling_reset_token_invalidated_on_new_issue(client, db_session) -> None:
    _verify_via_service(client, db_session)
    user = _user(db_session)
    raw1 = auth_service.issue_password_reset_token(db_session, user)
    db_session.commit()
    raw2 = auth_service.issue_password_reset_token(db_session, user)
    db_session.commit()
    url = "/api/auth/reset-password"
    resp = client.post(
        url, json={"token": raw1, "new_password": "brand-new-password-1"}
    )
    assert resp.status_code == 400
    assert client.post(
        url, json={"token": raw2, "new_password": "brand-new-password-1"}
    ).status_code == 200


def test_sibling_verification_token_invalidated_on_new_issue(client, db_session) -> None:
    assert _register(client).status_code == 201
    user = _user(db_session)
    raw1 = auth_service.issue_email_verification_token(db_session, user)
    db_session.commit()
    raw2 = auth_service.issue_email_verification_token(db_session, user)
    db_session.commit()
    assert client.post("/api/auth/verify-email", json={"token": raw1}).status_code == 400
    assert client.post("/api/auth/verify-email", json={"token": raw2}).status_code == 200


def test_consume_invalidates_remaining_sibling_tokens(client, db_session) -> None:
    assert _register(client).status_code == 201
    user = _user(db_session)
    raw1 = auth_service.issue_email_verification_token(db_session, user)
    db_session.commit()
    raw2 = auth_service.issue_email_verification_token(db_session, user)
    db_session.commit()
    # Consuming raw2 must kill raw1 too (raw1 was already superseded
    # by the issue of raw2, so this also proves the issue path).
    assert client.post("/api/auth/verify-email", json={"token": raw2}).status_code == 200
    assert client.post("/api/auth/verify-email", json={"token": raw1}).status_code == 400


# ---------------------------------------------------------------------------
# P1-4: atomic consume — concurrent replay can use a token only once
# ---------------------------------------------------------------------------

def test_concurrent_verify_token_single_use(client, db_session) -> None:
    assert _register(client).status_code == 201
    user = _user(db_session)
    raw = auth_service.issue_email_verification_token(db_session, user)
    db_session.commit()

    def _attempt(_n):
        from app.db import SessionLocal

        session = SessionLocal()
        try:
            return auth_service.verify_email_token(session, raw) is not None
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(_attempt, range(10)))
    assert sum(1 for r in results if r) == 1
    assert sum(1 for r in results if not r) == 9


# ---------------------------------------------------------------------------
# P1-5: seed_plans never overwrites existing rows
# ---------------------------------------------------------------------------

def test_seed_plans_does_not_overwrite_customised_rows(db_session) -> None:
    auth_service.seed_plans(db_session)
    db_session.commit()
    free = db_session.get(Plan, "free")
    assert free is not None
    free.monthly_conversion_limit = 99
    free.max_file_size_mb = 42
    db_session.commit()
    auth_service.seed_plans(db_session)
    db_session.commit()
    db_session.expire_all()
    free = db_session.get(Plan, "free")
    assert free.monthly_conversion_limit == 99
    assert free.max_file_size_mb == 42
    # A missing row is still created with the defaults.
    db_session.delete(db_session.get(Plan, "pro"))
    db_session.commit()
    auth_service.seed_plans(db_session)
    db_session.commit()
    assert db_session.get(Plan, "pro").monthly_conversion_limit == 0


# ---------------------------------------------------------------------------
# P1-6: Pro subscription rolls forward instead of downgrading
# ---------------------------------------------------------------------------

def test_pro_subscription_rolls_forward_into_next_month(client, db_session) -> None:
    _verify_via_service(client, db_session)
    token = _login(client).json()["access_token"]
    user = _user(db_session)
    # Replace the free subscription with a Pro one for LAST month.
    db_session.query(Subscription).filter(
        Subscription.user_id == user.id
    ).delete()
    now = _utcnow()
    first_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    prior_day = first_of_month - timedelta(days=1)
    start, end = auth_service.current_period_bounds(prior_day)
    db_session.add(
        Subscription(
            user_id=user.id, plan_id="pro", status="active",
            current_period_start=start, current_period_end=end,
        )
    )
    db_session.commit()
    assert auth_service.get_user_plan_slug(db_session, user) == "pro"
    allowed, remaining, limit, slug = check_quota(db_session, user, None)
    assert (allowed, remaining, limit, slug) == (True, None, 0, "pro")
    # The period rolled forward to the current month (persisted on commit).
    db_session.commit()
    db_session.expire_all()
    sub = (
        db_session.query(Subscription)
        .filter(Subscription.user_id == user.id)
        .first()
    )
    assert sub is not None
    assert sub.plan_id == "pro"
    assert sub.current_period_start == end
    assert sub.current_period_end > now
    assert token  # login still works for the rolled-forward Pro user


# ---------------------------------------------------------------------------
# P1-2: session revocation on password change / reset, logout-all
# ---------------------------------------------------------------------------

def test_logout_all_revokes_all_sessions(client, db_session) -> None:
    _verify_via_service(client, db_session)
    resp = _login(client)
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    cookie_a = client.cookies.get("ff_refresh")
    assert cookie_a
    with TestClient(app) as other:
        assert other.post(
            "/api/auth/login", json={"email": EMAIL, "password": PASSWORD}
        ).status_code == 200
        cookie_b = other.cookies.get("ff_refresh")
    assert cookie_b and cookie_b != cookie_a
    resp = client.post(
        "/api/auth/logout-all", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    assert resp.json()["message"] == "Logged out from all devices."
    with TestClient(app) as bare:
        for cookie in (cookie_a, cookie_b):
            assert bare.post(
                "/api/auth/refresh", headers={"Cookie": f"ff_refresh={cookie}"}
            ).status_code == 401
    # Fresh login still works.
    assert _login(client).status_code == 200


def test_logout_all_requires_auth(client) -> None:
    assert client.post("/api/auth/logout-all").status_code == 401


def test_change_password_revokes_other_sessions_keeps_current(client, db_session) -> None:
    _verify_via_service(client, db_session)
    resp = _login(client)
    token = resp.json()["access_token"]
    cookie_a = client.cookies.get("ff_refresh")
    assert cookie_a
    with TestClient(app) as other:
        assert other.post(
            "/api/auth/login", json={"email": EMAIL, "password": PASSWORD}
        ).status_code == 200
        cookie_b = other.cookies.get("ff_refresh")
    assert cookie_b and cookie_b != cookie_a
    resp = client.patch(
        "/api/account/password",
        json={"current_password": PASSWORD, "new_password": "brand-new-password-1"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    # Current session (cookie A) still refreshes; the other is dead.
    with TestClient(app) as bare:
        assert bare.post(
            "/api/auth/refresh", headers={"Cookie": f"ff_refresh={cookie_a}"}
        ).status_code == 200
        assert bare.post(
            "/api/auth/refresh", headers={"Cookie": f"ff_refresh={cookie_b}"}
        ).status_code == 401


def test_reset_password_revokes_all_sessions(client, db_session) -> None:
    _verify_via_service(client, db_session)
    _login(client)
    cookie = client.cookies.get("ff_refresh")
    assert cookie
    user = _user(db_session)
    raw = auth_service.issue_password_reset_token(db_session, user)
    db_session.commit()
    assert client.post(
        "/api/auth/reset-password",
        json={"token": raw, "new_password": "brand-new-password-1"},
    ).status_code == 200
    with TestClient(app) as bare:
        assert bare.post(
            "/api/auth/refresh", headers={"Cookie": f"ff_refresh={cookie}"}
        ).status_code == 401
    assert _login(client, password="brand-new-password-1").status_code == 200


# ---------------------------------------------------------------------------
# P1-12: password length cap + generic 401 for deleted users
# ---------------------------------------------------------------------------

def test_register_password_over_128_chars_400(client) -> None:
    resp = _register(client, password="x" * 129)
    assert resp.status_code == 400
    assert "at most 128" in resp.json()["detail"]
    # Exactly 128 is accepted.
    assert _register(client, email="longpw@example.com", password="x" * 128).status_code == 201


def test_login_deleted_user_generic_401(client, db_session) -> None:
    _verify_via_service(client, db_session)
    user = _user(db_session)
    user.deleted_at = _utcnow()
    db_session.commit()
    resp = _login(client)
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Invalid email or password."}


# ---------------------------------------------------------------------------
# P2-6: dev mailer never logs the link
# ---------------------------------------------------------------------------

def test_dev_mailer_logs_token_id_not_url(caplog) -> None:
    link = "http://localhost:3000/auth/verify-email?token=secret-token-123"
    with caplog.at_level(logging.WARNING, logger="app.services.mailer"):
        result = DevLogMailer().send_verification_email("a@example.com", link)
    assert result == {"sent": False, "dev_logged": True}
    assert link not in caplog.text
    assert "secret-token-123" not in caplog.text
    assert "a@example.com" in caplog.text
    assert "token" in caplog.text


# ---------------------------------------------------------------------------
# P1-7: security headers on API responses
# ---------------------------------------------------------------------------

def test_security_headers_present_on_api_responses(client, db_session) -> None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.headers["Strict-Transport-Security"] == "max-age=31536000; includeSubDomains"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert "default-src 'none'" in resp.headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in resp.headers["Content-Security-Policy"]
    _verify_via_service(client, db_session)
    token = _login(client).json()["access_token"]
    resp = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"


# ---------------------------------------------------------------------------
# P0-4: account deletion requires the current password (+ files deleted)
# ---------------------------------------------------------------------------

def _delete_account(client, token, password="__absent__"):
    headers = {"Authorization": f"Bearer {token}"}
    if password == "__absent__":
        return client.request("DELETE", "/api/account", headers=headers)
    return client.request(
        "DELETE", "/api/account",
        json={"current_password": password}, headers=headers,
    )


def test_delete_account_without_password_fails(client, db_session) -> None:
    _verify_via_service(client, db_session)
    token = _login(client).json()["access_token"]
    assert _delete_account(client, token).status_code == 401
    assert _delete_account(client, token, "wrong-password").status_code == 401
    # Account is untouched: still logged in.
    assert client.get(
        "/api/auth/me", headers={"Authorization": f"Bearer {token}"}
    ).status_code == 200


def test_delete_account_with_password_succeeds_and_deletes_files(
    client, db_session, storage_dir
) -> None:
    _verify_via_service(client, db_session)
    token = _login(client).json()["access_token"]
    user = _user(db_session)
    user_id = user.id
    pdf = make_pdf_bytes(["delete me probe"])
    resp = client.post(
        "/api/uploads",
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        data={"conversion": "pdf-to-txt"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    assert (storage_dir / "uploads" / job_id).exists()
    assert (storage_dir / "outputs" / job_id).exists()
    refresh_cookie = client.cookies.get("ff_refresh")
    assert refresh_cookie
    resp = _delete_account(client, token, PASSWORD)
    assert resp.status_code == 200, resp.text
    assert resp.json()["message"] == "Account deleted."
    # Files are gone immediately (not waiting for the hourly sweep);
    # the job row itself is kept.
    assert db_session.query(UploadedFile).filter(
        UploadedFile.job_id == job_id
    ).count() == 0
    assert db_session.query(ConvertedFile).filter(
        ConvertedFile.job_id == job_id
    ).count() == 0
    assert not (storage_dir / "uploads" / job_id).exists()
    assert not (storage_dir / "outputs" / job_id).exists()
    assert db_session.get(ConversionJob, job_id) is not None
    # Old tokens/sessions are dead; login is rejected.
    assert client.get(
        "/api/auth/me", headers={"Authorization": f"Bearer {token}"}
    ).status_code == 401
    with TestClient(app) as bare:
        assert bare.post(
            "/api/auth/refresh",
            headers={"Cookie": f"ff_refresh={refresh_cookie}"},
        ).status_code == 401
    assert _login(client).status_code == 401
    db_session.expire_all()
    deleted = db_session.get(User, user_id)
    assert deleted.deleted_at is not None
    assert deleted.email.endswith("@deleted.invalid")
