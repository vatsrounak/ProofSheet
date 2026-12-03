"""Excel formula parser for the supported grammar.

Supported: numeric and Boolean literals, same-sheet single-cell references
(``B4``, ``$B$4``, ``Pricing!B4``, ``'Pricing'!B4``), unary ``+``/``-``,
``+ - * /``, comparisons ``= <> < <= > >=``, parentheses, and the functions
IF (2 or 3 arguments), MIN and MAX (one or more arguments).

Precedence, tightest first, all left-associative: unary sign, ``* /``,
``+ -``, comparisons.

Error policy: ``parse_formula`` never raises. If any part of the formula is
outside the grammar or malformed, the *whole formula* is returned as a single
``Unsupported`` node. Its ``text`` is the offending token (or the whole input
when no single token is at fault, e.g. an empty formula or missing operand)
and its ``reason`` explains the problem. Whole-formula granularity keeps the
dependency graph simple: a cell is either fully supported or not.

A leading ``=`` is optional; a formula without one is parsed as if it had one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal, Union

from openpyxl.formula.tokenizer import Token, Tokenizer

__all__ = [
    "Num",
    "BoolLit",
    "Ref",
    "Unary",
    "Binary",
    "Call",
    "Unsupported",
    "Node",
    "parse_formula",
    "to_formula",
]


@dataclass(frozen=True)
class Num:
    """Numeric literal, held as an exact rational."""

    value: Fraction


@dataclass(frozen=True)
class BoolLit:
    """TRUE or FALSE literal."""

    value: bool


@dataclass(frozen=True)
class Ref:
    """Same-sheet single-cell reference, normalized to e.g. ``B4``."""

    cell: str


@dataclass(frozen=True)
class Unary:
    """Prefix sign applied to an operand."""

    op: Literal["-", "+"]
    operand: "Node"


@dataclass(frozen=True)
class Binary:
    """Infix arithmetic or comparison."""

    op: Literal["+", "-", "*", "/", "=", "<>", "<", "<=", ">", ">="]
    left: "Node"
    right: "Node"


@dataclass(frozen=True)
class Call:
    """Call of IF, MIN or MAX (name is upper-cased)."""

    name: Literal["IF", "MIN", "MAX"]
    args: tuple["Node", ...]


@dataclass(frozen=True)
class Unsupported:
    """Construct outside the grammar: offending text and the reason."""

    text: str
    reason: str


Node = Union[Num, BoolLit, Ref, Unary, Binary, Call, Unsupported]

_CELL_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")
_MAX_COL = 16384  # XFD
_MAX_ROW = 1048576
_COMPARISONS = {"=", "<>", "<", "<=", ">", ">="}
_ADDITIVE = {"+", "-"}
_MULTIPLICATIVE = {"*", "/"}
_FUNCTIONS = {"IF", "MIN", "MAX"}
# Binding power of infix operators (higher binds tighter).
_PREC = {**{o: 1 for o in _COMPARISONS}, **{o: 2 for o in _ADDITIVE}, **{o: 3 for o in _MULTIPLICATIVE}}


class _Fail(Exception):
    """Internal: carries the data for an ``Unsupported`` node."""

    def __init__(self, text: str, reason: str) -> None:
        super().__init__(reason)
        self.text = text
        self.reason = reason


def parse_formula(formula: str, sheet: str) -> Node:
    """Parse ``formula`` (cell text such as ``=B4+1``) for worksheet ``sheet``.

    Returns an AST node. Never raises; unsupported or malformed input yields
    an ``Unsupported`` node covering the whole formula.
    """
    try:
        return _Parser(formula, sheet).parse()
    except _Fail as exc:
        return Unsupported(exc.text, exc.reason)
    except Exception as exc:  # safety net: never raise
        return Unsupported(formula, f"internal parser error: {exc!r}")


class _Parser:
    def __init__(self, formula: str, sheet: str) -> None:
        self.sheet = sheet
        self.source = formula
        text = formula.strip()
        if not text:
            raise _Fail(formula, "empty formula")
        if not text.startswith("="):
            text = "=" + text
        if text == "=":
            raise _Fail(formula, "empty formula")
        try:
            items = Tokenizer(text).items
        except Exception as exc:  # TokenizerError, IndexError on unmatched ')', ...
            raise _Fail(formula, f"malformed formula: {exc!r}") from exc
        self.tokens: list[Token] = [t for t in items if t.type != Token.WSPACE]
        self.pos = 0

    # -- token helpers -------------------------------------------------
    def _peek(self) -> Token | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _next(self) -> Token:
        tok = self._peek()
        if tok is None:
            raise _Fail(self.source, "unexpected end of formula")
        self.pos += 1
        return tok

    def parse(self) -> Node:
        node = self._expr(1)
        extra = self._peek()
        if extra is not None:
            raise _Fail(extra.value, f"unexpected token {extra.value!r}")
        return node

    # -- grammar -------------------------------------------------------
    def _expr(self, min_prec: int) -> Node:
        left = self._unary()
        while True:
            tok = self._peek()
            if tok is None or tok.type != Token.OP_IN:
                return left
            op = tok.value
            if op not in _PREC:
                raise _Fail(op, f"unsupported operator {op!r}")
            prec = _PREC[op]
            if prec < min_prec:
                return left
            self.pos += 1
            right = self._expr(prec + 1)  # left-associative
            left = Binary(op, left, right)  # type: ignore[arg-type]

    def _unary(self) -> Node:
        tok = self._peek()
        if tok is not None and tok.type == Token.OP_PRE:
            self.pos += 1
            return Unary(tok.value, self._unary())  # type: ignore[arg-type]
        return self._postfix_check(self._primary())

    def _postfix_check(self, node: Node) -> Node:
        tok = self._peek()
        if tok is not None and tok.type == Token.OP_POST:
            raise _Fail(tok.value, f"unsupported operator {tok.value!r}")
        return node

    def _primary(self) -> Node:
        tok = self._next()
        if tok.type == Token.OPERAND:
            return self._operand(tok)
        if tok.type == Token.FUNC and tok.subtype == Token.OPEN:
            return self._call(tok)
        if tok.type == Token.PAREN and tok.subtype == Token.OPEN:
            inner = self._expr(1)
            close = self._next()
            if not (close.type == Token.PAREN and close.subtype == Token.CLOSE):
                raise _Fail(close.value, f"expected ')' but found {close.value!r}")
            return inner
        if tok.type == Token.ARRAY:
            raise _Fail(tok.value, "array constants are not supported")
        raise _Fail(tok.value, f"unexpected token {tok.value!r}")

    def _operand(self, tok: Token) -> Node:
        if tok.subtype == Token.NUMBER:
            return Num(Fraction(tok.value))
        if tok.subtype == Token.LOGICAL:
            return BoolLit(tok.value.upper() == "TRUE")
        if tok.subtype == Token.TEXT:
            raise _Fail(tok.value, "string literals are not supported")
        if tok.subtype == Token.ERROR:
            raise _Fail(tok.value, "error literals are not supported")
        folded = tok.value.casefold()
        if folded in ("true", "false"):
            return BoolLit(folded == "true")
        return self._reference(tok.value)

    def _reference(self, text: str) -> Node:
        body = text
        if "!" in text:
            prefix, body = text.rsplit("!", 1)
            name = prefix
            if len(name) >= 2 and name.startswith("'") and name.endswith("'"):
                name = name[1:-1].replace("''", "'")
            if name.casefold() != self.sheet.casefold():
                raise _Fail(text, f"reference to another sheet ({prefix})")
        m = _CELL_RE.match(body)
        if not m:
            if ":" in body:
                raise _Fail(text, "ranges are not supported")
            raise _Fail(text, "not a single-cell reference (named range or unknown name)")
        letters, digits = m.group(1).upper(), m.group(2)
        col = 0
        for ch in letters:
            col = col * 26 + (ord(ch) - 64)
        if digits.startswith("0"):
            # Excel normalizes A01 to A1 on entry; a stored formula should never
            # contain it, so treat it (and row 0) as unsupported rather than guess.
            raise _Fail(text, f"row {digits!r} is not a canonical row number in grid A1:XFD1048576")
        row = int(digits)
        if not (1 <= col <= _MAX_COL and 1 <= row <= _MAX_ROW):
            raise _Fail(text, f"cell {letters}{digits} is outside the Excel grid A1:XFD1048576")
        return Ref(f"{letters}{digits}")

    def _call(self, open_tok: Token) -> Node:
        name = open_tok.value[:-1].upper()
        args: list[Node] = []
        nxt = self._peek()
        if nxt is not None and nxt.type == Token.FUNC and nxt.subtype == Token.CLOSE:
            self.pos += 1
        else:
            while True:
                a = self._peek()
                if a is not None and (a.type == Token.SEP or (a.type == Token.FUNC and a.subtype == Token.CLOSE)):
                    raise _Fail(open_tok.value + ")", f"empty argument in {name}")
                args.append(self._expr(1))
                tok = self._next()
                if tok.type == Token.SEP and tok.subtype == Token.ARG:
                    continue
                if tok.type == Token.FUNC and tok.subtype == Token.CLOSE:
                    break
                raise _Fail(tok.value, f"unexpected token {tok.value!r} in arguments of {name}")
        if name not in _FUNCTIONS:
            raise _Fail(name, f"unsupported function {name}")
        if name == "IF" and len(args) not in (2, 3):
            raise _Fail(name, f"IF takes 2 or 3 arguments, got {len(args)}")
        if name in ("MIN", "MAX") and len(args) < 1:
            raise _Fail(name, f"{name} needs at least one argument")
        return Call(name, tuple(args))  # type: ignore[arg-type]


# -- serializer ----------------------------------------------------------


def _num_text(value: Fraction) -> str:
    """Exact decimal text for a Fraction whose denominator is 2^a*5^b."""
    den = value.denominator
    k = 0
    while (10**k) % den != 0:
        k += 1
        if k > 64:
            raise ValueError(f"{value} has no finite decimal form")
    scaled = value.numerator * (10**k // den)
    sign = "-" if scaled < 0 else ""
    digits = str(abs(scaled)).rjust(k + 1, "0")
    if k == 0:
        return sign + digits
    return f"{sign}{digits[:-k]}.{digits[-k:]}"


def _ser(node: Node, nested: bool) -> str:
    if isinstance(node, Num):
        text = _num_text(node.value)
        return f"({text})" if text.startswith("-") else text
    if isinstance(node, BoolLit):
        return "TRUE" if node.value else "FALSE"
    if isinstance(node, Ref):
        return node.cell
    if isinstance(node, Unary):
        text = f"{node.op}{_ser(node.operand, True)}"
        return f"({text})" if nested else text
    if isinstance(node, Binary):
        text = f"{_ser(node.left, True)}{node.op}{_ser(node.right, True)}"
        return f"({text})" if nested else text
    if isinstance(node, Call):
        return f"{node.name}({','.join(_ser(a, False) for a in node.args)})"
    raise ValueError(f"cannot serialize unsupported node: {node.text!r} ({node.reason})")


def to_formula(node: Node) -> str:
    """Serialize ``node`` to canonical formula text with a leading ``=``.

    Every nested Binary/Unary is parenthesized, so the text re-parses to the
    same tree shape up to redundant parentheses (which the AST does not keep).
    Numbers print as exact decimals. A negative ``Num`` (never produced by the
    parser) prints as ``(-x)`` and re-parses as ``Unary``. Raises ``ValueError``
    if the tree contains an ``Unsupported`` node.
    """
    return "=" + _ser(node, False)
