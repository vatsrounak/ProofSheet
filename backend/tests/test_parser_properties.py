"""Feature: excel-z3-compiler, Property 1 (parser stage).

Generated supported formulas parse without Unsupported nodes and round-trip
through the serializer to an equivalent parse.

**Validates: Requirements 2.2**
"""

from __future__ import annotations

import random
from fractions import Fraction

from hypothesis import given, settings
from hypothesis import strategies as st

from backend.compiler.formula_parser import (
    Binary,
    BoolLit,
    Call,
    Num,
    Ref,
    Unary,
    Unsupported,
    parse_formula,
    to_formula,
)

SHEET = "Pricing"
SETTINGS = settings(max_examples=300, deadline=None, derandomize=True)

BINARY_OPS = ["+", "-", "*", "/", "=", "<>", "<", "<=", ">", ">="]
PREC = {"=": 1, "<>": 1, "<": 1, "<=": 1, ">": 1, ">=": 1, "+": 2, "-": 2, "*": 3, "/": 3}
UNARY_PREC = 4
ATOM_PREC = 9

# -- strategies ----------------------------------------------------------

_cells = [f"B{n}" for n in range(4, 25)] + ["A1", "Z99", "AA10"]


def _decimal_fractions() -> st.SearchStrategy[Fraction]:
    ints = st.integers(min_value=0, max_value=10**6).map(Fraction)
    decs = st.tuples(st.integers(0, 10**8), st.integers(1, 4)).map(lambda t: Fraction(t[0], 10 ** t[1]))
    return st.one_of(ints, decs)


_leaves = st.one_of(
    _decimal_fractions().map(Num),
    st.booleans().map(BoolLit),
    st.sampled_from(_cells).map(Ref),
)


def _extend(children: st.SearchStrategy) -> st.SearchStrategy:
    return st.one_of(
        st.tuples(st.sampled_from(["-", "+"]), children).map(lambda t: Unary(t[0], t[1])),
        st.tuples(st.sampled_from(BINARY_OPS), children, children).map(lambda t: Binary(*t)),
        st.lists(children, min_size=2, max_size=3).map(lambda a: Call("IF", tuple(a))),
        st.tuples(st.sampled_from(["MIN", "MAX"]), st.lists(children, min_size=1, max_size=4)).map(
            lambda t: Call(t[0], tuple(t[1]))
        ),
    )


asts = st.recursive(_leaves, _extend, max_leaves=12)


def contains_unsupported(node) -> bool:
    if isinstance(node, Unsupported):
        return True
    if isinstance(node, Unary):
        return contains_unsupported(node.operand)
    if isinstance(node, Binary):
        return contains_unsupported(node.left) or contains_unsupported(node.right)
    if isinstance(node, Call):
        return any(contains_unsupported(a) for a in node.args)
    return False


# -- Excel-style renderer with spelling variants -------------------------


def _num_text(value: Fraction, rng: random.Random) -> str:
    k = 0
    while (10**k) % value.denominator:
        k += 1
    k += rng.choice([0, 0, 1, 2]) if k else 0  # optional trailing zeros
    scaled = value.numerator * (10**k // value.denominator)
    digits = str(scaled).rjust(k + 1, "0")
    return digits if k == 0 else f"{digits[:-k]}.{digits[-k:]}"


def _ref_text(cell: str, rng: random.Random) -> str:
    col = cell.rstrip("0123456789")
    row = cell[len(col):]
    if rng.random() < 0.3:
        col = col.lower()
    if rng.random() < 0.3:
        col = "$" + col
    if rng.random() < 0.3:
        row = "$" + row
    prefix = rng.choice(["", "", "Pricing!", "'Pricing'!", "pricing!", "'PRICING'!"])
    return f"{prefix}{col}{row}"


def _case(name: str, rng: random.Random) -> str:
    return "".join(c.lower() if rng.random() < 0.5 else c.upper() for c in name)


def _ws(rng: random.Random) -> str:
    return rng.choice(["", "", " ", "  "])


def _render(node, rng: random.Random) -> tuple[str, int]:
    text, prec = _render_inner(node, rng)
    if rng.random() < 0.15:  # redundant parentheses
        return f"({_ws(rng)}{text}{_ws(rng)})", ATOM_PREC
    return text, prec


def _render_inner(node, rng: random.Random) -> tuple[str, int]:
    if isinstance(node, Num):
        return _num_text(node.value, rng), ATOM_PREC
    if isinstance(node, BoolLit):
        return ("TRUE" if node.value else "FALSE"), ATOM_PREC
    if isinstance(node, Ref):
        return _ref_text(node.cell, rng), ATOM_PREC
    if isinstance(node, Unary):
        text, prec = _render(node.operand, rng)
        if prec < UNARY_PREC:
            text = f"({text})"
        return f"{node.op}{_ws(rng)}{text}", UNARY_PREC
    if isinstance(node, Binary):
        p = PREC[node.op]
        lt, lp = _render(node.left, rng)
        rt, rp = _render(node.right, rng)
        if lp < p:
            lt = f"({lt})"
        if rp <= p:
            rt = f"({rt})"
        return f"{lt}{_ws(rng)}{node.op}{_ws(rng)}{rt}", p
    if isinstance(node, Call):
        args = [_render(a, rng)[0] for a in node.args]
        sep = "," + _ws(rng)
        return f"{_case(node.name, rng)}({_ws(rng)}{sep.join(args)}{_ws(rng)})", ATOM_PREC
    raise AssertionError(f"unexpected node {node!r}")


# -- properties ----------------------------------------------------------


@SETTINGS
@given(asts)
def test_ast_text_ast_round_trip(ast):
    """Feature: excel-z3-compiler, Property 1 (parser stage): AST -> text -> AST."""
    parsed = parse_formula(to_formula(ast), SHEET)
    assert not contains_unsupported(parsed), parsed
    assert parsed == ast


@SETTINGS
@given(asts, st.randoms(use_true_random=False), st.booleans())
def test_spelling_variants_parse_and_reserialize_idempotently(ast, rng, with_equals):
    """Feature: excel-z3-compiler, Property 1 (parser stage): text -> AST -> text."""
    body, _ = _render(ast, rng)
    text = ("=" if with_equals else "") + body
    parsed = parse_formula(text, SHEET)
    assert not contains_unsupported(parsed), (text, parsed)
    assert parsed == ast, text
    again = parse_formula(to_formula(parsed), SHEET)
    assert again == parsed
