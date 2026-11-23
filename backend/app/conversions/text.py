"""Text converter (Stage 2) — plain text to PDF via PyMuPDF.

The text is laid out with word wrapping at a readable size; long
documents flow onto additional pages automatically.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pymupdf  # PyMuPDF

from app.conversions.registry import ConversionError

_FONT_SIZE = 11
_LINE_HEIGHT = 15
_MARGIN = 54  # 0.75 inch
_WRAP_WIDTH = 95


def txt_to_pdf(input_path: Path, output_path: Path, options: dict) -> None:
    """Render a plain-text file as a PDF (text stays selectable)."""
    try:
        text = input_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ConversionError(
            "This text file is not valid UTF-8 text."
        ) from None
    except Exception:
        raise ConversionError("This text file could not be read.") from None
    doc = pymupdf.open()
    try:
        page = doc.new_page()
        y = _MARGIN
        for raw_line in text.splitlines() or [""]:
            wrapped = textwrap.wrap(raw_line, width=_WRAP_WIDTH) or [""]
            for line in wrapped:
                if y + _LINE_HEIGHT > page.rect.height - _MARGIN:
                    page = doc.new_page()
                    y = _MARGIN
                page.insert_text(
                    (_MARGIN, y), line, fontsize=_FONT_SIZE, fontname="helv"
                )
                y += _LINE_HEIGHT
        doc.save(str(output_path))
    except ConversionError:
        raise
    except Exception:
        raise ConversionError("The PDF could not be created.") from None
    finally:
        doc.close()
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise ConversionError(
            "The conversion did not produce a file. Please try again."
        )
