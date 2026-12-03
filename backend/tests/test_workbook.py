"""Unit tests for backend.compiler.workbook (task 2.3). Requirements 2.1, 2.3, 2.5, 2.6."""
from __future__ import annotations

import hashlib
import os
from fractions import Fraction
from pathlib import Path

import openpyxl
import pytest

from backend.compiler.workbook import (
    CellData,
    ErrorValue,
    WorkbookError,
    load_workbook_snapshot,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
CAP_ONLY = FIXTURES / "pricing_rev2_cap_only.xlsx"
CIRCULAR = FIXTURES / "pricing_circular.xlsx"


def load(path: Path = ORIGINAL):
    return load_workbook_snapshot(path, "Pricing")


# -- literals ---------------------------------------------------------------


def test_input_literals():
    cells = load().cells
    assert cells["B4"].literal == Fraction(50)
    assert isinstance(cells["B4"].literal, Fraction)
    for ref in ("B5", "B6"):
        assert cells[ref].literal is False
        assert not isinstance(cells[ref].literal, Fraction)
        assert cells[ref].formula is None


def test_constant_literals_are_exact_fractions():
    cells = load().cells
    for ref, value in {"B8": 10000, "B9": 4884, "B10": 4000, "B11": 2000}.items():
        assert cells[ref].literal == Fraction(value)
        assert isinstance(cells[ref].literal, Fraction)


def test_label_cells_load_as_strings():
    assert load().cells["A4"].literal == "Seats"


# -- formulas and cached values ---------------------------------------------


def test_formula_text_and_no_literal():
    cells = load().cells
    assert cells["B18"].formula == "=IF(B5,1500,0)+IF(B4>100,2000,0)+IF(B6,1000,0)"
    assert cells["B19"].formula == "=B8*(10000-B18)/10000"
    assert cells["B20"].formula == "=(B8-B19)*10000/B8"
    assert cells["B21"].formula == "=(B19-B9)*10000/B19"
    assert cells["B22"].formula == "=B19*B4"
    assert cells["B24"].formula == "=100/(B4-250)"
    for ref in ("B18", "B19", "B20", "B21", "B22", "B24"):
        assert cells[ref].literal is None


def test_cached_values_are_exact_fractions():
    cells = load().cells
    assert cells["B19"].cached == Fraction(10000)
    assert cells["B21"].cached == Fraction(5116)
    assert cells["B24"].cached == Fraction(-1, 2)
    assert isinstance(cells["B24"].cached, Fraction)


def test_circular_fixture_cached_error_value():
    cell = load(CIRCULAR).cells["B19"]
    assert cell.cached == ErrorValue("#VALUE!")
    assert cell.formula is not None


def test_snapshot_metadata():
    wb = load()
    assert wb.path == ORIGINAL
    assert wb.sheet == "Pricing"
    assert isinstance(wb.cells["B4"], CellData)
    assert wb.cells["B4"].ref == "B4"


def test_cells_mapping_is_read_only():
    wb = load()
    with pytest.raises(TypeError):
        wb.cells["B4"] = CellData("B4", None, Fraction(1), None)  # type: ignore[index]


# -- decimal conversion -------------------------------------------------------


def test_decimal_text_converts_exactly(tmp_path):
    path = tmp_path / "dec.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Pricing"
    ws["A1"] = 0.1
    ws["A2"] = 1234.5678
    wb.save(path)
    cells = load_workbook_snapshot(path, "Pricing").cells
    assert cells["A1"].literal == Fraction(1, 10)
    assert cells["A2"].literal == Fraction("1234.5678")


# -- hash and source file ------------------------------------------------------


def test_sha256_matches_file_bytes_and_is_stable():
    expected = hashlib.sha256(ORIGINAL.read_bytes()).hexdigest()
    assert load().sha256 == expected
    assert load().sha256 == expected


def test_sha256_differs_between_revisions():
    assert load(ORIGINAL).sha256 != load(CAP_ONLY).sha256


def test_source_file_unchanged_after_load(tmp_path):
    copy = tmp_path / "copy.xlsx"
    copy.write_bytes(ORIGINAL.read_bytes())
    os.utime(copy, (1_600_000_000, 1_600_000_000))
    before_bytes = copy.read_bytes()
    before_mtime = copy.stat().st_mtime_ns
    load_workbook_snapshot(copy, "Pricing")
    assert copy.read_bytes() == before_bytes
    assert copy.stat().st_mtime_ns == before_mtime


# -- errors ----------------------------------------------------------------------


def test_missing_file(tmp_path):
    path = tmp_path / "nope.xlsx"
    with pytest.raises(WorkbookError) as exc:
        load_workbook_snapshot(path, "Pricing")
    assert str(path) in str(exc.value)


def test_non_xlsx_file(tmp_path):
    path = tmp_path / "junk.xlsx"
    path.write_bytes(b"this is not a zip file \x00\x01\x02")
    with pytest.raises(WorkbookError) as exc:
        load_workbook_snapshot(path, "Pricing")
    assert str(path) in str(exc.value)


def test_missing_sheet_lists_available_sheets():
    with pytest.raises(WorkbookError) as exc:
        load_workbook_snapshot(ORIGINAL, "Nope")
    assert str(ORIGINAL) in str(exc.value)
    assert "'Pricing'" in str(exc.value)


def test_workbook_error_is_value_error():
    assert issubclass(WorkbookError, ValueError)


# -- array formulas and data tables -------------------------------------------------


def _save_with_pricing(tmp_path, fill, name="x.xlsx"):
    path = tmp_path / name
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Pricing"
    ws["B4"] = 50
    fill(wb, ws)
    wb.save(path)
    return path


def test_array_formula_rejected(tmp_path):
    from openpyxl.worksheet.formula import ArrayFormula

    path = _save_with_pricing(
        tmp_path, lambda wb, ws: ws.__setitem__("C1", ArrayFormula(ref="C1:C3", text="=B4+1"))
    )
    with pytest.raises(WorkbookError) as exc:
        load_workbook_snapshot(path, "Pricing")
    msg = str(exc.value)
    assert str(path) in msg and "C1" in msg and "C1:C3" in msg and "array" in msg


def test_data_table_rejected(tmp_path):
    import shutil
    import zipfile

    from openpyxl.worksheet.formula import DataTableFormula

    base = _save_with_pricing(tmp_path, lambda wb, ws: ws.__setitem__("C5", 1), "base.xlsx")
    path = tmp_path / "dt.xlsx"
    with zipfile.ZipFile(base) as zin, zipfile.ZipFile(path, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                text = data.decode()
                assert '<c r="C5"' in text
                start = text.index('<c r="C5"')
                end = text.index("</c>", start) + 4
                text = (
                    text[:start]
                    + '<c r="C5"><f t="dataTable" ref="C5:D6" dt2D="1" dtr="0" r1="B4" r2="B5"/>'
                    + "<v>1</v></c>"
                    + text[end:]
                )
                data = text.encode()
            zout.writestr(item, data)
    raw = openpyxl.load_workbook(path)["Pricing"]["C5"].value
    assert isinstance(raw, DataTableFormula)
    with pytest.raises(WorkbookError) as exc:
        load_workbook_snapshot(path, "Pricing")
    msg = str(exc.value)
    assert str(path) in msg and "C5" in msg and "C5:D6" in msg and "data table" in msg
    assert "B4" in msg and "B5" in msg


def test_array_formula_on_other_sheet_is_ignored(tmp_path):
    from openpyxl.worksheet.formula import ArrayFormula

    def fill(wb, ws):
        other = wb.create_sheet("Other")
        other["A1"] = ArrayFormula(ref="A1:A2", text="=1+1")

    path = _save_with_pricing(tmp_path, fill)
    assert load_workbook_snapshot(path, "Pricing").cells["B4"].literal == Fraction(50)


def test_source_file_unchanged_after_rejected_load(tmp_path):
    from openpyxl.worksheet.formula import ArrayFormula

    path = _save_with_pricing(
        tmp_path, lambda wb, ws: ws.__setitem__("C1", ArrayFormula(ref="C1:C3", text="=B4+1"))
    )
    before = path.read_bytes()
    with pytest.raises(WorkbookError):
        load_workbook_snapshot(path, "Pricing")
    assert path.read_bytes() == before
