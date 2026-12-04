"""Tests for evaluate_at_witness (Requirements 9.7, 9.8, 11.13, 11.14)."""

from __future__ import annotations

import shutil
import zipfile
from fractions import Fraction
from pathlib import Path

import pytest
from openpyxl import load_workbook

from compiler.depgraph import parse_workbook
from compiler.replay import REPORT_CELLS, CellEvaluation, evaluate_at_witness
from compiler.ruleset import load_ruleset
from compiler.workbook import load_workbook_snapshot

from . import oracle

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "fixtures"
RULESET = load_ruleset(FIX / "pricing_ruleset.json")
W = {"B4": 101, "B5": True, "B6": True}
F = Fraction


def run(path, inputs=W, **kw):
    wb = load_workbook_snapshot(Path(path), "Pricing")
    asts = parse_workbook(wb)
    return evaluate_at_witness(wb, asts, inputs, ruleset=RULESET, **kw)


def oracle_value(path, cell, inputs):
    cells = oracle.load_cells(path)
    return oracle.evaluate_cell(
        cells, cell, {k: (v if isinstance(v, bool) else F(v)) for k, v in inputs.items()}
    )


def test_original_at_witness_exact_values():
    path = FIX / "pricing_rev1_original.xlsx"
    res = run(path)
    assert tuple(res) == REPORT_CELLS == ("B18", "B19", "B20", "B21", "B22", "B24")
    expected = {"B18": F(4500), "B19": F(5500), "B20": F(4500), "B21": F(1120),
                "B22": F(555500), "B24": F(-100, 149)}
    for cell, want in expected.items():
        r = res[cell]
        assert isinstance(r, CellEvaluation) and r.cell == cell
        assert r.status == "available" and r.defined is True and r.reason is None
        assert type(r.value) is Fraction and r.value == want
        assert oracle_value(path, cell, W) == want


def test_b24_undefined_at_250_false_false():
    inputs = {"B4": 250, "B5": False, "B6": False}
    res = run(FIX / "pricing_rev1_original.xlsx", inputs)
    b24 = res["B24"]
    assert b24.status == "available" and b24.defined is False
    assert b24.value is None and b24.reason is None
    for c in ("B18", "B19", "B20", "B21", "B22"):
        assert res[c].status == "available" and res[c].defined is True


def test_unsupported_b22_only(tmp_path):
    p = tmp_path / "rev3.xlsx"
    shutil.copyfile(FIX / "pricing_rev3_repaired.xlsx", p)
    wb = load_workbook(p)
    wb["Pricing"]["B22"] = "=ROUND(B19*B4,0)"
    wb.save(p)
    res = run(p)
    b22 = res["B22"]
    assert b22.status == "unavailable" and b22.defined is None and b22.value is None
    assert b22.reason and "ROUND" in b22.reason
    expected = {"B18": F(4500), "B19": F(6105), "B20": F(3895), "B21": F(2000),
                "B24": F(-100, 149)}
    for cell, want in expected.items():
        r = res[cell]
        assert r.status == "available" and r.defined is True and r.reason is None
        assert type(r.value) is Fraction and r.value == want
        assert oracle_value(FIX / "pricing_rev3_repaired.xlsx", cell, W) == want


def test_unsupported_fixture_propagates_but_others_continue():
    res = run(FIX / "pricing_unsupported.xlsx")
    assert res["B18"].status == "available" and res["B24"].status == "available"
    for c in ("B19", "B20", "B21", "B22"):
        r = res[c]
        assert r.status == "unavailable" and r.value is None and r.defined is None
        assert r.reason and ("ROUND" in r.reason or "B19" in r.reason)


def test_circular_fixture():
    res = run(FIX / "pricing_circular.xlsx")
    for c in ("B18", "B19", "B20", "B21", "B22"):
        r = res[c]
        assert r.status == "unavailable" and r.value is None and r.defined is None
        assert r.reason and ("circular" in r.reason.lower() or "cycle" in r.reason.lower())
    assert res["B24"].status == "available"


def test_custom_cells_order():
    res = run(FIX / "pricing_rev1_original.xlsx", cells=("B24", "B19"))
    assert list(res) == ["B24", "B19"]


@pytest.mark.parametrize(
    "inputs,cell",
    [
        ({"B4": 101, "B5": True}, "B6"),
        ({"B4": True, "B5": True, "B6": True}, "B4"),
        ({"B4": 101, "B5": 1, "B6": True}, "B5"),
        ({"B4": 0, "B5": True, "B6": True}, "B4"),
        ({"B4": 101, "B5": True, "B6": True, "B7": 3}, "B7"),
    ],
)
def test_input_validation(inputs, cell):
    with pytest.raises(ValueError, match=cell):
        run(FIX / "pricing_rev1_original.xlsx", inputs)


def test_cached_values_not_used(tmp_path):
    src = FIX / "pricing_rev1_original.xlsx"
    p = tmp_path / "tampered.xlsx"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                import re

                text = data.decode()
                new, n = re.subn(
                    r'(<c r="B19"[^>]*>(?:(?!</c>).)*?<v>)[^<]*(</v>)', r"\g<1>1\g<2>",
                    text, flags=re.S,
                )
                assert n == 1
                data = new.encode()
            zout.writestr(item, data)
    assert load_workbook(p, data_only=True)["Pricing"]["B19"].value == 1
    res = run(p)
    assert res["B19"].value == F(5500) and res["B19"].defined is True
