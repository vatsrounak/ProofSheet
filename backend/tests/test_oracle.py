"""Oracle-only regressions (task 4.1): unary plus identity semantics."""

import ast
from fractions import Fraction
from pathlib import Path

from backend.tests.oracle import OracleError, evaluate_formula


def test_unary_plus_keeps_true():
    r = evaluate_formula("=+B5", {"B5": True})
    assert isinstance(r, bool) and r is True


def test_unary_plus_keeps_false():
    r = evaluate_formula("=+B5", {"B5": False})
    assert isinstance(r, bool) and r is False


def test_unary_plus_keeps_number():
    r = evaluate_formula("=+B4", {"B4": Fraction(7)})
    assert r == Fraction(7) and not isinstance(r, bool)


def test_unary_plus_keeps_error():
    r = evaluate_formula("=+(1/(B4-250))", {"B4": Fraction(250)})
    assert r == OracleError("#DIV/0!")


def test_unary_minus_coerces_bool():
    assert evaluate_formula("=-B5", {"B5": True}) == Fraction(-1)
    r = evaluate_formula("=-B5", {"B5": False})
    assert r == 0 and not isinstance(r, bool)


def test_unary_plus_bool_compares_as_bool():
    assert evaluate_formula("=+B5=TRUE", {"B5": True}) is True


def test_unary_plus_bool_arithmetic_coerces():
    assert evaluate_formula("=+B5+1", {"B5": True}) == Fraction(2)


def test_oracle_imports_stay_independent():
    src = (Path(__file__).parent / "oracle.py").read_text()
    names = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            names.append(mod)
            names += [f"{mod}.{a.name}" for a in node.names]
    for n in names:
        assert not n.startswith(("backend.compiler", "compiler", "z3", "openpyxl.formula")), n
