"""Text converter (Stage 2) — plain text to PDF via PyMuPDF.

The text is laid out with word wrapping at a readable size; long
documents flow onto additional pages automatically.

Stage 5 (P1-11): Base-14 Helvetica is Latin-only, so text that needs
characters beyond Latin-1 is rendered with an embedded Unicode TTF
instead of failing with a generic error. Font candidates, in order:

- DejaVu Sans — present in this VM (``fonts-dejavu-core``); covers
  Latin, Greek, Cyrillic and more.
- Liberation Sans — installed in the Docker image (``fonts-liberation``);
  covers Latin, Greek and Cyrillic.
- Carlito / Caladea — installed in the Docker image
  (``fonts-crosextra-carlito`` / ``fonts-crosextra-caladea``); Latin,
  Greek and Cyrillic.

No font in the image covers every script, and PyMuPDF's
``insert_text`` does no shaping — so scripts that need shaping
(Arabic, Hebrew: right-to-left joining) and scripts with no glyph in
the chosen font (e.g. CJK) are refused with a clear error naming the
script, instead of rendering as disconnected letters or blank boxes.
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

# Unicode TTF candidates (first existing file wins). The Docker image
# installs fonts-liberation + fonts-crosextra-carlito/caladea, so the
# Liberation/Carlito entries are the ones that exist in the container;
# DejaVu is the VM/dev fallback. No Dockerfile change is needed — and
# none was made, since the image cannot be built in this VM to verify
# a new package name.
_UNICODE_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/crosextra/Carlito-Regular.ttf",
    "/usr/share/fonts/truetype/crosextra/Caladea-Regular.ttf",
)

# Scripts PyMuPDF insert_text cannot render correctly even when glyphs
# exist: right-to-left scripts need joining/shaping, which insert_text
# does not do (letters would come out disconnected and in the wrong
# order). Refused with a clear error naming the script.
_SHAPING_REQUIRED_RANGES = (
    (0x0590, 0x05FF, "Hebrew"),
    (0x0600, 0x06FF, "Arabic"),
    (0x0750, 0x077F, "Arabic"),
    (0xFB50, 0xFDFF, "Arabic"),
    (0xFE70, 0xFEFF, "Arabic"),
)


def _script_name(char: str) -> str:
    """Human name for a character's script (for error messages)."""
    code = ord(char)
    for low, high, name in _SHAPING_REQUIRED_RANGES:
        if low <= code <= high:
            return name
    if 0x0400 <= code <= 0x04FF:
        return "Cyrillic"
    if 0x0370 <= code <= 0x03FF:
        return "Greek"
    if 0x0900 <= code <= 0x097F:
        return "Devanagari"
    if 0x4E00 <= code <= 0x9FFF or 0x3040 <= code <= 0x30FF or 0xAC00 <= code <= 0xD7AF:
        return "Chinese/Japanese/Korean (CJK)"
    return "non-Latin"


def _find_unicode_font() -> str | None:
    """First available Unicode TTF candidate, or None."""
    for candidate in _UNICODE_FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return None


def _resolve_unicode_font(text: str) -> str:
    """Pick the TTF for non-Latin-1 text, or raise a clear error.

    Raises ConversionError naming the script when the text needs
    shaping, when no Unicode font exists at runtime, or when the
    chosen font has no glyph for a character in the text.
    """
    for char in text:
        for low, high, name in _SHAPING_REQUIRED_RANGES:
            if low <= ord(char) <= high:
                raise ConversionError(
                    f"This text contains {name} script, which needs "
                    "right-to-left shaping that this converter does "
                    "not support. Please use Latin, Greek or Cyrillic "
                    "text."
                )
    fontfile = _find_unicode_font()
    if fontfile is None:
        raise ConversionError(
            "This text contains non-Latin characters, but no Unicode "
            "font is available on the server to render them. Please "
            "use Latin text."
        )
    font = pymupdf.Font(fontfile=fontfile)
    missing = sorted({c for c in text if ord(c) > 255 and not font.has_glyph(ord(c))})
    if missing:
        raise ConversionError(
            f"This text contains {_script_name(missing[0])} characters "
            "that the available font cannot render. Please remove "
            "them or use Latin, Greek or Cyrillic text."
        )
    return fontfile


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
    # P1-11: Base-14 "helv" covers Latin-1 only. Any character beyond
    # it switches the whole document to the embedded Unicode TTF.
    fontfile = _resolve_unicode_font(text) if any(ord(c) > 255 for c in text) else None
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
                if fontfile is not None:
                    page.insert_text(
                        (_MARGIN, y),
                        line,
                        fontsize=_FONT_SIZE,
                        fontname="unicode",
                        fontfile=fontfile,
                    )
                else:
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
