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
