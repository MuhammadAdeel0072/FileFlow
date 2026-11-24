"""Converter tests — PDF (Stage 2).

Every test OPENS and VERIFIES the output file (page counts, rotation
values, extracted text) — a 200 or a non-empty file is never enough.
"""

import gc
import io
import zipfile
from pathlib import Path

import pymupdf
import pytest
from pypdf import PdfReader, PdfWriter

from app.conversions.pdf import (
    pdf_compress,
    pdf_extract_pages,
    pdf_merge,
    pdf_rotate,
    pdf_split,
    pdf_to_txt,
    pdf_to_images,
)
from app.conversions.registry import ConversionError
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


# ---------------------------------------------------------------------------
# Stage 5 fixes (P1-10 / P1-11 / P1-12 / P1-17 / P2-3 / P2-4 / P2-8)
# ---------------------------------------------------------------------------


def _make_indirect_pdf_bytes(text: str) -> bytes:
    """A PDF whose /Contents stream is an indirect object (as pypdf
    writes it) — the shape that exposes the P1-10 reader-rebind bug:
    the writer holds pages whose content lives in the reader."""
    src = io.BytesIO(make_pdf_bytes([text]))
    reader = PdfReader(src)
    writer = PdfWriter()
    writer.add_page(reader.pages[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_pdf_merge_three_indirect_pdfs_keeps_all_pages(tmp_path: Path) -> None:
    """P1-10 regression: merging 3 PDFs with indirect /Contents
    streams keeps every page's text (earlier readers must stay alive
    until after writer.write())."""
    paths = []
    for i, label in enumerate(["merge-one", "merge-two", "merge-three"]):
        p = tmp_path / f"part{i}.pdf"
        p.write_bytes(_make_indirect_pdf_bytes(label))
        paths.append(p)
    out = tmp_path / "merged.pdf"
    pdf_merge(
        paths[0], out, {"extra_input_paths": [str(p) for p in paths[1:]]}
    )
    gc.collect()
    reader = PdfReader(str(out))
    assert len(reader.pages) == 3
    texts = [p.extract_text() or "" for p in reader.pages]
    assert "merge-one" in texts[0]
    assert "merge-two" in texts[1]
    assert "merge-three" in texts[2]


def test_pdf_to_txt_empty_pdf_has_clear_error(tmp_path: Path) -> None:
    """P1-12: a text-less PDF fails with a clear message, not a
    misleading 'did not produce a file'."""
    doc = pymupdf.open()
    doc.new_page()  # blank page, no text layer
    src = tmp_path / "blank.pdf"
    doc.save(str(src))
    doc.close()
    out = tmp_path / "blank.txt"
    with pytest.raises(ConversionError, match="No text could be found"):
        pdf_to_txt(src, out, {})


def _make_transparent_pdf_bytes() -> bytes:
    """A PDF page with real transparency (a semi-transparent red
    rectangle over white) — renders as an RGBA pixmap when alpha is
    requested."""
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=200)
    page.draw_rect(
        pymupdf.Rect(10, 10, 150, 150),
        color=(1, 0, 0),
        fill=(1, 0, 0),
        fill_opacity=0.5,
        width=1,
    )
    out = io.BytesIO()
    doc.save(out)
    doc.close()
    return out.getvalue()


def test_pdf_to_images_jpg_with_transparent_page(tmp_path: Path) -> None:
    """P1-17 regression: a page with transparency converts to JPG
    (RGBA pixmap must be rendered without alpha for JPEG)."""
    src = tmp_path / "alpha.pdf"
    src.write_bytes(_make_transparent_pdf_bytes())
    out = tmp_path / "pages.zip"
    pdf_to_images(src, out, {"image_format": "jpg", "dpi": 72})
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        assert len(names) == 1
        assert names[0].endswith(".jpg")
        from PIL import Image as PilImage

        with PilImage.open(io.BytesIO(zf.read(names[0]))) as img:
            assert img.format == "JPEG"


def test_pdf_to_images_png_keeps_transparency(tmp_path: Path) -> None:
    """P1-17 (PNG side): the PNG path keeps alpha, so a transparent
    page renders as RGBA — with the old default (no alpha requested)
    it came out RGB."""
    src = tmp_path / "alpha.pdf"
    src.write_bytes(_make_transparent_pdf_bytes())
    out = tmp_path / "pages.zip"
    pdf_to_images(src, out, {"image_format": "png", "dpi": 72})
    with zipfile.ZipFile(out) as zf:
        assert zf.namelist() == [f"{src.stem}-page-01.png"] or zf.namelist()[0].endswith(
            "-page-01.png"
        )
        from PIL import Image as PilImage

        with PilImage.open(io.BytesIO(zf.read(zf.namelist()[0]))) as img:
            assert img.format == "PNG"
            assert img.mode == "RGBA"


def _make_encrypted_pdf_bytes() -> bytes:
    """A password-protected PDF (pypdf encryption, password 'secret')."""
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    writer.encrypt("secret")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize(
    "handler,kwargs",
    [
        (pdf_merge, {"extra_input_paths": []}),
        (pdf_rotate, {"degrees": 90}),
        (pdf_compress, {}),
        (pdf_extract_pages, {"pages": "1"}),
        (pdf_to_txt, {}),
        (pdf_split, {}),
        (pdf_to_images, {"image_format": "jpg", "dpi": 72}),
    ],
)
def test_password_protected_pdf_has_clear_error(
    tmp_path: Path, handler, kwargs
) -> None:
    """P2-4: every PDF handler refuses a password-protected file with
    the same clear message (pdf_to_word / pdf_to_excel are covered by
    the same _open_doc probe; pdf_to_images/pdf_to_word already had it)."""
    src = tmp_path / "locked.pdf"
    src.write_bytes(_make_encrypted_pdf_bytes())
    out = tmp_path / "out.bin"
    if handler is pdf_merge:
        # Merge needs a second source; the encrypted first file must
        # fail before the second is even read.
        other = tmp_path / "other.pdf"
        other.write_bytes(make_pdf_bytes(["other"]))
        kwargs = {"extra_input_paths": [str(other)]}
    with pytest.raises(ConversionError, match="password-protected"):
        handler(src, out, dict(kwargs))


def test_pdf_split_zip_members_use_original_stem(tmp_path: Path) -> None:
    """P2-3: ZIP members are named from the original filename stem,
    not the random UUID storage stem."""
    src = tmp_path / "a1b2c3d4.pdf"  # UUID-like storage name
    src.write_bytes(make_pdf_bytes(["p1", "p2"]))
    out = tmp_path / "split.zip"
    pdf_split(src, out, {"pages_per_chunk": 1, "original_stem": "report"})
    with zipfile.ZipFile(out) as zf:
        assert sorted(zf.namelist()) == ["report-part-01.pdf", "report-part-02.pdf"]


def test_pdf_to_images_zip_members_use_original_stem(tmp_path: Path) -> None:
    """P2-3 for pdf-to-images."""
    src = tmp_path / "a1b2c3d4.pdf"
    src.write_bytes(make_pdf_bytes(["page one"]))
    out = tmp_path / "pages.zip"
    pdf_to_images(src, out, {"image_format": "png", "dpi": 72, "original_stem": "slides"})
    with zipfile.ZipFile(out) as zf:
        assert zf.namelist() == ["slides-page-01.png"]


def test_txt_to_pdf_renders_cyrillic(tmp_path: Path) -> None:
    """P1-11: non-Latin-1 text the Unicode font covers (Cyrillic)
    renders as selectable text instead of failing."""
    src = tmp_path / "note.txt"
    src.write_text("Привет мир — hello 123", encoding="utf-8")
    out = tmp_path / "note.pdf"
    txt_to_pdf(src, out, {})
    doc = pymupdf.open(str(out))
    text = "".join(page.get_text() for page in doc)
    doc.close()
    assert "Привет мир" in text
    assert "hello 123" in text


def test_txt_to_pdf_arabic_has_clear_error(tmp_path: Path) -> None:
    """P1-11 fallback: Arabic script needs shaping that insert_text
    cannot do — refused with a clear error naming the script."""
    src = tmp_path / "urdu.txt"
    src.write_text("سلام دنیا", encoding="utf-8")
    out = tmp_path / "urdu.pdf"
    with pytest.raises(ConversionError, match="Arabic"):
        txt_to_pdf(src, out, {})


def test_txt_to_pdf_cjk_has_clear_error(tmp_path: Path) -> None:
    """P1-11 fallback: CJK has no glyph in the available fonts."""
    src = tmp_path / "cjk.txt"
    src.write_text("你好世界", encoding="utf-8")
    out = tmp_path / "cjk.pdf"
    with pytest.raises(ConversionError, match="Chinese/Japanese/Korean"):
        txt_to_pdf(src, out, {})


def test_register_all_fills_partially_populated_registry() -> None:
    """P2-8: register_all is idempotent per name — a registry that
    already holds one conversion gets the other 16 filled in."""
    from app.conversions import register_all
    from app.conversions.pdf import pdf_merge as _merge
    from app.conversions.registry import ConversionRegistry

    partial = ConversionRegistry()
    partial.register("pdf-merge", {".pdf"}, {".pdf"}, _merge)
    assert len(partial) == 1
    register_all(partial)
    assert len(partial) == 17
    assert partial.get("pdf-merge") is not None
    assert partial.get("csv-to-excel") is not None
    # Calling again changes nothing (no duplicate-name error).
    register_all(partial)
    assert len(partial) == 17


def test_pdf_over_global_page_cap_rejected(tmp_path: Path) -> None:
    """P1-8: the global 500-page cap fires before any page is processed."""
    src = tmp_path / "big.pdf"
    doc = pymupdf.open()
    for _ in range(501):
        doc.new_page()
    doc.save(str(src))
    doc.close()
    out = tmp_path / "big.txt"
    with pytest.raises(ConversionError, match="maximum is 500"):
        pdf_to_txt(src, out, {})
    assert not out.exists()
