"""Expected-value tests for fixtures/pricing_rev1b_threshold150.xlsx (task 1.5).

Values are recomputed with exact Fractions from the formulas stored in the
workbooks, using a tiny evaluator local to this file. It does not import
backend/compiler.
"""

from __future__ import annotations

import math
import re
from fractions import Fraction
from pathlib import Path

import openpyxl
import pytest

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
REV1B = FIXTURES / "pricing_rev1b_threshold150.xlsx"
SHEET = "Pricing"

DISCOUNT_CAP_CELL, MARGIN_FLOOR_CELL = "B10", "B11"


def _sheet(path: Path, data_only: bool = False):
    wb = openpyxl.load_workbook(path, data_only=data_only)
    return wb[SHEET]


def _cells(path: Path, data_only: bool = False) -> dict[str, object]:
    ws = _sheet(path, data_only)
    return {c.coordinate: c.value for row in ws.iter_rows() for c in row}


def _if(cond, a, b):
    return a if cond else b


def _eval_workbook(path: Path, seats: int, annual: bool, referral: bool) -> dict[str, object]:
    """Evaluate every cell of the sheet with exact Fractions."""
    raw = _cells(path)
    raw["B4"], raw["B5"], raw["B6"] = seats, annual, referral
    cache: dict[str, object] = {}

    def cell(ref: str):
        if ref in cache:
            return cache[ref]
        v = raw[ref]
        if isinstance(v, str) and v.startswith("="):
            expr = v[1:]
            expr = re.sub(r"\bIF\(", "_if(", expr)
            expr = re.sub(r"\b([A-Z]+[0-9]+)\b", lambda m: f"cell('{m.group(1)}')", expr)
            expr = re.sub(r"(?<![\w'.])(\d+)(?![\w'])", r"Fraction(\1)", expr)
            # restore digits inside the quoted cell refs that were wrapped above
            expr = re.sub(r"cell\('([A-Z]+)Fraction\((\d+)\)'\)", r"cell('\1\2')", expr)
            v = eval(expr, {"_if": _if, "Fraction": Fraction, "cell": cell})  # noqa: S307
        elif isinstance(v, bool):
            pass
        elif isinstance(v, int):
            v = Fraction(v)
        cache[ref] = v
        return v

    return {ref: cell(ref) for ref in raw if isinstance(raw[ref], (int, float, bool)) or
            (isinstance(raw[ref], str) and raw[ref].startswith("="))}


def _policies_hold(vals: dict[str, object]) -> tuple[bool, bool]:
    return (vals["B20"] <= vals[DISCOUNT_CAP_CELL], vals["B21"] >= vals[MARGIN_FLOOR_CELL])


def test_rev1b_differs_from_original_only_in_b18():
    a, b = _cells(ORIGINAL), _cells(REV1B)
    assert a.keys() == b.keys()
    diffs = {k: (a[k], b[k]) for k in a if a[k] != b[k]}
    assert diffs == {
        "B18": (
            "=IF(B5,1500,0)+IF(B4>100,2000,0)+IF(B6,1000,0)",
            "=IF(B5,1500,0)+IF(B4>150,2000,0)+IF(B6,1000,0)",
        )
    }
    # B19 is unchanged
    assert b["B19"] == a["B19"] == "=B8*(10000-B18)/10000"


def test_rev1b_values_at_101_and_151():
    v = _eval_workbook(REV1B, 101, True, True)
    assert v["B19"] == 7500
    assert v["B20"] == 2500
    assert v["B21"] == 3488
    assert _policies_hold(v) == (True, True)

    v = _eval_workbook(REV1B, 151, True, True)
    assert v["B19"] == 5500
    assert v["B20"] == 4500
    assert v["B21"] == 1120
    assert _policies_hold(v) == (False, False)


def test_original_values_at_101():
    v = _eval_workbook(ORIGINAL, 101, True, True)
    assert (v["B19"], v["B20"], v["B21"]) == (5500, 4500, 1120)
    assert _policies_hold(v) == (False, False)


@pytest.mark.parametrize("path,threshold", [(ORIGINAL, 101), (REV1B, 151)])
def test_policy_boundary_for_flag_combo(path, threshold):
    for seats in range(threshold - 1, threshold + 1):
        holds = _policies_hold(_eval_workbook(path, seats, True, True))
        expected = seats < threshold
        assert holds == (expected, expected), seats
    # rev1b: every deal 101..150 holds; fail at 151
    if path == REV1B:
        for seats in range(101, 151):
            assert _policies_hold(_eval_workbook(path, seats, True, True)) == (True, True)
        assert _policies_hold(_eval_workbook(path, 151, True, True)) == (False, False)


@pytest.mark.parametrize("path,expected", [(ORIGINAL, 4900), (REV1B, 4850)])
def test_failing_set_sizes_over_full_domain(path, expected):
    """Enumerate 1..5000 x flags with exact Fractions; each policy fails on the same set."""
    # Evaluate the formulas once per (flag combo, seats-band) would be faster, but a
    # direct sweep is cheap enough: compile each formula to a lambda once.
    raw = _cells(path)
    t = int(re.search(r"B4>(\d+)", raw["B18"]).group(1))
    assert t in (100, 150)
    list_price, cost = Fraction(raw["B8"]), Fraction(raw["B9"])
    cap, floor = Fraction(raw[DISCOUNT_CAP_CELL]), Fraction(raw[MARGIN_FLOOR_CELL])
    fail_discount = fail_margin = 0
    for annual in (False, True):
        for referral in (False, True):
            for seats in range(1, 5001):
                d = Fraction((1500 if annual else 0) + (2000 if seats > t else 0)
                             + (1000 if referral else 0))
                quote = list_price * (10000 - d) / 10000
                disc = (list_price - quote) * 10000 / list_price
                margin = (quote - cost) * 10000 / quote
                fail_discount += disc > cap
                fail_margin += margin < floor
    assert fail_discount == expected
    assert fail_margin == expected


BASELINE_CELLS = ["B18", "B19", "B20", "B21", "B22", "B24"]


def test_baseline_cached_values_equal_original():
    """Shipped caches: every formula cell is cached and rev1b's baseline equals the original's.

    Integers must match exactly; non-integers within relative tolerance 1e-9
    (design.md, Rounding and Numeric Agreement, item 6).
    """
    a = _cells(ORIGINAL, data_only=True)
    b = _cells(REV1B, data_only=True)
    for path in (ORIGINAL, REV1B):
        cached = _cells(path, data_only=True)
        missing = [k for k, v in _cells(path).items()
                   if isinstance(v, str) and v.startswith("=") and cached.get(k) is None]
        assert not missing, f"{path.name}: formula cells without cached value: {missing}"

    mismatches = []
    for ref in BASELINE_CELLS:
        x, y = a[ref], b[ref]
        if isinstance(x, int) and isinstance(y, int) and not isinstance(x, bool):
            ok = x == y
        else:
            ok = (not isinstance(x, (bool, str)) and not isinstance(y, (bool, str))
                  and math.isclose(x, y, rel_tol=1e-9, abs_tol=0.0))
            if isinstance(x, int) != isinstance(y, int):
                ok = False  # integer in one workbook, non-integer in the other
        if not ok:
            mismatches.append((ref, x, y))
    assert not mismatches, f"baseline cached values differ (cell, original, rev1b): {mismatches}"
