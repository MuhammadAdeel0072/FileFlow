"""Tests for the LibreOffice Office -> PDF converters (Stage 4 Phase 3, Step 5).

Tests that run the real `soffice` binary are skipped when it is not
installed; the timeout and missing-binary paths are mocked and run
everywhere.
"""

import io
import shutil
import subprocess
import zipfile
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.conversions.office import pptx_to_pdf, word_to_pdf
from app.conversions.registry import ConversionError
from app.core.config import settings
from tests.helpers import make_docx_bytes, make_pptx_bytes

needs_soffice = pytest.mark.skipif(
    shutil.which("soffice") is None, reason="LibreOffice not installed"
)


@needs_soffice
def test_word_to_pdf_produces_real_pdf(tmp_path: Path) -> None:
    src = tmp_path / "doc.docx"
    src.write_bytes(make_docx_bytes())
    out = tmp_path / "out.pdf"
    word_to_pdf(src, out, {})
    assert out.stat().st_size > 0
    doc = pymupdf.open(str(out))
    try:
        assert len(doc) >= 1
        text = "".join(p.get_text() for p in doc)
    finally:
        doc.close()
    assert "Validation sample" in text
    assert "alpha" in text and "delta" in text


# --- PowerPoint -> PDF -----------------------------------------------------


@needs_soffice
def test_pptx_to_pdf_produces_real_pdf(tmp_path: Path) -> None:
    src = tmp_path / "deck.pptx"
    src.write_bytes(make_pptx_bytes())
    out = tmp_path / "out.pdf"
    pptx_to_pdf(src, out, {})
    assert out.stat().st_size > 0
    doc = pymupdf.open(str(out))
    try:
        # One slide renders as one PDF page.
        assert len(doc) == 1
        text = "".join(p.get_text() for p in doc)
    finally:
        doc.close()
    assert "Validation deck" in text
    assert "bullet one" in text and "bullet two" in text


@needs_soffice
def test_pptx_to_pdf_rejects_corrupt_file(tmp_path: Path) -> None:
    bad = tmp_path / "bad.pptx"
    bad.write_bytes(b"PK\x03\x04 garbage, not a real presentation")
    out = tmp_path / "out.pdf"
    with pytest.raises(ConversionError, match="could not be converted"):
        pptx_to_pdf(bad, out, {})


@needs_soffice
def test_upload_pptx_to_pdf_completes_eagerly(client: TestClient) -> None:
    resp = client.post(
        "/api/uploads",
        files=[("files", ("deck.pptx", io.BytesIO(make_pptx_bytes()), "application/vnd.openxmlformats-officedocument.presentationml.presentation"))],
        data={"conversion": "pptx-to-pdf"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "completed"
    assert body["conversion"] == "pptx-to-pdf"
    assert body["output_filename"] == "deck.pdf"
    assert body["output_size_bytes"] > 0
    assert body["download_url"].startswith("/api/downloads/")
    # The download is the real PDF: open it and verify the text.
    dl = client.get(body["download_url"])
    assert dl.status_code == 200
    assert dl.headers["content-type"] == "application/pdf"
    doc = pymupdf.open(stream=dl.content, filetype="pdf")
    try:
        text = "".join(p.get_text() for p in doc)
        assert len(doc) == 1
    finally:
        doc.close()
    assert "Validation deck" in text


@needs_soffice
def test_word_to_pdf_rejects_corrupt_and_renamed_zip(tmp_path: Path) -> None:
    bad = tmp_path / "bad.docx"
    bad.write_bytes(b"PK\x03\x04 garbage, not a real document")
    out = tmp_path / "out.pdf"
    with pytest.raises(ConversionError, match="could not be converted"):
        word_to_pdf(bad, out, {})
    renamed = tmp_path / "renamed.docx"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("hello.txt", "just a zip")
    renamed.write_bytes(buf.getvalue())
    with pytest.raises(ConversionError, match="could not be converted"):
        word_to_pdf(renamed, out, {})


def test_word_to_pdf_timeout_is_a_clean_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A LibreOffice run that never finishes is killed and reported as a
    clean ConversionError, not a hung worker."""

    class _HangingPopen:
        def __init__(self, *args, **kwargs) -> None:
            self.pid = 999999  # no such process group; killpg is a no-op
            self.returncode = None

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd="soffice", timeout=timeout)

        def wait(self):
            return None

    import app.conversions.office as office

    monkeypatch.setattr(office.subprocess, "Popen", _HangingPopen)
    src = tmp_path / "doc.docx"
    src.write_bytes(make_docx_bytes())
    out = tmp_path / "out.pdf"
    with pytest.raises(ConversionError, match="took too long"):
        word_to_pdf(src, out, {})


def test_word_to_pdf_missing_binary_is_a_clean_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "libreoffice_binary", "/nonexistent/soffice")
    src = tmp_path / "doc.docx"
    src.write_bytes(make_docx_bytes())
    out = tmp_path / "out.pdf"
    with pytest.raises(ConversionError, match="not available"):
        word_to_pdf(src, out, {})


@needs_soffice
def test_upload_word_to_pdf_completes_eagerly(client: TestClient) -> None:
    resp = client.post(
        "/api/uploads",
        files=[("files", ("doc.docx", io.BytesIO(make_docx_bytes()), "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))],
        data={"conversion": "word-to-pdf"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "completed"
    assert body["conversion"] == "word-to-pdf"
    assert body["output_filename"] == "doc.pdf"
    assert body["output_size_bytes"] > 0
    assert body["download_url"].startswith("/api/downloads/")
    # The download is the real PDF: open it and verify the text.
    dl = client.get(body["download_url"])
    assert dl.status_code == 200
    assert dl.headers["content-type"] == "application/pdf"
    doc = pymupdf.open(stream=dl.content, filetype="pdf")
    try:
        text = "".join(p.get_text() for p in doc)
        assert len(doc) >= 1
    finally:
        doc.close()
    assert "Validation sample" in text
