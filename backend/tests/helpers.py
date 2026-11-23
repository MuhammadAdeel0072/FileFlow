"""Sample-file builders for converter tests.

Every sample is generated in memory at test time with the same
libraries the converters use (PyMuPDF, Pillow, openpyxl) — no binary
fixtures are committed to the repo.
"""

from __future__ import annotations

import csv
import io
import random

import pymupdf
from openpyxl import Workbook
from PIL import Image


def make_pdf_bytes(pages: list[str]) -> bytes:
    """A PDF whose page i contains ``pages[i]`` as selectable text."""
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=14, fontname="helv")
    buf = io.BytesIO()
    doc.save(buf, deflate=False, garbage=0)  # deliberately uncompressed
    doc.close()
    return buf.getvalue()


def make_pdf_with_table_bytes(
    tables_per_page: list[list[list[list[str]]]],
) -> bytes:
    """A PDF whose page i contains the tables listed for that page.

    Each table is a list of rows; each row is a list of cell strings.
    Tables are drawn with ruling lines (140 x 28 pt cells) so table
    extraction can detect them. Pages with no tables get one line of
    plain text instead.
    """
    doc = pymupdf.open()
    for tables in tables_per_page:
        page = doc.new_page()
        y = 72
        if not tables:
            page.insert_text((72, 72), "plain text, no table here", fontsize=12)
            continue
        for table in tables:
            rows = len(table)
            cols = max(len(row) for row in table)
            x0, y0, cw, ch = 72, y, 140, 28
            for r in range(rows + 1):
                page.draw_line((x0, y0 + r * ch), (x0 + cols * cw, y0 + r * ch))
            for c in range(cols + 1):
                page.draw_line((x0 + c * cw, y0), (x0 + c * cw, y0 + rows * ch))
            for r, row in enumerate(table):
                for c, value in enumerate(row):
                    if value:
                        page.insert_text(
                            (x0 + c * cw + 6, y0 + r * ch + 20),
                            value,
                            fontsize=11,
                            fontname="helv",
                        )
            y = y0 + rows * ch + 36
    buf = io.BytesIO()
    doc.save(buf, deflate=False, garbage=0)
    doc.close()
    return buf.getvalue()


def make_image_bytes(fmt: str = "PNG", size: tuple[int, int] = (200, 100)) -> bytes:
    """A noisy photo-like image (compresses measurably as JPEG)."""
    rng = random.Random(42)
    img = Image.new("RGB", size)
    pixels = [
        (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        for _ in range(size[0] * size[1])
    ]
    img.putdata(pixels)
    buf = io.BytesIO()
    save_kwargs = {"format": fmt}
    if fmt in ("JPEG", "WEBP"):
        save_kwargs["quality"] = 95
    img.save(buf, **save_kwargs)
    return buf.getvalue()


def make_csv_bytes() -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["name", "qty", "price"])
    writer.writerow(["apple", 3, 1.5])
    writer.writerow(["banana", 7, 0.75])
    return buf.getvalue().encode("utf-8")


def make_xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["name", "qty", "price"])
    ws.append(["apple", 3, 1.5])
    ws.append(["banana", 7, 0.75])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def make_docx_bytes() -> bytes:
    """A minimal Word document (heading, paragraph, 2x2 table)."""
    from docx import Document

    doc = Document()
    doc.add_heading("Validation sample", 0)
    doc.add_paragraph("A paragraph that must survive the round trip.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "alpha"
    table.cell(0, 1).text = "beta"
    table.cell(1, 0).text = "gamma"
    table.cell(1, 1).text = "delta"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def make_pptx_bytes() -> bytes:
    """A minimal PowerPoint deck (title slide + bullets)."""
    from pptx import Presentation

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Validation deck"
    slide.placeholders[1].text = "bullet one\nbullet two"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()
