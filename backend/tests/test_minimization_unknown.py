"""Solver unknown after the first sat (task 5.10).

Requirements 6.5, 6.10, 6.11, 6.12, 6.13, 11.11, 11.16, 11.17, 11.18, 11.19.

The wrapper in ``_solver_scripts`` sits around a real ``new_solver()``. The first violation
query is steered to ``B4 >= 3000`` so the first sat model differs from the minimized 101.
"""
from __future__ import annotations

import z3
import pytest

from backend.tests._solver_scripts import (
    ORIGINAL,
    STEER_MIN,
    assert_pins,
    expected_binary_steps,
    fresh,
    plan,
    run_check,
)

TARGET = {"discount_cap": "B20", "margin_floor": "B21"}
POLICIES = ["discount_cap", "margin_floor"]
CASES = [("binary", 1), ("boolean", 0), ("boolean", 1), ("pinned", 0), ("below", 0)]
INJECTED = "scripted reason: canceled"


@pytest.fixture(scope="module", params=POLICIES)
def pl(request):
    return request.param, plan(ORIGINAL, "policy", request.param)


def test_normal_run_check_count_and_scripted_answers(pl):
    pid, p = pl
    s, w = p.solver, p.result.witness
    assert w.inputs == {"B4": 101, "B5": True, "B6": True}
    binary = len(expected_binary_steps(1, 5000, 101))
    # base(1) + first violation(1) + binary steps + Boolean steps + pinned(1) + below(1)
    assert s.checks == 1 + 1 + binary + 2 + 1 + 1 == p.total
    assert [p.count(k) for k in ("binary", "boolean", "pinned", "below")] == [binary, 2, 1, 1]
    # domain query at depth 0, every violation query inside its own scope at depth 1
    assert [d for _, d, _ in s.check_log] == [0] + [1] * (s.checks - 1)
    assert not any(e[0] == "reason_unknown" for e in s.events)
    # Replaying with the full expected sat/unsat script is accepted by the real solver.
    r2, s2 = run_check(ORIGINAL, "policy", pid, script=p.full_script())
    assert r2.witness == w and s2.checks == p.total


@pytest.mark.parametrize("kind,nth", CASES, ids=[f"{k}-{n}" for k, n in CASES])
def test_unknown_after_first_sat_returns_saved_witness(pl, kind, nth):
    pid, p = pl
    idx = p.index_of(kind, nth)
    if kind == "binary":
        assert idx == 4  # the second query after the first sat
    step = p.steps[idx - 3][1]
    r, s = run_check(ORIGINAL, "policy", pid, script={idx: "unknown"}, reason=INJECTED)
    w = r.witness
    rec_in, rec_cells = s.first_inputs, s.first_cells

    assert r.verdict == "Violation found" and w is not None
    # saved first-sat witness, not the minimized one
    assert rec_in["B4"] >= STEER_MIN and rec_in["B4"] != 101
    assert w.inputs == rec_in
    for cell, v in rec_cells.items():
        assert w.cells[cell] == v and type(w.cells[cell]) is type(v), cell
    assert set(w.cells) >= set(rec_cells) and TARGET[pid] in rec_cells
    assert w.minimal is False and w.smtlib_below is None
    assert w.minimality_reason and step in w.minimality_reason and INJECTED in w.minimality_reason
    undefined = TARGET[pid] if rec_cells[TARGET[pid]] is None else None
    assert w.undefined_cell == undefined and r.affected_cell == undefined
    assert w.violation_kind == ("target_undefined" if undefined else "policy_false")

    # the unknown query ran in its own scope; reason read before the matching pop
    assert s.events.count(("reason_unknown", 1)) == 1
    assert sum(1 for e in s.events if e[0] == "reason_unknown") == 1
    i = s.events.index(("reason_unknown", 1))
    assert s.events[i + 1] == ("pop", 1)
    assert s.check_log[-1] == (idx, 1, "unknown")

    # no further check(), in particular none to render the Witness_Query
    assert s.checks == idx
    # Witness_Query: sat in a fresh solver, pins exactly the saved inputs
    assert_pins(w.smtlib_witness, rec_in)


def test_first_sat_differs_from_minimized_witness(pl):
    """First sat at >= 3000 seats, later unknown: result equals the saved model."""
    pid, p = pl
    minimized = p.result.witness
    idx = p.index_of("pinned")
    r, s = run_check(ORIGINAL, "policy", pid, script={idx: "unknown"}, reason=INJECTED)
    w = r.witness
    assert s.first_inputs["B4"] >= STEER_MIN
    assert w.inputs == s.first_inputs and w.inputs != minimized.inputs
    assert w.cells != minimized.cells
    assert w.smtlib_witness != minimized.smtlib_witness
    model = fresh(w.smtlib_witness)
    assert model.check() == z3.sat
    assert model.model().eval(z3.Int("B4")).as_long() == s.first_inputs["B4"]


# --- Witness_Query rendering must not call check() (guarded) ---------------------------

from backend.compiler import verify as verify_mod  # noqa: E402
from backend.tests._solver_scripts import GUARD_MESSAGE, guard_render  # noqa: E402

RENDER_CASES = [("binary", 0), ("boolean", 0), ("pinned", 0), ("below", 0)]


@pytest.mark.parametrize("kind,nth", RENDER_CASES, ids=[f"{k}-{n}" for k, n in RENDER_CASES])
def test_fallback_render_makes_no_check_call(kind, nth):
    p = plan(ORIGINAL, "policy", "margin_floor")
    idx = p.index_of(kind, nth)
    mp = pytest.MonkeyPatch()
    try:
        state = guard_render(mp)
        r, s = run_check(ORIGINAL, "policy", "margin_floor", script={idx: "unknown"}, reason=INJECTED)
    finally:
        mp.undo()
    w = r.witness
    assert state["entered"] >= 1
    assert r.verdict == "Violation found" and w.minimal is False
    assert s.first_inputs["B4"] >= STEER_MIN and w.inputs == s.first_inputs
    assert s.checks == idx
    # guard restored: the text replays sat in a fresh solver
    assert_pins(w.smtlib_witness, s.first_inputs)


def test_fallback_render_makes_no_check_call_defined_b24():
    p = plan(ORIGINAL, "defined", "")
    idx = p.index_of("pinned")
    mp = pytest.MonkeyPatch()
    try:
        state = guard_render(mp)
        r, s = run_check(ORIGINAL, "defined", "", script={idx: "unknown"}, reason=INJECTED)
    finally:
        mp.undo()
    w = r.witness
    assert state["entered"] >= 1
    assert r.verdict == "Violation found" and w.minimal is False
    # The division violation exists only at 250 seats, so steering to >= 3000 cannot apply.
    assert w.inputs == s.first_inputs and w.inputs["B4"] == 250
    assert s.checks == idx
    assert_pins(w.smtlib_witness, s.first_inputs)


def test_guard_catches_check_during_render():
    """Negative control: a render helper that checks its throwaway solver trips the guard."""
    p = plan(ORIGINAL, "policy", "margin_floor")
    idx = p.index_of("pinned")
    real = verify_mod._render_witness_query

    def bad(*a, **k):
        z3.Solver().check()
        return real(*a, **k)

    mp = pytest.MonkeyPatch()
    try:
        state = guard_render(mp, inner=bad)
        with pytest.raises(AssertionError, match=GUARD_MESSAGE.replace("(", r"\(").replace(")", r"\)")):
            run_check(ORIGINAL, "policy", "margin_floor", script={idx: "unknown"}, reason=INJECTED)
    finally:
        mp.undo()
    assert state["entered"] == 1
    assert z3.Solver.check.__name__ == "check"  # restored after the failure
