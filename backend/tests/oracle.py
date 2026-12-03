"""Independent Fraction-based formula oracle (Requirement 11.1).

This module deliberately imports nothing from ``backend.compiler``, ``z3`` or
openpyxl's formula tokenizer. It has its own tokenizer and recursive-descent
parser for the supported subset, and evaluates with exact ``Fraction`` values.

Public API
----------
``evaluate_formula(text, env, sheet="Pricing") -> Value``
    Evaluate one formula string. ``env`` maps cell refs ("B4") to Fraction/bool
    values; refs absent from ``env`` are blank (0).
``load_cells(path, sheet="Pricing") -> dict[str, Fraction | bool | str]``
    Plain openpyxl load (formulas not evaluated). Formula cells keep their text
    (starting with "="); numbers become Fraction (ints exactly, floats through
    ``Fraction(repr(x))``); booleans stay bool; other text stays str.
``evaluate_cell(cells, ref, inputs=None, sheet="Pricing") -> Value``
    Evaluate ``ref``. ``inputs`` override cell contents (the compiler's
    symbolic inputs become concrete values here).
``evaluate_workbook(path, inputs, targets, sheet="Pricing") -> dict[str, Value]``
    load_cells + evaluate_cell for each target.

Value is ``Fraction | bool | OracleError``. ``OracleError`` carries a code such
as "#DIV/0!". ``OracleUnsupported`` is raised for anything outside the subset.

Semantics
---------
* Booleans coerce to 1/0 in arithmetic and MIN/MAX. A numeric IF condition is
  ``!= 0``. A 2-argument IF with a false condition returns FALSE.
* Comparing a Boolean with a number raises OracleUnsupported. Bool vs Bool
  uses Excel's order FALSE < TRUE for every comparison operator.
* Blank (absent) referenced cells are Fraction(0), so as an IF condition they
  are FALSE.
* Errors propagate through arithmetic, comparisons, MIN/MAX (any argument) and
  IF (condition and selected branch only; the other branch is not evaluated).
* The cone of the target (every transitively referenced cell, including
  untaken IF branches) is checked first: any unsupported formula, cycle, or
  referenced text/error literal raises OracleUnsupported, mirroring the
  compiler's conservative blocker rule. The Bool-vs-number comparison check is
  dynamic, so it only fires on evaluated paths.
"""

from __future__ import annotations

import re
from fractions import Fraction
from pathlib import Path
from typing import Mapping, Union


class OracleUnsupported(Exception):
    """Construct outside the supported subset; the message names the text."""


class OracleError:
    """Excel error value."""

    def __init__(self, code: str):
        self.code = code

    def __eq__(self, other):
        return isinstance(other, OracleError) and other.code == self.code

    def __hash__(self):
        return hash(self.code)

    def __repr__(self):
        return f"OracleError({self.code!r})"


Value = Union[Fraction, bool, OracleError]

DIV0 = OracleError("#DIV/0!")

# ---------------------------------------------------------------- tokenizer

_FUNC_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*(?=\()")
_BOOL_RE = re.compile(r"(TRUE|FALSE)(?![A-Za-z0-9_.!(])", re.I)
_REF_RE = re.compile(
    r"(?:(?P<sheet>'[^']+'|[A-Za-z_][A-Za-z0-9_.]*)!)?"
    r"\$?(?P<col>[A-Za-z]{1,3})\$?(?P<row>\d+)(?![A-Za-z0-9_(.])"
)
_NUM_RE = re.compile(r"(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_OPS = ["<=", ">=", "<>", "+", "-", "*", "/", "=", "<", ">", "(", ")", ","]


def _tokenize(text: str, sheet: str):
    s = text[1:] if text.startswith("=") else text
    i, out = 0, []
    while i < len(s):
        c = s[i]
        if c.isspace():
            i += 1
            continue
        m = _FUNC_RE.match(s, i)
        if m:
            out.append(("func", m.group().upper()))
            i = m.end()
            continue
        m = _BOOL_RE.match(s, i)
        if m:
            out.append(("bool", m.group().upper() == "TRUE"))
            i = m.end()
            continue
        m = _REF_RE.match(s, i)
        if m:
            if s[m.end():m.end() + 1] == ":":
                raise OracleUnsupported(f"range at {s[i:]!r}")
            sh = m.group("sheet")
            if sh is not None and sh.strip("'").lower() != sheet.lower():
                raise OracleUnsupported(f"other-sheet reference {m.group()!r}")
            out.append(("ref", m.group("col").upper() + m.group("row")))
            i = m.end()
            continue
        m = _NUM_RE.match(s, i)
        if m:
            if s[m.end():m.end() + 1] == "%":
                raise OracleUnsupported("percent literal")
            out.append(("num", Fraction(m.group())))
            i = m.end()
            continue
        for op in _OPS:
            if s.startswith(op, i):
                out.append(("op", op))
                i += len(op)
                break
        else:
            raise OracleUnsupported(f"unsupported text {s[i:]!r}")
    return out


# ------------------------------------------------------------------- parser
# AST: ("num", F) ("bool", b) ("ref", r) ("neg", n) ("bin", op, l, r)
#      ("call", name, [args])

_CMP = {"=", "<>", "<", "<=", ">", ">="}


class _Parser:
    def __init__(self, toks, text):
        self.t, self.i, self.text = toks, 0, text

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def eat(self, kind=None, val=None):
        tok = self.peek()
        if tok[0] is None or (kind and tok[0] != kind) or (val is not None and tok[1] != val):
            raise OracleUnsupported(f"unexpected token in {self.text!r}")
        self.i += 1
        return tok

    def parse(self):
        node = self.cmp()
        if self.i != len(self.t):
            raise OracleUnsupported(f"trailing tokens in {self.text!r}")
        return node

    def _left(self, sub, ops):
        node = sub()
        while self.peek()[0] == "op" and self.peek()[1] in ops:
            op = self.eat()[1]
            node = ("bin", op, node, sub())
        return node

    def cmp(self):
        return self._left(self.add, _CMP)

    def add(self):
        return self._left(self.mul, {"+", "-"})

    def mul(self):
        return self._left(self.unary, {"*", "/"})

    def unary(self):
        k, v = self.peek()
        if k == "op" and v in ("+", "-"):
            self.eat()
            operand = self.unary()
            return ("neg", operand) if v == "-" else ("pos", operand)
        return self.atom()

    def atom(self):
        k, v = self.peek()
        if k in ("num", "bool", "ref"):
            self.eat()
            return (k, v)
        if k == "op" and v == "(":
            self.eat()
            node = self.cmp()
            self.eat("op", ")")
            return node
        if k == "func":
            self.eat()
            if v not in ("IF", "MIN", "MAX"):
                raise OracleUnsupported(f"function {v}")
            self.eat("op", "(")
            args = [self.cmp()]
            while self.peek() == ("op", ","):
                self.eat()
                args.append(self.cmp())
            self.eat("op", ")")
            if v == "IF" and len(args) not in (2, 3):
                raise OracleUnsupported("IF arity")
            return ("call", v, args)
        raise OracleUnsupported(f"unexpected token in {self.text!r}")


def _parse(text: str, sheet: str):
    return _Parser(_tokenize(text, sheet), text).parse()


def _refs(node, out):
    if node[0] == "ref":
        out.append(node[1])
    elif node[0] in ("neg", "pos"):
        _refs(node[1], out)
    elif node[0] == "bin":
        _refs(node[2], out)
        _refs(node[3], out)
    elif node[0] == "call":
        for a in node[2]:
            _refs(a, out)


# ---------------------------------------------------------------- evaluator


def _num(v):
    return Fraction(1 if v else 0) if isinstance(v, bool) else v


def _eval(node, lookup):
    k = node[0]
    if k in ("num", "bool"):
        return node[1]
    if k == "ref":
        return lookup(node[1])
    if k in ("neg", "pos"):
        v = _eval(node[1], lookup)
        if k == "pos" or isinstance(v, OracleError):
            return v  # unary plus is the identity: keeps type and errors
        return -_num(v)
    if k == "bin":
        op = node[1]
        a = _eval(node[2], lookup)
        b = _eval(node[3], lookup)
        if isinstance(a, OracleError):
            return a
        if isinstance(b, OracleError):
            return b
        if op in _CMP:
            if isinstance(a, bool) != isinstance(b, bool):
                raise OracleUnsupported("comparison of Boolean with number")
            return {
                "=": a == b, "<>": a != b, "<": a < b,
                "<=": a <= b, ">": a > b, ">=": a >= b,
            }[op]
        x, y = _num(a), _num(b)
        if op == "+":
            return x + y
        if op == "-":
            return x - y
        if op == "*":
            return x * y
        return DIV0 if y == 0 else x / y
    name, args = node[1], node[2]
    if name == "IF":
        c = _eval(args[0], lookup)
        if isinstance(c, OracleError):
            return c
        truth = c if isinstance(c, bool) else c != 0
        if truth:
            return _eval(args[1], lookup)
        return _eval(args[2], lookup) if len(args) == 3 else False
    vals = [_eval(a, lookup) for a in args]
    for v in vals:
        if isinstance(v, OracleError):
            return v
    nums = [_num(v) for v in vals]
    return min(nums) if name == "MIN" else max(nums)


def evaluate_formula(text: str, env: Mapping[str, Value], sheet: str = "Pricing") -> Value:
    ast = _parse(text, sheet)
    return _eval(ast, lambda r: env.get(r, Fraction(0)))


# ------------------------------------------------------------ cells / loading


def _to_fraction(x):
    if isinstance(x, bool):
        return x
    if isinstance(x, int):
        return Fraction(x)
    if isinstance(x, float):
        return Fraction(repr(x))
    return x


def load_cells(path, sheet: str = "Pricing") -> dict:
    from openpyxl import load_workbook  # plain load: formulas stay as text

    wb = load_workbook(Path(path), data_only=False)
    try:
        ws = wb[sheet]
        cells = {}
        for row in ws.iter_rows():
            for c in row:
                if c.value is not None:
                    cells[c.coordinate] = _to_fraction(c.value)
        return cells
    finally:
        wb.close()


def _is_formula(v):
    return isinstance(v, str) and v.startswith("=")


def evaluate_cell(cells: Mapping, ref: str, inputs: Mapping[str, Value] | None = None,
                  sheet: str = "Pricing") -> Value:
    inputs = inputs or {}
    asts: dict[str, tuple] = {}

    # Static cone check: unsupported syntax, cycles, text/error literals.
    def visit(r, stack):
        if r in inputs or r in asts:
            return
        if r in stack:
            raise OracleUnsupported("circular reference: " + " -> ".join(stack[stack.index(r):] + [r]))
        v = cells.get(r)
        if v is None:
            return
        if isinstance(v, str) and not _is_formula(v):
            raise OracleUnsupported(f"text or error literal in {r}: {v!r}")
        if not _is_formula(v):
            return
        try:
            ast = _parse(v, sheet)
        except OracleUnsupported as e:
            raise OracleUnsupported(f"{r}: {e}") from None
        deps = []
        _refs(ast, deps)
        for d in deps:
            visit(d, stack + [r])
        asts[r] = ast

    visit(ref, [])

    memo: dict[str, Value] = {}

    def lookup(r):
        if r in inputs:
            return inputs[r]
        if r in memo:
            return memo[r]
        v = cells.get(r)
        if v is None:
            val = Fraction(0)
        elif _is_formula(v):
            val = _eval(asts[r], lookup)
        else:
            val = v
        memo[r] = val
        return val

    return lookup(ref)


def evaluate_workbook(path, inputs: Mapping[str, Value], targets, sheet: str = "Pricing") -> dict:
    cells = load_cells(path, sheet)
    return {t: evaluate_cell(cells, t, inputs, sheet) for t in targets}
