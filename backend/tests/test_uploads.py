"""API tests — uploads + job status (Stage 2).

Uploads run with Celery eager mode, so a successful upload is already
converted by the time the response returns; tests assert on the real
job state and (in test_downloads) on the real output bytes.
"""

import io
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

import app.api.uploads as uploads_mod
import app.workers.tasks as tasks_mod
from app.core.config import settings
from app.core.storage import storage_root, upload_path
from app.core.validation import ValidationError, validate_file
from app.db import SessionLocal
from app.models import ConversionJob, ConvertedFile, UploadedFile, UsageRecord
from app.workers.tasks import run_conversion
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


# ---------------------------------------------------------------------------
# Stage 5 fixes
# ---------------------------------------------------------------------------


def _seed_queued_job(db_session, guest_id: str, conversion="pdf-to-txt",
                     output_format=".txt", pages=("seeded job text",)) -> str:
    """A queued job with a real input file on disk (worker-path tests)."""
    job = ConversionJob(
        guest_id=guest_id,
        conversion_name=conversion,
        input_format=".pdf",
        output_format=output_format,
        status="queued",
        original_filename="doc.pdf",
    )
    db_session.add(job)
    db_session.commit()
    path = upload_path(job.id, ".pdf")
    data = make_pdf_bytes(list(pages))
    path.write_bytes(data)
    db_session.add(
        UploadedFile(
            job_id=job.id,
            stored_filename=path.name,
            original_filename="doc.pdf",
            mime_type="application/pdf",
            size_bytes=len(data),
            sort_order=0,
        )
    )
    db_session.commit()
    return job.id


def _usage_used(db_session, guest_id: str) -> int:
    record = (
        db_session.query(UsageRecord)
        .filter(UsageRecord.guest_id == guest_id)
        .first()
    )
    return int(record.conversions_used) if record is not None else 0


# --- P1-1 atomic claim -------------------------------------------------


def test_atomic_claim_loser_returns_without_converting(db_session) -> None:
    """P1-1 (deterministic): a job already claimed by another worker
    is not converted again — run_conversion returns its status and
    leaves no output and no quota consumed."""
    job_id = _seed_queued_job(db_session, "guest-p11-loser")
    db_session.execute(
        update(ConversionJob)
        .where(ConversionJob.id == job_id)
        .values(status="processing")
    )
    db_session.commit()
    assert run_conversion(job_id) == "processing"
    db_session.expire_all()
    assert (
        db_session.query(ConvertedFile)
        .filter(ConvertedFile.job_id == job_id)
        .count()
        == 0
    )
    assert _usage_used(db_session, "guest-p11-loser") == 0


def test_atomic_claim_two_racers_convert_only_once(db_session) -> None:
    """P1-1 (concurrent): two workers racing the same queued job —
    exactly one ConvertedFile row and exactly one quota unit."""
    job_id = _seed_queued_job(db_session, "guest-p11-race")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: run_conversion(job_id), range(2)))
    assert "completed" in results
    assert "failed" not in results
    db_session.expire_all()
    job = db_session.get(ConversionJob, job_id)
    assert job.status == "completed"
    assert (
        db_session.query(ConvertedFile)
        .filter(ConvertedFile.job_id == job_id)
        .count()
        == 1
    )
    assert _usage_used(db_session, "guest-p11-race") == 1


# --- P1-2 broker failure ------------------------------------------------


def test_broker_failure_marks_job_failed_with_503(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, db_session
) -> None:
    """P1-2: apply_async raising (Redis/kombu down) must not leave the
    job queued forever — it is failed with a retryable message and
    the caller gets a 503."""
    def _boom(*args, **kwargs):
        raise RuntimeError("broker down")

    monkeypatch.setattr(tasks_mod.run_conversion, "apply_async", _boom)
    pdf = make_pdf_bytes(["broker down probe"])
    resp = _upload(
        client,
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        conversion="pdf-to-txt",
    )
    assert resp.status_code == 503
    assert "could not be queued" in resp.json()["detail"]
    db_session.expire_all()
    job = db_session.query(ConversionJob).one()
    assert job.status == "failed"
    assert "could not be queued" in job.error_message


# --- P1-3 quota exactly-once -------------------------------------------


def test_quota_consumed_exactly_once_on_success(
    client: TestClient, db_session
) -> None:
    """P1-3 (happy path): one successful conversion consumes exactly
    one quota unit and creates exactly one output row."""
    pdf = make_pdf_bytes(["quota once"])
    resp = _upload(
        client,
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        conversion="pdf-to-txt",
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "completed"
    guest_id = client.cookies.get("ff_guest")
    assert guest_id
    db_session.expire_all()
    assert _usage_used(db_session, guest_id) == 1
    assert (
        db_session.query(ConvertedFile)
        .filter(ConvertedFile.job_id == resp.json()["job_id"])
        .count()
        == 1
    )


def test_quota_not_consumed_when_completion_commit_fails(
    db_session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-3 regression: if the final commit (quota + output row +
    completed marking, one transaction) fails, the rollback must undo
    the quota increment too — the job fails with quota untouched."""
    job_id = _seed_queued_job(db_session, "guest-p13-fail")
    real_session = SessionLocal()
    calls = {"n": 0}
    orig_commit = real_session.commit

    def counting_commit():
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated commit failure")
        return orig_commit()

    monkeypatch.setattr(real_session, "commit", counting_commit)
    monkeypatch.setattr(tasks_mod, "SessionLocal", lambda: real_session)
    try:
        result = run_conversion(job_id)
    finally:
        real_session.close()
    assert result == "failed"
    assert calls["n"] >= 2
    db_session.expire_all()
    job = db_session.get(ConversionJob, job_id)
    assert job.status == "failed"
    assert _usage_used(db_session, "guest-p13-fail") == 0


# --- P1-4 partial output leak -------------------------------------------


@pytest.mark.parametrize("error_kind", ["conversion", "generic"])
def test_partial_output_deleted_on_handler_failure(
    db_session, error_kind: str
) -> None:
    """P1-4: a handler that writes a partial output and then fails
    must not leave the partial file on disk (either failure kind)."""
    from app.conversions.registry import Conversion, ConversionError, registry

    job_id = _seed_queued_job(db_session, f"guest-p14-{error_kind}")

    def failing_handler(input_path, output_path, options):
        output_path.write_bytes(b"partial output bytes")
        if error_kind == "conversion":
            raise ConversionError("boom")
        raise RuntimeError("boom")

    orig = registry.get("pdf-to-txt")
    registry._by_name["pdf-to-txt"] = Conversion(
        name="pdf-to-txt",
        input_exts=frozenset({".pdf"}),
        output_exts=frozenset({".txt"}),
        handler=failing_handler,
    )
    try:
        assert run_conversion(job_id) == "failed"
    finally:
        registry._by_name["pdf-to-txt"] = orig
    db_session.expire_all()
    assert db_session.get(ConversionJob, job_id).status == "failed"
    out_dir = storage_root() / "outputs" / job_id
    assert not out_dir.exists() or not any(out_dir.iterdir())


# --- P1-5 merge order ----------------------------------------------------


def test_merge_inputs_store_upload_order(client: TestClient, db_session) -> None:
    """P1-5: UploadedFile rows carry sort_order 0,1,2 in the order the
    files were received, so merges sort deterministically."""
    files = [
        ("files", (f"{name}.pdf", io.BytesIO(make_pdf_bytes([name])), "application/pdf"))
        for name in ("aaa", "bbb", "ccc")
    ]
    resp = _upload(client, files=files, conversion="pdf-merge")
    assert resp.status_code == 202
    assert resp.json()["status"] == "completed"
    job_id = resp.json()["job_id"]
    db_session.expire_all()
    rows = (
        db_session.query(UploadedFile)
        .filter(UploadedFile.job_id == job_id)
        .order_by(UploadedFile.sort_order)
        .all()
    )
    assert [r.original_filename for r in rows] == ["aaa.pdf", "bbb.pdf", "ccc.pdf"]
    assert [r.sort_order for r in rows] == [0, 1, 2]


# --- P1-7 unbounded RAM read --------------------------------------------


def test_oversize_upload_creates_no_job(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, db_session, storage_dir: Path
) -> None:
    """P1-7: an oversize file is rejected by the bounded read before
    any job row or stored file exists."""
    monkeypatch.setattr(settings, "max_file_size_free_mb", 0)
    pdf = make_pdf_bytes(["too big"])
    resp = _upload(
        client,
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        conversion="pdf-to-txt",
    )
    assert resp.status_code == 400
    assert "too large" in resp.json()["detail"]
    assert db_session.query(ConversionJob).count() == 0
    uploads_dir = storage_dir / "uploads"
    assert not uploads_dir.exists() or not any(uploads_dir.iterdir())


# --- P1-8 orphaned uploads ----------------------------------------------


def test_failed_store_removes_orphaned_upload_files(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, db_session, storage_dir: Path
) -> None:
    """P1-8: if storing the second file fails, the first file's bytes
    are removed with the job's upload directory (no orphaned files)."""
    from app.core.storage import upload_path as real_upload_path

    calls = {"n": 0}

    def flaky(job_id, ext):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise OSError("disk full")
        return real_upload_path(job_id, ext)

    monkeypatch.setattr(uploads_mod, "upload_path", flaky)
    files = [
        ("files", (f"{name}.pdf", io.BytesIO(make_pdf_bytes([name])), "application/pdf"))
        for name in ("one", "two")
    ]
    resp = _upload(client, files=files, conversion="pdf-merge")
    assert resp.status_code == 500
    assert db_session.query(ConversionJob).count() == 0
    uploads_dir = storage_dir / "uploads"
    assert not uploads_dir.exists() or not any(uploads_dir.iterdir())


# --- P1-13 late validation ----------------------------------------------


def test_upload_rejects_late_invalid_utf8_txt(client: TestClient) -> None:
    """P1-13: a .txt valid for 8 KB then invalid UTF-8 must fail at
    upload (full-contents validation), not in the worker."""
    data = (b"valid line here\n" * 1000) + b"\xff\xfe invalid bytes"
    assert len(data) > 8192
    resp = _upload(
        client,
        files=[("files", ("note.txt", io.BytesIO(data), "text/plain"))],
        conversion="txt-to-pdf",
    )
    assert resp.status_code == 400
    assert "UTF-8" in resp.json()["detail"]


def test_upload_rejects_empty_csv(client: TestClient) -> None:
    """P1-13: an empty CSV is rejected at upload with a clear 400."""
    resp = _upload(
        client,
        files=[("files", ("empty.csv", io.BytesIO(b""), "text/csv"))],
        conversion="csv-to-excel",
    )
    assert resp.status_code == 400
    assert "empty" in resp.json()["detail"].lower()


# --- P1-15 resize caps at upload ----------------------------------------


def test_upload_rejects_huge_resize_dimensions(client: TestClient) -> None:
    """P1-15: a resize width over 10,000 px is rejected at upload."""
    png = make_image_bytes("PNG", (40, 40))
    resp = _upload(
        client,
        files=[("files", ("pic.png", io.BytesIO(png), "image/png"))],
        conversion="image-resize",
        output_format=".png",
        options='{"width": 20000, "height": 100}',
    )
    assert resp.status_code == 400
    assert "10000" in resp.json()["detail"]


# --- P2-2 plan name in size error ---------------------------------------


def test_validate_file_size_error_names_plan() -> None:
    """P2-2: the size error names the caller's actual plan."""
    with pytest.raises(ValidationError, match="Pro plan limit is 100 MB"):
        validate_file(
            "doc.pdf", b"%PDF-1.4", 150 * 1024 * 1024, {".pdf"},
            100 * 1024 * 1024, plan_name="Pro",
        )
    with pytest.raises(ValidationError, match="Your plan limit is 25 MB"):
        validate_file(
            "doc.pdf", b"%PDF-1.4", 30 * 1024 * 1024, {".pdf"},
            25 * 1024 * 1024,
        )


# --- P2-3 ZIP member names via the API -----------------------------------


def test_pdf_split_zip_members_use_original_filename(client: TestClient) -> None:
    """P2-3: a pdf-split download names its members from the original
    filename, not the random storage stem."""
    pdf = make_pdf_bytes(["p1", "p2"])
    resp = _upload(
        client,
        files=[("files", ("report.pdf", io.BytesIO(pdf), "application/pdf"))],
        conversion="pdf-split",
        options='{"pages_per_chunk": 1}',
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "completed"
    downloaded = client.get(resp.json()["download_url"])
    assert downloaded.status_code == 200
    with zipfile.ZipFile(io.BytesIO(downloaded.content)) as zf:
        assert sorted(zf.namelist()) == [
            "report-part-01.pdf",
            "report-part-02.pdf",
        ]


def test_pdf_to_images_zip_members_use_original_filename(client: TestClient) -> None:
    """P2-3: a pdf-to-images download names its members from the
    original filename."""
    pdf = make_pdf_bytes(["page one"])
    resp = _upload(
        client,
        files=[("files", ("slides.pdf", io.BytesIO(pdf), "application/pdf"))],
        conversion="pdf-to-images",
        options='{"image_format": "png", "dpi": 72}',
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "completed"
    downloaded = client.get(resp.json()["download_url"])
    assert downloaded.status_code == 200
    with zipfile.ZipFile(io.BytesIO(downloaded.content)) as zf:
        assert zf.namelist() == ["slides-page-01.png"]


# --- P2-7 jpeg output alias ----------------------------------------------


def test_image_convert_accepts_jpeg_output_alias(client: TestClient) -> None:
    """P2-7: output_format 'jpeg' is accepted as an alias for 'jpg'."""
    png = make_image_bytes("PNG", (40, 40))
    resp = _upload(
        client,
        files=[("files", ("pic.png", io.BytesIO(png), "image/png"))],
        conversion="image-convert",
        output_format="jpeg",
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "completed"
    assert resp.json()["output_filename"] == "pic.jpg"


# --- Cross-agent contract: invalid Authorization -> 401 -------------------


def test_upload_with_invalid_authorization_header_returns_401(
    client: TestClient, db_session
) -> None:
    """A request carrying an Authorization header that resolves to no
    valid user gets 401 — it must not silently become a guest job."""
    pdf = make_pdf_bytes(["auth contract"])
    resp = client.post(
        "/api/uploads",
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        data={"conversion": "pdf-to-txt"},
        headers={"Authorization": "Bearer invalid.invalid.invalid"},
    )
    assert resp.status_code == 401
    assert db_session.query(ConversionJob).count() == 0


def test_upload_with_token_for_unknown_user_returns_401(
    client: TestClient, db_session
) -> None:
    """Same contract for a well-formed token whose user does not exist."""
    from app.core.security import create_access_token

    token = create_access_token("00000000-0000-0000-0000-000000000000")
    pdf = make_pdf_bytes(["auth contract"])
    resp = client.post(
        "/api/uploads",
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        data={"conversion": "pdf-to-txt"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 401
    assert db_session.query(ConversionJob).count() == 0


def test_upload_response_exposes_job_priority(client: TestClient, db_session) -> None:
    """Stage 5: job_to_dict exposes priority so the queue routing is
    observable via the API — standard for free/guest, priority for Pro."""
    from app.models import Subscription, User
    from app.services import auth as auth_service

    pdf = make_pdf_bytes(["priority probe"])
    # Guest upload: standard queue.
    resp = _upload(
        client,
        [("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        "pdf-to-txt",
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["priority"] == "standard"

    # Authed Pro user: priority queue.
    assert client.post(
        "/api/auth/register",
        json={"email": "prio@example.com", "password": "password-123"},
    ).status_code == 201
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == "prio@example.com").first()
        raw = auth_service.issue_email_verification_token(db, user)
        db.commit()
        user_id = user.id
    finally:
        db.close()
    assert client.post("/api/auth/verify-email", json={"token": raw}).status_code == 200
    resp = client.post(
        "/api/auth/login",
        json={"email": "prio@example.com", "password": "password-123"},
    )
    token = resp.json()["access_token"]
    db_session.query(Subscription).filter(
        Subscription.user_id == user_id
    ).update({"plan_id": "pro"})
    db_session.commit()
    resp = client.post(
        "/api/uploads",
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        data={"conversion": "pdf-to-txt"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["priority"] == "priority"
