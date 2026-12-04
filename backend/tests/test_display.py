"""Tests for backend/compiler/display.py. Validates: Requirements 10.4."""

from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import given, strategies as st

from backend.compiler.display import (
    UNDEFINED_DISPLAY,
    bp_to_percent,
    cents_to_dollars,
)


@pytest.mark.parametrize(
    "cents,expected",
    [(5500, "$55.00"), (6105, "$61.05"), (6000, "$60.00"), (0, "$0.00"),
     (5, "$0.05"), (123456, "$1234.56")],
)
def test_cents_demo(cents, expected):
    assert cents_to_dollars(cents) == expected


@pytest.mark.parametrize(
    "bp,expected",
    [(1120, "11.2%"), (1860, "18.6%"), (2000, "20.0%"), (4500, "45.0%"),
     (4000, "40.0%"), (3895, "39.0%"), (0, "0.0%")],
)
def test_bp_demo(bp, expected):
    assert bp_to_percent(bp) == expected


@pytest.mark.parametrize(
    "bp,expected",
    [
        (1125, "11.3%"),
        (1124, "11.2%"),
        (Fraction(22499, 20), "11.2%"),  # 1124.95 bp = 11.2495%
        (Fraction(2249, 2), "11.2%"),    # 1124.5 bp = 11.245%
        (1135, "11.4%"),
        (Fraction(1125), "11.3%"),
        (Fraction(112499999999, 100000000), "11.2%"),
    ],
)
def test_bp_half_up_boundaries(bp, expected):
    assert bp_to_percent(bp) == expected


def test_cents_half_up():
    assert cents_to_dollars(Fraction(1, 2)) == "$0.01"
    assert cents_to_dollars(Fraction(1, 3)) == "$0.00"
    assert cents_to_dollars(Fraction(149, 100)) == "$0.01"
    assert cents_to_dollars(Fraction(150, 100)) == "$0.02"


def test_non_terminating_fraction():
    assert bp_to_percent(Fraction(1616 * 10000, 6500)) == "24.9%"
    assert bp_to_percent(Fraction(1221 * 10000, 6105)) == "20.0%"


def test_negative_values():
    assert cents_to_dollars(-123) == "-$1.23"
    assert cents_to_dollars(Fraction(-1, 2)) == "-$0.01"  # away from zero
    assert cents_to_dollars(Fraction(-1, 3)) == "$0.00"   # no "-$0.00"
    assert bp_to_percent(-500) == "-5.0%"
    assert bp_to_percent(-1125) == "-11.3%"
    assert bp_to_percent(Fraction(-1, 100)) == "0.0%"


def test_none_placeholder():
    assert cents_to_dollars(None) == UNDEFINED_DISPLAY
    assert bp_to_percent(None) == UNDEFINED_DISPLAY


@pytest.mark.parametrize("bad", [1.5, 5500.0, True, False, Decimal("1"), "5"])
def test_type_rejections(bad):
    with pytest.raises(TypeError):
        cents_to_dollars(bad)
    with pytest.raises(TypeError):
        bp_to_percent(bad)


@given(st.integers(min_value=-10**9, max_value=10**9))
def test_property_integer_cents_exact(c):
    s = cents_to_dollars(c)
    digits = s.replace("-", "").replace("$", "").replace(".", "")
    assert int(digits) == abs(c)
    assert s.startswith("-") == (c < 0)


@given(st.integers(min_value=-10**6, max_value=10**6))
def test_property_integer_bp_tenths(bp):
    # An integer bp is a multiple of 0.01%, so its display is within 0.05%.
    shown = Fraction(bp_to_percent(bp).rstrip("%"))
    assert abs(shown - Fraction(bp, 100)) <= Fraction(5, 100)
