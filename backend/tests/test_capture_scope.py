"""SMT-LIB capture scope (task 4.6). Requirements 4.7, 11.12.

``capture_query`` must be called inside the pushed scope, before ``pop()``.
These tests build the real B21 cone of the original fixture, capture inside
and after the scope, and replay the text in fresh solvers using z3 only.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pytest
import z3

from backend.compiler.depgraph import build_graph, cone_of, parse_workbook
from backend.compiler.workbook import load_workbook_snapshot
from backend.compiler.z3_compile import (
    capture_query,
    compile_cone,
    domain_constraints,
    new_solver,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"


@dataclass(frozen=True)
class InputSpec:
    cell: str
    kind: Literal["int", "bool"]
    min: int | None = None
    max: int | None = None


INPUTS = [
    InputSpec("B4", "int", 1, 5000),
    InputSpec("B5", "bool"),
    InputSpec("B6", "bool"),
]

B4 = z3.Int("B4")
CELL_B21 = z3.Real("cell__rev__B21")
FLOOR = z3.RealVal(2000)


@pytest.fixture(scope="module")
def compiled():
    wb = load_workbook_snapshot(ORIGINAL, "Pricing")
    asts = parse_workbook(wb)
    cone = cone_of(build_graph(wb, asts), "B21", frozenset(i.cell for i in INPUTS))
    return compile_cone(wb, asts, cone, INPUTS, namespace="rev")


def base_solver(compiled):
    s = new_solver()
    s.add(compiled.solver_assertions)
    s.add(domain_constraints(INPUTS, compiled))
    return s


def replay(text: str, *extra: z3.BoolRef) -> z3.CheckSatResult:
    """Parse SMT-LIB text into a fresh solver (z3 only) and check it."""
    s = z3.Solver()
    s.from_string(text)
    s.add(*extra)
    return s.check()


def assert_scope_captured(text: str) -> None:
    """The text must contain the scoped violation and the scoped bound."""
    assert replay(text) == z3.sat, "capture is not satisfiable"
    assert replay(text, B4 >= 102) == z3.unsat, "bound B4 <= 101 is missing"
    assert replay(text, CELL_B21 >= FLOOR) == z3.unsat, "violation B21 < 2000 is missing"


@pytest.fixture(scope="module")
def captures(compiled):
    s = base_solver(compiled)
    s.push()
    s.add(CELL_B21 < FLOOR)  # violation
    s.add(B4 <= 101)  # bound
    status = s.check()
    inside = capture_query(s)
    s.pop()
    after = capture_query(s)

    s2 = base_solver(compiled)
    s2.push()
    s2.add(CELL_B21 < FLOOR)
    s2.add(B4 <= 100)
    status_unsat = s2.check()
    unsat_text = capture_query(s2)
    s2.pop()
    return {
        "status": status,
        "inside": inside,
        "after": after,
        "status_unsat": status_unsat,
        "unsat_text": unsat_text,
    }


def test_pipeline_check_is_sat(captures):
    assert captures["status"] == z3.sat


def test_capture_inside_scope_contains_violation_and_bound(captures):
    assert_scope_captured(captures["inside"])


def test_capture_declares_inputs_and_cells(captures):
    text = captures["inside"]
    for name in ("B4", "B5", "B6", "cell__rev__B21", "cell__rev__B19", "def__rev__B21"):
        assert f"(declare-fun {name} " in text or f"(declare-const {name} " in text, name
    # base-level cell definitions are present
    assert "cell__rev__B21" in text and "cell__rev__B19" in text


def test_capture_after_pop_lacks_scoped_assertions(captures):
    after = captures["after"]
    assert replay(after, B4 >= 102) == z3.sat  # bound absent
    assert replay(after, CELL_B21 >= FLOOR) == z3.sat  # violation absent
    # base-level assertions remain
    assert "cell__rev__B21" in after
    assert replay(after, B4 > 5000) == z3.unsat  # domain still present


def test_checker_fails_on_post_pop_capture(captures):
    with pytest.raises(AssertionError):
        assert_scope_captured(captures["after"])


def test_replay_matches_original_sat(captures):
    assert replay(captures["inside"]) == captures["status"] == z3.sat


def test_unsat_query_captured_before_pop_replays_unsat(captures):
    assert captures["status_unsat"] == z3.unsat
    assert replay(captures["unsat_text"]) == z3.unsat


def test_capture_is_plain_smtlib(captures):
    text = captures["inside"]
    assert "(assert" in text
    for junk in ("<z3", "Fraction(", "object at 0x", "ExprRef", "BoolRef", "None"):
        assert junk not in text
    # replay needs nothing but the text
    assert replay(text) == z3.sat


def test_checkpoint_line(captures, capsys):
    with capsys.disabled():
        print("CHECKPOINT capture: scoped assertions present before pop, absent after pop")
    assert_scope_captured(captures["inside"])
    with pytest.raises(AssertionError):
        assert_scope_captured(captures["after"])
