"""Verdict driver: check one policy or one definedness check over the whole domain.

Implements design Component 6, "Check driver", "Division check" and "Minimal
witness search" (Tasks 5.2 and 5.3). The first violation query decides the
verdict and its sat model is saved. The search then returns the smallest
violating deal over undefined-target, undefined-threshold and failed-comparison
points together, or falls back to the saved witness on any unknown.

``verify_preserved`` and ``verify_all`` are Task 5.4.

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
    _check_namespace,
    SOLVER_TIMEOUT_MS,
    CompileError,
    Compiled,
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
    "verify_all",
    "verify_defined",
    "verify_policy",
    "verify_preserved",
]

Verdict = Literal["Violation found", "Verified for the stated inputs", "Unable to verify"]

NAMESPACE = "policy"

SolverFactory = Callable[[], z3.Solver]
default_solver: SolverFactory = new_solver  # z3.Solver with the 3000 ms timeout


@dataclass(frozen=True)
class Witness:
    inputs: dict[str, int | bool]
    cells: dict[str, Fraction | bool | None]  # None means an Excel error
    # "quote_changed" and "quote_undefined" are used only by verify_preserved.
    violation_kind: Literal["policy_false", "target_undefined", "quote_changed", "quote_undefined"]
    minimal: bool
    minimality_reason: str | None
    smtlib_witness: str
    smtlib_below: str | None
    undefined_cell: str | None = None  # set for target_undefined and quote_undefined
    # Preservation only (None for policy checks). baseline_quote is always defined at a
    # witness, because only baseline-compliant deals can violate. candidate_quote None
    # means the candidate quote is an Excel error at the witness.
    baseline_quote: Fraction | None = None
    candidate_quote: Fraction | None = None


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
    # Preservation results only (None for policy checks). ``workbook_sha256`` and
    # ``workbook_name`` then identify the candidate, and these identify the baseline.
    # They are set in every preservation result, whatever the verdict.
    baseline_sha256: str | None = None
    baseline_name: str | None = None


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
    wb: LoadedWorkbook  # the checked workbook; the candidate for a preservation check
    baseline: LoadedWorkbook | None = None

    def result(self, verdict: Verdict, **kw) -> CheckResult:
        fields = dict(witness=None, reason=None, affected_cell=None, smtlib_proof=None)
        if self.baseline is not None:
            fields.update(
                baseline_sha256=self.baseline.sha256, baseline_name=Path(self.baseline.path).name
            )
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
        parts, problem = _policy_parts(
            compiled.cells, target, comparison, threshold_cell, threshold_value
        )
        if parts is None:
            return ctx.unable(problem, target)
        t_target, t_thr, cmp = parts
        violation = z3.Or(
            z3.Not(t_target.defined),
            z3.Not(t_thr.defined),
            z3.And(t_target.defined, t_thr.defined, z3.Not(cmp)),
        )
    domain = domain_constraints(ruleset.inputs, compiled)
    thr = threshold_cell if comparison is not None else None
    return _solve(
        ctx, solver_factory, compiled, ruleset, domain, violation,
        lambda inputs, cells, **kw: _make_witness(
            inputs, cells, target=target, threshold_cell=thr, **kw
        ),
    )


def _policy_parts(cells, target, comparison, threshold_cell, threshold_value):
    """(target term, threshold term, comparison formula), None and a reason on a sort mismatch."""
    t_target = cells[target]
    if threshold_cell is not None:
        t_thr = cells[threshold_cell]
    else:
        t_thr = Term(z3.RealVal(threshold_value), z3.BoolVal(True), "num")
    if t_target.sort != t_thr.sort:
        def kind(t: Term) -> str:
            return "bool" if t.sort == "bool" else "number"

        thr_name = threshold_cell if threshold_cell is not None else str(threshold_value)
        return None, (
            f"cannot compare {target} ({kind(t_target)}) with {thr_name} ({kind(t_thr)}) using {comparison}"
        )
    return (t_target, t_thr, _compare(comparison, _num(t_target), _num(t_thr))), None


def _solve(ctx, solver_factory, compiled, ruleset, domain, violation, make) -> CheckResult:
    """Steps (e) to (g): domain satisfiability, first violation query, minimal witness."""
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

    original = make(
        saved.inputs,
        saved.cells,
        minimal=False,
        minimality_reason=None,
        smtlib_witness=_render_witness_query(compiled, domain, violation, saved.inputs),
        smtlib_below=None,
    )

    # (g) minimal witness search. Any unknown or unexpected status falls back to `original`.
    witness = _minimize(S, compiled, ruleset, domain, violation, original, make)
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


def _minimize(S, compiled, ruleset, domain, violation, original: Witness, make) -> Witness:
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

    return make(
        final_inputs,
        cells,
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


def _label_blocker(rep: ConeReport, role: str, which: str) -> tuple[str, str | None]:
    b = rep.first_blocker
    why = _blocker_reason(rep, b, role) if b else "cone is not checkable"
    return f"{which} workbook: {why}", b


def verify_preserved(
    base_wb: LoadedWorkbook,
    cand_wb: LoadedWorkbook,
    ruleset: Ruleset,
    target_cell: str = "B19",
    solver_factory: SolverFactory = default_solver,
    *,
    base_namespace: str = "base",
    cand_namespace: str = "cand",
) -> CheckResult:
    """Check that every baseline-compliant deal keeps its quoted price in the candidate.

    A deal is baseline-compliant when, in the baseline, the quote is defined and
    every policy's target and threshold are defined and the comparison holds.
    Verified means no such deal has a different or undefined candidate quote.

    Choices:
    * Equal namespaces raise ``ValueError`` before anything else, because the two
      workbooks' formula symbols would collide. That is a caller error, not a verdict.
    * Unable to verify reasons start with "baseline workbook:" or "candidate workbook:".
    * In the result, ``workbook_sha256`` and ``workbook_name`` identify the candidate
      and ``baseline_sha256`` and ``baseline_name`` identify the baseline.
    * ``Witness.cells`` is keyed "baseline!<cell>" and "candidate!<cell>". The witness
      also carries ``baseline_quote`` and ``candidate_quote`` (None means undefined).
      ``violation_kind`` is "quote_changed" or "quote_undefined".
    """
    if base_namespace == cand_namespace:
        raise ValueError(f"base and candidate namespaces must differ, both are {base_namespace!r}")
    _check_namespace(base_namespace)
    _check_namespace(cand_namespace)

    ctx = _Ctx(
        f"preserve_{target_cell}",
        f"baseline-compliant deals keep {target_cell}",
        domain_text(ruleset),
        cand_wb,
        baseline=base_wb,
    )

    # (a) mapped inputs: baseline first, then candidate
    for which, wb in (("baseline", base_wb), ("candidate", cand_wb)):
        issues = validate_ruleset(ruleset, wb)
        if issues:
            return ctx.unable(f"{which} workbook: {issues[0].reason}", issues[0].cell)

    # (b), (c) cones: base quote, base policies (target then threshold), then candidate quote
    base_asts = parse_workbook(base_wb)
    cand_asts = parse_workbook(cand_wb)
    base_graph = build_graph(base_wb, base_asts)
    cand_graph = build_graph(cand_wb, cand_asts)
    input_cells = frozenset(i.cell for i in ruleset.inputs)
    base_roles = [("quote", target_cell)]
    for p in ruleset.policies:
        base_roles.append(("target", p.target))
        if p.threshold_cell is not None:
            base_roles.append(("threshold", p.threshold_cell))
    base_reports: list[ConeReport] = []
    for role, cell in base_roles:
        rep = cone_of(base_graph, cell, input_cells)
        if not rep.checkable:
            reason, b = _label_blocker(rep, role, "baseline")
            return ctx.unable(reason, b)
        base_reports.append(rep)
    cand_rep = cone_of(cand_graph, target_cell, input_cells)
    if not cand_rep.checkable:
        reason, b = _label_blocker(cand_rep, "quote", "candidate")
        return ctx.unable(reason, b)

    # (d) compile both. Mapped input symbols are shared by name.
    try:
        base_c = compile_cone(base_wb, base_asts, _merge(base_reports), ruleset.inputs, namespace=base_namespace)
    except CompileError as exc:
        return ctx.unable(f"baseline workbook: {exc.reason}", exc.cell)
    try:
        cand_c = compile_cone(cand_wb, cand_asts, cand_rep, ruleset.inputs, namespace=cand_namespace)
    except CompileError as exc:
        return ctx.unable(f"candidate workbook: {exc.reason}", exc.cell)

    bq, cq = base_c.cells[target_cell], cand_c.cells[target_cell]
    # Still before any solver: the factory is only called in _solve. Baseline is reported first.
    for which, term in (("baseline", bq), ("candidate", cq)):
        if term.sort != "num":
            return ctx.unable(
                f"{which} workbook: quote {target_cell} is not numeric ({term.sort})", target_cell
            )

    compliant = [bq.defined]
    for p in ruleset.policies:
        parts, problem = _policy_parts(
            base_c.cells, p.target, p.comparison, p.threshold_cell, p.threshold_value
        )
        if parts is None:
            return ctx.unable(f"baseline workbook: {problem}", p.target)
        t_target, t_thr, cmp = parts
        compliant.append(z3.And(t_target.defined, t_thr.defined, cmp))
    unchanged = z3.And(cq.defined, cq.value == bq.value)
    violation = z3.And(*compliant, z3.Not(unchanged))

    merged = Compiled(
        solver_assertions=base_c.solver_assertions + cand_c.solver_assertions,
        cells={
            **{f"baseline!{c}": t for c, t in base_c.cells.items()},
            **{f"candidate!{c}": t for c, t in cand_c.cells.items()},
        },
        inputs=base_c.inputs,
        specs=base_c.specs,
    )
    domain = domain_constraints(ruleset.inputs, merged)

    def make(inputs, cells, **kw) -> Witness:
        base_q, cand_q = cells[f"baseline!{target_cell}"], cells[f"candidate!{target_cell}"]
        undefined = cand_q is None
        return Witness(
            inputs=inputs,
            cells=cells,
            violation_kind="quote_undefined" if undefined else "quote_changed",
            undefined_cell=target_cell if undefined else None,
            baseline_quote=base_q,
            candidate_quote=cand_q,
            **kw,
        )

    return _solve(ctx, solver_factory, merged, ruleset, domain, violation, make)


def verify_all(
    wb: LoadedWorkbook, ruleset: Ruleset, solver_factory: SolverFactory = default_solver
) -> list[CheckResult]:
    """Run every policy, then every check, in ruleset order. Each runs independently
    with its own solver, so one Unable to verify never stops the others."""
    results = [verify_policy(wb, ruleset, p, solver_factory) for p in ruleset.policies]
    results += [verify_defined(wb, ruleset, c, solver_factory) for c in ruleset.checks]
    return results
