"""Backend tests — Stage 3 part C: ownership / authorization.

Proves the access rules: a job (and its download) answers only to its
owner; everyone else gets the same generic 404, never a 403 (so job
existence is not leaked). Legacy jobs (no owner) stay open to anyone
holding a valid legacy token, exactly as in Stage 2.
"""

import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.core.signing import sign_download  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import ConversionJob, ConvertedFile, User  # noqa: E402
from app.services import auth as auth_service  # noqa: E402
from tests.helpers import make_pdf_bytes  # noqa: E402

PASSWORD = "password-123"


def _make_user(client, email):
    """Register + verify + login; return (access_token, user_id)."""
    assert client.post(
        "/api/auth/register", json={"email": email, "password": PASSWORD}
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
        "/api/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"], user_id


def _upload_pdf(client, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    pdf = make_pdf_bytes(["authz probe"])
    resp = client.post(
        "/api/uploads",
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        data={"conversion": "pdf-to-txt"},
        headers=headers,
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["status"] == "completed"
    return body


def _stored_filename(job_id):
    db = SessionLocal()
    try:
        row = (
            db.query(ConvertedFile).filter(ConvertedFile.job_id == job_id).first()
        )
        assert row is not None
        return row.stored_filename
    finally:
        db.close()


def _auth_headers(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Job status access
# ---------------------------------------------------------------------------

def test_user_cannot_get_other_users_job(client) -> None:
    token_a, _ = _make_user(client, "a-authz@example.com")
    token_b, _ = _make_user(client, "b-authz@example.com")
    job_b = _upload_pdf(client, token_b)
    resp = client.get(f"/api/jobs/{job_b['job_id']}", headers=_auth_headers(token_a))
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Job not found."
    # The owner can still read it.
    resp = client.get(f"/api/jobs/{job_b['job_id']}", headers=_auth_headers(token_b))
    assert resp.status_code == 200
    assert resp.json()["job_id"] == job_b["job_id"]


def test_guest_cannot_get_other_guests_job(client) -> None:
    with TestClient(app) as guest_x, TestClient(app) as guest_y:
        job_x = _upload_pdf(guest_x)
        assert "ff_guest" in guest_x.cookies
        resp = guest_y.get(f"/api/jobs/{job_x['job_id']}")
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Job not found."
        # The owning guest can still read it (cookie persisted).
        assert guest_x.get(f"/api/jobs/{job_x['job_id']}").status_code == 200
        # And a stranger with no cookie at all cannot.
        assert client.get(f"/api/jobs/{job_x['job_id']}").status_code == 404


# ---------------------------------------------------------------------------
# Download access
# ---------------------------------------------------------------------------

def test_user_cannot_download_other_users_file(client) -> None:
    token_a, id_a = _make_user(client, "a-dl@example.com")
    token_b, _ = _make_user(client, "b-dl@example.com")
    job_b = _upload_pdf(client, token_b)
    url_b = job_b["download_url"]
    assert url_b.startswith("/api/downloads/")
    # As user A (Bearer) -> 404.
    resp = client.get(url_b, headers=_auth_headers(token_a))
    assert resp.status_code == 404
    # As a guest (A's guest cookie) -> 404.
    with TestClient(app) as guest_a:
        _upload_pdf(guest_a)  # issues guest_a a ff_guest cookie
        resp = guest_a.get(url_b)
        assert resp.status_code == 404
    # The owner, as themselves, can download it.
    resp = client.get(url_b, headers=_auth_headers(token_b))
    assert resp.status_code == 200
    assert b"authz probe" in resp.content
    # Anonymous holder of the signed link CANNOT download a user-owned
    # file: the token alone is never enough — an authenticated session
    # belonging to the owner is also required (Anti's decision).
    resp = client.get(url_b)
    assert resp.status_code == 404


def test_anonymous_with_valid_owner_token_gets_404(client) -> None:
    token_b, id_b = _make_user(client, "b-anon@example.com")
    job_b = _upload_pdf(client, token_b)
    stored = _stored_filename(job_b["job_id"])
    # A freshly minted, valid, owner-bound token — but no session.
    fresh_token = sign_download(
        job_b["job_id"], stored, owner_key=f"u:{id_b}"
    )
    resp = client.get(f"/api/downloads/{fresh_token}")
    assert resp.status_code == 404
    # Same token WITH the owner's Bearer works.
    resp = client.get(
        f"/api/downloads/{fresh_token}", headers=_auth_headers(token_b)
    )
    assert resp.status_code == 200
    assert b"authz probe" in resp.content


def test_owner_with_expired_token_gets_404(client) -> None:
    token_b, id_b = _make_user(client, "b-exp@example.com")
    job_b = _upload_pdf(client, token_b)
    stored = _stored_filename(job_b["job_id"])
    expired = sign_download(
        job_b["job_id"], stored, owner_key=f"u:{id_b}", ttl_minutes=-1
    )
    # Even the owner cannot use an expired token.
    resp = client.get(
        f"/api/downloads/{expired}", headers=_auth_headers(token_b)
    )
    assert resp.status_code == 404
    # And neither can anyone else.
    resp = client.get(f"/api/downloads/{expired}")
    assert resp.status_code == 404


def test_guest_download_requires_own_cookie(client) -> None:
    with TestClient(app) as guest_x, TestClient(app) as guest_y:
        job_x = _upload_pdf(guest_x)
        url_x = job_x["download_url"]
        # Owning guest (cookie) -> 200.
        assert guest_x.get(url_x).status_code == 200
        # Another guest (different cookie) -> 404.
        assert guest_y.get(url_x).status_code == 404
        # No cookie at all -> 404 (guest identity IS the cookie).
        assert client.get(url_x).status_code == 404


def test_tampered_download_token_404(client) -> None:
    token_b, _ = _make_user(client, "b-tamper@example.com")
    job = _upload_pdf(client, token_b)
    token = job["download_url"].rsplit("/", 1)[-1]
    tampered = token[:-1] + ("a" if token[-1] != "a" else "b")
    resp = client.get(f"/api/downloads/{tampered}")
    assert resp.status_code == 404


def test_foreign_owner_token_404(client) -> None:
    token_a, id_a = _make_user(client, "a-foreign@example.com")
    token_b, id_b = _make_user(client, "b-foreign@example.com")
    job_b = _upload_pdf(client, token_b)
    stored = _stored_filename(job_b["job_id"])
    # Valid signature, wrong owner key (user A) -> 404.
    wrong_user = sign_download(
        job_b["job_id"], stored, owner_key=f"u:{id_a}"
    )
    assert client.get(f"/api/downloads/{wrong_user}").status_code == 404
    # Valid signature, legacy owner key on an owned job -> 404.
    legacy = sign_download(job_b["job_id"], stored, owner_key="legacy")
    assert client.get(f"/api/downloads/{legacy}").status_code == 404
    # Valid signature, a guest owner key on a user job -> 404.
    wrong_guest = sign_download(
        job_b["job_id"], stored, owner_key="g:00000000000000000000000000000000"
    )
    assert client.get(f"/api/downloads/{wrong_guest}").status_code == 404
    assert id_b  # (keeps the B id bound — the job is B's, not A's)


# ---------------------------------------------------------------------------
# Legacy jobs
# ---------------------------------------------------------------------------

def test_legacy_job_still_downloadable(client) -> None:
    with TestClient(app) as guest:
        job = _upload_pdf(guest)
    # Strip the owner: this is now a pre-Stage-3 legacy job.
    db = SessionLocal()
    try:
        row = db.get(ConversionJob, job["job_id"])
        row.guest_id = None
        db.commit()
    finally:
        db.close()
    # Anyone can read its status (legacy rule).
    assert client.get(f"/api/jobs/{job['job_id']}").status_code == 200
    # A legacy token (3-part, or explicit "legacy" owner key) downloads it.
    stored = _stored_filename(job["job_id"])
    legacy_token = sign_download(job["job_id"], stored)
    resp = client.get(f"/api/downloads/{legacy_token}")
    assert resp.status_code == 200
    assert b"authz probe" in resp.content
    # But an owner-bound token does NOT work on a legacy job.
    owned_token = sign_download(
        job["job_id"], stored, owner_key="u:00000000-0000-0000-0000-000000000000"
    )
    assert client.get(f"/api/downloads/{owned_token}").status_code == 404


# ---------------------------------------------------------------------------
# History scoping
# ---------------------------------------------------------------------------

def test_user_cannot_list_other_users_history(client) -> None:
    token_a, _ = _make_user(client, "a-hist@example.com")
    token_b, _ = _make_user(client, "b-hist@example.com")
    job_b = _upload_pdf(client, token_b)
    resp = client.get("/api/dashboard/history", headers=_auth_headers(token_a))
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 0
    assert body["jobs"] == []
    resp = client.get("/api/dashboard/history", headers=_auth_headers(token_b))
    assert resp.status_code == 200
    assert resp.json()["total"] == 1
    assert resp.json()["jobs"][0]["job_id"] == job_b["job_id"]
