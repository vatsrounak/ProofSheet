"""Tests for backend.compiler.verify (task 5.2). Requirements 5.x, 6.8, 6.9, 7.3."""
from __future__ import annotations

import dataclasses
from fractions import Fraction
from pathlib import Path

import openpyxl
import pytest
import z3

from backend.compiler import verify as verify_mod
from backend.compiler.ruleset import InputSpec, PolicySpec, load_ruleset
from backend.compiler.verify import verify_defined, verify_policy
from backend.compiler.workbook import load_workbook_snapshot
from backend.tests import oracle

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
CAP_ONLY = FIXTURES / "pricing_rev2_cap_only.xlsx"
GUARDED = FIXTURES / "pricing_rev3_guarded.xlsx"
UNSUPPORTED = FIXTURES / "pricing_unsupported.xlsx"
RULESET = load_ruleset(FIXTURES / "pricing_ruleset.json")
POLICY = {p.id: p for p in RULESET.policies}
DEFINED = RULESET.checks[0]
DOMAIN = "B4 in [1, 5000]; B5 in {FALSE, TRUE}; B6 in {FALSE, TRUE}"


def load(path):
    return load_workbook_snapshot(path, "Pricing")


class Recorder:
    """Wraps a real solver, records calls with scope depth, can script unknown."""

    def __init__(self, unknown_on=(), reason="scripted reason"):
        self.s = z3.Solver()
        self.s.set("timeout", 3000)
        self.depth = 0
        self.checks = 0
        self.unknown_on = set(unknown_on)
        self.reason = reason
        self.events: list[tuple[str, int]] = []

    def add(self, *a):
        self.s.add(*a)

    def push(self):
        self.depth += 1
        self.s.push()

    def pop(self):
        self.depth -= 1
        self.s.pop()

    def check(self):
        self.checks += 1
        if self.checks in self.unknown_on:
            return z3.unknown
        return self.s.check()

    def model(self):
        return self.s.model()

    def reason_unknown(self):
        self.events.append(("reason_unknown", self.depth))
        return self.reason

    def to_smt2(self):
        self.events.append(("to_smt2", self.depth))
        return self.s.to_smt2()


class Factory:
    def __init__(self, **kw):
        self.kw, self.made = kw, []

    def __call__(self):
        r = Recorder(**self.kw)
        self.made.append(r)
        return r


def never():
    raise AssertionError("solver factory must not be called")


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


def oracle_env(w):
    return {k: (Fraction(v) if not isinstance(v, bool) else v) for k, v in w.inputs.items()}


@pytest.mark.parametrize("pid,target,thr,cmp", [
    ("discount_cap", "B20", "B10", lambda a, b: a <= b),
    ("margin_floor", "B21", "B11", lambda a, b: a >= b),
])
def test_original_violates_and_matches_oracle(pid, target, thr, cmp):
    wb = load(ORIGINAL)
    r = verify_policy(wb, RULESET, POLICY[pid])
    assert r.verdict == "Violation found"
    assert r.workbook_sha256 == wb.sha256
    assert r.workbook_name == ORIGINAL.name
    assert r.domain_text == DOMAIN
    assert r.timeout_ms == 3000
    assert r.rule_text == f"{target} {POLICY[pid].comparison} {thr}"
    w = r.witness
    assert w.minimal is True and w.smtlib_below is not None and w.minimality_reason is None
    assert w.violation_kind == "policy_false" and w.undefined_cell is None
    vals = oracle.evaluate_workbook(ORIGINAL, oracle_env(w), [target, thr, "B19"])
    assert not cmp(vals[target], vals[thr])
    assert w.cells[target] == vals[target]
    assert w.cells["B19"] == vals["B19"]
    # replay: pinned query is sat, pins hold, and the policy is false on it
    s = sat_text(w.smtlib_witness)
    assert s.check() == z3.sat
    for cell, v in w.inputs.items():
        raw = z3.Bool(cell) if isinstance(v, bool) else z3.Int(cell)
        s2 = sat_text(w.smtlib_witness)
        s2.add(raw != v)
        assert s2.check() == z3.unsat
    s3 = sat_text(w.smtlib_witness)
    ref = z3.Real(f"cell__policy__{target}")
    s3.add(z3.Bool(f"def__policy__{target}"), ref <= 4000 if pid == "discount_cap" else ref >= 2000)
    assert s3.check() == z3.unsat


def test_cap_only_discount_verified_margin_violated():
    wb = load(CAP_ONLY)
    ok = verify_policy(wb, RULESET, POLICY["discount_cap"])
    assert ok.verdict == "Verified for the stated inputs"
    assert ok.witness is None and ok.workbook_sha256 == wb.sha256
    assert ok.domain_text == DOMAIN and ok.rule_text == "B20 <= B10"
    assert sat_text(ok.smtlib_proof).check() == z3.unsat
    bad = verify_policy(wb, RULESET, POLICY["margin_floor"])
    assert bad.verdict == "Violation found"
    assert bad.smtlib_proof is None


def test_unguarded_division_violation_at_250():
    r = verify_defined(load(ORIGINAL), RULESET, DEFINED)
    assert r.verdict == "Violation found"
    assert r.witness.violation_kind == "target_undefined"
    assert r.witness.inputs["B4"] == 250
    assert r.affected_cell == "B24" == r.witness.undefined_cell
    assert r.witness.cells["B24"] is None
    assert sat_text(r.witness.smtlib_witness).check() == z3.sat
    s = sat_text(r.witness.smtlib_witness)
    s.add(z3.Bool("def__policy__B24"))
    assert s.check() == z3.unsat


def test_guarded_division_verified():
    r = verify_defined(load(GUARDED), RULESET, DEFINED)
    assert r.verdict == "Verified for the stated inputs"
    assert sat_text(r.smtlib_proof).check() == z3.unsat


def test_undefined_threshold_cell(tmp_path):
    p = edit(tmp_path, "thr.xlsx", {"B11": "=1/(B4-250)"})
    rs = dataclasses.replace(
        RULESET, inputs=(InputSpec("B4", "int", 250, 250, True),) + RULESET.inputs[1:]
    )
    r = verify_policy(load(p), rs, POLICY["margin_floor"])
    assert r.verdict == "Violation found"
    assert r.witness.violation_kind == "target_undefined"
    assert r.witness.undefined_cell == "B11" == r.affected_cell
    assert r.witness.inputs["B4"] == 250
    assert r.witness.cells["B11"] is None and r.witness.cells["B21"] is not None


def test_literal_threshold_zero_is_kept():
    wb = load(ORIGINAL)
    ge = PolicySpec("ge0", "", "B20", ">=", "0")
    le = PolicySpec("le0", "", "B20", "<=", "0")
    assert verify_policy(wb, RULESET, ge).verdict == "Verified for the stated inputs"
    bad = verify_policy(wb, RULESET, le)
    assert bad.verdict == "Violation found" and bad.witness.violation_kind == "policy_false"
    assert bad.rule_text == "B20 <= 0"


def test_empty_domain_issues_no_violation_query():
    rs = dataclasses.replace(
        RULESET, inputs=(InputSpec("B4", "int", 10, 5, True),) + RULESET.inputs[1:]
    )
    f = Factory()
    r = verify_policy(load(ORIGINAL), rs, POLICY["discount_cap"], f)
    assert r.verdict == "Unable to verify" and r.reason == "empty domain"
    assert len(f.made) == 1 and f.made[0].checks == 1 and f.made[0].depth == 0


@pytest.mark.parametrize("which,depth", [(1, 0), (2, 1)])
def test_solver_unknown_reason_read_before_pop(which, depth):
    f = Factory(unknown_on={which}, reason="canceled")
    r = verify_policy(load(ORIGINAL), RULESET, POLICY["margin_floor"], f)
    assert r.verdict == "Unable to verify"
    assert "canceled" in r.reason
    assert ("reason_unknown", depth) in f.made[0].events
    assert f.made[0].checks == which


def test_proof_captured_at_scope_depth_one():
    f = Factory()
    r = verify_policy(load(CAP_ONLY), RULESET, POLICY["discount_cap"], f)
    assert r.verdict == "Verified for the stated inputs"
    assert f.made[0].events == [("to_smt2", 1)]
    assert f.made[0].depth == 0


def test_input_issue_stops_before_cones_and_solver(tmp_path, monkeypatch):
    p = edit(tmp_path, "blank.xlsx", {"B4": None})

    def boom(*a, **k):
        raise AssertionError("cone/parse must not run")

    monkeypatch.setattr(verify_mod, "cone_of", boom)
    monkeypatch.setattr(verify_mod, "parse_workbook", boom)
    for r in (
        verify_policy(load(p), RULESET, POLICY["discount_cap"], never),
        verify_defined(load(p), RULESET, DEFINED, never),
    ):
        assert r.verdict == "Unable to verify" and r.affected_cell == "B4"
        assert r.reason


def test_blocker_stops_before_solver_but_independent_check_runs():
    wb = load(UNSUPPORTED)
    r = verify_policy(wb, RULESET, POLICY["discount_cap"], never)
    assert r.verdict == "Unable to verify" and r.affected_cell == "B19"
    assert "unsupported" in r.reason
    d = verify_defined(wb, RULESET, DEFINED)
    assert d.verdict == "Violation found" and d.witness.inputs["B4"] == 250
