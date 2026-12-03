"""Feature: excel-z3-compiler, Property 1: Compiler agrees with oracle.

For well-sorted formulas over the supported subset, and for the real pricing
fixtures, the Z3 compiler (``compile_cone`` + ``evaluate_at``) returns exactly
the value of the independent Fraction oracle. An oracle error value
(``#DIV/0!``) corresponds to the compiler reporting the cell as undefined
(``None``).

**Validates: Requirements 4.1, 4.6, 11.1, 11.2**
"""

from __future__ import annotations

import tempfile
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Literal

import hypothesis
import openpyxl
import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from backend.compiler.depgraph import build_graph, cone_of, parse_workbook
from backend.compiler.workbook import load_workbook_snapshot
from backend.compiler.z3_compile import compile_cone, evaluate_at
from backend.tests.oracle import OracleError, evaluate_cell, load_cells

SHEET = "Pricing"
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


@dataclass(frozen=True)
class Spec:
    cell: str
    kind: Literal["int", "bool"]
    min: int | None
    max: int | None


INPUTS = (
    Spec("B4", "int", 1, 5000),
    Spec("B5", "bool", None, None),
    Spec("B6", "bool", None, None),
)
INPUT_CELLS = frozenset(s.cell for s in INPUTS)


def compile_target(path: Path, target: str):
    wb = load_workbook_snapshot(path, SHEET)
    asts = parse_workbook(wb)
    cone = cone_of(build_graph(wb, asts), target, INPUT_CELLS)
    return compile_cone(wb, asts, cone, INPUTS, namespace="rev")


def assert_agree(compiled, cells, target: str, seats: int, f1: bool, f2: bool, context: str):
    """Compare compiler and oracle; returns the oracle value."""
    values = {"B4": seats, "B5": f1, "B6": f2}
    oracle_inputs = {"B4": Fraction(seats), "B5": f1, "B6": f2}
    expected = evaluate_cell(cells, target, oracle_inputs)
    actual = evaluate_at(compiled, target, values)
    if isinstance(expected, OracleError):
        assert actual is None, f"{context}: oracle {expected!r}, compiler {actual!r}, inputs {values}"
        return expected
    assert actual is not None, f"{context}: oracle {expected!r}, compiler undefined, inputs {values}"
    assert isinstance(actual, bool) == isinstance(expected, bool), (
        f"{context}: sort mismatch oracle {expected!r}, compiler {actual!r}, inputs {values}"
    )
    assert actual == expected, f"{context}: oracle {expected!r}, compiler {actual!r}, inputs {values}"
    return expected


# ---------------------------------------------------------------- generator

K_POOL = [1, 2, 3, 5, 10, 100, 101]
NUM_LITERALS = ["0", "1", "2", "3", "7", "10", "100", "0.5", "0.25", "1.5", "2.75", "0.1"]
CMP_OPS = ["=", "<>", "<", "<=", ">", ">="]


def expr_strategies(nrefs: list[str], brefs: list[str]):
    """Mutually recursive (numeric, Boolean) expression strategies.

    Depth is bounded by the size of the nested ``st.deferred`` draw tree, and
    each strategy is defined once, so the strategy repr stays small.
    """
    # Markers used by the coverage classifier (see _classify):
    #   "(0.0+("  Boolean operand in arithmetic; "IF(0.0+("  numeric IF condition;
    #   "C9"      reference to a cell that is never written.
    num = st.deferred(
        lambda: st.one_of(
            st.sampled_from(NUM_LITERALS),
            st.sampled_from(nrefs),
            st.sampled_from(K_POOL).map(lambda k: f"(B4-{k})"),  # can be zero
            st.tuples(st.sampled_from(["+", "-", "*", "/"]), num, num).map(
                lambda t: f"({t[1]}{t[0]}{t[2]})"
            ),
            # divisions whose denominator is zero exactly when seats == k
            st.tuples(num, st.sampled_from(K_POOL)).map(lambda t: f"({t[0]}/(B4-{t[1]}))"),
            st.tuples(num, st.sampled_from(K_POOL)).map(lambda t: f"({t[0]}/(({t[1]})-B4))"),
            # Boolean operand coerced in arithmetic
            st.tuples(st.sampled_from(["+", "-", "*", "/"]), boo, num).map(
                lambda t: f"(0.0+({t[1]}){t[0]}{t[2]})"
            ),
            st.tuples(st.sampled_from(["+", "-", "*"]), num, boo).map(
                lambda t: f"({t[1]}{t[0]}(0.0+({t[2]})))"
            ),
            boo.map(lambda b: f"(-(0.0+({b})))"),
            num.map(lambda x: f"(-{x})"),
            st.tuples(boo, num, num).map(lambda t: f"IF({t[0]},{t[1]},{t[2]})"),
            # numeric IF condition
            st.tuples(num, num, num).map(lambda t: f"IF(0.0+({t[0]}),{t[1]},{t[2]})"),
            st.tuples(st.sampled_from(["MIN", "MAX"]), st.lists(num, min_size=1, max_size=3)).map(
                lambda t: f"{t[0]}({','.join(t[1])})"
            ),
        )
    )
    boo = st.deferred(
        lambda: st.one_of(
            st.sampled_from(["TRUE", "FALSE"]),
            st.sampled_from(brefs),
            st.tuples(st.sampled_from(CMP_OPS), num, num).map(lambda t: f"({t[1]}{t[0]}{t[2]})"),
            st.tuples(boo, boo, boo).map(lambda t: f"IF({t[0]},{t[1]},{t[2]})"),
            st.tuples(boo, boo).map(lambda t: f"IF({t[0]},{t[1]})"),
            st.tuples(num, boo, boo).map(lambda t: f"IF(0.0+({t[0]}),{t[1]},{t[2]})"),
            st.tuples(st.sampled_from(["=", "<>"]), boo, boo).map(lambda t: f"({t[1]}{t[0]}{t[2]})"),
        )
    )
    return num, boo


@st.composite
def scenarios(draw):
    nrefs = ["B4", "B7", "B8", "C9"]  # seats, two literal cells, one never-written cell
    brefs = ["B5", "B6"]
    formulas: list[tuple[str, str]] = []
    forced_k = None
    n = draw(st.integers(1, 3))
    for i in range(n):
        cell = f"B{10 + i}"
        is_bool = draw(st.booleans())
        num, boo = expr_strategies(nrefs, brefs)
        text = draw(boo if is_bool else num)
        if i == n - 1 and not is_bool and draw(st.integers(0, 99)) < 35:
            # Force a reachable division by zero in the target: the divisor is
            # zero exactly when seats == k, and seats is pinned to k below.
            forced_k = draw(st.sampled_from(K_POOL))
            text = f"({text}/(B4-{forced_k}))"
        if is_bool:
            brefs = brefs + [cell]
        else:
            nrefs = nrefs + [cell]
        formulas.append((cell, "=" + text))
    seats = draw(
        st.one_of(
            st.sampled_from(K_POOL),  # hits (B4-k) == 0 for the k in K_POOL
            st.sampled_from(K_POOL),
            st.sampled_from([1, 4, 5000]),
            st.integers(1, 20),
            st.integers(1, 5000),
        )
    )
    if forced_k is not None:
        seats = forced_k
    return formulas, seats, draw(st.booleans()), draw(st.booleans())


def build_workbook(path: Path, formulas: list[tuple[str, str]]) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET
    ws["B4"] = 1
    ws["B5"] = False
    ws["B6"] = False
    ws["B7"] = 3
    ws["B8"] = 2.5
    for cell, text in formulas:
        ws[cell] = text
    wb.save(path)


COVERAGE: Counter = Counter()
CATEGORIES = (
    "target_error",
    "target_bool",
    "has_division",
    "bool_arith",
    "numeric_if_cond",
    "blank_ref",
)


def _classify(formulas, expected) -> set[str]:
    text = " ".join(f for _, f in formulas)
    cats = set()
    if isinstance(expected, OracleError):
        cats.add("target_error")
    if isinstance(expected, bool):
        cats.add("target_bool")
    if "/" in text:
        cats.add("has_division")
    if "(0.0+(" in text or "(-(0.0+(" in text:
        cats.add("bool_arith")
    if "IF(0.0+(" in text:
        cats.add("numeric_if_cond")
    if "C9" in text:
        cats.add("blank_ref")
    return cats


@settings(max_examples=200, deadline=None, derandomize=True)
@given(scenarios())
def test_generated_formulas_compiler_matches_oracle(scenario):
    """Feature: excel-z3-compiler, Property 1: Compiler agrees with oracle."""
    formulas, seats, f1, f2 = scenario
    target = formulas[-1][0]
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "gen.xlsx"
        build_workbook(path, formulas)
        compiled = compile_target(path, target)
        cells = load_cells(path)
    expected = assert_agree(compiled, cells, target, seats, f1, f2, f"{formulas}")
    COVERAGE["examples"] += 1
    for cat in _classify(formulas, expected):
        hypothesis.event(cat)
        COVERAGE[cat] += 1


def test_generated_coverage_is_meaningful():
    """Runs after the generated test (definition order): the run must have
    exercised error results and every category."""
    total = COVERAGE["examples"]
    if total == 0:
        pytest.skip("generated property test did not run in this session")
    print(f"\nCOVERAGE {dict(COVERAGE)}")
    missing = [c for c in CATEGORIES if COVERAGE[c] == 0]
    assert not missing, f"categories never hit: {missing}; counts {dict(COVERAGE)}"
    assert COVERAGE["target_error"] / total >= 0.15, (
        f"only {COVERAGE['target_error']} of {total} examples hit target_error"
    )


# ------------------------------------------------------- explicit regressions

ERR = None  # expected "undefined / oracle error"
F = Fraction
EXPLICIT_CASES = [
    # (id, formula, seats, B5, B6, expected)
    ("div_reachable_250_error", "=100/(B4-250)", 250, False, False, ERR),
    ("div_reachable_251_value", "=100/(B4-250)", 251, False, False, F(100)),
    ("if_inactive_div_250_is_0", "=IF(B4=250,0,100/(B4-250))", 250, False, False, F(0)),
    ("if_inactive_div_flag_false_7", "=IF(B5,1/(B4-B4),7)", 5, False, False, F(7)),
    ("if_active_div_flag_true_error", "=IF(B5,1/(B4-B4),7)", 5, True, False, ERR),
    ("bool_add_FF", "=B5+B6", 5, False, False, F(0)),
    ("bool_add_TF", "=B5+B6", 5, True, False, F(1)),
    ("bool_add_FT", "=B5+B6", 5, False, True, F(1)),
    ("bool_add_TT", "=B5+B6", 5, True, True, F(2)),
    ("bool_mul10_T", "=B5*10", 5, True, False, F(10)),
    ("bool_mul10_F", "=B5*10", 5, False, False, F(0)),
    ("bool_neg_T", "=-B5", 5, True, False, F(-1)),
    ("bool_neg_F", "=-B5", 5, False, False, F(0)),
    ("bool_unary_plus_T_stays_bool", "=+B5", 5, True, False, True),
    ("bool_unary_plus_F_stays_bool", "=+B5", 5, False, False, False),
    ("bool_unary_plus_add1_T", "=+B5+1", 5, True, False, F(2)),
    ("bool_unary_plus_add1_F", "=+B5+1", 5, False, False, F(1)),
    ("numeric_if_cond_at_3", "=IF(B4-3,10,20)", 3, False, False, F(20)),
    ("numeric_if_cond_at_4", "=IF(B4-3,10,20)", 4, False, False, F(10)),
    ("numeric_if_cond_guards_div_at_3", "=IF(B4-3,1/(B4-3),0)", 3, False, False, F(0)),
    ("blank_ref_plus_1", "=C9+1", 5, False, False, F(1)),
    ("blank_ref_if_cond", "=IF(C9,1,2)", 5, False, False, F(2)),
    ("blank_ref_times_seats", "=B4*C9", 5, False, False, F(0)),
]


@pytest.mark.parametrize(
    "formula,seats,f1,f2,want",
    [pytest.param(*c[1:], id=c[0]) for c in EXPLICIT_CASES],
)
def test_explicit_cases_compiler_matches_oracle(formula, seats, f1, f2, want):
    """Feature: excel-z3-compiler, Property 1: explicit compiler/oracle cases."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "case.xlsx"
        build_workbook(path, [("B10", formula)])
        compiled = compile_target(path, "B10")
        cells = load_cells(path)
    got = assert_agree(compiled, cells, "B10", seats, f1, f2, formula)
    if want is ERR:
        assert isinstance(got, OracleError)
    else:
        assert not isinstance(got, OracleError)
        assert isinstance(got, bool) == isinstance(want, bool)
        assert got == want


# ------------------------------------------------------------------ fixtures

FIXTURE_FILES = [
    "pricing_rev1_original.xlsx",
    "pricing_rev1b_threshold150.xlsx",
    "pricing_rev2_cap_only.xlsx",
    "pricing_rev3_guarded.xlsx",
    "pricing_rev3_repaired.xlsx",
]
TARGETS = ["B18", "B19", "B20", "B21", "B22", "B24"]


@lru_cache(maxsize=None)
def _fixture_compiled(name: str, target: str):
    return compile_target(FIXTURES / name, target)


@lru_cache(maxsize=None)
def _fixture_cells(name: str):
    return load_cells(FIXTURES / name)


def _fixture_examples(test):
    for seats in (100, 101, 150, 151, 250):
        for flag in (True, False):
            for name in FIXTURE_FILES:
                for target in ("B21", "B24"):
                    test = example(name=name, target=target, seats=seats, f1=flag, f2=flag)(test)
    return test


@_fixture_examples
@settings(max_examples=150, deadline=None, derandomize=True)
@given(
    name=st.sampled_from(FIXTURE_FILES),
    target=st.sampled_from(TARGETS),
    seats=st.one_of(st.sampled_from([1, 100, 101, 150, 151, 250, 5000]), st.integers(1, 5000)),
    f1=st.booleans(),
    f2=st.booleans(),
)
def test_fixture_cells_compiler_matches_oracle(name, target, seats, f1, f2):
    """Feature: excel-z3-compiler, Property 1: Compiler agrees with oracle (fixtures)."""
    assert_agree(
        _fixture_compiled(name, target), _fixture_cells(name), target, seats, f1, f2, f"{name}:{target}"
    )
