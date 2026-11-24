"""Backend tests — Stage 3 part C: dashboard + account API.

Covers overview/history scoping + pagination + history-days window,
password change, and soft account deletion (sessions revoked, login
after delete rejected).
"""

import io
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import ConversionJob, Session as SessionRow, User, _utcnow  # noqa: E402
from app.services import auth as auth_service  # noqa: E402
from tests.helpers import make_pdf_bytes  # noqa: E402

PASSWORD = "password-123"


def _make_user(client, email, password=PASSWORD):
    """Register + verify + login; return (token, user_id, refresh_cookie)."""
    assert client.post(
        "/api/auth/register", json={"email": email, "password": password}
    ).status_code == 201
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == email).first()
        assert user is not None
        raw = auth_service.issue_email_verification_token(db, user)
        db.commit()
        user_id = user.id
    finally:
        db.close()
    assert client.post("/api/auth/verify-email", json={"token": raw}).status_code == 200
    resp = client.post(
        "/api/auth/login", json={"email": email, "password": password}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"], user_id, client.cookies.get("ff_refresh")


def _upload_pdf(client, token):
    pdf = make_pdf_bytes(["dashboard probe"])
    resp = client.post(
        "/api/uploads",
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        data={"conversion": "pdf-to-txt"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["status"] == "completed"
    return resp.json()


def _headers(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------

def test_overview_plan_usage_recent_jobs_scoped(client) -> None:
    token_a, _, _ = _make_user(client, "a-dash@example.com")
    token_b, _, _ = _make_user(client, "b-dash@example.com")
    job_a1 = _upload_pdf(client, token_a)
    job_a2 = _upload_pdf(client, token_a)
    job_b = _upload_pdf(client, token_b)
    resp = client.get("/api/dashboard/overview", headers=_headers(token_a))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["plan"] == {
        "slug": "free",
        "name": "Free",
        "monthly_conversion_limit": 10,
        "max_file_size_mb": 25,
        "history_days": 30,
    }
    usage = body["usage"]
    assert usage["conversions_used"] == 2
    assert usage["conversions_remaining"] == 8
    now = _utcnow()
    assert usage["period_start"].startswith(
        f"{now.year}-{now.month:02d}-01"
    )
    recent_ids = [j["job_id"] for j in body["recent_jobs"]]
    assert recent_ids == [job_a2["job_id"], job_a1["job_id"]]  # newest first
    assert job_b["job_id"] not in recent_ids


def test_overview_requires_auth(client) -> None:
    assert client.get("/api/dashboard/overview").status_code == 401
    assert client.get("/api/dashboard/history").status_code == 401
    assert client.get("/api/account/me").status_code == 401
    assert client.patch("/api/account/password", json={}).status_code == 401
    assert client.delete("/api/account").status_code == 401


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------

def test_history_pagination_scoping_and_clamping(client) -> None:
    token_a, _, _ = _make_user(client, "a-hist2@example.com")
    token_b, _, _ = _make_user(client, "b-hist2@example.com")
    jobs_a = [_upload_pdf(client, token_a) for _ in range(3)]
    job_b = _upload_pdf(client, token_b)
    ids_a = {j["job_id"] for j in jobs_a}

    resp = client.get(
        "/api/dashboard/history?page=1&per_page=2", headers=_headers(token_a)
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 3
    assert body["page"] == 1 and body["per_page"] == 2
    assert len(body["jobs"]) == 2
    assert {j["job_id"] for j in body["jobs"]} <= ids_a

    resp = client.get(
        "/api/dashboard/history?page=2&per_page=2", headers=_headers(token_a)
    )
    body = resp.json()
    assert body["total"] == 3 and len(body["jobs"]) == 1
    assert {j["job_id"] for j in body["jobs"]} <= ids_a
    assert job_b["job_id"] not in {j["job_id"] for j in body["jobs"]}

    # per_page clamps to 1..100, page clamps to >= 1.
    body = client.get(
        "/api/dashboard/history?per_page=200", headers=_headers(token_a)
    ).json()
    assert body["per_page"] == 100 and body["total"] == 3
    body = client.get(
        "/api/dashboard/history?per_page=0", headers=_headers(token_a)
    ).json()
    assert body["per_page"] == 1 and len(body["jobs"]) == 1
    body = client.get(
        "/api/dashboard/history?page=0", headers=_headers(token_a)
    ).json()
    assert body["page"] == 1


def test_history_excludes_jobs_older_than_history_days(client, db_session) -> None:
    token_a, _, _ = _make_user(client, "a-old@example.com")
    job = _upload_pdf(client, token_a)
    # Backdate the job 40 days: free history is 30 days.
    db_session.expire_all()
    row = db_session.get(ConversionJob, job["job_id"])
    row.created_at = _utcnow() - timedelta(days=40)
    db_session.commit()
    resp = client.get("/api/dashboard/history", headers=_headers(token_a))
    assert resp.status_code == 200
    assert resp.json()["total"] == 0
    assert resp.json()["jobs"] == []


# ---------------------------------------------------------------------------
# Account: password change
# ---------------------------------------------------------------------------

def test_password_change_happy_path_and_errors(client) -> None:
    token, _, _ = _make_user(client, "a-pw@example.com")
    resp = client.patch(
        "/api/account/password",
        json={"current_password": PASSWORD, "new_password": "brand-new-pw-1"},
        headers=_headers(token),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["message"] == "Password changed successfully."
    # New password logs in; old one does not.
    assert client.post(
        "/api/auth/login",
        json={"email": "a-pw@example.com", "password": "brand-new-pw-1"},
    ).status_code == 200
    assert client.post(
        "/api/auth/login",
        json={"email": "a-pw@example.com", "password": PASSWORD},
    ).status_code == 401
    # Wrong current password -> 401.
    resp = client.patch(
        "/api/account/password",
        json={"current_password": "wrong-password", "new_password": "another-new-1"},
        headers=_headers(token),
    )
    assert resp.status_code == 401
    # New password too short -> 400.
    resp = client.patch(
        "/api/account/password",
        json={"current_password": "brand-new-pw-1", "new_password": "short"},
        headers=_headers(token),
    )
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Account: deletion
# ---------------------------------------------------------------------------

def test_account_deletion_soft_deletes_and_revokes_sessions(client, db_session) -> None:
    token, user_id, refresh_cookie = _make_user(client, "a-del@example.com")
    job = _upload_pdf(client, token)
    assert refresh_cookie
    # Delete requires the current password (Stage 5 hardening); the
    # TestClient.delete() shortcut takes no json kwarg, so use request().
    resp = client.request(
        "DELETE",
        "/api/account",
        json={"current_password": PASSWORD},
        headers=_headers(token),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["message"] == "Account deleted."
    # Old access token no longer works anywhere.
    assert client.get("/api/auth/me", headers=_headers(token)).status_code == 401
    assert client.get("/api/account/me", headers=_headers(token)).status_code == 401
    assert client.get("/api/dashboard/overview", headers=_headers(token)).status_code == 401
    # Old refresh cookie is rejected after deletion.
    with TestClient(app) as bare:
        resp = bare.post(
            "/api/auth/refresh", headers={"Cookie": f"ff_refresh={refresh_cookie}"}
        )
    assert resp.status_code == 401
    # Login with the old credentials is rejected.
    assert client.post(
        "/api/auth/login",
        json={"email": "a-del@example.com", "password": PASSWORD},
    ).status_code == 401
    # DB state: soft-deleted, anonymised, sessions revoked, jobs kept.
    db_session.expire_all()
    user = db_session.get(User, user_id)
    assert user.deleted_at is not None
    assert user.email.startswith("deleted-")
    assert user.email.endswith("@deleted.invalid")
    assert user.email != "a-del@example.com"
    sessions = (
        db_session.query(SessionRow)
        .filter(SessionRow.user_id == user_id)
        .all()
    )
    assert sessions and all(s.revoked_at is not None for s in sessions)
    assert db_session.get(ConversionJob, job["job_id"]) is not None


def test_account_me_shape(client) -> None:
    token, user_id, _ = _make_user(client, "a-me@example.com")
    _upload_pdf(client, token)
    resp = client.get("/api/account/me", headers=_headers(token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == user_id
    assert body["email"] == "a-me@example.com"
    assert body["email_verified"] is True
    assert body["plan"] == "free"
    assert body["created_at"]
    assert body["usage"]["conversions_used"] == 1
    assert body["usage"]["conversions_remaining"] == 9
