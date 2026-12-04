"""Unable to verify paths (task 5.6). Requirements 3.4, 3.5, 5.4, 11.5."""
from __future__ import annotations

import dataclasses
from pathlib import Path

import openpyxl
import pytest
import z3

from backend.compiler.ruleset import load_ruleset
from backend.compiler.verify import verify_all, verify_defined, verify_policy, verify_preserved
from backend.compiler.workbook import load_workbook_snapshot

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
UNSUPPORTED = FIXTURES / "pricing_unsupported.xlsx"
CIRCULAR = FIXTURES / "pricing_circular.xlsx"
RULESET = load_ruleset(FIXTURES / "pricing_ruleset.json")
DISCOUNT, MARGIN = RULESET.policies
DEFINED = RULESET.checks[0]
UNABLE = "Unable to verify"


def load(path):
    return load_workbook_snapshot(path, "Pricing")


class Recorder:
    """Wraps a real solver, records scope depth, can script unknown on chosen checks."""

    def __init__(self, unknown_on=(), reason="scripted reason"):
        self.s = z3.Solver()
        self.s.set("timeout", 3000)
        self.depth = 0
        self.checks = 0
        self.unknown_on = set(unknown_on)
        self.reason = reason
        self.reason_depths: list[int] = []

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
        self.reason_depths.append(self.depth)
        return self.reason

    def to_smt2(self):
        return self.s.to_smt2()


class Factory:
    def __init__(self, first_only=False, **kw):
        self.kw, self.first_only, self.made = kw, first_only, []

    def __call__(self):
        kw = {} if self.first_only and self.made else self.kw
        r = Recorder(**kw)
        self.made.append(r)
        return r


def never():
    raise AssertionError("solver factory must not be called")


def edit(tmp_path, changes, name="variant.xlsx"):
    wb = openpyxl.load_workbook(ORIGINAL)
    ws = wb["Pricing"]
    for k, v in changes.items():
        ws[k] = v
    p = tmp_path / name
    wb.save(p)
    return p


def assert_unable(r, cell, *fragments):
    assert r.verdict == UNABLE
    assert r.witness is None
    assert r.smtlib_proof is None
    assert r.affected_cell == cell
    assert r.reason
    for f in fragments:
        assert f in r.reason, (f, r.reason)


def assert_b24_violation(r):
    assert r.verdict == "Violation found"
    assert r.witness.inputs == {"B4": 250, "B5": False, "B6": False}


# ---- unsupported and circular dependencies (3.4, 3.5, 5.4) ----

def test_unsupported_blocks_policies_but_not_independent_check():
    wb = load(UNSUPPORTED)
    for p in (DISCOUNT, MARGIN):
        assert_unable(verify_policy(wb, RULESET, p), "B19", "ROUND")
    assert_b24_violation(verify_defined(wb, RULESET, DEFINED))


def test_unsupported_verify_all_still_returns_every_verdict():
    res = verify_all(load(UNSUPPORTED), RULESET)
    assert [r.check_id for r in res] == ["discount_cap", "margin_floor", "no_div_error_B24"]
    assert_unable(res[0], "B19", "ROUND")
    assert_unable(res[1], "B19", "ROUND")
    assert_b24_violation(res[2])


def test_circular_blocks_policies_but_not_independent_check():
    wb = load(CIRCULAR)
    for p in (DISCOUNT, MARGIN):
        assert_unable(verify_policy(wb, RULESET, p), "B18", "circular", "B18", "B19")
    assert_b24_violation(verify_defined(wb, RULESET, DEFINED))


def test_circular_verify_all_still_returns_every_verdict():
    res = verify_all(load(CIRCULAR), RULESET)
    assert_unable(res[0], "B18", "B19")
    assert_unable(res[1], "B18", "B19")
    assert_b24_violation(res[2])


# ---- empty domain ----

def test_empty_domain_every_check_unable_and_no_violation_query():
    inputs = (dataclasses.replace(RULESET.inputs[0], min=10, max=5), *RULESET.inputs[1:])
    rs = dataclasses.replace(RULESET, inputs=inputs)
    f = Factory()
    res = verify_all(load(ORIGINAL), rs, f)
    assert len(res) == 3
    for r in res:
        assert_unable(r, None, "empty domain")
        assert r.reason == "empty domain"
    assert len(f.made) == 3
    for s in f.made:
        assert s.checks == 1  # only the domain check, no violation query
        assert s.depth == 0


# ---- invalid mapped inputs: no solver is ever made ----

@pytest.mark.parametrize("changes,cell,fragment", [
    ({"B4": "=50"}, "B4", "formula"),
    ({"B5": "=TRUE()"}, "B5", "formula"),
    ({"B5": "=FALSE()"}, "B5", "formula"),
    ({"B6": None}, "B6", "blank"),
    ({"B4": True}, "B4", "whole-number"),
])
def test_invalid_mapped_input(tmp_path, changes, cell, fragment):
    wb = load(edit(tmp_path, changes))
    for r in (
        verify_policy(wb, RULESET, DISCOUNT, never),
        verify_policy(wb, RULESET, MARGIN, never),
        verify_defined(wb, RULESET, DEFINED, never),
    ):
        assert_unable(r, cell, fragment)
    if fragment == "formula":
        assert wb.cells[cell].formula is not None


def test_absent_policy_target():
    rs = dataclasses.replace(
        RULESET, policies=(dataclasses.replace(DISCOUNT, target="Z99"), MARGIN)
    )
    wb = load(ORIGINAL)
    assert_unable(verify_policy(wb, rs, rs.policies[0], never), "Z99", "absent")
    assert verify_policy(wb, rs, MARGIN).verdict == "Violation found"


def test_threshold_blocker_only_affects_its_policy(tmp_path):
    wb = load(edit(tmp_path, {"B11": "=ROUND(2000,0)"}))
    assert_unable(verify_policy(wb, RULESET, MARGIN, never), "B11", "ROUND")
    r = verify_policy(wb, RULESET, DISCOUNT)
    assert r.verdict == "Violation found"
    assert r.witness.inputs == {"B4": 101, "B5": True, "B6": True}


# ---- injected solver unknown before any witness ----

def test_unknown_on_domain_check():
    f = Factory(unknown_on={1}, reason="scripted domain unknown")
    r = verify_policy(load(ORIGINAL), RULESET, DISCOUNT, f)
    assert_unable(r, None, "scripted domain unknown")
    s = f.made[0]
    assert s.checks == 1
    assert s.reason_depths == [0]  # read in the base scope


def test_unknown_on_first_violation_query():
    f = Factory(unknown_on={2}, reason="scripted violation unknown")
    r = verify_policy(load(ORIGINAL), RULESET, DISCOUNT, f)
    assert_unable(r, None, "scripted violation unknown")
    s = f.made[0]
    assert s.checks == 2
    assert s.reason_depths == [1]  # read before the pop
    assert s.depth == 0


def test_unknown_on_first_solver_leaves_other_checks_normal():
    f = Factory(first_only=True, unknown_on={2}, reason="scripted violation unknown")
    res = verify_all(load(ORIGINAL), RULESET, f)
    assert_unable(res[0], None, "scripted violation unknown")
    assert res[1].verdict == "Violation found"
    assert res[2].verdict == "Violation found"
    assert res[1].witness is not None and res[2].witness is not None
    assert len(f.made) == 3


# ---- preservation smoke ----

def test_preservation_unsupported_candidate_is_unable():
    r = verify_preserved(load(ORIGINAL), load(UNSUPPORTED), RULESET, "B19", never)
    assert r.verdict == UNABLE
    assert r.reason.startswith("candidate workbook:")
    assert "ROUND" in r.reason
    assert r.affected_cell == "B19"
    assert r.witness is None
