"""Converter tests — document converters (Stage 4 Phase 3).

Step 2: PDF -> JPG/PNG images. Every test OPENS and VERIFIES the
output (ZIP members are real images with the expected dimensions) —
a 200 or a non-empty file is never enough.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.conversions.pdf import pdf_to_excel, pdf_to_images, pdf_to_word
from app.conversions.registry import ConversionError
from tests.helpers import make_pdf_bytes, make_pdf_with_table_bytes


def _expected_size(dpi: int) -> tuple[int, int]:
    # make_pdf_bytes pages are A4 (595 x 842 pt).
    return (round(595 * dpi / 72), round(842 * dpi / 72))


def _read_images(out: Path) -> list[tuple[str, str, tuple[int, int]]]:
    """[(member name, Pillow format, (width, height))] for a ZIP output."""
    with zipfile.ZipFile(out) as zf:
        members = sorted(zf.namelist())
        result = []
        for name in members:
            with Image.open(io.BytesIO(zf.read(name))) as img:
                img.load()
                result.append((name, img.format, img.size))
        return result


def test_pdf_to_images_zip_members_are_valid_jpgs(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(make_pdf_bytes(["one", "two", "three"]))
    out = tmp_path / "out.zip"
    pdf_to_images(src, out, {"image_format": "jpg", "dpi": 150})
    images = _read_images(out)
    assert [name for name, _, _ in images] == [
        "doc-page-01.jpg",
        "doc-page-02.jpg",
        "doc-page-03.jpg",
    ]
    assert all(fmt == "JPEG" for _, fmt, _ in images)
    w, h = _expected_size(150)
    for _, _, (iw, ih) in images:
        assert abs(iw - w) <= 2 and abs(ih - h) <= 2
    assert out.stat().st_size > 0


def test_pdf_to_images_png_variant(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(make_pdf_bytes(["one", "two"]))
    out = tmp_path / "out.zip"
    pdf_to_images(src, out, {"image_format": "png", "dpi": 72})
    images = _read_images(out)
    assert [name for name, _, _ in images] == [
        "doc-page-01.png",
        "doc-page-02.png",
    ]
    assert all(fmt == "PNG" for _, fmt, _ in images)
    w, h = _expected_size(72)
    for _, _, (iw, ih) in images:
        assert abs(iw - w) <= 2 and abs(ih - h) <= 2


def test_pdf_to_images_defaults_to_jpg_at_150_dpi(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(make_pdf_bytes(["one"]))
    out = tmp_path / "out.zip"
    pdf_to_images(src, out, {})
    images = _read_images(out)
    assert [name for name, _, _ in images] == ["doc-page-01.jpg"]
    assert images[0][1] == "JPEG"
    w, h = _expected_size(150)
    assert abs(images[0][2][0] - w) <= 2 and abs(images[0][2][1] - h) <= 2


def test_pdf_to_images_rejects_bad_dpi_and_format(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(make_pdf_bytes(["one"]))
    out = tmp_path / "out.zip"
    for bad_dpi in (71, 301, 0, "high"):
        with pytest.raises(ConversionError, match="DPI"):
            pdf_to_images(src, out, {"dpi": bad_dpi})
    with pytest.raises(ConversionError, match="JPG or PNG"):
        pdf_to_images(src, out, {"image_format": "gif"})


def test_pdf_to_images_page_cap(tmp_path: Path) -> None:
    src = tmp_path / "big.pdf"
    src.write_bytes(make_pdf_bytes([f"page {i}" for i in range(101)]))
    out = tmp_path / "out.zip"
    with pytest.raises(ConversionError, match="at most 100 pages"):
        pdf_to_images(src, out, {})


def test_pdf_to_images_rejects_corrupt_and_empty_pdfs(tmp_path: Path) -> None:
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4 garbage not a real pdf")
    out = tmp_path / "out.zip"
    with pytest.raises(ConversionError, match="could not be read"):
        pdf_to_images(bad, out, {})
    empty = tmp_path / "empty.pdf"
    # PyMuPDF cannot save a zero-page document, so build one with pypdf.
    from pypdf import PdfWriter

    buf = io.BytesIO()
    PdfWriter().write(buf)
    empty.write_bytes(buf.getvalue())
    with pytest.raises(ConversionError, match="no pages"):
        pdf_to_images(empty, out, {})


def test_pdf_to_images_rejects_password_protected_pdf(tmp_path: Path) -> None:
    src = tmp_path / "locked.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "secret", fontsize=14)
    buf = io.BytesIO()
    doc.save(buf, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret")
    doc.close()
    src.write_bytes(buf.getvalue())
    out = tmp_path / "out.zip"
    with pytest.raises(ConversionError, match="password-protected"):
        pdf_to_images(src, out, {})


# --- End-to-end (eager Celery) ------------------------------------------


def test_upload_pdf_to_images_completes_eagerly(client: TestClient) -> None:
    pdf = make_pdf_bytes(["eager image one", "eager image two"])
    resp = client.post(
        "/api/uploads",
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        data={
            "conversion": "pdf-to-images",
            "options": '{"image_format": "png", "dpi": 72}',
        },
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "completed"
    assert body["conversion"] == "pdf-to-images"
    assert body["output_filename"] == "doc.zip"
    assert body["output_size_bytes"] > 0
    assert body["download_url"].startswith("/api/downloads/")
    # The download is the real ZIP: open it and verify both PNG members.
    # Member stems are the randomised stored filename, not "doc".
    dl = client.get(body["download_url"])
    assert dl.status_code == 200
    assert dl.headers["content-type"] == "application/zip"
    images = _read_images_from_bytes(dl.content)
    assert [name.split("-page-")[1] for name, _, _ in images] == [
        "01.png",
        "02.png",
    ]
    assert all(name.endswith("-page-01.png") or name.endswith("-page-02.png")
               for name, _, _ in images)
    assert all(fmt == "PNG" for _, fmt, _ in images)


def _read_images_from_bytes(data: bytes) -> list[tuple[str, str, tuple[int, int]]]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        result = []
        for name in sorted(zf.namelist()):
            with Image.open(io.BytesIO(zf.read(name))) as img:
                img.load()
                result.append((name, img.format, img.size))
        return result


def test_upload_pdf_to_images_rejects_bad_dpi(client: TestClient) -> None:
    pdf = make_pdf_bytes(["one"])
    resp = client.post(
        "/api/uploads",
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        data={"conversion": "pdf-to-images", "options": '{"dpi": 500}'},
    )
    assert resp.status_code == 400


# --- PDF -> Excel --------------------------------------------------------


def _sheet_values(path: Path, name: str) -> list[list]:
    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=True)
    ws = wb[name]
    return [[cell.value for cell in row] for row in ws.iter_rows()]


def test_pdf_to_excel_table_values_match(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(
        make_pdf_with_table_bytes(
            [[[["name", "qty", "price"], ["apple", "3", "1.5"], ["banana", "7", "0.75"]]]]
        )
    )
    out = tmp_path / "out.xlsx"
    pdf_to_excel(src, out, {})
    assert out.stat().st_size > 0
    values = _sheet_values(out, "Page 1")
    assert values[0] == ["name", "qty", "price"]
    assert values[1] == ["apple", "3", "1.5"]
    assert values[2] == ["banana", "7", "0.75"]
    summary = _sheet_values(out, "Summary")
    assert summary[1] == ["Pages in PDF", 1]
    assert summary[4] == [1, 1]  # page 1, one table found


def test_pdf_to_excel_multi_page_sheets_and_summary(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(
        make_pdf_with_table_bytes(
            [
                [[["a", "b"], ["1", "2"]]],
                [],  # text-only page: no sheet, recorded in Summary
                [[["x", "y"], ["9", "8"]]],
            ]
        )
    )
    out = tmp_path / "out.xlsx"
    pdf_to_excel(src, out, {})
    from openpyxl import load_workbook

    wb = load_workbook(out, data_only=True)
    assert wb.sheetnames == ["Summary", "Page 1", "Page 3"]
    assert _sheet_values(out, "Page 1")[0] == ["a", "b"]
    assert _sheet_values(out, "Page 3")[0] == ["x", "y"]
    summary = _sheet_values(out, "Summary")
    assert summary[1] == ["Pages in PDF", 3]
    assert summary[4] == [1, 1]
    assert summary[5] == [2, 0]
    assert summary[6] == [3, 1]


def test_pdf_to_excel_empty_cells_kept(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(
        make_pdf_with_table_bytes(
            [[[["name", "qty", "price"], ["apple", "", "1.5"]]]]
        )
    )
    out = tmp_path / "out.xlsx"
    pdf_to_excel(src, out, {})
    values = _sheet_values(out, "Page 1")
    assert values[0] == ["name", "qty", "price"]
    # openpyxl reads an empty cell back as None; the position is kept.
    assert values[1] == ["apple", None, "1.5"]


def test_pdf_to_excel_no_tables_fails_clearly(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(make_pdf_bytes(["just text, no table at all"]))
    out = tmp_path / "out.xlsx"
    with pytest.raises(ConversionError, match="No tables could be detected"):
        pdf_to_excel(src, out, {})


def test_pdf_to_excel_rejects_corrupt_and_empty_pdfs(tmp_path: Path) -> None:
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4 garbage not a real pdf")
    out = tmp_path / "out.xlsx"
    with pytest.raises(ConversionError, match="could not be read"):
        pdf_to_excel(bad, out, {})
    empty = tmp_path / "empty.pdf"
    from pypdf import PdfWriter

    buf = io.BytesIO()
    PdfWriter().write(buf)
    empty.write_bytes(buf.getvalue())
    with pytest.raises(ConversionError, match="no pages"):
        pdf_to_excel(empty, out, {})


def test_pdf_to_excel_page_cap(tmp_path: Path) -> None:
    src = tmp_path / "big.pdf"
    src.write_bytes(make_pdf_bytes([f"page {i}" for i in range(201)]))
    out = tmp_path / "out.xlsx"
    with pytest.raises(ConversionError, match="at most 200 pages"):
        pdf_to_excel(src, out, {})


def test_upload_pdf_to_excel_completes_eagerly(client: TestClient) -> None:
    pdf = make_pdf_with_table_bytes(
        [[[["name", "qty", "price"], ["apple", "3", "1.5"]]]]
    )
    resp = client.post(
        "/api/uploads",
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        data={"conversion": "pdf-to-excel"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "completed"
    assert body["conversion"] == "pdf-to-excel"
    assert body["output_filename"] == "doc.xlsx"
    assert body["output_size_bytes"] > 0
    assert body["download_url"].startswith("/api/downloads/")
    # The download is the real workbook: open it and verify the cells.
    dl = client.get(body["download_url"])
    assert dl.status_code == 200
    assert "spreadsheetml" in dl.headers["content-type"]
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(dl.content), data_only=True)
    assert wb.sheetnames == ["Summary", "Page 1"]
    ws = wb["Page 1"]
    rows = [[c.value for c in row] for row in ws.iter_rows()]
    assert rows[0] == ["name", "qty", "price"]
    assert rows[1] == ["apple", "3", "1.5"]


# --- PDF -> Word ---------------------------------------------------------


def _docx_texts(path: Path) -> tuple[list[str], list[list[str]]]:
    from docx import Document

    doc = Document(path)
    paragraphs = [p.text for p in doc.paragraphs]
    tables = [[c.text for c in row.cells] for t in doc.tables for row in t.rows]
    return paragraphs, tables


def test_pdf_to_word_text_preserved(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(make_pdf_bytes(["round trip heading", "round trip paragraph"]))
    out = tmp_path / "out.docx"
    pdf_to_word(src, out, {})
    assert out.stat().st_size > 0
    paragraphs, _ = _docx_texts(out)
    joined = "\n".join(paragraphs)
    assert "round trip heading" in joined
    assert "round trip paragraph" in joined


def test_pdf_to_word_table_preserved(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(
        make_pdf_with_table_bytes(
            [[[["name", "qty", "price"], ["apple", "3", "1.5"], ["banana", "7", "0.75"]]]]
        )
    )
    out = tmp_path / "out.docx"
    pdf_to_word(src, out, {})
    _, tables = _docx_texts(out)
    flat = [c for row in tables for c in row]
    assert "name" in flat and "apple" in flat
    assert "banana" in flat and "1.5" in flat


def test_pdf_to_word_scanned_pdf_embeds_image_not_text(tmp_path: Path) -> None:
    """An image-only PDF converts without crashing; the image is
    embedded in the DOCX, but its text is not editable (no OCR)."""
    src = tmp_path / "scan.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.Rect(0, 0, 120, 80))
    pix.clear_with(180)
    page.insert_image(pymupdf.Rect(72, 72, 192, 152), pixmap=pix)
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    src.write_bytes(buf.getvalue())
    out = tmp_path / "out.docx"
    pdf_to_word(src, out, {})
    from docx import Document

    docx = Document(out)
    assert len(docx.inline_shapes) >= 1
    assert "".join(p.text for p in docx.paragraphs).strip() == ""


def test_pdf_to_word_rejects_corrupt_empty_and_protected(tmp_path: Path) -> None:
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4 garbage not a real pdf")
    out = tmp_path / "out.docx"
    with pytest.raises(ConversionError, match="could not be read"):
        pdf_to_word(bad, out, {})
    empty = tmp_path / "empty.pdf"
    from pypdf import PdfWriter

    buf = io.BytesIO()
    PdfWriter().write(buf)
    empty.write_bytes(buf.getvalue())
    with pytest.raises(ConversionError, match="no pages"):
        pdf_to_word(empty, out, {})
    locked = tmp_path / "locked.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "secret", fontsize=14)
    buf = io.BytesIO()
    doc.save(buf, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret")
    doc.close()
    locked.write_bytes(buf.getvalue())
    with pytest.raises(ConversionError, match="password-protected"):
        pdf_to_word(locked, out, {})


def test_pdf_to_word_page_cap(tmp_path: Path) -> None:
    src = tmp_path / "big.pdf"
    src.write_bytes(make_pdf_bytes([f"page {i}" for i in range(201)]))
    out = tmp_path / "out.docx"
    with pytest.raises(ConversionError, match="at most 200 pages"):
        pdf_to_word(src, out, {})


def test_upload_pdf_to_word_completes_eagerly(client: TestClient) -> None:
    pdf = make_pdf_bytes(["eager word check 456"])
    resp = client.post(
        "/api/uploads",
        files=[("files", ("doc.pdf", io.BytesIO(pdf), "application/pdf"))],
        data={"conversion": "pdf-to-word"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "completed"
    assert body["conversion"] == "pdf-to-word"
    assert body["output_filename"] == "doc.docx"
    assert body["output_size_bytes"] > 0
    assert body["download_url"].startswith("/api/downloads/")
    # The download is the real DOCX: open it and verify the text.
    dl = client.get(body["download_url"])
    assert dl.status_code == 200
    assert "wordprocessingml" in dl.headers["content-type"]
    from docx import Document

    docx = Document(io.BytesIO(dl.content))
    joined = "\n".join(p.text for p in docx.paragraphs)
    assert "eager word check 456" in joined
