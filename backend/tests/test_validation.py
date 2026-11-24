"""Validation tests — OOXML detection, macro rejection, DPI options
(Stage 4 Phase 3, Step 1).

Every test builds its sample in memory (python-docx / python-pptx /
openpyxl / zipfile) — no binary fixtures are committed. A renamed ZIP,
a macro-enabled document, or a mismatched Office type must be rejected
at upload validation, before anything is stored or converted.
"""

from __future__ import annotations

import io
import zipfile

import pytest
from pydantic import ValidationError as PydanticValidationError

from app.api.uploads import _validate_options
from app.core.config import Settings, settings
from app.core.validation import ValidationError, validate_file
from tests.helpers import make_docx_bytes, make_pptx_bytes, make_xlsx_bytes


def _zip_with_extra(data: bytes, entry_name: str, payload: bytes = b"X") -> bytes:
    """Copy a ZIP's entries into a new archive plus one extra entry."""
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for item in src.infolist():
            zf.writestr(item, src.read(item.filename))
        zf.writestr(entry_name, payload)
    return out.getvalue()


def _plain_zip_bytes() -> bytes:
    """A ZIP that is not an Office document (two text files)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("notes.txt", "just some notes")
        zf.writestr("data.csv", "a,b\n1,2\n")
    return buf.getvalue()


def _check(filename: str, data: bytes, allowed: set[str]):
    return validate_file(
        filename, data[:8192], len(data), allowed, contents=data
    )


# --- Valid Office documents -------------------------------------------


def test_valid_docx_accepted() -> None:
    assert _check("report.docx", make_docx_bytes(), {".docx"}) == ".docx"


def test_valid_pptx_accepted() -> None:
    assert _check("deck.pptx", make_pptx_bytes(), {".pptx"}) == ".pptx"


def test_valid_xlsx_accepted() -> None:
    assert _check("sheet.xlsx", make_xlsx_bytes(), {".xlsx"}) == ".xlsx"


# --- Renamed / mismatched files ----------------------------------------


def test_renamed_plain_zip_rejected_as_docx() -> None:
    with pytest.raises(ValidationError, match="not a supported Office"):
        _check("report.docx", _plain_zip_bytes(), {".docx"})


def test_xlsx_bytes_named_docx_rejected() -> None:
    with pytest.raises(ValidationError, match="not a .docx"):
        _check("report.docx", make_xlsx_bytes(), {".docx"})


def test_docx_bytes_named_xlsx_rejected() -> None:
    with pytest.raises(ValidationError, match="not a .xlsx"):
        _check("sheet.xlsx", make_docx_bytes(), {".xlsx"})


def test_pptx_bytes_named_docx_rejected() -> None:
    with pytest.raises(ValidationError, match="not a .docx"):
        _check("report.docx", make_pptx_bytes(), {".docx"})


def test_zip_missing_content_types_rejected() -> None:
    """A ZIP with word/document.xml but no [Content_Types].xml is not
    a Word document — the mandatory OOXML structure is missing."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "<w:document/>")
    with pytest.raises(ValidationError, match="required document structure"):
        _check("report.docx", buf.getvalue(), {".docx"})


# --- Macro / executable content ----------------------------------------


def test_macro_docx_rejected() -> None:
    data = _zip_with_extra(make_docx_bytes(), "word/vbaProject.bin", b"\x00\x01")
    with pytest.raises(ValidationError, match="Macro-enabled"):
        _check("report.docx", data, {".docx"})


def test_macro_xlsx_rejected() -> None:
    data = _zip_with_extra(make_xlsx_bytes(), "xl/vbaProject.bin", b"\x00\x01")
    with pytest.raises(ValidationError, match="Macro-enabled"):
        _check("sheet.xlsx", data, {".xlsx"})


def test_macro_pptx_rejected() -> None:
    data = _zip_with_extra(make_pptx_bytes(), "ppt/vbaProject.bin", b"\x00\x01")
    with pytest.raises(ValidationError, match="Macro-enabled"):
        _check("deck.pptx", data, {".pptx"})


def test_embedded_executable_rejected() -> None:
    data = _zip_with_extra(
        make_docx_bytes(), "word/embeddings/payload.exe", b"MZ"
    )
    with pytest.raises(ValidationError, match="executable"):
        _check("report.docx", data, {".docx"})


# --- Corrupted / unverifiable inputs -----------------------------------


def test_corrupt_truncated_docx_rejected() -> None:
    data = make_docx_bytes()
    truncated = data[: len(data) // 2]  # central directory cut off
    assert truncated.startswith(b"PK\x03\x04")
    with pytest.raises(ValidationError, match="could not be read"):
        _check("report.docx", truncated, {".docx"})


def test_garbage_bytes_named_docx_rejected() -> None:
    with pytest.raises(ValidationError, match="could not be read"):
        _check("report.docx", b"\x00\x01\x02\x03" * 64, {".docx"})


def test_office_file_without_contents_rejected() -> None:
    """Fail closed: without the full bytes the Office type cannot be
    verified, so the file is rejected rather than trusted."""
    data = make_docx_bytes()
    with pytest.raises(ValidationError, match="could not be verified"):
        validate_file("report.docx", data[:8192], len(data), {".docx"})


# --- DPI options (pdf-to-images) ---------------------------------------


def test_dpi_valid_values_accepted() -> None:
    assert _validate_options("pdf-to-images", '{"dpi": 72}') == {"dpi": 72}
    assert _validate_options("pdf-to-images", '{"dpi": 150}') == {"dpi": 150}
    assert _validate_options("pdf-to-images", '{"dpi": 300}') == {"dpi": 300}


def test_dpi_omitted_is_allowed() -> None:
    # The converter applies the configured default (150) when omitted.
    assert _validate_options("pdf-to-images", None) == {}
    assert _validate_options("pdf-to-images", "{}") == {}


def test_dpi_out_of_range_rejected() -> None:
    for bad in (71, 301, 0, -5):
        with pytest.raises(ValidationError, match="dpi"):
            _validate_options("pdf-to-images", f'{{"dpi": {bad}}}')
    with pytest.raises(ValidationError, match="dpi"):
        _validate_options("pdf-to-images", '{"dpi": "high"}')


def test_dpi_unknown_option_rejected() -> None:
    with pytest.raises(ValidationError, match="not supported"):
        _validate_options("pdf-to-images", '{"quality": 90}')


# --- Configuration defaults + validation --------------------------------


def test_phase3_config_defaults() -> None:
    assert settings.libreoffice_binary == "soffice"
    assert settings.libreoffice_timeout_seconds == 180
    assert settings.pdf_to_word_max_pages == 200
    assert settings.pdf_to_excel_max_pages == 200
    assert settings.pdf_to_images_max_pages == 100
    assert settings.pdf_to_images_default_dpi == 150
    assert settings.max_output_size_mb == 100


def test_phase3_config_rejects_invalid_values() -> None:
    with pytest.raises(PydanticValidationError):
        Settings(pdf_to_images_default_dpi=10)
    with pytest.raises(PydanticValidationError):
        Settings(pdf_to_images_default_dpi=301)
    with pytest.raises(PydanticValidationError):
        Settings(libreoffice_timeout_seconds=0)
    with pytest.raises(PydanticValidationError):
        Settings(pdf_to_word_max_pages=0)
    with pytest.raises(PydanticValidationError):
        Settings(max_output_size_mb=0)


# --- Decompression-bomb guards (Stage 5, P1-8) --------------------------


def test_ooxml_too_many_entries_rejected() -> None:
    """P1-8: an Office file with >1000 ZIP entries is rejected."""
    from app.core.validation import inspect_ooxml

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(1001):
            zf.writestr(f"file{i}.txt", b"x")
    with pytest.raises(ValidationError, match="too many files"):
        inspect_ooxml(buf.getvalue())


def test_ooxml_total_uncompressed_size_capped(monkeypatch) -> None:
    """P1-8: total uncompressed size over the cap is rejected.

    The cap is monkeypatched small so the test does not need a real
    512 MB document; the check itself is exercised on a real docx.
    """
    from app.core.validation import inspect_ooxml

    monkeypatch.setattr(
        "app.core.validation.MAX_OOXML_TOTAL_UNCOMPRESSED_BYTES", 10
    )
    with pytest.raises(ValidationError, match="too much data"):
        inspect_ooxml(make_docx_bytes())


def test_ooxml_single_entry_too_large_capped(monkeypatch) -> None:
    """P1-8: one entry expanding past the per-entry cap is rejected."""
    from app.core.validation import inspect_ooxml

    monkeypatch.setattr(
        "app.core.validation.MAX_OOXML_ENTRY_UNCOMPRESSED_BYTES", 10
    )
    with pytest.raises(ValidationError, match="too large"):
        inspect_ooxml(make_docx_bytes())


def test_ooxml_caps_are_sane_defaults() -> None:
    """P1-8: the production caps are what the code documents."""
    from app.core import validation

    assert validation.MAX_OOXML_ENTRIES == 1_000
    assert validation.MAX_OOXML_TOTAL_UNCOMPRESSED_BYTES == 512 * 1024 * 1024
    assert validation.MAX_OOXML_ENTRY_UNCOMPRESSED_BYTES == 256 * 1024 * 1024
