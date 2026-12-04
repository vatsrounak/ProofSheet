"""Comparator-level tests for compare_with_calc (Requirements 9.3 to 9.5, 9.9, 9.10).

Calc output is simulated with openpyxl-written workbooks, so no LibreOffice is needed.
"""

from __future__ import annotations

import shutil
from fractions import Fraction
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from compiler.depgraph import build_graph, cone_of, parse_workbook
from compiler.replay import (
    REPORT_CELLS,
    CellComparison,
    CellEvaluation,
    ReplayResult,
    compare_with_calc,
    evaluate_at_witness,
)
from compiler.ruleset import load_ruleset
from compiler.workbook import ErrorValue, load_workbook_snapshot

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "fixtures"
RULESET = load_ruleset(FIX / "pricing_ruleset.json")
W = {"B4": 101, "B5": True, "B6": True}
F = Fraction
B24 = -100 / 149
GOOD = {"B18": 4500, "B19": 5500, "B20": 4500, "B21": 1120, "B22": 555500, "B24": B24}
WITNESS = Path("witness.xlsx")


def evals_for(path, inputs=W):
    wb = load_workbook_snapshot(Path(path), "Pricing")
    return evaluate_at_witness(wb, parse_workbook(wb), inputs, ruleset=RULESET)


def write_calc(tmp_path, values, name="calc.xlsx"):
    wb = Workbook()
    ws = wb.active
    ws.title = "Pricing"
    for cell, v in values.items():
        ws[cell] = v
    p = tmp_path / name
    wb.save(p)
    return p


def compare(evals, recalculated, cone=frozenset(), **kw):
    return compare_with_calc(evals, recalculated, "Pricing", cone, witness_path=WITNESS, **kw)


def ev(cell, value, defined=True):
    return CellEvaluation(cell, "available", value, defined, None)


def only(cell, value, calc_value, tmp_path, defined=True):
    """Compare a single synthetic evaluation against a single Calc value."""
    evals = {c: ev(c, F(0)) for c in REPORT_CELLS}
    evals[cell] = ev(cell, value, defined)
    path = write_calc(tmp_path, {c: 0 for c in REPORT_CELLS} | {cell: calc_value})
    return compare(evals, path).compared[cell]


@pytest.fixture(scope="module")
def original_evals():
    return evals_for(FIX / "pricing_rev1_original.xlsx")


def test_error_cell_roundtrips_as_error_value(tmp_path):
    p = write_calc(tmp_path, {"B24": "#DIV/0!"})
    cell = load_workbook_snapshot(p, "Pricing").cells["B24"]
    assert cell.formula is None and cell.literal == ErrorValue("#DIV/0!")


def test_all_match(tmp_path, original_evals):
    res = compare(original_evals, write_calc(tmp_path, GOOD))
    assert isinstance(res, ReplayResult)
    for cell, cc in res.compared.items():
        assert isinstance(cc, CellComparison)
        assert cc.outcome == "match" and cc.reason is None, cell
    assert res.mismatches == () and res.unavailable == () and res.cone_mismatches == ()
    assert res.calc_unavailable_reason is None


def test_structure(tmp_path, original_evals):
    p = write_calc(tmp_path, GOOD)
    res = compare(original_evals, p)
    assert tuple(res.compared) == REPORT_CELLS
    assert all(res.compared[c].cell == c for c in REPORT_CELLS)
    assert res.witness_path == WITNESS
    assert res.recalculated_path == p
    assert res.compared["B19"].evaluation is original_evals["B19"]


def test_mismatch_reason_has_both_values(tmp_path, original_evals):
    res = compare(original_evals, write_calc(tmp_path, GOOD | {"B19": 5501}))
    cc = res.compared["B19"]
    assert cc.outcome == "mismatch" and cc.calc_value == F(5501)
    assert "5500" in cc.reason and "5501" in cc.reason
    assert res.mismatches == ("B19",)
    assert all(res.compared[c].outcome == "match" for c in REPORT_CELLS if c != "B19")


@pytest.mark.parametrize("scale,outcome", [(0.9e-9, "match"), (-0.9e-9, "match"),
                                           (1.1e-9, "mismatch"), (-1.1e-9, "mismatch")])
def test_relative_tolerance_non_integer(tmp_path, scale, outcome):
    z = F(1, 3)
    cc = only("B24", z, (1 / 3) * (1 + scale), tmp_path)
    assert cc.outcome == outcome
    assert (cc.reason is None) == (outcome == "match")


def test_tolerance_on_real_b24(tmp_path, original_evals):
    z = B24
    res = compare(original_evals, write_calc(tmp_path, GOOD | {"B24": z * (1 + 0.9e-9)}))
    assert res.compared["B24"].outcome == "match"
    res = compare(original_evals, write_calc(tmp_path, GOOD | {"B24": z * (1 + 1.1e-9)}, "c2.xlsx"))
    assert res.compared["B24"].outcome == "mismatch"


def test_integer_requires_exact_equality(tmp_path):
    cc = only("B19", F(5500), 5500.0000001, tmp_path)
    assert cc.outcome == "mismatch"
    assert only("B19", F(5500), 5500.0, tmp_path).outcome == "match"


def test_bool_matches_bool(tmp_path):
    assert only("B22", True, True, tmp_path).outcome == "match"
    assert only("B22", True, False, tmp_path).outcome == "mismatch"


def test_bool_vs_numeric_no_coercion(tmp_path):
    assert only("B22", True, 1, tmp_path).outcome == "mismatch"
    assert only("B22", F(1), True, tmp_path).outcome == "mismatch"
    assert only("B22", False, 0, tmp_path).outcome == "mismatch"
    assert only("B22", F(0), False, tmp_path).outcome == "mismatch"


def test_undefined_matches_calc_error(tmp_path):
    evals = evals_for(FIX / "pricing_rev1_original.xlsx", {"B4": 250, "B5": False, "B6": False})
    assert evals["B24"].defined is False
    values = {c: float(evals[c].value) for c in REPORT_CELLS if c != "B24"}
    res = compare(evals, write_calc(tmp_path, values | {"B24": "#DIV/0!"}))
    cc = res.compared["B24"]
    assert cc.outcome == "match" and cc.reason is None
    assert cc.calc_value == ErrorValue("#DIV/0!")
    assert res.unavailable == () and res.mismatches == ()


def test_undefined_vs_absent_cell_is_calc_unavailable(tmp_path):
    evals = evals_for(FIX / "pricing_rev1_original.xlsx", {"B4": 250, "B5": False, "B6": False})
    values = {c: float(evals[c].value) for c in REPORT_CELLS if c != "B24"}
    res = compare(evals, write_calc(tmp_path, values))
    cc = res.compared["B24"]
    assert cc.outcome == "calc_unavailable" and cc.reason and cc.calc_value is None
    assert res.unavailable == ("B24",) and res.mismatches == ()


def test_undefined_vs_number_is_mismatch(tmp_path):
    cc = only("B24", None, 0, tmp_path, defined=False)
    assert cc.outcome == "mismatch" and cc.reason


def test_defined_vs_calc_error_is_mismatch(tmp_path, original_evals):
    res = compare(original_evals, write_calc(tmp_path, GOOD | {"B24": "#DIV/0!"}))
    cc = res.compared["B24"]
    assert cc.outcome == "mismatch" and "#DIV/0!" in cc.reason
    assert res.mismatches == ("B24",)


def test_calc_missing_with_custom_reason(original_evals):
    res = compare(original_evals, None, calc_unavailable_reason="soffice not found")
    assert res.recalculated_path is None
    assert res.calc_unavailable_reason == "soffice not found"
    for c in REPORT_CELLS:
        cc = res.compared[c]
        assert cc.outcome == "calc_unavailable" and cc.reason == "soffice not found"
        assert cc.calc_value is None
    assert res.unavailable == REPORT_CELLS and res.mismatches == ()


def test_calc_missing_default_reason(original_evals):
    res = compare(original_evals, None)
    assert res.calc_unavailable_reason
    for c in REPORT_CELLS:
        assert res.compared[c].outcome == "calc_unavailable"
        assert res.compared[c].reason == res.calc_unavailable_reason


def _garbage(tmp_path):
    p = tmp_path / "garbage.xlsx"
    p.write_bytes(b"not a zip at all")
    return p


def _wrong_sheet(tmp_path):
    wb = Workbook()
    wb.active.title = "Other"
    p = tmp_path / "other.xlsx"
    wb.save(p)
    return p


@pytest.mark.parametrize("make", [lambda t: t / "nope.xlsx", _garbage, _wrong_sheet],
                         ids=["missing-file", "garbage", "missing-sheet"])
def test_unreadable_recalculated_file(tmp_path, original_evals, make):
    p = make(tmp_path)
    res = compare(original_evals, p)
    assert res.recalculated_path == p
    assert "unreadable" in res.calc_unavailable_reason
    for c in REPORT_CELLS:
        cc = res.compared[c]
        assert cc.outcome == "calc_unavailable" and "unreadable" in cc.reason
    assert res.unavailable == REPORT_CELLS


def test_calc_unavailable_covers_all_cells_even_without_z3_evaluation():
    evals = {c: ev(c, F(1)) for c in REPORT_CELLS if c not in ("B22", "B24")}
    unsupported = CellEvaluation("B22", "unavailable", None, None, "unsupported ROUND")
    evals["B22"] = unsupported
    res = compare(evals, None, calc_unavailable_reason="soffice not found")
    assert res.recalculated_path is None
    for c in REPORT_CELLS:
        cc = res.compared[c]
        assert cc.outcome == "calc_unavailable" and cc.reason == "soffice not found", c
        assert cc.calc_value is None
    assert res.compared["B22"].evaluation is unsupported
    assert res.compared["B24"].evaluation is None  # missing evaluation
    assert res.unavailable == REPORT_CELLS
    assert res.mismatches == () and res.cone_mismatches == ()


def test_unreadable_file_keeps_z3_side_first(tmp_path):
    evals = {c: ev(c, F(1)) for c in REPORT_CELLS if c != "B22"}
    evals["B22"] = CellEvaluation("B22", "unavailable", None, None, "unsupported ROUND")
    res = compare(evals, tmp_path / "nope.xlsx")
    assert res.compared["B22"].outcome == "z3_unavailable"
    assert res.compared["B22"].reason == "unsupported ROUND"
    assert all(res.compared[c].outcome == "calc_unavailable" for c in REPORT_CELLS if c != "B22")


def test_readable_calc_unsupported_b22_is_z3_unavailable_others_compared(tmp_path, original_evals):
    evals = dict(original_evals)
    evals["B22"] = CellEvaluation("B22", "unavailable", None, None, "unsupported ROUND")
    res = compare(evals, write_calc(tmp_path, GOOD))
    assert res.compared["B22"].outcome == "z3_unavailable"
    assert all(res.compared[c].outcome == "match" for c in REPORT_CELLS if c != "B22")


def _date_format_calc(tmp_path, b21, name="dated.xlsx"):
    p = write_calc(tmp_path, GOOD | {"B21": b21}, name)
    wb = load_workbook(p)
    wb["Pricing"]["B21"].number_format = "yyyy-mm-dd"
    wb.save(p)
    # the trap: openpyxl reads this numeric cell back as a date
    assert not isinstance(load_workbook(p)["Pricing"]["B21"].value, (int, float))
    return p


def test_date_formatted_numeric_result_matches(tmp_path, original_evals):
    res = compare(original_evals, _date_format_calc(tmp_path, 1120), _policy_cone("B21"))
    cc = res.compared["B21"]
    assert cc.outcome == "match" and cc.in_policy_cone and cc.calc_value == F(1120)
    assert res.mismatches == () and res.cone_mismatches == ()


def test_date_formatted_numeric_result_mismatch_reports_numbers(tmp_path, original_evals):
    res = compare(original_evals, _date_format_calc(tmp_path, 1121), _policy_cone("B21"))
    cc = res.compared["B21"]
    assert cc.outcome == "mismatch" and "1120" in cc.reason and "1121" in cc.reason
    assert res.cone_mismatches == ("B21",)


def test_stored_value_types_from_xml(tmp_path):
    from compiler.replay import _read_stored_values

    wb = Workbook()
    ws = wb.active
    ws.title = "Pricing"
    ws["B18"] = True
    ws["B19"] = "#DIV/0!"  # openpyxl writes this as an error cell
    ws["B20"] = 0.001
    ws["B21"] = "text"
    ws["B22"] = None
    p = tmp_path / "t.xlsx"
    wb.save(p)
    got = _read_stored_values(p, "Pricing", REPORT_CELLS)
    assert got["B18"] is True
    assert got["B19"] == ErrorValue("#DIV/0!")
    assert got["B20"] == F("0.001")
    assert got["B21"] == "text"
    assert got["B22"] is None and got["B24"] is None
    with pytest.raises(ValueError):
        _read_stored_values(p, "Other", REPORT_CELLS)


def test_unavailable_b22(tmp_path):
    p = tmp_path / "rev3.xlsx"
    shutil.copyfile(FIX / "pricing_rev3_repaired.xlsx", p)
    wb = load_workbook(p)
    wb["Pricing"]["B22"] = "=ROUND(B19*B4,0)"
    wb.save(p)
    evals = evals_for(p)
    calc = write_calc(tmp_path, {"B18": 4500, "B19": 6105, "B20": 3895, "B21": 2000,
                                 "B22": 616605, "B24": B24})
    res = compare(evals, calc)
    cc = res.compared["B22"]
    assert cc.outcome == "z3_unavailable" and cc.reason and "ROUND" in cc.reason
    assert res.unavailable == ("B22",)
    for c in ("B18", "B19", "B20", "B21", "B24"):
        assert res.compared[c].outcome == "match", c
    assert res.mismatches == ()


def _policy_cone(policy_target):
    wb = load_workbook_snapshot(FIX / "pricing_rev1_original.xlsx", "Pricing")
    graph = build_graph(wb, parse_workbook(wb))
    inputs = frozenset(s.cell for s in RULESET.inputs)
    pol = next(p for p in RULESET.policies if p.target == policy_target)
    cells = set(cone_of(graph, pol.target, inputs).order)
    if pol.threshold_cell:
        cells |= set(cone_of(graph, pol.threshold_cell, inputs).order)
    return frozenset(cells)


def test_same_b21_mismatch_depends_on_policy_cone(tmp_path, original_evals):
    calc = write_calc(tmp_path, GOOD | {"B21": 1121})
    margin = _policy_cone("B21")
    discount = _policy_cone("B20")
    assert "B21" in margin and "B21" not in discount

    res = compare(original_evals, calc, margin)
    cc = res.compared["B21"]
    assert cc.outcome == "mismatch" and cc.in_policy_cone is True
    assert res.mismatches == ("B21",) and res.cone_mismatches == ("B21",)

    res = compare(original_evals, calc, discount)
    cc = res.compared["B21"]
    assert cc.outcome == "mismatch" and cc.in_policy_cone is False
    assert res.mismatches == ("B21",) and res.cone_mismatches == ()
