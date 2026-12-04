"""Tests for verify_preserved and verify_all (task 5.4). Requirement 8.3 to 8.5."""
from __future__ import annotations

import dataclasses
from fractions import Fraction
from pathlib import Path

import openpyxl
import pytest
import z3

from backend.compiler import verify as verify_mod
from backend.compiler.ruleset import load_ruleset
from backend.compiler.verify import verify_all, verify_preserved
from backend.compiler.workbook import load_workbook_snapshot

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
CAP_ONLY = FIXTURES / "pricing_rev2_cap_only.xlsx"
REPAIRED = FIXTURES / "pricing_rev3_repaired.xlsx"
UNSUPPORTED = FIXTURES / "pricing_unsupported.xlsx"
CIRCULAR = FIXTURES / "pricing_circular.xlsx"
RULESET = load_ruleset(FIXTURES / "pricing_ruleset.json")
QUOTE = "=B8*(10000-B18)/10000"


def load(path):
    return load_workbook_snapshot(path, "Pricing")


def edit(tmp_path, name, changes):
    wb = openpyxl.load_workbook(ORIGINAL)
    ws = wb["Pricing"]
    for k, v in changes.items():
        ws[k] = v
    p = tmp_path / name
    wb.save(p)
    return p


def sat_text(text):
    s = z3.Solver()
    s.from_string(text)
    return s


class Recorder:
    def __init__(self, unknown_on=()):
        self.s = z3.Solver()
        self.checks = 0
        self.unknown_on = set(unknown_on)

    def add(self, *a):
        self.s.add(*a)

    def push(self):
        self.s.push()

    def pop(self):
        self.s.pop()

    def check(self):
        self.checks += 1
        return z3.unknown if self.checks in self.unknown_on else self.s.check()

    def model(self):
        return self.s.model()

    def reason_unknown(self):
        return "scripted reason"

    def to_smt2(self):
        return self.s.to_smt2()


def preserve(base, cand, **kw):
    return verify_preserved(load(base), load(cand), RULESET, **kw)


def assert_replays(w, pins):
    assert sat_text(w.smtlib_witness).check() == z3.sat
    for cell, v in pins.items():
        raw = z3.Bool(cell) if isinstance(v, bool) else z3.Int(cell)
        s = sat_text(w.smtlib_witness)
        s.add(raw != v)
        assert s.check() == z3.unsat
    assert sat_text(w.smtlib_below).check() == z3.unsat


def test_original_to_repaired_verified_with_identities():
    r = preserve(ORIGINAL, REPAIRED)
    assert r.verdict == "Verified for the stated inputs"
    assert sat_text(r.smtlib_proof).check() == z3.unsat
    b, c = load(ORIGINAL), load(REPAIRED)
    assert (r.baseline_sha256, r.baseline_name) == (b.sha256, ORIGINAL.name)
    assert (r.workbook_sha256, r.workbook_name) == (c.sha256, REPAIRED.name)
    assert r.check_id == "preserve_B19" and r.rule_text == "baseline-compliant deals keep B19"
    assert r.timeout_ms == 3000 and r.witness is None


def test_original_to_cap_only_verified():
    assert preserve(ORIGINAL, CAP_ONLY).verdict == "Verified for the stated inputs"


def test_changed_quote_violation(tmp_path):
    cand = edit(tmp_path, "c.xlsx", {"B19": QUOTE + "+IF(B4=50,1,0)"})
    r = preserve(ORIGINAL, cand)
    w = r.witness
    assert r.verdict == "Violation found"
    assert w.inputs == {"B4": 50, "B5": False, "B6": False}
    assert w.baseline_quote == 10000 and w.candidate_quote == 10001
    assert w.violation_kind == "quote_changed" and w.undefined_cell is None
    assert w.minimal is True
    assert w.cells["baseline!B19"] == 10000 and w.cells["candidate!B19"] == 10001
    assert_replays(w, w.inputs)
    assert r.baseline_sha256 == load(ORIGINAL).sha256


def test_undefined_candidate_quote_violation(tmp_path):
    cand = edit(tmp_path, "c.xlsx", {"B19": QUOTE + "+0/(B4-60)"})
    r = preserve(ORIGINAL, cand)
    w = r.witness
    assert r.verdict == "Violation found"
    assert w.inputs == {"B4": 60, "B5": False, "B6": False}
    assert w.candidate_quote is None and w.baseline_quote == 10000
    assert w.violation_kind == "quote_undefined" and w.undefined_cell == "B19"
    assert r.affected_cell == "B19" and w.minimal is True
    assert_replays(w, w.inputs)


def test_change_only_on_noncompliant_deal_verified(tmp_path):
    cand = edit(tmp_path, "c.xlsx", {"B19": QUOTE + "+IF(B4=101,IF(B5,IF(B6,1,0),0),0)"})
    assert preserve(ORIGINAL, cand).verdict == "Verified for the stated inputs"


def test_blocked_candidate_and_baseline():
    never = lambda: pytest.fail("solver factory must not be called")
    r = preserve(ORIGINAL, UNSUPPORTED, solver_factory=never)
    assert r.verdict == "Unable to verify"
    assert "candidate" in r.reason and "ROUND" in r.reason and r.affected_cell == "B19"
    assert r.baseline_sha256 == load(ORIGINAL).sha256 and r.workbook_sha256 == load(UNSUPPORTED).sha256
    r = preserve(CIRCULAR, ORIGINAL, solver_factory=never)
    assert r.verdict == "Unable to verify" and "baseline" in r.reason
    assert r.baseline_name == CIRCULAR.name and r.workbook_name == ORIGINAL.name


def _never_called():
    calls = []

    def factory():
        calls.append(1)
        pytest.fail("solver factory must not be called")

    return factory


@pytest.mark.parametrize("formula,kind", [("=B5", "bool"), (True, "bool")])
def test_nonnumeric_candidate_quote_unable_before_solver(tmp_path, formula, kind):
    cand = edit(tmp_path, "c.xlsx", {"B19": formula})
    r = preserve(ORIGINAL, cand, solver_factory=_never_called())
    assert r.verdict == "Unable to verify" and r.affected_cell == "B19"
    assert r.reason == f"candidate workbook: quote B19 is not numeric ({kind})"
    assert r.baseline_sha256 == load(ORIGINAL).sha256 and r.baseline_name == ORIGINAL.name
    assert r.workbook_sha256 == load(cand).sha256 and r.workbook_name == "c.xlsx"


def test_nonnumeric_baseline_quote_unable_before_solver(tmp_path):
    base = edit(tmp_path, "b.xlsx", {"B19": "=B4>100"})
    r = preserve(base, ORIGINAL, solver_factory=_never_called())
    assert r.verdict == "Unable to verify" and r.affected_cell == "B19"
    assert r.reason == "baseline workbook: quote B19 is not numeric (bool)"
    assert r.baseline_sha256 == load(base).sha256 and r.baseline_name == "b.xlsx"
    assert r.workbook_sha256 == load(ORIGINAL).sha256 and r.workbook_name == ORIGINAL.name


def test_both_nonnumeric_reports_baseline(tmp_path):
    base = edit(tmp_path, "b.xlsx", {"B19": "=B4>100"})
    cand = edit(tmp_path, "c.xlsx", {"B19": "=B5"})
    r = preserve(base, cand, solver_factory=_never_called())
    assert r.verdict == "Unable to verify" and r.affected_cell == "B19"
    assert r.reason == "baseline workbook: quote B19 is not numeric (bool)"
    assert r.baseline_name == "b.xlsx" and r.workbook_name == "c.xlsx"


def test_invalid_candidate_input_before_cones(tmp_path, monkeypatch):
    cand = edit(tmp_path, "c.xlsx", {"B4": None})
    monkeypatch.setattr(verify_mod, "cone_of", lambda *a: pytest.fail("cones built"))
    r = preserve(ORIGINAL, cand)
    assert r.verdict == "Unable to verify" and r.affected_cell == "B4"
    assert "candidate" in r.reason and r.baseline_name == ORIGINAL.name


def test_equal_namespaces_rejected_before_compile(monkeypatch):
    monkeypatch.setattr(verify_mod, "compile_cone", lambda *a, **k: pytest.fail("compiled"))
    with pytest.raises(ValueError):
        preserve(ORIGINAL, REPAIRED, base_namespace="x", cand_namespace="x")


def test_empty_domain():
    inputs = (dataclasses.replace(RULESET.inputs[0], min=10, max=5), *RULESET.inputs[1:])
    rs = dataclasses.replace(RULESET, inputs=inputs)
    r = verify_preserved(load(ORIGINAL), load(REPAIRED), rs)
    assert r.verdict == "Unable to verify" and r.reason == "empty domain"
    assert r.baseline_sha256 == load(ORIGINAL).sha256


def test_unknown_on_base_check_and_during_minimization(tmp_path):
    r = preserve(ORIGINAL, REPAIRED, solver_factory=lambda: Recorder({1}))
    assert r.verdict == "Unable to verify" and "scripted reason" in r.reason
    cand = edit(tmp_path, "c.xlsx", {"B19": QUOTE + "+IF(B4=50,1,0)"})
    r = preserve(ORIGINAL, cand, solver_factory=lambda: Recorder({3}))
    w = r.witness
    assert r.verdict == "Violation found" and w.minimal is False
    assert "binary search" in w.minimality_reason and "scripted reason" in w.minimality_reason
    assert w.smtlib_below is None and w.candidate_quote != w.baseline_quote
    assert sat_text(w.smtlib_witness).check() == z3.sat


def test_verify_all_original():
    rs = verify_all(load(ORIGINAL), RULESET)
    assert [r.check_id for r in rs] == ["discount_cap", "margin_floor", "no_div_error_B24"]
    assert all(r.verdict == "Violation found" for r in rs)
    assert [(r.witness.inputs["B4"], r.witness.inputs["B5"], r.witness.inputs["B6"]) for r in rs] == [
        (101, True, True), (101, True, True), (250, False, False)
    ]


def test_verify_all_independent_on_unsupported():
    rs = verify_all(load(UNSUPPORTED), RULESET)
    assert [r.verdict for r in rs[:2]] == ["Unable to verify"] * 2
    assert all(r.affected_cell == "B19" for r in rs[:2])
    assert rs[2].verdict == "Violation found" and rs[2].witness.inputs["B4"] == 250
