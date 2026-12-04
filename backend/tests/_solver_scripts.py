"""Shared helpers for the query-replay and solver-unknown tests (tasks 5.9 to 5.11).

* ``ScriptedSolver`` wraps a real ``new_solver()``. Per check index (1-based, counted over
  every ``check()`` call of one verifier run) a script can say ``"unknown"`` (the real
  solver is not asked), or ``"sat"`` / ``"unsat"`` (the real solver is asked and the test
  fails if its answer differs, so a script documents and enforces the expected trace).
  ``reason_unknown()`` returns the scripted text. Scope depth is recorded at every
  ``reason_unknown()``, ``pop()`` and ``check()``. The model of the first sat violation
  query (the first check at scope depth 1) is copied before the pop. With ``steer`` that
  first query runs through check-with-assumptions ``B4 >= 3000`` so its sat model is far
  from minimal while the asserted state is unchanged.
* ``plan`` runs a check once without unknowns and derives the exact query trace, so tests
  can address "the n-th query after the first sat" by kind.
* ``fresh`` and ``assert_pins`` load exported SMT-LIB text into a new, separate solver.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import z3

from backend.compiler.depgraph import cell_key
from backend.compiler.ruleset import load_ruleset
from backend.compiler.verify import verify_defined, verify_policy
from backend.compiler.workbook import load_workbook_snapshot
from backend.compiler.z3_compile import new_solver

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
REV1B = FIXTURES / "pricing_rev1b_threshold150.xlsx"
CAP_ONLY = FIXTURES / "pricing_rev2_cap_only.xlsx"
GUARDED = FIXTURES / "pricing_rev3_guarded.xlsx"
REPAIRED = FIXTURES / "pricing_rev3_repaired.xlsx"
RULESET = load_ruleset(FIXTURES / "pricing_ruleset.json")
POLICY = {p.id: p for p in RULESET.policies}
DEFINED = RULESET.checks[0]

STEER_MIN = 3000
SOLVER_TIMEOUT_MS = 3000


def load(path):
    return load_workbook_snapshot(path, "Pricing")


def fresh(text: str) -> z3.Solver:
    """A new solver, separate from the verifier's, loaded from exported SMT-LIB text."""
    s = z3.Solver()
    s.from_string(text)
    return s


def pin(cell: str, v):
    return z3.Bool(cell) == v if isinstance(v, bool) else z3.Int(cell) == v


def assert_pins(text: str, inputs: dict) -> None:
    """Text is sat in a fresh solver, its model has these inputs, and no other value of
    any single input is possible (disequality -> unsat)."""
    s = fresh(text)
    assert s.check() == z3.sat
    m = s.model()
    for cell, v in inputs.items():
        got = m.eval(z3.Bool(cell) if isinstance(v, bool) else z3.Int(cell), model_completion=True)
        assert (z3.is_true(got) if isinstance(v, bool) else got.as_long()) == v, cell
    for cell, v in inputs.items():
        s = fresh(text)
        s.add(z3.Not(pin(cell, v)))
        assert s.check() == z3.unsat, cell


def _consts(exprs):
    seen, out, stack = set(), {}, list(exprs)
    while stack:
        e = stack.pop()
        if e.get_id() in seen:
            continue
        seen.add(e.get_id())
        if z3.is_const(e) and e.decl().kind() == z3.Z3_OP_UNINTERPRETED:
            out[e.decl().name()] = e
        stack.extend(e.children())
    return out


class ScriptedSolver:
    def __init__(self, script=None, reason="scripted reason", steer=True):
        self.s = new_solver()
        self.depth = 0
        self.checks = 0
        self.script = dict(script or {})
        self.reason = reason
        self.steer = steer
        self.first_inputs = None
        self.first_cells = None
        self.events: list[tuple[str, int]] = []  # ("pop"|"reason_unknown", depth)
        self.check_log: list[tuple[int, int, str]] = []  # (index, depth, answer)

    def add(self, *a):
        self.s.add(*a)

    def push(self):
        self.depth += 1
        self.s.push()

    def pop(self):
        self.events.append(("pop", self.depth))
        self.depth -= 1
        self.s.pop()

    def _record(self):
        m = self.s.model()
        consts = _consts(self.s.assertions())
        self.first_inputs = {
            "B4": m.eval(z3.Int("B4"), model_completion=True).as_long(),
            "B5": z3.is_true(m.eval(z3.Bool("B5"), model_completion=True)),
            "B6": z3.is_true(m.eval(z3.Bool("B6"), model_completion=True)),
        }
        cells = {}
        for name, c in consts.items():
            if not name.startswith("cell__policy__"):
                continue
            ref = name.rsplit("__", 1)[1]
            if not z3.is_true(m.eval(consts[f"def__policy__{ref}"], model_completion=True)):
                cells[ref] = None
                continue
            v = m.eval(c, model_completion=True)
            if c.sort() == z3.BoolSort():
                cells[ref] = z3.is_true(v)
            else:
                cells[ref] = Fraction(v.numerator_as_long(), v.denominator_as_long())
        self.first_cells = cells

    def check(self):
        self.checks += 1
        want = self.script.get(self.checks)
        if want == "unknown":
            self.check_log.append((self.checks, self.depth, "unknown"))
            return z3.unknown
        first = self.depth == 1 and self.first_inputs is None
        r = z3.unknown
        if first and self.steer:
            r = self.s.check(z3.Int("B4") >= STEER_MIN)
        if r != z3.sat:
            r = self.s.check()
        self.check_log.append((self.checks, self.depth, str(r)))
        if want is not None:
            assert str(r) == want, f"check {self.checks}: scripted {want}, real solver said {r}"
        if first and r == z3.sat:
            self._record()
        return r

    def model(self):
        return self.s.model()

    def reason_unknown(self):
        self.events.append(("reason_unknown", self.depth))
        return self.reason

    def to_smt2(self):
        return self.s.to_smt2()


GUARD_MESSAGE = "check() during witness rendering"


def guard_render(monkeypatch, inner=None) -> dict:
    """Wrap ``verify._render_witness_query`` so ``z3.Solver.check`` raises while it runs.

    The patch is applied only for the duration of one render call and restored in
    ``finally``, so the verifier's own solver and later fresh-solver replays are unaffected.
    Because ``ScriptedSolver`` wraps a real ``z3.Solver``, a check on the verifier's own
    solver during rendering would trip the guard too, which is also a regression.
    ``inner`` replaces the original helper (used for the negative control). Returns a dict
    with the call counter under ``"entered"``.
    """
    from backend.compiler import verify as verify_mod

    original = inner or verify_mod._render_witness_query
    state = {"entered": 0}

    def forbidden(self, *a, **k):
        raise AssertionError(GUARD_MESSAGE)

    def wrapper(*a, **k):
        state["entered"] += 1
        saved = z3.Solver.check
        z3.Solver.check = forbidden
        try:
            return original(*a, **k)
        finally:
            z3.Solver.check = saved

    monkeypatch.setattr(verify_mod, "_render_witness_query", wrapper)
    return state


def run_check(path, kind: str, cid: str, script=None, reason="scripted reason", steer=True):
    """Run one verifier check with one ScriptedSolver. Returns (result, solver)."""
    made: list[ScriptedSolver] = []

    def factory():
        assert not made, "factory must be called once per check"
        made.append(ScriptedSolver(script, reason, steer))
        return made[0]

    wb = load(path)
    if kind == "policy":
        r = verify_policy(wb, RULESET, POLICY[cid], factory)
    else:
        r = verify_defined(wb, RULESET, DEFINED, factory)
    return r, made[0]


def expected_binary_steps(lo: int, hi: int, s: int) -> list[tuple[int, str]]:
    """Independent simulation of the binary search for smallest violating value ``s``."""
    steps = []
    while lo < hi:
        mid = (lo + hi) // 2
        if s <= mid:
            steps.append((mid, "sat"))
            hi = mid
        else:
            steps.append((mid, "unsat"))
            lo = mid + 1
    return steps


@dataclass(frozen=True)
class Plan:
    """Trace of a run without unknowns. ``steps`` holds one (kind, step text, answer) per
    query after the first sat, in order. Check numbers start at 3."""

    result: object
    solver: ScriptedSolver
    steps: tuple[tuple[str, str, str], ...]

    @property
    def total(self) -> int:
        return 2 + len(self.steps)

    def index_of(self, kind: str, nth: int = 0) -> int:
        idx = [i for i, (k, _, _) in enumerate(self.steps) if k == kind]
        return 3 + idx[nth]

    def count(self, kind: str) -> int:
        return sum(1 for k, _, _ in self.steps if k == kind)

    def full_script(self) -> dict[int, str]:
        script = {1: "sat", 2: "sat"}
        script.update({3 + i: ans for i, (_, _, ans) in enumerate(self.steps)})
        return script


def plan(path, kind, cid) -> Plan:
    """Run once without unknowns, then derive the expected query trace independently."""
    r, s = run_check(path, kind, cid)
    assert r.verdict == "Violation found" and r.witness.minimal
    w = r.witness
    m = RULESET.minimized_input
    smin = w.inputs[m.cell]
    steps = [
        ("binary", f"binary search {m.cell} <= {mid}", ans)
        for mid, ans in expected_binary_steps(m.min, m.max, smin)
    ]
    bools = sorted((i for i in RULESET.inputs if i.kind == "bool"), key=lambda i: cell_key(i.cell))
    for spec in bools:
        steps.append(("boolean", f"fixing {spec.cell} = FALSE", "unsat" if w.inputs[spec.cell] else "sat"))
    steps.append(("pinned", "pinned re-solve", "sat"))
    if smin > m.min:
        steps.append(("below", f"below-witness query {m.cell} <= {smin - 1}", "unsat"))
    return Plan(r, s, tuple(steps))
