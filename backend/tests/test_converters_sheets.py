"""Converter tests — spreadsheets (Stage 2).

Round-trips verify actual CELL VALUES, not just that a file appeared.
"""

import csv
import io
from pathlib import Path

from openpyxl import load_workbook

from app.conversions.sheets import csv_to_excel, excel_to_csv
from tests.helpers import make_csv_bytes, make_xlsx_bytes


def test_csv_to_excel_values_round_trip(tmp_path: Path) -> None:
    src = tmp_path / "data.csv"
    src.write_bytes(make_csv_bytes())
    out = tmp_path / "data.xlsx"
    csv_to_excel(src, out, {})
    wb = load_workbook(out)
    ws = wb.active
    rows = [[c.value for c in row] for row in ws.iter_rows()]
    assert rows[0] == ["name", "qty", "price"]
    # P1-14: everything is read as strings, so values survive verbatim
    # ("3" stays the string "3", never re-typed as a number).
    assert rows[1] == ["apple", "3", "1.5"]
    assert rows[2] == ["banana", "7", "0.75"]


def test_csv_to_excel_preserves_values_verbatim(tmp_path: Path) -> None:
    """P1-14 regression: leading zeros, date-like strings and big
    integers must not be mangled by pandas type inference."""
    src = tmp_path / "codes.csv"
    src.write_text(
        "code,ship_date,big_id\n007,2024-01-02,12345678901234567890\n",
        encoding="utf-8",
    )
    out = tmp_path / "codes.xlsx"
    csv_to_excel(src, out, {})
    wb = load_workbook(out)
    ws = wb.active
    rows = [[c.value for c in row] for row in ws.iter_rows()]
    assert rows[1] == ["007", "2024-01-02", "12345678901234567890"]


def test_excel_to_csv_values_round_trip(tmp_path: Path) -> None:
    src = tmp_path / "data.xlsx"
    src.write_bytes(make_xlsx_bytes())
    out = tmp_path / "data.csv"
    excel_to_csv(src, out, {})
    with open(out, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["name", "qty", "price"]
    assert rows[1] == ["apple", "3", "1.5"]
    assert rows[2] == ["banana", "7", "0.75"]
    assert "banana" in out.read_text(encoding="utf-8")
