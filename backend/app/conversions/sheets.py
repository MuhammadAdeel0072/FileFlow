"""Spreadsheet converters (Stage 2) — pandas + openpyxl.

CSV <-> Excel round-trips preserve cell values; formatting (colours,
fonts, formulas) is not preserved — a limitation stated on the tool.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from app.conversions.registry import ConversionError


def _ensure_output(output_path: Path) -> None:
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise ConversionError(
            "The conversion did not produce a file. Please try again."
        )


def csv_to_excel(input_path: Path, output_path: Path, options: dict) -> None:
    """Convert a CSV file into an .xlsx workbook (one sheet, values kept)."""
    # P1-14: read everything as strings with no NA substitution, so
    # values survive verbatim — "007" stays "007", a date-like string
    # is not rewritten as a date, and big integers do not overflow.
    try:
        df = pd.read_csv(input_path, dtype=str, keep_default_na=False)
    except Exception:
        raise ConversionError(
            "This CSV file could not be read — check it is a valid CSV file."
        ) from None
    try:
        df.to_excel(output_path, index=False, engine="openpyxl")
    except Exception:
        raise ConversionError("The spreadsheet could not be created.") from None
    _ensure_output(output_path)


def excel_to_csv(input_path: Path, output_path: Path, options: dict) -> None:
    """Convert an .xlsx workbook (first sheet) into a CSV file."""
    try:
        df = pd.read_excel(input_path, engine="openpyxl")
    except Exception:
        raise ConversionError(
            "This Excel file could not be read — check it is a valid .xlsx file."
        ) from None
    try:
        df.to_csv(output_path, index=False)
    except Exception:
        raise ConversionError("The CSV file could not be created.") from None
    _ensure_output(output_path)
