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

import pdfplumber
import pymupdf  # PyMuPDF
from openpyxl import Workbook
from pdf2docx import Converter
from pypdf import PdfReader, PdfWriter

from app.conversions.registry import ConversionError
from app.core.config import settings


def _ensure_output(output_path: Path) -> None:
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise ConversionError(
            "The conversion did not produce a file. Please try again."
        )


_PASSWORD_MESSAGE = (
    "This PDF is password-protected. Please remove the password and try again."
)

# Global page cap (Stage 5, P1-8): a backstop for the converters
# without their own stricter cap (pdf-to-images 100, pdf-to-word /
# pdf-to-excel 200). A small file with an enormous page count would
# otherwise burn unbounded worker time before the output-size cap
# could stop it. Checked on open, before any page is processed.
MAX_PDF_PAGES = 500


def _check_page_count(count: int) -> None:
    if count > MAX_PDF_PAGES:
        raise ConversionError(
            f"This PDF has {count} pages. The maximum is {MAX_PDF_PAGES} "
            "pages — please split it and try again."
        )


def _open_reader(input_path: Path) -> PdfReader:
    try:
        reader = PdfReader(str(input_path))
    except Exception:
        raise ConversionError(
            "This PDF could not be read — it may be corrupt or password-protected."
        ) from None
    # P2-4: password-protected PDFs fail here with a clear message in
    # every pypdf handler, instead of failing later (or silently).
    if reader.is_encrypted:
        raise ConversionError(_PASSWORD_MESSAGE)
    _check_page_count(len(reader.pages))
    return reader


def _open_doc(input_path: Path) -> pymupdf.Document:
    """Open a PDF with PyMuPDF, refusing password-protected files (P2-4)."""
    try:
        doc = pymupdf.open(str(input_path))
    except Exception:
        raise ConversionError(
            "This PDF could not be read — it may be corrupt or password-protected."
        ) from None
    if doc.needs_pass:
        doc.close()
        raise ConversionError(_PASSWORD_MESSAGE)
    _check_page_count(len(doc))
    return doc


def _safe_stem(stem: str | None, fallback: str) -> str:
    """ZIP member stem: only safe characters, never a path / traversal."""
    raw = (stem or "").strip()
    safe = "".join(c for c in raw if c.isalnum() or c in ("-", "_", " ")).strip()
    safe = safe.replace(" ", "_")
    return safe or fallback


def pdf_merge(input_path: Path, output_path: Path, options: dict) -> None:
    """Merge 2+ PDFs into one; page count of the output is the sum."""
    extra = options.get("extra_input_paths") or []
    sources = [input_path, *[Path(p) for p in extra]]
    if len(sources) < 2:
        raise ConversionError("Merging needs at least two PDF files.")
    writer = PdfWriter()
    # P1-10: keep every reader alive until after writer.write() — the
    # writer holds pages that reference their reader, and rebinding
    # the reader each iteration lets earlier readers be GC'd while
    # their pages are still needed (indirect /Contents streams).
    readers: list[PdfReader] = []
    try:
        for src in sources:
            reader = _open_reader(src)
            readers.append(reader)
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
    # P2-3: ZIP members use the sanitised original filename stem
    # (threaded through options by the worker), not the random UUID
    # storage stem.
    stem = _safe_stem(options.get("original_stem"), input_path.stem)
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
    doc = _open_doc(input_path)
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
    doc = _open_doc(input_path)
    try:
        parts = [page.get_text() for page in doc]
    except Exception:
        raise ConversionError("The text could not be extracted from this PDF.") from None
    finally:
        doc.close()
    # P1-12: a text-less PDF (e.g. a single scanned page) extracts to
    # nothing — say so clearly instead of writing 0 bytes and letting
    # _ensure_output raise a misleading "did not produce a file".
    if not "".join(parts).strip():
        raise ConversionError(
            "No text could be found in this PDF — it may be a scanned document."
        )
    try:
        output_path.write_text("\n".join(parts), encoding="utf-8")
    except Exception:
        raise ConversionError("The text file could not be written.") from None
    _ensure_output(output_path)


def pdf_to_images(input_path: Path, output_path: Path, options: dict) -> None:
    """Render every page of a PDF as an image; the output is a ZIP.

    ``options["image_format"]`` is ``"jpg"`` (default) or ``"png"``;
    ``options["dpi"]`` (default: ``settings.pdf_to_images_default_dpi``)
    controls the render resolution (72-300). JPG is encoded at quality
    90, PNG is lossless. Page count is capped by
    ``settings.pdf_to_images_max_pages``. Members are named
    ``<stem>-page-01.jpg`` etc. inside the ZIP.

    Limitation: this renders pages as they look — text is not extracted
    and scanned pages are not made searchable. No OCR is involved.
    """
    image_format = str(options.get("image_format") or "jpg").lower()
    if image_format not in ("jpg", "png"):
        raise ConversionError("Choose JPG or PNG as the image format.")
    raw_dpi = options.get("dpi")
    if raw_dpi is None:
        dpi = settings.pdf_to_images_default_dpi
    else:
        try:
            dpi = int(raw_dpi)
        except (TypeError, ValueError):
            raise ConversionError(
                "DPI must be a whole number between 72 and 300."
            ) from None
    if not 72 <= dpi <= 300:
        raise ConversionError("DPI must be between 72 and 300.")
    doc = _open_doc(input_path)
    try:
        total = len(doc)
        if total == 0:
            raise ConversionError("This PDF has no pages to convert.")
        if total > settings.pdf_to_images_max_pages:
            raise ConversionError(
                f"This PDF has {total} pages; at most "
                f"{settings.pdf_to_images_max_pages} pages can be "
                "converted to images at once."
            )
        # P2-3: ZIP members use the sanitised original filename stem.
        stem = _safe_stem(options.get("original_stem"), input_path.stem)
        try:
            with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for i, page in enumerate(doc, start=1):
                    # P1-17: JPEG cannot hold an alpha channel — a
                    # transparent page renders as an RGBA pixmap and
                    # pil_save fails ("cannot write mode RGBA as
                    # JPEG"). Render JPG without alpha; PNG keeps it.
                    pix = page.get_pixmap(
                        dpi=dpi, alpha=(image_format == "png")
                    )
                    buf = io.BytesIO()
                    if image_format == "jpg":
                        pix.pil_save(buf, format="JPEG", quality=90)
                    else:
                        pix.pil_save(buf, format="PNG")
                    zf.writestr(f"{stem}-page-{i:02d}.{image_format}", buf.getvalue())
        except ConversionError:
            raise
        except Exception:
            raise ConversionError("The PDF pages could not be rendered.") from None
    finally:
        doc.close()
    _ensure_output(output_path)


def pdf_to_excel(input_path: Path, output_path: Path, options: dict) -> None:
    """Extract tables from a PDF into an Excel workbook (pdfplumber).

    One sheet per PDF page that contains at least one detected table
    (``Page 1``, ``Page 2``, ...), plus a ``Summary`` sheet listing the
    page count and tables found per page. Cell values are kept;
    formatting and formulas are not. Page count is capped by
    ``settings.pdf_to_excel_max_pages``.

    Limitation: only tables pdfplumber can detect from ruling lines
    and text alignment are reconstructed. Merged cells are approximated,
    borderless tables often fail, and a PDF with no detectable tables
    fails with a clear message instead of an empty workbook. Scanned
    PDFs contain no text layer, so they contain no tables either. No
    OCR is involved.
    """
    # P2-4: pdfplumber's error on an encrypted PDF is cryptic — refuse
    # password-protected files up front with the clear message.
    _probe = _open_doc(input_path)
    _probe.close()
    try:
        pdf = pdfplumber.open(str(input_path))
    except Exception:
        raise ConversionError(
            "This PDF could not be read — it may be corrupt or password-protected."
        ) from None
    try:
        total = len(pdf.pages)
        if total == 0:
            raise ConversionError("This PDF has no pages to convert.")
        if total > settings.pdf_to_excel_max_pages:
            raise ConversionError(
                f"This PDF has {total} pages; at most "
                f"{settings.pdf_to_excel_max_pages} pages can be "
                "converted to Excel at once."
            )
        workbook = Workbook()
        summary = workbook.active
        summary.title = "Summary"
        summary.append(["FileFlow PDF to Excel"])
        summary.append(["Pages in PDF", total])
        summary.append([])
        summary.append(["Page", "Tables found"])
        found_any = False
        for i, page in enumerate(pdf.pages, start=1):
            try:
                tables = page.extract_tables() or []
            except ConversionError:
                raise
            except Exception:
                raise ConversionError(
                    "The tables could not be extracted from this PDF."
                ) from None
            summary.append([i, len(tables)])
            if not tables:
                continue
            found_any = True
            ws = workbook.create_sheet(f"Page {i}")
            for table in tables:
                for row in table:
                    ws.append([("" if cell is None else cell) for cell in row])
                ws.append([])  # blank row between tables on the same page
        if not found_any:
            raise ConversionError(
                "No tables could be detected in this PDF. Only PDFs "
                "with visible tables can be converted to Excel."
            )
        summary.append([])
        summary.append(
            [
                "Note",
                "Only tables that could be detected are included. "
                "Cell values are kept; formatting and formulas are not.",
            ]
        )
        try:
            workbook.save(str(output_path))
        except Exception:
            raise ConversionError("The spreadsheet could not be created.") from None
    finally:
        pdf.close()
    _ensure_output(output_path)


def pdf_to_word(input_path: Path, output_path: Path, options: dict) -> None:
    """Convert a PDF into an editable Word document (pdf2docx).

    Text, tables, and images are reconstructed; page count is capped
    by ``settings.pdf_to_word_max_pages`` and checked before converting.

    Limitation: layout is approximated — multi-column layouts,
    footnotes, equations, and complex formatting may reflow. Scanned
    (image-only) PDFs are converted with their images embedded, but
    the text in those images is not editable. No OCR is involved.
    """
    doc = _open_doc(input_path)
    try:
        total = len(doc)
        if total == 0:
            raise ConversionError("This PDF has no pages to convert.")
        if total > settings.pdf_to_word_max_pages:
            raise ConversionError(
                f"This PDF has {total} pages; at most "
                f"{settings.pdf_to_word_max_pages} pages can be "
                "converted to Word at once."
            )
    finally:
        doc.close()
    try:
        converter = Converter(str(input_path))
        try:
            converter.convert(str(output_path))
        finally:
            converter.close()
    except ConversionError:
        raise
    except Exception:
        raise ConversionError(
            "The PDF could not be converted to Word."
        ) from None
    _ensure_output(output_path)
