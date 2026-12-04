"""Verdict driver: check one policy or one definedness check over the whole domain.

Implements design Component 6, "Check driver", "Division check" and "Minimal
witness search" (Tasks 5.2 and 5.3). The first violation query decides the
verdict and its sat model is saved. The search then returns the smallest
violating deal over undefined-target, undefined-threshold and failed-comparison
points together, or falls back to the saved witness on any unknown.

Not here yet (TODO): ``verify_preserved`` and ``verify_all`` (Task 5.4).

Choices
-------
* Order: (a) validate mapped inputs, (b) parse, build graph, one cone for the
  target and one for a cell threshold, (c) blockers, (d) compile once over the
  union of the cones with namespace ``"policy"``, (e) domain satisfiability,
  (f) the violation query. Steps (a) to (c) return before any solver is made.
  A blocker in the target cone is reported before one in the threshold cone.
* A literal threshold is compared as an exact rational constant that is always
  defined. ``PolicySpec.threshold_value`` is tested with ``is not None``, so
  ``0`` is a valid threshold.
* The injected ``solver_factory`` makes every checked solver (one per check).
  The Witness_Query is rendered with a throwaway ``z3.Solver()`` that is never
  checked. The factory is therefore called at most once per check.
* ``reason_unknown()`` and ``capture_query`` are called before the matching
  ``pop()``. Values are copied out of the model before the pop.
* Tie-break (Requirement 6.2): Booleans are fixed in worksheet address order (row, then
  column), FALSE before TRUE, with other integer inputs left symbolic. A final pinned
  re-solve reads their exact values and the cell values from one model.
* Witness: after a complete search ``minimal`` is True and the inputs are the
  smallest violating deal (minimized input first, then the other inputs in
  declared order, FALSE before TRUE). On any unknown or unexpected status the
  saved first-sat witness is returned with ``minimal`` False, no below query,
  and a ``minimality_reason`` naming the step and the solver reason.
* Undefined cell: ``Witness.undefined_cell`` names it, and the same name is set
  as ``CheckResult.affected_cell``. Target first, then threshold. For
  ``policy_false`` both are None. For Unable to verify, ``affected_cell`` is
  the blocker, input cell or None.
* ``CheckResult.timeout_ms`` records the three second timeout, because the
  SMT-LIB text does not carry it.
* A comparison of a Boolean with a number is Unable to verify, as the compiler
  treats it as unsupported (Requirement 4.5).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Callable, Literal

import z3

from .depgraph import ConeReport, build_graph, cell_key, cone_of, parse_workbook
from .ruleset import CheckSpec, PolicySpec, Ruleset, validate_ruleset
from .workbook import LoadedWorkbook
from .z3_compile import (
    SOLVER_TIMEOUT_MS,
    CompileError,
    Term,
    capture_query,
    compile_cone,
    domain_constraints,
    new_solver,
)

__all__ = [
    "CheckResult",
    "SavedSat",
    "Verdict",
    "Witness",
    "default_solver",
    "domain_text",
    "verify_defined",
    "verify_policy",
]

Verdict = Literal["Violation found", "Verified for the stated inputs", "Unable to verify"]

NAMESPACE = "policy"

SolverFactory = Callable[[], z3.Solver]
default_solver: SolverFactory = new_solver  # z3.Solver with the 3000 ms timeout


@dataclass(frozen=True)
class Witness:
    inputs: dict[str, int | bool]
    cells: dict[str, Fraction | bool | None]  # None means an Excel error
    violation_kind: Literal["policy_false", "target_undefined"]
    minimal: bool
    minimality_reason: str | None
    smtlib_witness: str
    smtlib_below: str | None
    undefined_cell: str | None = None  # set for target_undefined


@dataclass(frozen=True)
class SavedSat:
    """Exact values read from the model of the first sat violation query."""

    inputs: dict[str, int | bool]
    cells: dict[str, Fraction | bool | None]


@dataclass(frozen=True)
class CheckResult:
    check_id: str
    verdict: Verdict
    workbook_sha256: str
    workbook_name: str
    rule_text: str
    domain_text: str
    timeout_ms: int
    witness: Witness | None
    reason: str | None
    affected_cell: str | None
    smtlib_proof: str | None
    warnings: tuple[str, ...] = ()


def domain_text(ruleset: Ruleset) -> str:
    parts = []
    for i in ruleset.inputs:
        if i.kind == "int":
            parts.append(f"{i.cell} in [{i.min}, {i.max}]")
        else:
            parts.append(f"{i.cell} in {{FALSE, TRUE}}")
    return "; ".join(parts)


@dataclass(frozen=True)
class _Ctx:
    check_id: str
    rule_text: str
    domain: str
    wb: LoadedWorkbook

    def result(self, verdict: Verdict, **kw) -> CheckResult:
        fields = dict(witness=None, reason=None, affected_cell=None, smtlib_proof=None)
        fields.update(kw)
        return CheckResult(
            check_id=self.check_id,
            verdict=verdict,
            workbook_sha256=self.wb.sha256,
            workbook_name=Path(self.wb.path).name,
            rule_text=self.rule_text,
            domain_text=self.domain,
            timeout_ms=SOLVER_TIMEOUT_MS,
            **fields,
        )

    def unable(self, reason: str, cell: str | None = None) -> CheckResult:
        return self.result("Unable to verify", reason=reason, affected_cell=cell)


def _blocker_reason(rep: ConeReport, cell: str, role: str) -> str:
    if cell in rep.absent:
        return "mapped input is absent" if cell != rep.target else f"{role} cell is absent"
    for c, why in rep.unsupported:
        if c == cell:
            return f"unsupported formula: {why}"
    for cyc in rep.cycles:
        if cell in cyc:
            return "circular reference: " + ", ".join(cyc)
    if cell in rep.missing:
        return "text or error literal referenced in the cone"
    return "cone is not checkable"


def _merge(reports: list[ConeReport]) -> ConeReport:
    if len(reports) == 1:
        return reports[0]
    order: list[str] = []
    seen: set[str] = set()
    for rep in reports:
        for c in rep.order:
            if c not in seen:
                seen.add(c)
                order.append(c)
    empty = tuple(dict.fromkeys(c for rep in reports for c in rep.empty))
    return ConeReport(reports[0].target, tuple(order), (), (), (), empty, ())


def _num(t: Term) -> z3.ArithRef:
    return z3.If(t.value, z3.RealVal(1), z3.RealVal(0)) if t.sort == "bool" else t.value


def _compare(op: str, x: z3.ArithRef, y: z3.ArithRef) -> z3.BoolRef:
    return {"<=": x <= y, ">=": x >= y, "<": x < y, ">": x > y, "=": x == y}[op]


def _exact(m: z3.ModelRef, term: Term) -> Fraction | bool | None:
    if not z3.is_true(m.eval(term.defined, model_completion=True)):
        return None
    val = m.eval(term.value, model_completion=True)
    if term.sort == "bool":
        return z3.is_true(val)
    return Fraction(val.numerator_as_long(), val.denominator_as_long())


def _save_sat(m: z3.ModelRef, compiled, ruleset: Ruleset) -> SavedSat:
    inputs: dict[str, int | bool] = {}
    for spec in ruleset.inputs:
        raw = m.eval(compiled.inputs[spec.cell], model_completion=True)
        inputs[spec.cell] = raw.as_long() if spec.kind == "int" else z3.is_true(raw)
    cells = {c: _exact(m, t) for c, t in compiled.cells.items()}
    return SavedSat(inputs, cells)


def _render_witness_query(compiled, domain, violation, inputs) -> str:
    """SMT-LIB text built without a check: assertions, domain, violation, pins."""
    t = z3.Solver()
    t.add(compiled.solver_assertions)
    t.add(domain)
    t.add(violation)
    for cell, v in inputs.items():
        raw = compiled.inputs[cell]
        t.add(raw == (z3.BoolVal(v) if isinstance(v, bool) else z3.IntVal(v)))
    return t.to_smt2()


def _run(
    wb: LoadedWorkbook,
    ruleset: Ruleset,
    solver_factory: SolverFactory,
    *,
    check_id: str,
    rule_text: str,
    target: str,
    comparison: str | None,
    threshold_cell: str | None,
    threshold_value: int | None,
) -> CheckResult:
    ctx = _Ctx(check_id, rule_text, domain_text(ruleset), wb)

    # (a) mapped inputs, before any cone or solver
    issues = validate_ruleset(ruleset, wb)
    if issues:
        return ctx.unable(issues[0].reason, issues[0].cell)

    # (b) cones
    asts = parse_workbook(wb)
    graph = build_graph(wb, asts)
    input_cells = frozenset(i.cell for i in ruleset.inputs)
    roles = [("target", target)]
    if threshold_cell is not None:
        roles.append(("threshold", threshold_cell))
    reports: list[ConeReport] = []
    for role, cell in roles:
        rep = cone_of(graph, cell, input_cells)
        # (c) blockers stop the check before compilation
        if not rep.checkable:
            b = rep.first_blocker
            return ctx.unable(_blocker_reason(rep, b, role) if b else "cone is not checkable", b)
        reports.append(rep)

    # (d) compile
    try:
        compiled = compile_cone(wb, asts, _merge(reports), ruleset.inputs, namespace=NAMESPACE)
    except CompileError as exc:
        return ctx.unable(exc.reason, exc.cell)
    t_target = compiled.cells[target]
    if comparison is None:
        violation = z3.Not(t_target.defined)
    else:
        if threshold_cell is not None:
            t_thr = compiled.cells[threshold_cell]
        else:
            t_thr = Term(z3.RealVal(threshold_value), z3.BoolVal(True), "num")
        if t_target.sort != t_thr.sort:
            def kind(t: Term) -> str:
                return "bool" if t.sort == "bool" else "number"

            thr_name = threshold_cell if threshold_cell is not None else str(threshold_value)
            return ctx.unable(
                f"cannot compare {target} ({kind(t_target)}) with {thr_name} ({kind(t_thr)}) using {comparison}",
                target,
            )
        cmp = _compare(comparison, _num(t_target), _num(t_thr))
        violation = z3.Or(
            z3.Not(t_target.defined),
            z3.Not(t_thr.defined),
            z3.And(t_target.defined, t_thr.defined, z3.Not(cmp)),
        )
    domain = domain_constraints(ruleset.inputs, compiled)

    # (e) domain satisfiability
    S = solver_factory()
    S.add(compiled.solver_assertions)
    S.add(domain)
    status = S.check()
    if status == z3.unsat:
        return ctx.unable("empty domain")
    if status != z3.sat:
        return ctx.unable("solver unknown: " + str(S.reason_unknown()))

    # (f) first violation query. On sat, save the model before the pop.
    S.push()
    S.add(violation)
    status = S.check()
    if status == z3.unsat:
        proof = capture_query(S)  # before the pop
        S.pop()
        return ctx.result("Verified for the stated inputs", smtlib_proof=proof)
    if status != z3.sat:
        reason = str(S.reason_unknown())  # before the pop
        S.pop()
        return ctx.unable("solver unknown: " + reason)
    saved = _save_sat(S.model(), compiled, ruleset)  # before the pop
    S.pop()

    original = _make_witness(
        saved.inputs,
        saved.cells,
        target=target,
        threshold_cell=threshold_cell if comparison is not None else None,
        minimal=False,
        minimality_reason=None,
        smtlib_witness=_render_witness_query(compiled, domain, violation, saved.inputs),
        smtlib_below=None,
    )

    # (g) minimal witness search. Any unknown or unexpected status falls back to `original`.
    witness = _minimize(S, compiled, ruleset, domain, violation, original, target,
                        threshold_cell if comparison is not None else None)
    return ctx.result("Violation found", witness=witness, affected_cell=witness.undefined_cell)


def _make_witness(inputs, cells, *, target, threshold_cell, **kw) -> Witness:
    """Classify by Requirement 7.4 from these cell values: target first, then threshold."""
    undefined = None
    if cells.get(target, True) is None:
        undefined = target
    elif threshold_cell is not None and cells.get(threshold_cell, True) is None:
        undefined = threshold_cell
    return Witness(
        inputs=inputs,
        cells=cells,
        violation_kind="target_undefined" if undefined else "policy_false",
        undefined_cell=undefined,
        **kw,
    )


def _pin(compiled, cell: str, value) -> z3.BoolRef:
    raw = compiled.inputs[cell]
    return raw == (z3.BoolVal(value) if isinstance(value, bool) else z3.IntVal(value))


def _query(S, constraints, *, on_sat=None, capture=False):
    """One scoped query. Reads the model, the reason and the SMT-LIB text before the pop."""
    S.push()
    S.add(*constraints)
    status = S.check()
    reason = text = result = None
    if status == z3.unknown:
        reason = str(S.reason_unknown())
    elif status == z3.sat and on_sat is not None:
        result = on_sat(S.model())
    elif status == z3.unsat and capture:
        text = capture_query(S)
    S.pop()
    return status, reason, text, result


def _minimize(S, compiled, ruleset, domain, violation, original: Witness, target, threshold_cell) -> Witness:
    def fallback(step: str, status, reason) -> Witness:
        why = f"{step} returned {status}" + (f": {reason}" if reason else "")
        return dataclasses.replace(original, minimal=False, minimality_reason=why)

    mspec = ruleset.minimized_input
    mvar = compiled.inputs[mspec.cell]
    lo, hi = mspec.min, mspec.max

    # Binary search for the smallest violating value of the minimized input.
    while lo < hi:
        mid = (lo + hi) // 2
        step = f"binary search {mspec.cell} <= {mid}"
        status, reason, _, _ = _query(S, [violation, mvar <= mid])
        if status == z3.sat:
            hi = mid
        elif status == z3.unsat:
            lo = mid + 1
        else:
            return fallback(step, status, reason)
    s = lo

    # Fix the Boolean inputs in worksheet address order (row, then column, so B5 before B6
    # whatever the ruleset order), FALSE before TRUE. Non-minimized integer inputs stay
    # symbolic here (domain bounds only), so they never constrain the Boolean choice.
    fixed: dict[str, int | bool] = {mspec.cell: s}
    bools = sorted((i for i in ruleset.inputs if i.kind == "bool"), key=lambda i: cell_key(i.cell))
    for spec in bools:
        pins = [_pin(compiled, c, v) for c, v in fixed.items()]
        step = f"fixing {spec.cell} = FALSE"
        status, reason, _, _ = _query(S, [violation, *pins, _pin(compiled, spec.cell, False)])
        if status == z3.sat:
            fixed[spec.cell] = False
        elif status == z3.unsat:
            fixed[spec.cell] = True  # a violation exists at the fixed prefix, so TRUE must hold
        else:
            return fallback(step, status, reason)

    # Pinned re-solve with the minimized input and the Booleans fixed. Reads the exact
    # value of every remaining integer input and of every cell from one model.
    other_ints = [i.cell for i in ruleset.inputs if i.kind == "int" and not i.minimize]
    pins = [_pin(compiled, c, v) for c, v in fixed.items()]

    def read(m):
        ints = {c: m.eval(compiled.inputs[c], model_completion=True).as_long() for c in other_ints}
        return ints, {c: _exact(m, t) for c, t in compiled.cells.items()}

    status, reason, _, res = _query(S, [violation, *pins], on_sat=read)
    if status != z3.sat:
        return fallback("pinned re-solve", status, reason)
    ints, cells = res
    fixed.update(ints)
    final_inputs = {i.cell: fixed[i.cell] for i in ruleset.inputs}  # declared order

    below = None
    if s > mspec.min:
        step = f"below-witness query {mspec.cell} <= {s - 1}"
        status, reason, text, _ = _query(S, [violation, mvar <= s - 1], capture=True)
        if status == z3.sat:
            return fallback(step, status, reason)
        if status != z3.unsat:
            return fallback(step, status, reason)
        below = text

    return _make_witness(
        final_inputs,
        cells,
        target=target,
        threshold_cell=threshold_cell,
        minimal=True,
        minimality_reason=None,
        smtlib_witness=_render_witness_query(compiled, domain, violation, final_inputs),
        smtlib_below=below,
    )


def verify_policy(
    wb: LoadedWorkbook,
    ruleset: Ruleset,
    policy: PolicySpec,
    solver_factory: SolverFactory = default_solver,
) -> CheckResult:
    """Check ``policy.target <comparison> policy.threshold`` over the whole domain."""
    return _run(
        wb,
        ruleset,
        solver_factory,
        check_id=policy.id,
        rule_text=f"{policy.target} {policy.comparison} {policy.threshold}",
        target=policy.target,
        comparison=policy.comparison,
        threshold_cell=policy.threshold_cell,
        threshold_value=policy.threshold_value,
    )


def verify_defined(
    wb: LoadedWorkbook,
    ruleset: Ruleset,
    check: CheckSpec,
    solver_factory: SolverFactory = default_solver,
) -> CheckResult:
    """Check that ``check.target`` is never an Excel error over the whole domain."""
    return _run(
        wb,
        ruleset,
        solver_factory,
        check_id=check.id,
        rule_text=f"{check.target} is defined",
        target=check.target,
        comparison=None,
        threshold_cell=None,
        threshold_value=None,
    )


# TODO(Task 5.4): verify_preserved, verify_all.
