"""Unit tests for backend.compiler.formula_parser (task 2.3). Requirements 2.2, 2.3, 2.4."""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from backend.compiler.formula_parser import (
    Binary,
    BoolLit,
    Call,
    Num,
    Ref,
    Unary,
    Unsupported,
    parse_formula,
)
from backend.compiler.workbook import load_workbook_snapshot

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def n(v) -> Num:
    return Num(Fraction(v))


def r(cell: str) -> Ref:
    return Ref(cell)


def p(text: str):
    return parse_formula(text, "Pricing")


# -- precedence and associativity ---------------------------------------


def test_multiplication_binds_tighter_than_addition():
    assert p("=1+2*3") == Binary("+", n(1), Binary("*", n(2), n(3)))


def test_subtraction_is_left_associative():
    assert p("=1-2-3") == Binary("-", Binary("-", n(1), n(2)), n(3))


def test_division_is_left_associative():
    assert p("=8/4/2") == Binary("/", Binary("/", n(8), n(4)), n(2))


def test_comparison_has_lowest_precedence():
    assert p("=B4>100+1") == Binary(">", r("B4"), Binary("+", n(100), n(1)))


def test_parentheses_override_precedence():
    assert p("=(1+2)*3") == Binary("*", Binary("+", n(1), n(2)), n(3))


def test_unary_minus_binds_tighter_than_multiplication():
    assert p("=-B4*2") == Binary("*", Unary("-", r("B4")), n(2))


def test_double_unary_minus():
    assert p("=--B4") == Unary("-", Unary("-", r("B4")))


def test_unary_plus():
    assert p("=+B4") == Unary("+", r("B4"))


@pytest.mark.parametrize("op", ["=", "<>", "<", "<=", ">", ">="])
def test_each_comparison_operator(op):
    assert p(f"=B4{op}5") == Binary(op, r("B4"), n(5))


def test_missing_leading_equals_is_accepted():
    assert p("1+2") == p("=1+2")


def test_whitespace_is_ignored():
    assert p("= B4 + 1 ") == Binary("+", r("B4"), n(1))


# -- references -----------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["=B4", "=$B$4", "=B$4", "=$B4", "=Pricing!B4", "='Pricing'!B4", "=pricing!b4", "=b4"],
)
def test_reference_forms_normalize_to_b4(text):
    assert p(text) == Ref("B4")


# -- literals ---------------------------------------------------------------


def test_decimal_literal_is_exact():
    assert p("=0.1") == n(Fraction(1, 10))
    assert isinstance(p("=0.1").value, Fraction)


def test_scientific_literal():
    assert p("=1E3") == n(1000)


def test_boolean_literals():
    assert p("=TRUE") == BoolLit(True)
    assert p("=FALSE") == BoolLit(False)


def test_lowercase_boolean_literal():
    assert p("=true") == BoolLit(True)
    assert p("=false") == BoolLit(False)


@pytest.mark.parametrize("text", ["=TRUEX", "=falsey"])
def test_boolean_prefixed_identifiers_are_unsupported(text):
    result = parse_formula(text, "Pricing")
    assert isinstance(result, Unsupported)
    assert not isinstance(result, BoolLit)


# -- functions ---------------------------------------------------------------


def test_if_with_two_arguments():
    assert p("=IF(B5,1)") == Call("IF", (r("B5"), n(1)))


def test_if_with_three_arguments():
    assert p("=IF(B5,1,0)") == Call("IF", (r("B5"), n(1), n(0)))


@pytest.mark.parametrize("text", ["=IF(B5)", "=IF(B5,1,2,3)", "=IF()"])
def test_if_wrong_arity_is_unsupported(text):
    node = p(text)
    assert isinstance(node, Unsupported)
    assert "IF" in node.reason and node.reason


@pytest.mark.parametrize("name", ["MIN", "MAX"])
def test_min_max_arities(name):
    assert p(f"={name}(B4)") == Call(name, (r("B4"),))
    assert p(f"={name}(B4,B5,3)") == Call(name, (r("B4"), r("B5"), n(3)))


@pytest.mark.parametrize("name", ["MIN", "MAX"])
def test_min_max_without_arguments_is_unsupported(name):
    node = p(f"={name}()")
    assert isinstance(node, Unsupported) and node.reason


def test_function_names_are_case_insensitive():
    assert p("=if(b5,1,0)") == Call("IF", (r("B5"), n(1), n(0)))
    assert p("=Min(B4,2)") == Call("MIN", (r("B4"), n(2)))
    assert p("=max(B4,2)") == Call("MAX", (r("B4"), n(2)))


def test_nested_calls():
    assert p("=MAX(MIN(B4,1),2)") == Call("MAX", (Call("MIN", (r("B4"), n(1))), n(2)))


def test_empty_argument_is_unsupported():
    assert isinstance(p("=MIN(B4,)"), Unsupported)


# -- unsupported shapes ---------------------------------------------------------


@pytest.mark.parametrize(
    "text,fragment",
    [
        ("=B4:B6", "B4:B6"),
        ("=B:B", "B:B"),
        ("=Other!B4", "Other!B4"),
        ("='Other Sheet'!B4", "Other Sheet"),
        ("=B4^2", "^"),
        ("=B4%", "%"),
        ("=B4&B5", "&"),
        ('="abc"', "abc"),
        ("=#DIV/0!", "#DIV/0!"),
        ("={1,2}", ""),
        ("=ROUND(B4,0)", "ROUND"),
        ("=SUM(B4)", "SUM"),
        ("=TotalPrice", "TotalPrice"),
    ],
)
def test_unsupported_shapes(text, fragment):
    node = p(text)
    assert isinstance(node, Unsupported), node
    assert node.reason
    assert node.text
    assert fragment in node.text


@pytest.mark.parametrize(
    "text",
    [
        "=1+",
        "=(B4",
        "=",
        "",
        "   ",
        "=B4)",
        "=1+*2",
        "=IF(B4,1",
    ],
)
def test_malformed_formulas_are_unsupported_and_never_raise(text):
    node = p(text)
    assert isinstance(node, Unsupported)
    assert node.reason
    assert node.text is not None


def test_unsupported_covers_whole_formula_when_nested():
    node = p("=B4+ROUND(B5,0)")
    assert isinstance(node, Unsupported)
    assert node.text == "ROUND"


# -- fixture formulas -------------------------------------------------------------


def _formulas(name: str) -> dict[str, str]:
    wb = load_workbook_snapshot(FIXTURES / name, "Pricing")
    return {ref: c.formula for ref, c in wb.cells.items() if c.formula is not None}


ALL_FIXTURES = [
    "pricing_rev1_original.xlsx",
    "pricing_rev1b_threshold150.xlsx",
    "pricing_rev2_cap_only.xlsx",
    "pricing_rev3_guarded.xlsx",
    "pricing_rev3_repaired.xlsx",
    "pricing_circular.xlsx",
    "pricing_unsupported.xlsx",
]


@pytest.mark.parametrize("name", ALL_FIXTURES)
def test_every_fixture_formula_parses_except_unsupported_b19(name):
    for ref, text in _formulas(name).items():
        node = parse_formula(text, "Pricing")
        if name == "pricing_unsupported.xlsx" and ref == "B19":
            assert node == Unsupported("ROUND", node.reason) and node.reason
        else:
            assert not isinstance(node, Unsupported), (name, ref, node)


B18_ORIG = Binary(
    "+",
    Binary(
        "+",
        Call("IF", (r("B5"), n(1500), n(0))),
        Call("IF", (Binary(">", r("B4"), n(100)), n(2000), n(0))),
    ),
    Call("IF", (r("B6"), n(1000), n(0))),
)


def test_original_b18_ast():
    assert parse_formula(_formulas("pricing_rev1_original.xlsx")["B18"], "Pricing") == B18_ORIG


def test_original_b19_ast():
    expected = Binary("/", Binary("*", r("B8"), Binary("-", n(10000), r("B18"))), n(10000))
    assert parse_formula(_formulas("pricing_rev1_original.xlsx")["B19"], "Pricing") == expected


def test_repaired_b19_ast():
    capped = Binary(
        "/",
        Binary("*", r("B8"), Binary("-", n(10000), Call("MIN", (r("B18"), r("B10"))))),
        n(10000),
    )
    floor = Binary("/", Binary("*", r("B9"), n(10000)), Binary("-", n(10000), r("B11")))
    expected = Call("MAX", (capped, floor))
    assert parse_formula(_formulas("pricing_rev3_repaired.xlsx")["B19"], "Pricing") == expected


def test_guarded_b24_ast():
    expected = Call(
        "IF",
        (
            Binary("=", r("B4"), n(250)),
            n(0),
            Binary("/", n(100), Binary("-", r("B4"), n(250))),
        ),
    )
    assert parse_formula(_formulas("pricing_rev3_guarded.xlsx")["B24"], "Pricing") == expected


# -- grid bounds ---------------------------------------------------------


@pytest.mark.parametrize(
    "text, offending",
    [
        ("=A0", "A0"),
        ("=XFE1", "XFE1"),
        ("=A1048577", "A1048577"),
        ("=$XFE$1", "$XFE$1"),
        ("=Pricing!A0", "Pricing!A0"),
        ("=B4+A1048577", "A1048577"),
        ("=IF(B5,XFE1,0)", "XFE1"),
        ("=A01", "A01"),
    ],
)
def test_out_of_grid_reference_is_unsupported(text, offending):
    node = p(text)
    assert isinstance(node, Unsupported)
    assert node.reason
    assert node.text == offending


@pytest.mark.parametrize(
    "text, cell",
    [
        ("=XFD1048576", "XFD1048576"),
        ("=A1", "A1"),
        ("=XFD1", "XFD1"),
        ("=A1048576", "A1048576"),
        ("=$XFD$1048576", "XFD1048576"),
    ],
)
def test_grid_boundary_reference_parses(text, cell):
    assert p(text) == Ref(cell)
