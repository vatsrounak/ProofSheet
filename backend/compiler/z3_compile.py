"""Compile a dependency cone into exact Z3 terms with explicit definedness.

Each compiled expression is a ``Term(value, defined, sort)``. ``value`` is a Z3
Real (sort ``"num"``) or Bool (sort ``"bool"``). ``defined`` is a Z3 Bool that
is true when no Excel error occurs on the active evaluation path.

Conventions
-----------
* Only mapped input cells are symbolic: ``z3.Int(cell)`` for int inputs (used
  as ``ToReal`` in arithmetic) and ``z3.Bool(cell)`` for bool inputs. Input
  constants are named by cell, without the prefix. Two calls to
  ``compile_cone`` with different prefixes therefore share the same input
  constants (Z3 identifies constants by name and sort), which the
  preservation check relies on.
* Other literal cells are constants. Numbers are exact rationals built from
  numerator and denominator, never from floats.
* Formula cells get fresh constants ``cell__<namespace>__<ref>`` and
  ``def__<namespace>__<ref>``, tied to their expression by assertions in
  ``Compiled.solver_assertions``. ``namespace`` is a required keyword argument
  matching ``[A-Za-z]([A-Za-z0-9_]*[A-Za-z0-9])?`` with no ``"__"``; anything
  else raises ``ValueError``.
  Collision freedom: a namespace has no ``"__"`` and no leading or trailing
  underscore, and a cell reference has no underscore at all, so splitting a
  symbol name on ``"__"`` recovers (kind, namespace, ref) uniquely. Different
  (namespace, ref) pairs therefore give different names, ``cell__`` and
  ``def__`` names never coincide, and neither can equal a mapped input name,
  because input cells must be plain references (``[A-Za-z]{1,3}[0-9]+``,
  checked, ``ValueError`` otherwise) and contain no underscore.
* Blank ordinary dependencies (``cone.empty``) compile as the constant 0.
* A blocked cone (``not cone.checkable``) never produces a ``Compiled``:
  ``CompileError`` is raised naming ``cone.first_blocker``.

Sort rules (choices documented here)
------------------------------------
* A Bool operand of ``+ - * /`` or unary minus coerces to ``If(b, 1, 0)``.
  Unary plus returns its operand unchanged (value, sort, definedness), as
  Excel and LibreOffice do.
* A numeric IF condition is coerced as ``<> 0``.
* A comparison that mixes a Bool and a number is unsupported (Requirement
  4.5). Two Bool operands may be compared with ``=`` and ``<>`` and with the
  ordered operators (FALSE < TRUE, via the 0/1 coercion).
* IF branches must have the same sort, otherwise ``CompileError``. A 2-argument
  IF yields FALSE on its false branch, as in Excel, so a 2-argument IF with a
  numeric true branch is a mixed-sort IF and is unsupported.
* MIN and MAX accept numeric arguments only. A Bool argument is unsupported,
  because Excel treats Booleans differently in references and literals.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Literal, Mapping, Protocol, Sequence

import re

import z3

from .depgraph import ConeReport
from .formula_parser import Binary, BoolLit, Call, Node, Num, Ref, Unary, Unsupported
from .workbook import LoadedWorkbook

__all__ = [
    "CompileError",
    "Compiled",
    "InputSpecLike",
    "SOLVER_TIMEOUT_MS",
    "Term",
    "capture_query",
    "compile_cone",
    "domain_constraints",
    "evaluate_at",
    "new_solver",
]

SOLVER_TIMEOUT_MS = 3000

_NAMESPACE_RE = re.compile(r"[A-Za-z]([A-Za-z0-9_]*[A-Za-z0-9])?")
_INPUT_CELL_RE = re.compile(r"[A-Za-z]{1,3}[0-9]+")


def _check_namespace(namespace: str) -> None:
    if (
        not isinstance(namespace, str)
        or _NAMESPACE_RE.fullmatch(namespace) is None
        or "__" in namespace
    ):
        raise ValueError(
            f"invalid namespace {namespace!r}: need a nonempty name matching "
            "[A-Za-z]([A-Za-z0-9_]*[A-Za-z0-9])? without '__'"
        )


class CompileError(Exception):
    """A cone cannot be compiled. ``cell`` is the affected cell, if any."""

    def __init__(self, cell: str | None, reason: str) -> None:
        super().__init__(f"{cell}: {reason}" if cell else reason)
        self.cell = cell
        self.reason = reason


class InputSpecLike(Protocol):
    """What the compiler needs from a ruleset input (see ruleset.py)."""

    cell: str
    kind: Literal["int", "bool"]
    min: int | None
    max: int | None


@dataclass(frozen=True)
class Term:
    value: z3.ExprRef
    defined: z3.BoolRef
    sort: Literal["num", "bool"]


@dataclass
class Compiled:
    solver_assertions: list[z3.BoolRef] = field(default_factory=list)
    cells: dict[str, Term] = field(default_factory=dict)
    inputs: dict[str, z3.ExprRef] = field(default_factory=dict)
    # Declared input specs, used by ``evaluate_at`` to validate pins.
    specs: tuple[InputSpecLike, ...] = ()


def new_solver() -> z3.Solver:
    """A solver with the 3 second per-query timeout."""
    s = z3.Solver()
    s.set("timeout", SOLVER_TIMEOUT_MS)
    return s


def _real(value: Fraction) -> z3.ArithRef:
    return z3.Q(value.numerator, value.denominator)


def _num(t: Term) -> z3.ArithRef:
    """Numeric view of a term (Bool coerces to 1 or 0)."""
    return z3.If(t.value, z3.RealVal(1), z3.RealVal(0)) if t.sort == "bool" else t.value


def _blocker_reason(cone: ConeReport, cell: str) -> str:
    if cell in cone.absent:
        return "cell is absent from the workbook (check target or mapped input)"
    for c, why in cone.unsupported:
        if c == cell:
            return f"unsupported formula: {why}"
    for cyc in cone.cycles:
        if cell in cyc:
            return "circular reference: " + ", ".join(cyc)
    if cell in cone.missing:
        return "text or error literal referenced in the cone"
    return "cone is not checkable"


def _tru() -> z3.BoolRef:
    return z3.BoolVal(True)


class _Compiler:
    def __init__(self, terms: dict[str, Term]) -> None:
        self.terms = terms
        self.cell = ""  # cell being compiled, for error messages

    def fail(self, reason: str) -> CompileError:
        return CompileError(self.cell, reason)

    def compile(self, node: Node) -> Term:
        if isinstance(node, Num):
            return Term(_real(node.value), _tru(), "num")
        if isinstance(node, BoolLit):
            return Term(z3.BoolVal(node.value), _tru(), "bool")
        if isinstance(node, Ref):
            t = self.terms.get(node.cell)
            if t is None:
                raise self.fail(f"internal error: reference to {node.cell} outside the cone")
            return t
        if isinstance(node, Unary):
            a = self.compile(node.operand)
            if node.op == "+":
                return a
            return Term(-_num(a), a.defined, "num")
        if isinstance(node, Binary):
            return self._binary(node)
        if isinstance(node, Call):
            return self._call(node)
        if isinstance(node, Unsupported):
            raise self.fail(f"unsupported formula: {node.reason} (offending text: {node.text!r})")
        raise self.fail(f"internal error: unknown node {node!r}")

    def _binary(self, node: Binary) -> Term:
        a = self.compile(node.left)
        b = self.compile(node.right)
        both = z3.And(a.defined, b.defined)
        op = node.op
        if op in ("+", "-", "*", "/"):
            x, y = _num(a), _num(b)
            if op == "+":
                return Term(x + y, both, "num")
            if op == "-":
                return Term(x - y, both, "num")
            if op == "*":
                return Term(x * y, both, "num")
            return Term(x / y, z3.And(both, y != 0), "num")
        if a.sort != b.sort:
            def kind(t: Term) -> str:
                return "bool" if t.sort == "bool" else "number"

            raise self.fail(
                f"comparison mixes Boolean and number: left {_operand_text(node.left)} ({kind(a)}), "
                f"right {_operand_text(node.right)} ({kind(b)}), operator {op}"
            )
        if a.sort == "bool" and op in ("=", "<>"):
            eq = a.value == b.value
            return Term(eq if op == "=" else z3.Not(eq), both, "bool")
        x, y = _num(a), _num(b)
        cmp = {"=": x == y, "<>": x != y, "<": x < y, "<=": x <= y, ">": x > y, ">=": x >= y}[op]
        return Term(cmp, both, "bool")

    def _call(self, node: Call) -> Term:
        if node.name == "IF":
            c = self.compile(node.args[0])
            t = self.compile(node.args[1])
            e = (
                self.compile(node.args[2])
                if len(node.args) == 3
                else Term(z3.BoolVal(False), _tru(), "bool")
            )
            if t.sort != e.sort:
                raise self.fail(
                    "IF branches have different sorts"
                    + (" (2-argument IF yields FALSE when the condition is false)" if len(node.args) == 2 else "")
                )
            cond = c.value if c.sort == "bool" else c.value != 0
            return Term(
                z3.If(cond, t.value, e.value),
                z3.And(c.defined, z3.If(cond, t.defined, e.defined)),
                t.sort,
            )
        args = [self.compile(a) for a in node.args]
        if any(a.sort != "num" for a in args):
            raise self.fail(f"{node.name} with a Boolean argument is not supported")
        acc = args[0].value
        for a in args[1:]:
            better = a.value < acc if node.name == "MIN" else a.value > acc
            acc = z3.If(better, a.value, acc)
        return Term(acc, z3.And(*[a.defined for a in args]), "num")


def compile_cone(
    wb: LoadedWorkbook,
    asts: Mapping[str, Node],
    cone: ConeReport,
    inputs: Sequence[InputSpecLike],
    *,
    namespace: str,
) -> Compiled:
    """Compile every cell of ``cone`` (dependencies first) into Z3.

    ``namespace`` is required and keeps formula symbols of different
    revisions apart (see the module docstring). Raises ``ValueError`` for a
    bad namespace or input cell name, ``CompileError`` for a blocked cone or an
    unsupported construct.
    """
    _check_namespace(namespace)
    for spec in inputs:
        if _INPUT_CELL_RE.fullmatch(spec.cell) is None:
            raise ValueError(f"invalid input cell reference {spec.cell!r}")
    if not cone.checkable:
        blocker = cone.first_blocker
        raise CompileError(blocker, _blocker_reason(cone, blocker) if blocker else "cone is not checkable")

    out = Compiled(specs=tuple(inputs))
    specs = {i.cell: i for i in inputs}
    for cell, spec in specs.items():
        out.inputs[cell] = z3.Int(cell) if spec.kind == "int" else z3.Bool(cell)

    terms = out.cells
    for cell in cone.empty:
        terms[cell] = Term(z3.RealVal(0), _tru(), "num")
    comp = _Compiler(terms)

    for cell in cone.order:
        comp.cell = cell
        if cell in specs:
            raw = out.inputs[cell]
            if specs[cell].kind == "int":
                terms[cell] = Term(z3.ToReal(raw), _tru(), "num")
            else:
                terms[cell] = Term(raw, _tru(), "bool")
            continue
        data = wb.cells.get(cell)
        if data is None:
            raise CompileError(cell, "cell is absent from the workbook")
        if data.formula is not None:
            ast = asts.get(cell)
            if ast is None:
                raise CompileError(cell, "formula was not parsed")
            t = comp.compile(ast)
            const = z3.Real if t.sort == "num" else z3.Bool
            var = const(f"cell__{namespace}__{cell}")
            dvar = z3.Bool(f"def__{namespace}__{cell}")
            out.solver_assertions.append(var == t.value)
            out.solver_assertions.append(dvar == t.defined)
            terms[cell] = Term(var, dvar, t.sort)
            continue
        lit = data.literal
        if isinstance(lit, bool):
            terms[cell] = Term(z3.BoolVal(lit), _tru(), "bool")
        elif isinstance(lit, Fraction):
            terms[cell] = Term(_real(lit), _tru(), "num")
        else:
            raise CompileError(cell, "literal is not a number or Boolean")
    return out


def domain_constraints(inputs: Sequence[InputSpecLike], compiled: Compiled) -> list[z3.BoolRef]:
    """``min <= x <= max`` for each int input. Bool inputs need none."""
    cons: list[z3.BoolRef] = []
    for spec in inputs:
        if spec.kind != "int":
            continue
        x = compiled.inputs[spec.cell]
        if spec.min is not None:
            cons.append(x >= spec.min)
        if spec.max is not None:
            cons.append(x <= spec.max)
    return cons


def _operand_text(node: Node) -> str:
    """Short text for an operand in a diagnostic: cell ref, literal, or 'expression'."""
    if isinstance(node, Ref):
        return node.cell
    if isinstance(node, Num):
        v = node.value
        return str(v.numerator) if v.denominator == 1 else f"{v.numerator}/{v.denominator}"
    if isinstance(node, BoolLit):
        return "TRUE" if node.value else "FALSE"
    return "expression"


def capture_query(solver: z3.Solver) -> str:
    """SMT-LIB text of the solver's active assertions, with declarations.

    Call after ``check()`` and before the matching ``pop()``, otherwise the
    scoped assertions are missing from the text.
    """
    return solver.to_smt2()


def evaluate_at(
    compiled: Compiled, target: str, input_values: Mapping[str, int | bool]
) -> Fraction | bool | None:
    """Exact value of ``target`` with the inputs pinned, None if undefined.

    ``input_values`` must hold exactly the input cells declared when the cone
    was compiled (``compiled.specs``). Int inputs need a real ``int`` (not
    ``bool``) inside ``[min, max]``; bool inputs need a real ``bool``.
    Violations raise ``ValueError`` naming the cell. Uses a fresh solver with
    the 3 second timeout. Raises ``KeyError`` for a cell not in the cone and
    ``RuntimeError`` if the solver does not return sat.
    """
    term = compiled.cells[target]
    declared = {sp.cell: sp for sp in compiled.specs}
    for cell in declared:
        if cell not in input_values:
            raise ValueError(f"missing value for input cell {cell}")
    for cell in input_values:
        if cell not in declared:
            raise ValueError(f"{cell} is not a declared input cell")
    for cell, sp in declared.items():
        v = input_values[cell]
        if sp.kind == "bool":
            if type(v) is not bool:
                raise ValueError(f"input {cell} must be a bool, got {v!r}")
        else:
            if type(v) is not int:
                raise ValueError(f"input {cell} must be an int, got {v!r}")
            if (sp.min is not None and v < sp.min) or (sp.max is not None and v > sp.max):
                raise ValueError(f"input {cell} value {v} outside bounds [{sp.min}, {sp.max}]")
    s = new_solver()
    s.add(compiled.solver_assertions)
    for cell, v in input_values.items():
        raw = compiled.inputs[cell]
        s.add(raw == (z3.BoolVal(v) if isinstance(v, bool) else z3.IntVal(v)))
    status = s.check()
    if status != z3.sat:
        raise RuntimeError(f"evaluation of {target} returned {status}: {s.reason_unknown()}")
    m = s.model()
    if not z3.is_true(m.eval(term.defined, model_completion=True)):
        return None
    val = m.eval(term.value, model_completion=True)
    if term.sort == "bool":
        return z3.is_true(val)
    return Fraction(val.numerator_as_long(), val.denominator_as_long())
