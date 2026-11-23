"""PDF converters (Stage 2) — pypdf + PyMuPDF.

Each handler follows the registry contract: ``(input_path, output_path,
options)`` and raises ``ConversionError`` with a user-safe message on any
file problem. Outputs are always verified to exist and be non-empty
before the handler returns.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pymupdf  # PyMuPDF
from pypdf import PdfReader, PdfWriter

from app.conversions.registry import ConversionError


def _ensure_output(output_path: Path) -> None:
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise ConversionError(
            "The conversion did not produce a file. Please try again."
        )


def _open_reader(input_path: Path) -> PdfReader:
    try:
        return PdfReader(str(input_path))
    except Exception:
        raise ConversionError(
            "This PDF could not be read — it may be corrupt or password-protected."
        ) from None


def pdf_merge(input_path: Path, output_path: Path, options: dict) -> None:
    """Merge 2+ PDFs into one; page count of the output is the sum."""
    extra = options.get("extra_input_paths") or []
    sources = [input_path, *[Path(p) for p in extra]]
    if len(sources) < 2:
        raise ConversionError("Merging needs at least two PDF files.")
    writer = PdfWriter()
    try:
        for src in sources:
            reader = _open_reader(src)
            for page in reader.pages:
                writer.add_page(page)
        with open(output_path, "wb") as f:
            writer.write(f)
    except ConversionError:
        raise
    except Exception:
        raise ConversionError("The PDFs could not be merged.") from None
    _ensure_output(output_path)


def pdf_split(input_path: Path, output_path: Path, options: dict) -> None:
    """Split a PDF into chunks; the output is a ZIP of PDFs.

    ``options["pages_per_chunk"]`` (default 1) controls chunk size.
    Chunk files are named ``<stem>-part-01.pdf`` etc. inside the ZIP.
    """
    try:
        chunk = int(options.get("pages_per_chunk") or 1)
    except (TypeError, ValueError):
        raise ConversionError("The split size must be a whole number.") from None
    if chunk < 1:
        raise ConversionError("The split size must be at least 1 page.")
    reader = _open_reader(input_path)
    total = len(reader.pages)
    if total == 0:
        raise ConversionError("This PDF has no pages to split.")
    stem = input_path.stem
    try:
        with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for i, start in enumerate(range(0, total, chunk), start=1):
                writer = PdfWriter()
                for page in reader.pages[start : start + chunk]:
                    writer.add_page(page)
                buf = io.BytesIO()
                writer.write(buf)
                zf.writestr(f"{stem}-part-{i:02d}.pdf", buf.getvalue())
    except ConversionError:
        raise
    except Exception:
        raise ConversionError("The PDF could not be split.") from None
    _ensure_output(output_path)


def pdf_rotate(input_path: Path, output_path: Path, options: dict) -> None:
    """Rotate every page by 90, 180 or 270 degrees clockwise."""
    try:
        degrees = int(options.get("degrees") or 90)
    except (TypeError, ValueError):
        raise ConversionError("Rotation must be 90, 180 or 270 degrees.") from None
    if degrees not in (90, 180, 270):
        raise ConversionError("Rotation must be 90, 180 or 270 degrees.")
    reader = _open_reader(input_path)
    writer = PdfWriter()
    try:
        for page in reader.pages:
            writer.add_page(page.rotate(degrees))
        with open(output_path, "wb") as f:
            writer.write(f)
    except ConversionError:
        raise
    except Exception:
        raise ConversionError("The PDF could not be rotated.") from None
    _ensure_output(output_path)


def pdf_compress(input_path: Path, output_path: Path, options: dict) -> None:
    """Re-save a PDF with garbage collection + deflate (PyMuPDF).

    Limitation: this is a lossless clean-up, not a re-encode — already
    optimised PDFs may shrink only slightly, and scanned-image PDFs
    barely shrink at all. The output is always a valid PDF.
    """
    try:
        doc = pymupdf.open(str(input_path))
    except Exception:
        raise ConversionError(
            "This PDF could not be read — it may be corrupt or password-protected."
        ) from None
    try:
        doc.save(
            str(output_path),
            garbage=4,
            deflate=True,
            clean=True,
        )
    except Exception:
        raise ConversionError("The PDF could not be compressed.") from None
    finally:
        doc.close()
    _ensure_output(output_path)


def _parse_pages(spec, total: int) -> list[int]:
    """Parse a page selection into 0-based indices.

    Accepts ``"2-4"``, ``"1,3,5"``, ``"3"``, or a list of ints (1-based).
    Raises ConversionError on anything out of range or malformed.
    """
    pages: list[int] = []
    if isinstance(spec, list):
        raw = [str(v) for v in spec]
    elif isinstance(spec, str):
        raw = [p.strip() for p in spec.split(",") if p.strip()]
    else:
        raise ConversionError("Choose the pages to extract, e.g. 2-4.")
    for part in raw:
        if "-" in part:
            a, _, b = part.partition("-")
            try:
                start, end = int(a), int(b)
            except ValueError:
                raise ConversionError(f"'{part}' is not a valid page range.") from None
            if start < 1 or end > total or start > end:
                raise ConversionError(
                    f"Pages {start}-{end} are outside this {total}-page PDF."
                ) from None
            pages.extend(range(start - 1, end))
        else:
            try:
                n = int(part)
            except ValueError:
                raise ConversionError(f"'{part}' is not a valid page number.") from None
            if n < 1 or n > total:
                raise ConversionError(
                    f"Page {n} is outside this {total}-page PDF."
                ) from None
            pages.append(n - 1)
    if not pages:
        raise ConversionError("Choose at least one page to extract.")
    return sorted(set(pages))


def pdf_extract_pages(input_path: Path, output_path: Path, options: dict) -> None:
    """Extract a page range into a new PDF (``options["pages"]``)."""
    reader = _open_reader(input_path)
    total = len(reader.pages)
    pages = _parse_pages(options.get("pages"), total)
    writer = PdfWriter()
    try:
        for idx in pages:
            writer.add_page(reader.pages[idx])
        with open(output_path, "wb") as f:
            writer.write(f)
    except ConversionError:
        raise
    except Exception:
        raise ConversionError("The pages could not be extracted.") from None
    _ensure_output(output_path)


def pdf_to_txt(input_path: Path, output_path: Path, options: dict) -> None:
    """Extract the text of a PDF into a plain-text file (PyMuPDF)."""
    try:
        doc = pymupdf.open(str(input_path))
    except Exception:
        raise ConversionError(
            "This PDF could not be read — it may be corrupt or password-protected."
        ) from None
    try:
        parts = [page.get_text() for page in doc]
    except Exception:
        raise ConversionError("The text could not be extracted from this PDF.") from None
    finally:
        doc.close()
    try:
        output_path.write_text("\n".join(parts), encoding="utf-8")
    except Exception:
        raise ConversionError("The text file could not be written.") from None
    _ensure_output(output_path)
