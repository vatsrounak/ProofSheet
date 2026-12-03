"""Feature: excel-z3-compiler, Property 5: Definedness tracking.

For any division ``a / b``, the compiled definedness is false exactly when ``b``
evaluates to 0 on the active IF path. A division in an untaken IF branch does
not make the cell undefined.

**Validates: Requirements 4.3, 4.4, 7.1, 7.2**
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Literal

import pytest
import z3
from hypothesis import given, settings, strategies as st

from backend.compiler.depgraph import build_graph, cone_of, parse_workbook
from backend.compiler.workbook import CellData, LoadedWorkbook, load_workbook_snapshot
from backend.compiler.z3_compile import (
    Compiled,
    compile_cone,
    domain_constraints,
    evaluate_at,
    new_solver,
)
from backend.tests.oracle import OracleError, evaluate_cell

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
PBT = settings(max_examples=200, deadline=None, derandomize=True)


@dataclass(frozen=True)
class Spec:
    cell: str
    kind: Literal["int", "bool"]
    min: int | None
    max: int | None


INPUTS = [Spec("B4", "int", 1, 5000), Spec("B5", "bool", None, None), Spec("B6", "bool", None, None)]
INPUT_CELLS = frozenset(s.cell for s in INPUTS)
TARGET = "B7"


# ------------------------------------------------------------------ helpers


def synthetic(formula: str) -> tuple[LoadedWorkbook, dict]:
    """In-memory workbook: inputs B4..B6 plus one formula at B7."""
    lits = {"B4": Fraction(1), "B5": False, "B6": False}
    cells = {r: CellData(r, None, v, None) for r, v in lits.items()}
    cells[TARGET] = CellData(TARGET, formula, None, None)
    wb = LoadedWorkbook(Path("synthetic.xlsx"), "0" * 64, "Pricing", cells)
    oracle_cells = {**lits, TARGET: formula}
    return wb, oracle_cells


def compile_target(wb: LoadedWorkbook, target: str) -> Compiled:
    graph = build_graph(wb, parse_workbook(wb))
    cone = cone_of(graph, target, INPUT_CELLS)
    return compile_cone(wb, parse_workbook(wb), cone, INPUTS, namespace="rev")


def compile_formula(formula: str) -> tuple[Compiled, dict]:
    wb, oc = synthetic(formula)
    return compile_target(wb, TARGET), oc


def compiled_defined(c: Compiled, b4: int, b5: bool) -> bool:
    return evaluate_at(c, TARGET, {"B4": b4, "B5": b5, "B6": False}) is not None


def oracle_defined(oc: dict, b4: int, b5: bool) -> bool:
    v = evaluate_cell(oc, TARGET, {"B4": Fraction(b4), "B5": b5, "B6": False})
    return not isinstance(v, OracleError)


def undefined_points(c: Compiled, target: str, *extra: z3.BoolRef) -> tuple[z3.CheckSatResult, z3.ModelRef | None]:
    """Check Not(def target) over the declared domain."""
    s = new_solver()
    s.add(c.solver_assertions)
    s.add(domain_constraints(INPUTS, c))
    s.add(z3.Not(c.cells[target].defined))
    s.add(*extra)
    r = s.check()
    return r, (s.model() if r == z3.sat else None)


def model_int(m: z3.ModelRef, c: Compiled, cell: str) -> int:
    return m.eval(c.inputs[cell], model_completion=True).as_long()


b4_points = st.one_of(st.integers(1, 8), st.integers(1, 5000))
points = st.lists(st.tuples(b4_points, st.booleans()), min_size=1, max_size=3)


# ------------------------------------------- 1. branch-aware division


@PBT
@given(
    k=st.integers(1, 5000),
    n=st.integers(0, 1000),
    c=st.integers(0, 1000),
    extra=points,
)
def test_branch_aware_division(k, n, c, extra):
    # (formula, symbolic guarded?, defined at (b4, b5)?)
    forms = [
        (f"=IF(B4={k},{c},{n}/(B4-{k}))", True, lambda b4, b5: True),
        (f"=IF(B4<>{k},{n}/(B4-{k}),{c})", True, lambda b4, b5: True),
        (f"=IF(B5,{n}/(B4-{k}),{c})", False, lambda b4, b5: (not b5) or b4 != k),
        (f"={n}/(B4-{k})", False, lambda b4, b5: b4 != k),
    ]
    pts = [(k, True), (k, False), (max(1, k - 1), True), (min(5000, k + 1), False), *extra]
    for formula, guarded, expected in forms:
        comp, oc = compile_formula(formula)
        for b4, b5 in pts:
            got = compiled_defined(comp, b4, b5)
            assert got == oracle_defined(oc, b4, b5) == expected(b4, b5), (formula, b4, b5)
        status, model = undefined_points(comp, TARGET)
        if guarded:
            assert status == z3.unsat, formula
        else:
            assert status == z3.sat, formula
            assert model_int(model, comp, "B4") == k, formula
        if formula.startswith("=IF(B5"):
            assert z3.is_true(model.eval(comp.inputs["B5"], model_completion=True))


# --------------------------------------------- 2. error propagation


def _num_expr():
    leaves = st.one_of(
        st.integers(0, 9).map(str),
        st.just("B4"),
        st.just("(B5*1)"),
        st.integers(1, 8).map(lambda k: f"(B4-{k})"),
    )
    cmp_ops = st.sampled_from(["=", "<>", "<", "<=", ">", ">="])

    def extend(s):
        cond = st.one_of(
            st.tuples(s, cmp_ops, s).map(lambda t: f"{t[0]}{t[1]}{t[2]}"),
            st.just("B5"),
        )
        return st.one_of(
            st.tuples(s, st.sampled_from("+-*/"), s).map(lambda t: f"({t[0]}{t[1]}{t[2]})"),
            st.tuples(st.sampled_from(["MIN", "MAX"]), s, s).map(lambda t: f"{t[0]}({t[1]},{t[2]})"),
            st.tuples(cond, s, s).map(lambda t: f"IF({t[0]},{t[1]},{t[2]})"),
            s.map(lambda e: f"-({e})"),
        )

    return st.recursive(leaves, extend, max_leaves=8)


@PBT
@given(expr=_num_expr(), pts=points)
def test_undefined_iff_oracle_error(expr, pts):
    comp, oc = compile_formula("=" + expr)
    oc_pts = [*pts, (1, True), (2, False)]
    for b4, b5 in oc_pts:
        assert compiled_defined(comp, b4, b5) == oracle_defined(oc, b4, b5), (expr, b4, b5)


@PBT
@given(k=st.integers(1, 5000), a=st.integers(0, 100), swap=st.booleans(), fn=st.sampled_from(["MIN", "MAX"]))
def test_min_max_with_undefined_argument_is_undefined(k, a, swap, fn):
    args = (f"1/(B4-{k})", str(a)) if not swap else (str(a), f"1/(B4-{k})")
    comp, oc = compile_formula(f"={fn}({args[0]},{args[1]})")
    assert not compiled_defined(comp, k, True)
    assert not oracle_defined(oc, k, True)
    other = k + 1 if k < 5000 else k - 1
    assert compiled_defined(comp, other, True)
    status, _ = undefined_points(comp, TARGET)
    assert status == z3.sat


@PBT
@given(k=st.integers(1, 5000), a=st.integers(0, 100), b=st.integers(0, 100))
def test_unselected_branch_vs_undefined_condition(k, a, b):
    # Undefined value in the unselected branch: IF stays defined.
    unselected, oc1 = compile_formula(f"=IF(B5,{a},1/(B4-{k}))")
    assert compiled_defined(unselected, k, True) and oracle_defined(oc1, k, True)
    assert not compiled_defined(unselected, k, False) and not oracle_defined(oc1, k, False)
    # Undefined condition: IF is undefined even though both branches are defined.
    cond, oc2 = compile_formula(f"=IF(1/(B4-{k})>0,{a},{b})")
    assert not compiled_defined(cond, k, True) and not oracle_defined(oc2, k, True)
    other = k + 1 if k < 5000 else k - 1
    assert compiled_defined(cond, other, True)


# ----------------------------------------- 3. fixtures over the domain


def load_fixture(name: str) -> LoadedWorkbook:
    return load_workbook_snapshot(FIXTURES / name, "Pricing")


def test_declared_domain_is_satisfiable():
    comp = compile_target(load_fixture("pricing_rev1_original.xlsx"), "B24")
    s = new_solver()
    s.add(domain_constraints(INPUTS, comp))
    assert s.check() == z3.sat


def test_original_b24_undefined_only_at_250():
    comp = compile_target(load_fixture("pricing_rev1_original.xlsx"), "B24")
    status, model = undefined_points(comp, "B24")
    assert status == z3.sat
    assert model_int(model, comp, "B4") == 250
    status, _ = undefined_points(comp, "B24", z3.Not(comp.inputs["B4"] == 250))
    assert status == z3.unsat


def test_guarded_b24_defined_over_whole_domain():
    comp = compile_target(load_fixture("pricing_rev3_guarded.xlsx"), "B24")
    status, _ = undefined_points(comp, "B24")
    assert status == z3.unsat


@pytest.mark.parametrize(
    "name",
    ["pricing_rev1_original.xlsx", "pricing_rev2_cap_only.xlsx", "pricing_rev3_repaired.xlsx"],
)
@pytest.mark.parametrize("target", ["B19", "B20", "B21", "B22"])
def test_pricing_targets_defined_over_domain(name, target):
    comp = compile_target(load_fixture(name), target)
    status, model = undefined_points(comp, target)
    assert status == z3.unsat, model
