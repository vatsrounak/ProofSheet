"""Display formatting for cents and basis points.

DISPLAY ONLY. The strings produced here are for people. Never feed a
rounded or formatted value back into a check, comparison, witness, or
solver query; checks use the exact rational values.

Rules:
- Inputs are ``int`` or ``fractions.Fraction``. ``float``, ``bool``,
  ``Decimal``, and strings raise ``TypeError``.
- Rounding is half-up on the exact value using integer arithmetic only
  (no float, no Decimal context). Negative values round half away from zero.
- Negative values print with a leading minus: ``-$1.23``, ``-5.0%``.
  A negative value that rounds to zero prints without a sign.
- ``None`` (an undefined cell) prints as ``UNDEFINED_DISPLAY``.
"""

from __future__ import annotations

from fractions import Fraction

UNDEFINED_DISPLAY = "undefined"

__all__ = ["UNDEFINED_DISPLAY", "cents_to_dollars", "bp_to_percent"]


def _as_fraction(value: object) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, Fraction)):
        raise TypeError(
            f"expected int or Fraction, got {type(value).__name__}"
        )
    return Fraction(value)


def _round_half_away(q: Fraction) -> int:
    """Round to an integer, ties away from zero (half-up on magnitude)."""
    n = abs(q)
    r = (2 * n.numerator + n.denominator) // (2 * n.denominator)
    return -r if q < 0 else r


def cents_to_dollars(cents: int | Fraction | None) -> str:
    """Format cents as dollars with two decimals, e.g. 6105 -> "$61.05"."""
    if cents is None:
        return UNDEFINED_DISPLAY
    r = _round_half_away(_as_fraction(cents))
    dollars, c = divmod(abs(r), 100)
    sign = "-" if r < 0 else ""
    return f"{sign}${dollars}.{c:02d}"


def bp_to_percent(bp: int | Fraction | None) -> str:
    """Format basis points as a percent with one decimal, e.g. 1120 -> "11.2%"."""
    if bp is None:
        return UNDEFINED_DISPLAY
    # 1 bp = 0.01%, so tenths of a percent = bp / 10.
    r = _round_half_away(_as_fraction(bp) / 10)
    whole, tenth = divmod(abs(r), 10)
    sign = "-" if r < 0 else ""
    return f"{sign}{whole}.{tenth}%"
