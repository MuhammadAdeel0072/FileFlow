"""Converter tests — PDF (Stage 2).

Every test OPENS and VERIFIES the output file (page counts, rotation
values, extracted text) — a 200 or a non-empty file is never enough.
"""

import io
import zipfile
from pathlib import Path

import pymupdf
from pypdf import PdfReader

from app.conversions.pdf import (
    pdf_compress,
    pdf_extract_pages,
    pdf_merge,
    pdf_rotate,
    pdf_split,
    pdf_to_txt,
)
from app.conversions.text import txt_to_pdf
from tests.helpers import make_pdf_bytes


def test_pdf_merge_page_count_is_sum(tmp_path: Path) -> None:
    a = tmp_path / "a.pdf"
    b = tmp_path / "b.pdf"
    a.write_bytes(make_pdf_bytes(["alpha one", "alpha two"]))
    b.write_bytes(make_pdf_bytes(["beta one", "beta two", "beta three"]))
    out = tmp_path / "merged.pdf"
    pdf_merge(a, out, {"extra_input_paths": [str(b)]})
    reader = PdfReader(str(out))
    assert len(reader.pages) == 5
    texts = [p.extract_text() or "" for p in reader.pages]
    assert "alpha one" in texts[0] and "beta three" in texts[4]


def test_pdf_split_zip_members_have_expected_pages(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(make_pdf_bytes(["p1", "p2", "p3", "p4"]))
    out = tmp_path / "split.zip"
    pdf_split(src, out, {"pages_per_chunk": 2})
    with zipfile.ZipFile(out) as zf:
        names = sorted(zf.namelist())
        assert len(names) == 2
        for name in names:
            data = zf.read(name)
            assert len(PdfReader(io.BytesIO(data)).pages) == 2
    assert out.stat().st_size > 0


def test_pdf_rotate_sets_rotation_value(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(make_pdf_bytes(["hello"]))
    out = tmp_path / "rot.pdf"
    pdf_rotate(src, out, {"degrees": 90})
    reader = PdfReader(str(out))
    assert len(reader.pages) == 1
    assert reader.pages[0].get("/Rotate") == 90


def test_pdf_compress_produces_valid_smaller_pdf(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    raw = make_pdf_bytes(["compress me " * 50, "second page " * 50])
    src.write_bytes(raw)
    out = tmp_path / "small.pdf"
    pdf_compress(src, out, {})
    reader = PdfReader(str(out))
    assert len(reader.pages) == 2
    assert "compress me" in (reader.pages[0].extract_text() or "")
    assert out.stat().st_size <= src.stat().st_size


def test_pdf_extract_pages_keeps_range_and_text(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(make_pdf_bytes(["one", "two", "three", "four"]))
    out = tmp_path / "extract.pdf"
    pdf_extract_pages(src, out, {"pages": "2-3"})
    reader = PdfReader(str(out))
    assert len(reader.pages) == 2
    texts = [p.extract_text() or "" for p in reader.pages]
    assert "two" in texts[0] and "three" in texts[1]


def test_pdf_to_txt_contains_known_text(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(make_pdf_bytes(["known-source-text-123", "more words"]))
    out = tmp_path / "doc.txt"
    pdf_to_txt(src, out, {})
    text = out.read_text(encoding="utf-8")
    assert "known-source-text-123" in text


def test_txt_to_pdf_contains_text(tmp_path: Path) -> None:
    src = tmp_path / "note.txt"
    src.write_text("Hello FileFlow conversion test 456\nSecond line here.", encoding="utf-8")
    out = tmp_path / "note.pdf"
    txt_to_pdf(src, out, {})
    doc = pymupdf.open(str(out))
    text = "".join(page.get_text() for page in doc)
    doc.close()
    assert "Hello FileFlow conversion test 456" in text
    assert "Second line here." in text
