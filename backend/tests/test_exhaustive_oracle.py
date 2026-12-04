"""Exhaustive oracle enumeration over every Domain point (tasks 7.1 and 7.2).

Feature: excel-z3-compiler, Property 3: Witness minimality, Property 4: Verified soundness.
**Validates: Requirements 11.3, 6.1, 6.2, 5.3, 8.1**

For each pricing fixture and each ruleset check, the independent Fraction oracle
evaluates all 20,000 Domain points (B4 in 1..5000, B5 and B6 Boolean). The
resulting Failing_Set is compared with the solver verdict and witness.
"""
from __future__ import annotations

import operator
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

import pytest
import z3

from backend.compiler.ruleset import load_ruleset
from backend.compiler.verify import verify_defined, verify_policy
from backend.compiler.workbook import load_workbook_snapshot
from backend.tests.oracle import OracleError, evaluate_cell, load_cells

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
RULESET = load_ruleset(FIXTURES / "pricing_ruleset.json")
POLICIES = {p.id: p for p in RULESET.policies}
DEFINED = RULESET.checks[0]
VIOLATION = "Violation found"
VERIFIED = "Verified for the stated inputs"

DOMAIN_SIZE = 5000 * 2 * 2
OPS = {"<=": operator.le, ">=": operator.ge}

# fixture file -> {check id: expected Failing_Set size}. B24 = 100/(B4-250) is
# undefined at B4 = 250 for the four Boolean combinations in every fixture.
B24 = {"no_div_error_B24": 4}
EXPECTED = {
    "pricing_rev1_original.xlsx": {"discount_cap": 4900, "margin_floor": 4900, **B24},
    "pricing_rev2_cap_only.xlsx": {"discount_cap": 0, "margin_floor": 4900, **B24},
    "pricing_rev3_repaired.xlsx": {"discount_cap": 0, "margin_floor": 0, **B24},
    "pricing_rev1b_threshold150.xlsx": {"discount_cap": 4850, "margin_floor": 4850, **B24},
    # The guarded revision also removes the B24 division error.
    "pricing_rev3_guarded.xlsx": {"discount_cap": 0, "margin_floor": 0, "no_div_error_B24": 0},
}
# Smallest B4 of each non-empty Failing_Set.
SMALLEST_B4 = {
    "pricing_rev1_original.xlsx": 101,
    "pricing_rev2_cap_only.xlsx": 101,
    "pricing_rev1b_threshold150.xlsx": 151,
}
CASES = [(f, c) for f, sizes in EXPECTED.items() for c in sizes]
IDS = [f"{f.removeprefix('pricing_').removesuffix('.xlsx')}-{c}" for f, c in CASES]
pytestmark = pytest.mark.slow


def _check_spec(check_id):
    return DEFINED if check_id == DEFINED.id else POLICIES[check_id]


@lru_cache(maxsize=None)
def failing_set(fixture: str, check_id: str) -> frozenset:
    """Every (B4, B5, B6) point where the oracle says the check fails."""
    path = FIXTURES / fixture
    cells = load_cells(path)
    spec = _check_spec(check_id)
    out = set()
    for b4 in range(1, 5001):
        for b5 in (False, True):
            for b6 in (False, True):
                inputs = {"B4": Fraction(b4), "B5": b5, "B6": b6}
                target = evaluate_cell(cells, spec.target, inputs)
                if check_id == DEFINED.id:
                    failed = isinstance(target, OracleError)
                else:
                    limit = evaluate_cell(cells, spec.threshold, inputs)
                    failed = (
                        isinstance(target, OracleError)
                        or isinstance(limit, OracleError)
                        or not OPS[spec.comparison](target, limit)
                    )
                if failed:
                    out.add((b4, b5, b6))
    return frozenset(out)


@lru_cache(maxsize=None)
def solver_result(fixture: str, check_id: str):
    wb = load_workbook_snapshot(FIXTURES / fixture, "Pricing")
    if check_id == DEFINED.id:
        return verify_defined(wb, RULESET, DEFINED)
    return verify_policy(wb, RULESET, POLICIES[check_id])


def _point(w):
    return (w.inputs["B4"], w.inputs["B5"], w.inputs["B6"])


@pytest.mark.parametrize("fixture,check_id", CASES, ids=IDS)
def test_failing_set_size(fixture, check_id):
    """Task 7.1: oracle Failing_Set sizes over the full 20,000-point Domain."""
    assert DOMAIN_SIZE == 20_000
    assert len(failing_set(fixture, check_id)) == EXPECTED[fixture][check_id]


@pytest.mark.parametrize("fixture,check_id", CASES, ids=IDS)
def test_verdict_and_witness_match_oracle(fixture, check_id):
    """Task 7.1: verdict, smallest witness, and the witness's own failure."""
    fs = failing_set(fixture, check_id)
    r = solver_result(fixture, check_id)
    if not fs:
        assert r.verdict == VERIFIED
        assert r.witness is None
        return
    assert r.verdict == VIOLATION
    w = r.witness
    assert w is not None
    assert _point(w) in fs
    assert w.inputs["B4"] == min(p[0] for p in fs)
    assert [type(v) for v in w.inputs.values()] == [int, bool, bool]
    assert w.inputs["B4"] == (250 if check_id == DEFINED.id else SMALLEST_B4[fixture])


@pytest.mark.parametrize("fixture,check_id", CASES, ids=IDS)
def test_property_3_witness_minimality(fixture, check_id):
    """Property 3: no Failing_Set point has a smaller B4 than the witness, and
    the witness is flagged minimal with an UNSAT below-witness query."""
    fs = failing_set(fixture, check_id)
    r = solver_result(fixture, check_id)
    if not fs:
        assert r.witness is None  # nothing to minimize
        return
    w = r.witness
    assert w.minimal is True and w.minimality_reason is None
    assert not any(p[0] < w.inputs["B4"] for p in fs)
    assert w.smtlib_below is not None
    s = z3.Solver()
    s.from_string(w.smtlib_below)
    assert s.check() == z3.unsat


@pytest.mark.parametrize("fixture,check_id", CASES, ids=IDS)
def test_property_4_verified_soundness(fixture, check_id):
    """Property 4: Verified implies an empty oracle Failing_Set, and the
    reported proof is UNSAT in a fresh solver. Violation implies a non-empty set."""
    fs = failing_set(fixture, check_id)
    r = solver_result(fixture, check_id)
    assert r.verdict in (VERIFIED, VIOLATION)
    if r.verdict == VERIFIED:
        assert fs == frozenset()
        assert r.smtlib_proof
        s = z3.Solver()
        s.from_string(r.smtlib_proof)
        assert s.check() == z3.unsat
    else:
        assert fs


@pytest.mark.parametrize("fixture", sorted(EXPECTED))
def test_fixture_verdict_set_is_consistent(fixture):
    """Every verified check in the fixture has an empty set, and every violation a non-empty one."""
    for check_id in EXPECTED[fixture]:
        verified = solver_result(fixture, check_id).verdict == VERIFIED
        assert verified == (not failing_set(fixture, check_id))


GUARDED = "pricing_rev3_guarded.xlsx"


@pytest.mark.parametrize("check_id", ["discount_cap", "margin_floor", DEFINED.id])
def test_guarded_fixture_verified_with_unsat_replay(check_id):
    """Guarded revision: empty oracle set over all 20,000 points, Verified, proof replays UNSAT."""
    assert len(failing_set(GUARDED, check_id)) == 0
    r = solver_result(GUARDED, check_id)
    assert r.verdict == VERIFIED
    assert r.witness is None
    assert r.smtlib_proof
    s = z3.Solver()
    s.from_string(r.smtlib_proof)
    assert s.check() == z3.unsat
