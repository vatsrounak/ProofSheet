"""Verdict matrix on the real fixtures (task 5.5).

Requirements 6.1, 6.3, 6.4, 7.1, 7.2, 8.1, 8.2, 8.4, 8.5, 11.9.
Exact values are Fractions in cents and basis points. Display strings are derived
here with Decimal half-up, because display.py does not exist yet.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path

import openpyxl
import pytest
import z3

from backend.compiler.depgraph import build_graph, cone_of, parse_workbook
from backend.compiler.ruleset import load_ruleset
from backend.compiler.verify import verify_all, verify_defined, verify_policy, verify_preserved
from backend.compiler.workbook import load_workbook_snapshot
from backend.compiler.z3_compile import compile_cone, evaluate_at

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
CAP_ONLY = FIXTURES / "pricing_rev2_cap_only.xlsx"
REPAIRED = FIXTURES / "pricing_rev3_repaired.xlsx"
GUARDED = FIXTURES / "pricing_rev3_guarded.xlsx"
REV1B = FIXTURES / "pricing_rev1b_threshold150.xlsx"

RULESET = load_ruleset(FIXTURES / "pricing_ruleset.json")
POLICY = {p.id: p for p in RULESET.policies}
DISCOUNT, MARGIN = POLICY["discount_cap"], POLICY["margin_floor"]
DEFINED = RULESET.checks[0]
DOMAIN = "B4 in [1, 5000]; B5 in {FALSE, TRUE}; B6 in {FALSE, TRUE}"

VIOLATION = "Violation found"
VERIFIED = "Verified for the stated inputs"


def load(path):
    return load_workbook_snapshot(path, "Pricing")


def money(cents) -> str:
    return str((Decimal(cents.numerator) / Decimal(cents.denominator) / 100).quantize(Decimal("0.01"), ROUND_HALF_UP))


def pct(bp) -> str:
    return str((Decimal(bp.numerator) / Decimal(bp.denominator) / 100).quantize(Decimal("0.1"), ROUND_HALF_UP))


def value_at(wb, cell, inputs):
    asts = parse_workbook(wb)
    graph = build_graph(wb, asts)
    cone = cone_of(graph, cell, frozenset(i.cell for i in RULESET.inputs))
    compiled = compile_cone(wb, asts, cone, RULESET.inputs, namespace="matrix")
    return evaluate_at(compiled, cell, inputs)


def check_common(r, path):
    assert r.workbook_sha256 == load(path).sha256
    assert r.domain_text == DOMAIN
    if r.verdict == VERIFIED:
        assert r.smtlib_proof
        assert r.witness is None
        s = z3.Solver()
        s.from_string(r.smtlib_proof)
        assert s.check() == z3.unsat


def assert_witness(w, inputs, kind="policy_false"):
    assert w.inputs == inputs
    assert [type(v) for v in w.inputs.values()] == [int, bool, bool][: len(inputs)]
    assert w.minimal is True and w.minimality_reason is None
    assert w.violation_kind == kind


def assert_below(w, bound):
    assert w.smtlib_below is not None
    assert f"(<= B4 {bound})" in w.smtlib_below
    s = z3.Solver()
    s.from_string(w.smtlib_below)
    assert s.check() == z3.unsat


def display(path, w):
    wb = load(path)
    v = {c: value_at(wb, c, w.inputs) for c in ("B19", "B20", "B21")}
    return money(v["B19"]), pct(v["B20"]), pct(v["B21"])


def assert_cells(w, path, b19, b20, b21):
    """Witness cells hold only the checked cone, so every cell is also replayed
    exactly at the witness inputs with evaluate_at."""
    wb = load(path)
    for cell, want in (("B19", b19), ("B20", b20), ("B21", b21)):
        assert value_at(wb, cell, w.inputs) == Fraction(want)
        if cell in w.cells:
            assert w.cells[cell] == Fraction(want)


# ---- original (6.3) ----

@pytest.mark.parametrize("policy", [DISCOUNT, MARGIN], ids=lambda p: p.id)
def test_original_both_policies_violated_at_101(policy):
    r = verify_policy(load(ORIGINAL), RULESET, policy)
    assert r.verdict == VIOLATION
    check_common(r, ORIGINAL)
    w = r.witness
    assert_witness(w, {"B4": 101, "B5": True, "B6": True})
    assert_below(w, 100)
    assert_cells(w, ORIGINAL, 5500, 4500, 1120)
    assert display(ORIGINAL, w) == ("55.00", "45.0", "11.2")


# ---- cap-only (6.4) ----

def test_cap_only_discount_verified():
    r = verify_policy(load(CAP_ONLY), RULESET, DISCOUNT)
    assert r.verdict == VERIFIED
    check_common(r, CAP_ONLY)


def test_cap_only_margin_violated_at_101():
    r = verify_policy(load(CAP_ONLY), RULESET, MARGIN)
    assert r.verdict == VIOLATION
    check_common(r, CAP_ONLY)
    w = r.witness
    assert_witness(w, {"B4": 101, "B5": True, "B6": True})
    assert_below(w, 100)
    assert_cells(w, CAP_ONLY, 6000, 4000, 1860)
    assert display(CAP_ONLY, w) == ("60.00", "40.0", "18.6")


# ---- repaired (8.1, 8.2) ----

@pytest.mark.parametrize("policy", [DISCOUNT, MARGIN], ids=lambda p: p.id)
def test_repaired_both_policies_verified(policy):
    r = verify_policy(load(REPAIRED), RULESET, policy)
    assert r.verdict == VERIFIED
    check_common(r, REPAIRED)


def test_repaired_values_at_original_witness():
    wb = load(REPAIRED)
    at = {"B4": 101, "B5": True, "B6": True}
    quote, margin = value_at(wb, "B19", at), value_at(wb, "B21", at)
    assert quote == Fraction(6105) and margin == Fraction(2000)
    assert value_at(wb, "B20", at) == Fraction(3895)
    assert money(quote) == "61.05" and pct(margin) == "20.0"


# ---- threshold 150 (rev1b) ----

@pytest.mark.parametrize("policy", [DISCOUNT, MARGIN], ids=lambda p: p.id)
def test_rev1b_both_policies_violated_at_151(policy):
    r = verify_policy(load(REV1B), RULESET, policy)
    assert r.verdict == VIOLATION
    check_common(r, REV1B)
    w = r.witness
    assert_witness(w, {"B4": 151, "B5": True, "B6": True})
    assert_below(w, 150)
    assert_cells(w, REV1B, 5500, 4500, 1120)


# ---- B24 division (7.1, 7.2) ----

def test_b24_unguarded_violation_at_250():
    r = verify_defined(load(ORIGINAL), RULESET, DEFINED)
    assert r.verdict == VIOLATION
    check_common(r, ORIGINAL)
    w = r.witness
    assert_witness(w, {"B4": 250, "B5": False, "B6": False}, kind="target_undefined")
    assert w.undefined_cell == "B24" and r.affected_cell == "B24"
    assert w.cells["B24"] is None
    assert_below(w, 249)


def test_b24_guarded_verified():
    r = verify_defined(load(GUARDED), RULESET, DEFINED)
    assert r.verdict == VERIFIED
    check_common(r, GUARDED)


# ---- preservation (8.4, 8.5) ----

@pytest.mark.parametrize("cand", [REPAIRED, CAP_ONLY], ids=lambda p: p.name)
def test_preservation_verified(cand):
    b, c = load(ORIGINAL), load(cand)
    r = verify_preserved(b, c, RULESET)
    assert r.verdict == VERIFIED
    assert r.smtlib_proof and r.witness is None
    assert (r.baseline_sha256, r.baseline_name) == (b.sha256, ORIGINAL.name)
    assert (r.workbook_sha256, r.workbook_name) == (c.sha256, cand.name)
    assert r.domain_text == DOMAIN
    s = z3.Solver()
    s.from_string(r.smtlib_proof)
    assert s.check() == z3.unsat


def test_preservation_detects_repriced_compliant_deal(tmp_path):
    wbk = openpyxl.load_workbook(ORIGINAL)
    wbk["Pricing"]["B19"] = "=B8*(10000-B18)/10000+IF(B4=50,1,0)"
    p = tmp_path / "reprice.xlsx"
    wbk.save(p)
    b, c = load(ORIGINAL), load(p)
    r = verify_preserved(b, c, RULESET)
    assert r.verdict == VIOLATION
    assert (r.baseline_sha256, r.baseline_name) == (b.sha256, ORIGINAL.name)
    assert (r.workbook_sha256, r.workbook_name) == (c.sha256, "reprice.xlsx")
    w = r.witness
    assert_witness(w, {"B4": 50, "B5": False, "B6": False}, kind="quote_changed")
    assert w.baseline_quote == Fraction(10000) and w.candidate_quote == Fraction(10001)
    assert w.cells["baseline!B19"] == Fraction(10000)
    assert w.cells["candidate!B19"] == Fraction(10001)
    assert_below(w, 49)


# ---- verify_all matrix per design "Expected verdict matrix" ----

V, X = VERIFIED, VIOLATION
MATRIX = [
    (ORIGINAL, (X, X, X), (101, True, True), (250, False, False)),
    (CAP_ONLY, (V, X, X), (101, True, True), (250, False, False)),
    (REPAIRED, (V, V, X), None, (250, False, False)),
    (GUARDED, (V, V, V), None, None),
    (REV1B, (X, X, X), (151, True, True), (250, False, False)),
]


@pytest.mark.parametrize("path,verdicts,policy_witness,div_witness", MATRIX, ids=lambda v: v.name if isinstance(v, Path) else None)
def test_verify_all_matrix(path, verdicts, policy_witness, div_witness):
    results = verify_all(load(path), RULESET)
    assert [r.check_id for r in results] == ["discount_cap", "margin_floor", "no_div_error_B24"]
    assert tuple(r.verdict for r in results) == verdicts
    for r in results:
        check_common(r, path)
    for r, v in zip(results[:2], verdicts[:2]):
        if v == X:
            assert tuple(r.witness.inputs.values()) == policy_witness
            assert r.witness.minimal is True
    if div_witness is not None:
        assert tuple(results[2].witness.inputs.values()) == div_witness
        assert results[2].witness.violation_kind == "target_undefined"
