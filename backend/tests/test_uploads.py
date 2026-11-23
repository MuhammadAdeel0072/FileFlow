"""API tests — uploads + job status (Stage 2).

Uploads run with Celery eager mode, so a successful upload is already
converted by the time the response returns; tests assert on the real
job state and (in test_downloads) on the real output bytes.
"""

import io

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from tests.helpers import make_csv_bytes, make_image_bytes, make_pdf_bytes


def _upload(client: TestClient, files, conversion, **form):
    data = {"conversion": conversion, **form}
    return client.post("/api/uploads", files=files, data=data)


def test_upload_pdf_to_txt_completes_eagerly(client: TestClient) -> None:
    pdf = make_pdf_bytes(["eager conversion check 789"])
    resp = _upload(
        client,
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        conversion="pdf-to-txt",
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "completed"
    assert body["conversion"] == "pdf-to-txt"
    assert body["output_filename"] == "doc.txt"
    assert body["output_size_bytes"] > 0
    assert body["download_url"].startswith("/api/downloads/")
    assert "storage" not in resp.text and "/data/" not in resp.text


def test_upload_merge_two_pdfs(client: TestClient) -> None:
    a = make_pdf_bytes(["merge-a"])
    b = make_pdf_bytes(["merge-b", "merge-b2"])
    resp = _upload(
        client,
        files=[
            ("files", ("a.pdf", io.BytesIO(a), "application/pdf")),
            ("files", ("b.pdf", io.BytesIO(b), "application/pdf")),
        ],
        conversion="pdf-merge",
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "completed"
    assert resp.json()["output_filename"] == "a.pdf"


def test_upload_image_convert_needs_output_format(client: TestClient) -> None:
    png = make_image_bytes("PNG", (40, 40))
    resp = _upload(
        client,
        files=[("files", ("pic.png", io.BytesIO(png), "image/png"))],
        conversion="image-convert",
    )
    assert resp.status_code == 400


def test_upload_image_convert_with_output_format(client: TestClient) -> None:
    png = make_image_bytes("PNG", (40, 40))
    resp = _upload(
        client,
        files=[("files", ("pic.png", io.BytesIO(png), "image/png"))],
        conversion="image-convert",
        output_format=".jpg",
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "completed"
    assert resp.json()["output_filename"] == "pic.jpg"


def test_upload_csv_to_excel(client: TestClient) -> None:
    resp = _upload(
        client,
        files=[("files", ("data.csv", io.BytesIO(make_csv_bytes()), "text/csv"))],
        conversion="csv-to-excel",
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "completed"


def test_job_status_endpoint_round_trip(client: TestClient) -> None:
    pdf = make_pdf_bytes(["status check"])
    created = _upload(
        client,
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        conversion="pdf-to-txt",
    )
    job_id = created.json()["job_id"]
    got = client.get(f"/api/jobs/{job_id}")
    assert got.status_code == 200
    assert got.json()["job_id"] == job_id
    assert got.json()["status"] == "completed"


def test_job_status_unknown_id_404(client: TestClient) -> None:
    resp = client.get("/api/jobs/00000000-0000-0000-0000-000000000000")
    assert resp.status_code == 404


def test_list_conversions_only_lists_implemented(client: TestClient) -> None:
    resp = client.get("/api/conversions")
    assert resp.status_code == 200
    names = {c["name"] for c in resp.json()["conversions"]}
    assert names == {
        "pdf-merge", "pdf-split", "pdf-rotate", "pdf-compress",
        "pdf-extract-pages", "pdf-to-txt", "pdf-to-images", "pdf-to-excel",
        "pdf-to-word", "word-to-pdf", "pptx-to-pdf", "txt-to-pdf",
        "image-convert", "image-resize", "image-compress",
        "csv-to-excel", "excel-to-csv",
    }
    assert "jpg-to-pdf" not in names  # deferred, never advertised


def test_upload_rejects_disallowed_extension(client: TestClient) -> None:
    resp = _upload(
        client,
        files=[("files", ("evil.exe", io.BytesIO(b"MZ fake"), "application/octet-stream"))],
        conversion="pdf-to-txt",
    )
    assert resp.status_code == 400


def test_upload_rejects_wrong_mime_for_extension(client: TestClient) -> None:
    # Claims to be a PDF but is plain text.
    resp = _upload(
        client,
        files=[("files", ("fake.pdf", io.BytesIO(b"just some text"), "application/pdf"))],
        conversion="pdf-to-txt",
    )
    assert resp.status_code == 400


def test_upload_rejects_traversal_filename(client: TestClient) -> None:
    pdf = make_pdf_bytes(["traversal"])
    resp = _upload(
        client,
        files=[("files", ("../../evil.pdf", io.BytesIO(pdf), "application/pdf"))],
        conversion="pdf-to-txt",
    )
    assert resp.status_code == 400


def test_upload_rejects_oversize_file(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "max_file_size_free_mb", 0)
    pdf = make_pdf_bytes(["too big"])
    resp = _upload(
        client,
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        conversion="pdf-to-txt",
    )
    assert resp.status_code == 400
    assert "too large" in resp.json()["detail"]


def test_upload_rejects_unknown_conversion(client: TestClient) -> None:
    pdf = make_pdf_bytes(["x"])
    resp = _upload(
        client,
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        conversion="pdf-to-magic",
    )
    assert resp.status_code == 400


def test_upload_merge_needs_two_files(client: TestClient) -> None:
    pdf = make_pdf_bytes(["only one"])
    resp = _upload(
        client,
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        conversion="pdf-merge",
    )
    assert resp.status_code == 400


def test_upload_rejects_bad_option_value(client: TestClient) -> None:
    pdf = make_pdf_bytes(["rotate me"])
    resp = _upload(
        client,
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        conversion="pdf-rotate",
        options='{"degrees": 45}',
    )
    assert resp.status_code == 400
