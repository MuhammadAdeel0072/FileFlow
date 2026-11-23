"""Conversion registry — all implemented converters registered here.

Importing this package registers every implemented conversion on the
process-wide ``registry`` (see ``registry.py`` for the contract). Only
conversions registered here are ever advertised to users; the frontend
tool catalogue mirrors this list. Adding a format pair = one handler +
one ``register()`` call below + tests.
"""

from __future__ import annotations

from app.conversions import images, office, pdf, sheets, text
from app.conversions.registry import ConversionRegistry, Converter, registry

__all__ = ["registry", "ConversionRegistry", "Converter", "register_all"]


def register_all(target: ConversionRegistry | None = None) -> ConversionRegistry:
    """Register every implemented converter on ``target`` (default: global)."""
    reg = target or registry
    if len(reg) > 0:
        return reg  # already registered (e.g. re-import in tests)
    reg.register(
        "pdf-merge",
        {".pdf"},
        {".pdf"},
        pdf.pdf_merge,
        description="Combine several PDFs into one document.",
    )
    reg.register(
        "pdf-split",
        {".pdf"},
        {".zip"},
        pdf.pdf_split,
        description="Split a PDF into smaller PDFs, delivered as a ZIP file.",
    )
    reg.register(
        "pdf-rotate",
        {".pdf"},
        {".pdf"},
        pdf.pdf_rotate,
        description="Rotate every page of a PDF by 90, 180 or 270 degrees.",
    )
    reg.register(
        "pdf-compress",
        {".pdf"},
        {".pdf"},
        pdf.pdf_compress,
        description="Shrink a PDF by cleaning up unused objects.",
        limitations=(
            "Lossless clean-up only — already-optimised or scanned-image "
            "PDFs may shrink only slightly."
        ),
    )
    reg.register(
        "pdf-extract-pages",
        {".pdf"},
        {".pdf"},
        pdf.pdf_extract_pages,
        description="Save selected pages of a PDF as a new PDF.",
    )
    reg.register(
        "pdf-to-txt",
        {".pdf"},
        {".txt"},
        pdf.pdf_to_txt,
        description="Extract the text of a PDF into a plain-text file.",
        limitations="Scanned-image PDFs have no text to extract.",
    )
    reg.register(
        "pdf-to-images",
        {".pdf"},
        {".zip"},
        pdf.pdf_to_images,
        description="Save every page of a PDF as a JPG or PNG image, delivered as a ZIP file.",
        limitations=(
            "Rendering only — the images show each page as it looks; "
            "text is not extracted and scanned pages are not made "
            "searchable. No OCR is involved."
        ),
    )
    reg.register(
        "pdf-to-excel",
        {".pdf"},
        {".xlsx"},
        pdf.pdf_to_excel,
        description="Extract tables from a PDF into a spreadsheet.",
        limitations=(
            "Only tables that can be detected from ruling lines and "
            "text alignment are included; cell values are kept, "
            "formatting and formulas are not. Scanned PDFs contain "
            "no detectable tables."
        ),
    )
    reg.register(
        "pdf-to-word",
        {".pdf"},
        {".docx"},
        pdf.pdf_to_word,
        description="Turn a PDF into an editable Word document.",
        limitations=(
            "Layout is approximated — complex layouts may reflow. "
            "Scanned PDFs are converted with their images embedded, "
            "but the text in those images is not editable. No OCR "
            "is involved."
        ),
    )
    # Office -> PDF (Stage 4 Phase 3, Step 5: LibreOffice headless).
    reg.register(
        "word-to-pdf",
        {".docx"},
        {".pdf"},
        office.word_to_pdf,
        description="Turn a Word document into a PDF.",
        limitations=(
            "Rendered with LibreOffice — ordinary documents convert "
            "faithfully, but complex elements may not render "
            "identically. Macro-enabled documents are rejected."
        ),
    )
    reg.register(
        "pptx-to-pdf",
        {".pptx"},
        {".pdf"},
        office.pptx_to_pdf,
        description="Turn a PowerPoint presentation into a PDF.",
        limitations=(
            "Slides render one PDF page each. Transitions, "
            "animations, and embedded media are not preserved. "
            "Macro-enabled presentations are rejected."
        ),
    )
    reg.register(
        "txt-to-pdf",
        {".txt"},
        {".pdf"},
        text.txt_to_pdf,
        description="Turn a plain-text file into a PDF.",
    )
    reg.register(
        "image-convert",
        {".jpg", ".png", ".webp"},
        {".jpg", ".png", ".webp"},
        images.image_convert,
        description="Convert an image between JPG, PNG and WebP.",
    )
    reg.register(
        "image-resize",
        {".jpg", ".png", ".webp"},
        {".jpg", ".png", ".webp"},
        images.image_resize,
        description="Resize an image to a width and/or height in pixels.",
    )
    reg.register(
        "image-compress",
        {".jpg", ".png", ".webp"},
        {".jpg", ".png", ".webp"},
        images.image_compress,
        description="Shrink an image file by re-encoding it at lower quality.",
        limitations="Already-compressed images may shrink only slightly.",
    )
    reg.register(
        "csv-to-excel",
        {".csv"},
        {".xlsx"},
        sheets.csv_to_excel,
        description="Turn a CSV file into an Excel workbook.",
        limitations="Cell values are kept; cell formatting is not.",
    )
    reg.register(
        "excel-to-csv",
        {".xlsx"},
        {".csv"},
        sheets.excel_to_csv,
        description="Turn an Excel workbook (first sheet) into a CSV file.",
        limitations="Cell values are kept; cell formatting is not.",
    )
    return reg


# Register on import so the API and workers see the full catalogue.
register_all()
