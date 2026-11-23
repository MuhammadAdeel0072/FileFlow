"""API tests — signed downloads (Stage 2).

Tests download the REAL converted bytes and check them; token tests
prove tampered and expired tokens are refused with the same generic 404.
"""

import io

from fastapi.testclient import TestClient

from app.core.signing import sign_download
from tests.helpers import make_pdf_bytes


def _completed_job(client: TestClient) -> dict:
    pdf = make_pdf_bytes(["download me 321"])
    resp = client.post(
        "/api/uploads",
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        data={"conversion": "pdf-to-txt"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "completed"
    return body


def test_download_serves_real_converted_text(client: TestClient) -> None:
    job = _completed_job(client)
    resp = client.get(job["download_url"])
    assert resp.status_code == 200
    assert b"download me 321" in resp.content
    assert "attachment" in resp.headers["content-disposition"]
    assert "doc.txt" in resp.headers["content-disposition"]


def test_download_tampered_token_rejected(client: TestClient) -> None:
    job = _completed_job(client)
    token = job["download_url"].rsplit("/", 1)[-1]
    tampered = token[:-1] + ("a" if token[-1] != "a" else "b")
    resp = client.get(f"/api/downloads/{tampered}")
    assert resp.status_code == 404
    assert "invalid or has expired" in resp.json()["detail"]


def test_download_expired_token_rejected(client: TestClient) -> None:
    job = _completed_job(client)
    # Re-sign the same job/file with a negative TTL: already expired.
    from app.db import SessionLocal
    from app.models import ConvertedFile

    session = SessionLocal()
    converted = (
        session.query(ConvertedFile)
        .filter(ConvertedFile.job_id == job["job_id"])
        .first()
    )
    stored = converted.stored_filename
    session.close()
    expired_token = sign_download(job["job_id"], stored, ttl_minutes=-1)
    resp = client.get(f"/api/downloads/{expired_token}")
    assert resp.status_code == 404


def test_download_unknown_job_rejected(client: TestClient) -> None:
    token = sign_download("00000000-0000-0000-0000-000000000000", "deadbeef.txt")
    resp = client.get(f"/api/downloads/{token}")
    assert resp.status_code == 404


def test_download_garbage_token_rejected(client: TestClient) -> None:
    resp = client.get("/api/downloads/not-a-token-at-all")
    assert resp.status_code == 404
