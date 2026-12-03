"""Fixture tests (task 1.4). Reads fixtures/ with openpyxl and raw sheet XML only; no backend.compiler imports.

Requirements 1.2, 1.4, 1.5, 1.6. The shipped workbooks must carry LibreOffice formula caches,
so missing caches FAIL. Only the regeneration test (marked `integration`) skips, and only when
soffice cannot be found (PROOFSHEET_SOFFICE, then PATH). Cached values are never computed here
except as Fraction hand calculations from the workbook's own literals.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import zipfile
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as ET

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "fixtures"
SHEET = "Pricing"

B18_ORIGINAL = "=IF(B5,1500,0)+IF(B4>100,2000,0)+IF(B6,1000,0)"
B18_T150 = "=IF(B5,1500,0)+IF(B4>150,2000,0)+IF(B6,1000,0)"
B19_REV1 = "=B8*(10000-B18)/10000"
B19_REV2 = "=B8*(10000-MIN(B18,B10))/10000"
B19_REV3 = "=MAX(B8*(10000-MIN(B18,B10))/10000,B9*10000/(10000-B11))"
B24_UNGUARDED = "=100/(B4-250)"
B24_GUARDED = "=IF(B4=250,0,100/(B4-250))"

LABELS = {
    "A4": "Seats",
    "A5": "Annual billing",
    "A6": "Referral",
    "A8": "List price (cents)",
    "A9": "Cost per seat (cents)",
    "A10": "Discount cap (bp)",
    "A11": "Margin floor (bp)",
    "A18": "Total discount (bp)",
    "A19": "Quoted price per seat (cents)",
    "A20": "Effective discount (bp)",
    "A21": "Gross margin (bp)",
    "A22": "Total price (cents)",
    "A24": "Division check",
}
LITERALS = {"B4": 50, "B5": False, "B6": False, "B8": 10000, "B9": 4884, "B10": 4000, "B11": 2000}
COMMON_FORMULAS = {
    "B20": "=(B8-B19)*10000/B8",
    "B21": "=(B19-B9)*10000/B19",
    "B22": "=B19*B4",
}

# file -> (B18, B19, B24)
EXPECTED: dict[str, tuple[str, str, str]] = {
    "pricing_rev1_original.xlsx": (B18_ORIGINAL, B19_REV1, B24_UNGUARDED),
    "pricing_rev2_cap_only.xlsx": (B18_ORIGINAL, B19_REV2, B24_UNGUARDED),
    "pricing_rev3_repaired.xlsx": (B18_ORIGINAL, B19_REV3, B24_UNGUARDED),
    "pricing_rev3_guarded.xlsx": (B18_ORIGINAL, B19_REV3, B24_GUARDED),
    "pricing_unsupported.xlsx": (B18_ORIGINAL, "=ROUND(" + B19_REV3[1:] + ",0)", B24_UNGUARDED),
    "pricing_circular.xlsx": (B18_ORIGINAL + "+B19*0", B19_REV3, B24_UNGUARDED),
    "pricing_rev1b_threshold150.xlsx": (B18_T150, B19_REV1, B24_UNGUARDED),
}

BASELINE_CACHED = {"B18": 0, "B19": 10000, "B20": 0, "B21": 5116, "B22": 500000, "B24": -0.5}
# The circular workbook is checked separately: B18-B22 are cached as error values.
CACHED_FILES = [n for n in EXPECTED if n != "pricing_circular.xlsx"]
ALL_FILES = list(EXPECTED)
EXCEL_ERRORS = {"#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A"}
SHEET_PART = "xl/worksheets/sheet1.xml"
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
INFO = FIXTURES / "fixture_cache_info.json"


def _cells(path: Path, data_only: bool = False) -> dict[str, object]:
    wb = openpyxl.load_workbook(path, data_only=data_only)
    assert wb.sheetnames == [SHEET]
    return {c.coordinate: c.value for row in wb[SHEET].iter_rows() for c in row if c.value is not None}


def find_soffice() -> str | None:
    env = os.environ.get("PROOFSHEET_SOFFICE")
    if env:
        return env if (Path(env).is_file() or shutil.which(env)) else None
    return shutil.which("soffice") or shutil.which("libreoffice")


def _require_soffice() -> str:
    soffice = find_soffice()
    if soffice is None:
        pytest.skip("LibreOffice unavailable: set PROOFSHEET_SOFFICE or put soffice/libreoffice on PATH")
    return soffice


def _raw_cells(path: Path) -> dict[str, dict[str, object]]:
    """Raw sheet XML per cell: {ref: {"t": type attr or None, "f": formula text or None, "v": <v> text or None}}."""
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read(SHEET_PART))
    out: dict[str, dict[str, object]] = {}
    for c in root.iter(f"{NS}c"):
        f, v = c.find(f"{NS}f"), c.find(f"{NS}v")
        out[c.get("r")] = {
            "t": c.get("t"),
            "f": None if f is None else (f.text or ""),
            "v": None if v is None else v.text,
        }
    return out


def _agrees(actual: Fraction, expected: Fraction) -> bool:
    """Integer expectation: exact equality. Otherwise relative tolerance 1e-9 (design.md item 6, Req 9.4)."""
    if expected.denominator == 1:
        return actual == expected
    return abs(actual - expected) <= Fraction(1, 10**9) * abs(expected)


def _cached_number(raw: dict[str, object], name: str, ref: str) -> Fraction:
    assert raw["t"] in (None, "n"), f"{name} {ref}: cached value is not numeric (t={raw['t']!r}, v={raw['v']!r})"
    assert raw["v"] not in (None, ""), f"{name} {ref}: no cached value"
    return Fraction(str(raw["v"]))


# ---- exact formulas and literals (Requirements 1.2, 1.3) ----------------------------


@pytest.mark.parametrize("name", list(EXPECTED))
def test_workbook_cells_are_exact(name: str) -> None:
    b18, b19, b24 = EXPECTED[name]
    expected = {**LABELS, **LITERALS, **COMMON_FORMULAS, "B18": b18, "B19": b19, "B24": b24}
    assert _cells(FIXTURES / name) == expected


def test_literal_types_are_exact() -> None:
    ws = openpyxl.load_workbook(FIXTURES / "pricing_rev1_original.xlsx")[SHEET]
    assert type(ws["B4"].value) is int
    assert ws["B5"].value is False and ws["B6"].value is False
    for ref in ("B8", "B9", "B10", "B11"):
        assert type(ws[ref].value) is int


def test_rev1b_differs_from_original_only_in_b18() -> None:
    a = _cells(FIXTURES / "pricing_rev1_original.xlsx")
    b = _cells(FIXTURES / "pricing_rev1b_threshold150.xlsx")
    assert {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)} == {"B18"}


# ---- hand calculation with Fraction (Requirement 1.5) -------------------------------


def _hand_quote(
    b19_kind: str, seats: int, annual: bool, referral: bool, lit: dict[str, object], threshold: int = 100
) -> Fraction:
    """Hand calculation of B19 from the workbook's own literals, independent of formula parsing."""
    list_p, cost, cap, floor = (Fraction(lit[k]) for k in ("B8", "B9", "B10", "B11"))
    raw = Fraction(1500 if annual else 0) + (2000 if seats > threshold else 0) + (1000 if referral else 0)
    if b19_kind == "rev1":
        disc = raw
    else:
        disc = min(raw, cap)
    quote = list_p * (10000 - disc) / 10000
    if b19_kind == "rev3":
        quote = max(quote, cost * 10000 / (10000 - floor))
    return quote


def _margin_bp(quote: Fraction, cost: Fraction) -> Fraction:
    return (quote - cost) * 10000 / quote


@pytest.mark.parametrize(
    "name, kind, quote, margin",
    [
        ("pricing_rev1_original.xlsx", "rev1", 5500, 1120),
        ("pricing_rev2_cap_only.xlsx", "rev2", 6000, 1860),
        ("pricing_rev3_repaired.xlsx", "rev3", 6105, 2000),
    ],
)
def test_witness_101_annual_referral_hand_calculation(name: str, kind: str, quote: int, margin: int) -> None:
    lit = {k: v for k, v in _cells(FIXTURES / name).items() if k in LITERALS}
    q = _hand_quote(kind, 101, True, True, lit)
    assert q == Fraction(quote)
    assert _margin_bp(q, Fraction(lit["B9"])) == Fraction(margin)  # exact, no rounding


# ---- shipped caches (Requirements 1.4, 9.4): missing caches fail, never skip ----------

_KIND = {
    "pricing_rev1_original.xlsx": ("rev1", 100),
    "pricing_rev1b_threshold150.xlsx": ("rev1", 150),
    "pricing_rev2_cap_only.xlsx": ("rev2", 100),
    "pricing_rev3_repaired.xlsx": ("rev3", 100),
    "pricing_rev3_guarded.xlsx": ("rev3", 100),
    "pricing_unsupported.xlsx": ("rev3", 100),  # ROUND(x,0) of an integer quote
}


def _hand_baseline(name: str) -> dict[str, Fraction]:
    """Baseline (B4=50, FALSE, FALSE) values by Fraction hand calculation from the workbook's own literals."""
    lit = _cells(FIXTURES / name)
    kind, threshold = _KIND[name]
    seats, annual, referral = lit["B4"], lit["B5"], lit["B6"]
    list_p, cost = Fraction(lit["B8"]), Fraction(lit["B9"])
    disc = Fraction(1500 if annual else 0) + (2000 if seats > threshold else 0) + (1000 if referral else 0)
    quote = _hand_quote(kind, seats, annual, referral, lit, threshold)
    return {
        "B18": disc,
        "B19": quote,
        "B20": (list_p - quote) * 10000 / list_p,
        "B21": (quote - cost) * 10000 / quote,
        "B22": quote * seats,
        "B24": Fraction(100, seats - 250),
    }


@pytest.mark.parametrize("name", ALL_FILES)
def test_every_formula_cell_has_a_cached_value(name: str) -> None:
    raw = _raw_cells(FIXTURES / name)
    formula_cells = {ref: c for ref, c in raw.items() if c["f"] is not None}
    assert formula_cells, f"{name}: no formula cells found"
    for ref, c in sorted(formula_cells.items()):
        assert c["v"] not in (None, ""), f"{name} {ref}: formula cell has no cached value"
    cached = _cells(FIXTURES / name, data_only=True)
    for ref in sorted(formula_cells):
        assert cached.get(ref) is not None, f"{name} {ref}: openpyxl sees no cached value"


@pytest.mark.parametrize("name", CACHED_FILES)
def test_cached_baseline_values(name: str) -> None:
    raw = _raw_cells(FIXTURES / name)
    expected = _hand_baseline(name)
    # the hand calculation must itself match the spec's stated baseline
    assert {k: float(v) for k, v in expected.items()} == {k: float(v) for k, v in BASELINE_CACHED.items()}
    for ref, want in expected.items():
        got = _cached_number(raw[ref], name, ref)
        assert _agrees(got, want), f"{name} {ref}: cached {got} != expected {want}"
        assert _agrees(got, Fraction(BASELINE_CACHED[ref])), f"{name} {ref}: cached {got} != {BASELINE_CACHED[ref]}"


def test_circular_cached_values_are_errors() -> None:
    name = "pricing_circular.xlsx"
    raw = _raw_cells(FIXTURES / name)
    for ref in ("B18", "B19", "B20", "B21", "B22"):
        assert raw[ref]["t"] == "e", f"{name} {ref}: expected error-typed cache, got t={raw[ref]['t']!r}"
        assert raw[ref]["v"] in EXCEL_ERRORS, f"{name} {ref}: {raw[ref]['v']!r} is not an Excel error"
    got = _cached_number(raw["B24"], name, "B24")
    assert _agrees(got, Fraction(-1, 2)), f"{name} B24: cached {got} != -0.5"


@pytest.mark.parametrize("name", ALL_FILES)
def test_boolean_inputs_are_raw_boolean_literals(name: str) -> None:
    raw = _raw_cells(FIXTURES / name)
    for ref in ("B5", "B6"):
        c = raw[ref]
        assert c["t"] == "b" and c["v"] == "0" and c["f"] is None, f"{name} {ref}: {c}"
    ws = openpyxl.load_workbook(FIXTURES / name)[SHEET]
    for ref in ("B5", "B6"):
        assert type(ws[ref].value) is bool and ws[ref].value is False, f"{name} {ref}"


@pytest.mark.parametrize("name", ALL_FILES)
def test_b19_and_b21_have_formula_and_cached_value(name: str) -> None:
    raw = _raw_cells(FIXTURES / name)
    for ref in ("B19", "B21"):
        assert raw[ref]["f"], f"{name} {ref}: no <f> in raw XML"
        assert raw[ref]["v"] not in (None, ""), f"{name} {ref}: no <v> in raw XML"


def test_libreoffice_version_is_recorded(record_property: pytest.RecordProperty) -> None:
    version = json.loads(INFO.read_text(encoding="utf-8")).get("libreoffice_version")
    assert isinstance(version, str) and version.strip(), "libreoffice_version missing or empty"
    assert "/" not in version and "\\" not in version, "version string must not contain a filesystem path"
    record_property("libreoffice_version", version)
    print(f"\nFixture caches generated by LibreOffice: {version}")


# ---- regeneration reproduces committed contents (Requirement 1.6) -------------------


def _assert_same_cached(new: dict[str, dict[str, object]], old: dict[str, dict[str, object]], name: str) -> None:
    for ref, o in old.items():
        if o["f"] is None:
            continue
        n = new[ref]
        assert n["t"] == o["t"], f"{name} {ref}: cached type {n['t']!r} != committed {o['t']!r}"
        if o["t"] in (None, "n"):
            assert _agrees(Fraction(str(n["v"])), Fraction(str(o["v"]))), (
                f"{name} {ref}: cached {n['v']} != committed {o['v']}"
            )
        else:
            assert n["v"] == o["v"], f"{name} {ref}: cached {n['v']!r} != committed {o['v']!r}"


@pytest.mark.integration
def test_regenerating_fixtures_reproduces_committed_contents(tmp_path: Path) -> None:
    soffice = _require_soffice()
    spec = importlib.util.spec_from_file_location("build_fixtures", FIXTURES / "build_fixtures.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    old = os.environ.get("PROOFSHEET_SOFFICE")
    os.environ["PROOFSHEET_SOFFICE"] = soffice
    try:
        rc = mod.main(["--out-dir", str(tmp_path)])
    finally:
        if old is None:
            os.environ.pop("PROOFSHEET_SOFFICE", None)
        else:
            os.environ["PROOFSHEET_SOFFICE"] = old
    assert rc == 0
    for name in EXPECTED:
        assert (tmp_path / name).is_file(), name
        assert _cells(tmp_path / name) == _cells(FIXTURES / name), f"formulas/literals differ: {name}"
        new_raw, old_raw = _raw_cells(tmp_path / name), _raw_cells(FIXTURES / name)
        assert {r: c["f"] for r, c in new_raw.items()} == {r: c["f"] for r, c in old_raw.items()}, (
            f"raw formulas differ: {name}"
        )
        _assert_same_cached(new_raw, old_raw, name)
