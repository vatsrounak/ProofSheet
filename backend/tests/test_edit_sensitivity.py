"""Edit sensitivity (task 7.3, Property 8). Requirements 4.6, 11.4, 11.8, 11.9.

Every variant is an openpyxl copy of a fixture written under tmp_path, or a
shipped fixture opened read-only. For each variant and policy the test builds:

* the oracle Failing_Set, by exact Fraction evaluation of every domain point with
  backend/tests/oracle.py (a point fails when the comparison is false or the
  target or threshold is an Excel error);
* the compiled Failing_Set, by asking Z3 over the compiled cone (flags pinned,
  seats bisected) for the maximal runs of failing seat counts.

Both are stored as sorted (B5, B6, first seat, last seat) runs.
"""
from __future__ import annotations

import functools
import re
from fractions import Fraction
from pathlib import Path

import openpyxl
import pytest
import z3

from backend.compiler.depgraph import build_graph, cone_of, parse_workbook
from backend.compiler.ruleset import load_ruleset
from backend.compiler.verify import verify_all, verify_policy
from backend.compiler.workbook import load_workbook_snapshot
from backend.compiler.z3_compile import compile_cone, domain_constraints, new_solver
from backend.tests.oracle import OracleError, evaluate_cell, load_cells

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
CAP_ONLY = FIXTURES / "pricing_rev2_cap_only.xlsx"
REV1B = FIXTURES / "pricing_rev1b_threshold150.xlsx"
RULESET = load_ruleset(FIXTURES / "pricing_ruleset.json")
POLICIES = {p.id: p for p in RULESET.policies}
SEATS_MIN, SEATS_MAX = 1, 5000
FLAGS = [(a, r) for a in (False, True) for r in (False, True)]
VIOLATION = "Violation found"
VERIFIED = "Verified for the stated inputs"

B19_CAP_ONLY = "=B8*(10000-MIN(B18,B10))/10000"
B18_THRESHOLD150 = "=IF(B5,1500,0)+IF(B4>150,2000,0)+IF(B6,1000,0)"
B24_GUARDED = "=IF(B4=250,0,100/(B4-250))"

_OPS = {"<=": lambda x, y: x <= y, ">=": lambda x, y: x >= y}


def canon(text: str | None) -> str | None:
    """SMT-LIB text with Z3's run-dependent let-variable numbers (?x13, $x41) renumbered
    by first appearance. The raw text differs between two runs on the same workbook."""
    if text is None:
        return None
    seen: dict[str, str] = {}
    return re.sub(r"[?$]x\d+", lambda m: seen.setdefault(m.group(0), f"{m.group(0)[0]}v{len(seen)}"), text)


def witness_view(w):
    """Everything about a witness that is stable across runs, with canonical queries."""
    if w is None:
        return None
    return (w.inputs, w.cells, w.violation_kind, w.minimal, w.minimality_reason,
            canon(w.smtlib_witness), canon(w.smtlib_below), w.undefined_cell)


def load(path):
    return load_workbook_snapshot(path, "Pricing")


def edit(tmp_path, changes, name="variant.xlsx"):
    wb = openpyxl.load_workbook(ORIGINAL)
    ws = wb["Pricing"]
    for cell, value in changes.items():
        ws[cell] = value
    path = tmp_path / name
    wb.save(path)
    return path


# ---------------------------------------------------------------- oracle Failing_Set
def _runs(points: dict[tuple[bool, bool], list[int]]) -> frozenset[tuple]:
    out = set()
    for (a, r), seats in points.items():
        start = prev = None
        for s in seats:
            if start is None:
                start = prev = s
            elif s == prev + 1:
                prev = s
            else:
                out.add((a, r, start, prev))
                start = prev = s
        if start is not None:
            out.add((a, r, start, prev))
    return frozenset(out)


def size(runs) -> int:
    return sum(hi - lo + 1 for _, _, lo, hi in runs)


def oracle_failing(path, policy) -> frozenset[tuple]:
    cells = load_cells(path)
    op = _OPS[policy.comparison]
    thr_is_formula = isinstance(cells.get(policy.threshold), str)
    thr_const = None if thr_is_formula else evaluate_cell(cells, policy.threshold)
    points = {f: [] for f in FLAGS}
    for a, r in FLAGS:
        for seats in range(SEATS_MIN, SEATS_MAX + 1):
            inputs = {"B4": Fraction(seats), "B5": a, "B6": r}
            target = evaluate_cell(cells, policy.target, inputs)
            thr = thr_const if not thr_is_formula else evaluate_cell(cells, policy.threshold, inputs)
            if isinstance(target, OracleError) or isinstance(thr, OracleError) or not op(target, thr):
                points[(a, r)].append(seats)
    return _runs(points)


def oracle_witness(runs) -> tuple[int, bool, bool] | None:
    """Smallest seat count, then B5 FALSE before TRUE, then B6 FALSE before TRUE."""
    if not runs:
        return None
    seats, a, r = min((lo, a, r) for a, r, lo, _ in runs)
    return seats, a, r


# ---------------------------------------------------------------- compiled Failing_Set
def compiled_failing(path, policy) -> frozenset[tuple]:
    wb = load(path)
    asts = parse_workbook(wb)
    graph = build_graph(wb, asts)
    input_cells = frozenset(i.cell for i in RULESET.inputs)
    reports = [cone_of(graph, policy.target, input_cells), cone_of(graph, policy.threshold, input_cells)]
    for rep in reports:
        assert rep.checkable
    order = tuple(dict.fromkeys(c for rep in reports for c in rep.order))
    merged = type(reports[0])(reports[0].target, order, (), (), (), (), ())
    compiled = compile_cone(wb, asts, merged, RULESET.inputs, namespace="edit")
    target, thr = compiled.cells[policy.target], compiled.cells[policy.threshold]
    holds = z3.And(target.defined, thr.defined, _OPS[policy.comparison](target.value, thr.value))
    b4 = compiled.inputs["B4"]
    out = set()
    for a, r in FLAGS:
        s = new_solver()
        s.add(compiled.solver_assertions)
        s.add(domain_constraints(RULESET.inputs, compiled))
        s.add(compiled.inputs["B5"] == z3.BoolVal(a), compiled.inputs["B6"] == z3.BoolVal(r))

        def some(lo, hi, want_holds):
            s.push()
            s.add(b4 >= lo, b4 <= hi, holds if want_holds else z3.Not(holds))
            res = s.check()
            s.pop()
            assert res in (z3.sat, z3.unsat), s.reason_unknown()
            return res == z3.sat

        lo = SEATS_MIN
        while lo <= SEATS_MAX and some(lo, SEATS_MAX, False):
            a_, b_ = lo, SEATS_MAX  # smallest failing seat in [lo, SEATS_MAX]
            while a_ < b_:
                mid = (a_ + b_) // 2
                a_, b_ = (a_, mid) if some(lo, mid, False) else (mid + 1, b_)
            first = a_
            a_, b_ = first, SEATS_MAX  # last seat of the failing run starting at first
            while a_ < b_:
                mid = (a_ + b_ + 1) // 2
                a_, b_ = (mid, b_) if not some(first, mid, True) else (a_, mid - 1)
            out.add((a, r, first, a_))
            lo = a_ + 1
    return frozenset(out)


# ---------------------------------------------------------------- per-variant snapshot
class Snapshot:
    def __init__(self, path):
        path = Path(path)
        self.results = {r.check_id: r for r in verify_all(load(path), RULESET)}
        self.oracle = {pid: oracle_failing(path, p) for pid, p in POLICIES.items()}
        self.compiled = {pid: compiled_failing(path, p) for pid, p in POLICIES.items()}

    def signature(self, pid):
        r = self.results[pid]
        return (
            self.compiled[pid],
            r.witness.inputs if r.witness else None,
            canon(r.smtlib_proof),
        )


@functools.cache
def baseline() -> Snapshot:
    return Snapshot(ORIGINAL)


def assert_consistent(snap: Snapshot, pid: str):
    """Compiled Failing_Set equals the oracle's, and the verdict and witness follow from it."""
    r = snap.results[pid]
    assert snap.compiled[pid] == snap.oracle[pid]
    expected = oracle_witness(snap.oracle[pid])
    if expected is None:
        assert r.verdict == VERIFIED
        assert r.witness is None and r.smtlib_proof
    else:
        seats, a, r_flag = expected
        assert r.verdict == VIOLATION
        assert r.witness.inputs == {"B4": seats, "B5": a, "B6": r_flag}
        assert r.smtlib_proof is None


# ---------------------------------------------------------------- the named mutations
def test_original_baseline_failing_sets():
    base = baseline()
    for pid in POLICIES:
        assert size(base.oracle[pid]) == 4900
        assert base.results[pid].verdict == VIOLATION
        assert base.results[pid].witness.inputs == {"B4": 101, "B5": True, "B6": True}
        assert_consistent(base, pid)


def test_original_to_cap_only_by_editing_b19(tmp_path):
    snap = Snapshot(edit(tmp_path, {"B19": B19_CAP_ONLY}))
    base = baseline()
    # discount: Violation found at 101, TRUE, TRUE (4,900 points) becomes Verified (empty)
    assert base.results["discount_cap"].verdict == VIOLATION
    assert size(base.oracle["discount_cap"]) == 4900
    assert snap.results["discount_cap"].verdict == VERIFIED
    assert snap.oracle["discount_cap"] == frozenset()
    assert snap.compiled["discount_cap"] == frozenset()
    assert snap.results["discount_cap"].witness is None
    assert snap.results["discount_cap"].smtlib_proof
    # margin still fails the 20% floor at 101, TRUE, TRUE
    assert snap.results["margin_floor"].verdict == VIOLATION
    assert snap.results["margin_floor"].witness.inputs == {"B4": 101, "B5": True, "B6": True}
    for pid in POLICIES:
        assert_consistent(snap, pid)
    assert snap.signature("discount_cap") != base.signature("discount_cap")
    # the cap leaves the 4,900-point margin Failing_Set unchanged (18.6% still fails)
    assert size(snap.oracle["margin_floor"]) == 4900
    assert snap.signature("margin_floor") == base.signature("margin_floor")
    # the edited copy agrees with the shipped cap-only fixture
    fixture = Snapshot(CAP_ONLY)
    for pid in POLICIES:
        assert fixture.compiled[pid] == snap.compiled[pid]
        assert fixture.results[pid].verdict == snap.results[pid].verdict
        fw, sw = fixture.results[pid].witness, snap.results[pid].witness
        assert (fw.inputs if fw else None) == (sw.inputs if sw else None)


@pytest.mark.parametrize("source", ["fixture", "copy"])
def test_original_to_rev1b_moves_witness_and_shrinks_failing_set(tmp_path, source):
    path = REV1B if source == "fixture" else edit(tmp_path, {"B18": B18_THRESHOLD150})
    snap = Snapshot(path)
    base = baseline()
    for pid in POLICIES:
        assert base.results[pid].witness.inputs == {"B4": 101, "B5": True, "B6": True}
        assert snap.results[pid].verdict == VIOLATION == base.results[pid].verdict
        assert snap.results[pid].witness.inputs == {"B4": 151, "B5": True, "B6": True}
        assert size(base.compiled[pid]) == 4900
        assert size(snap.compiled[pid]) == 4850
        assert size(snap.oracle[pid]) == 4850
        assert_consistent(snap, pid)
        assert snap.signature(pid) != base.signature(pid)


# (id, changes, discount verdict, margin verdict, discount set changed, margin set changed)
THRESHOLD_EDITS = [
    ("b10_4500", {"B10": 4500}, VERIFIED, VIOLATION, True, False),
    ("b10_2500", {"B10": 2500}, VIOLATION, VIOLATION, True, False),
    ("b10_4100", {"B10": 4100}, VIOLATION, VIOLATION, False, False),
    ("b11_1000", {"B11": 1000}, VIOLATION, VERIFIED, False, True),
    ("b11_1500", {"B11": 1500}, VIOLATION, VIOLATION, False, False),
    ("b11_3000", {"B11": 3000}, VIOLATION, VIOLATION, False, True),
    ("b10_and_b11", {"B10": 4500, "B11": 1000}, VERIFIED, VERIFIED, True, True),
    ("b9_cost_4000", {"B9": 4000}, VIOLATION, VERIFIED, False, True),
]


@pytest.mark.parametrize(
    "changes,disc,margin,disc_changed,margin_changed",
    [c[1:] for c in THRESHOLD_EDITS],
    ids=[c[0] for c in THRESHOLD_EDITS],
)
def test_threshold_and_cost_edits_change_verdicts_accordingly(
    tmp_path, changes, disc, margin, disc_changed, margin_changed
):
    snap = Snapshot(edit(tmp_path, changes))
    base = baseline()
    assert snap.results["discount_cap"].verdict == disc
    assert snap.results["margin_floor"].verdict == margin
    for pid, changed in (("discount_cap", disc_changed), ("margin_floor", margin_changed)):
        assert_consistent(snap, pid)
        assert (snap.oracle[pid] != base.oracle[pid]) is changed
        if changed:
            # Property 8: the compiled Failing_Set, smallest Witness or proof differs
            assert snap.signature(pid) != base.signature(pid)
            assert snap.compiled[pid] != base.compiled[pid]
        else:
            assert snap.compiled[pid] == base.compiled[pid]
            assert snap.results[pid].witness.inputs == base.results[pid].witness.inputs


def test_b10_edit_leaves_margin_result_untouched_and_b11_edit_leaves_discount_untouched(tmp_path):
    base = baseline()
    b10 = Snapshot(edit(tmp_path, {"B10": 2500}, "b10.xlsx"))
    b11 = Snapshot(edit(tmp_path, {"B11": 3000}, "b11.xlsx"))
    assert b10.signature("margin_floor") == base.signature("margin_floor")
    assert b11.signature("discount_cap") == base.signature("discount_cap")


# ---------------------------------------------------------------- edits that must change nothing
OUTSIDE_EDITS = [
    ("b24_guarded", {"B24": B24_GUARDED}),
    ("label_a8", {"A8": "List price per seat (cents), renamed"}),
    ("label_a4", {"A4": "Seat count"}),
    ("b22_total", {"B22": "=B19*B4+1"}),
]


@pytest.mark.parametrize("changes", [c[1] for c in OUTSIDE_EDITS], ids=[c[0] for c in OUTSIDE_EDITS])
def test_edits_outside_both_policy_cones_change_nothing(tmp_path, changes):
    snap = Snapshot(edit(tmp_path, changes))
    base = baseline()
    for pid in POLICIES:
        a, b = snap.results[pid], base.results[pid]
        assert a.verdict == b.verdict
        assert witness_view(a.witness) == witness_view(b.witness)  # inputs, cells, queries
        assert canon(a.smtlib_proof) == canon(b.smtlib_proof)
        assert snap.compiled[pid] == base.compiled[pid] == base.oracle[pid]
        assert snap.oracle[pid] == base.oracle[pid]
        assert snap.signature(pid) == base.signature(pid)


def test_b24_edit_changes_only_the_division_check(tmp_path):
    snap = Snapshot(edit(tmp_path, {"B24": B24_GUARDED}))
    base = baseline()
    assert base.results["no_div_error_B24"].verdict == VIOLATION
    assert base.results["no_div_error_B24"].witness.inputs == {"B4": 250, "B5": False, "B6": False}
    assert snap.results["no_div_error_B24"].verdict == VERIFIED
    assert snap.results["no_div_error_B24"].witness is None


def test_label_edit_leaves_division_check_unchanged(tmp_path):
    snap = Snapshot(edit(tmp_path, {"A8": "renamed label"}))
    a, b = snap.results["no_div_error_B24"], baseline().results["no_div_error_B24"]
    assert (a.verdict, witness_view(a.witness), canon(a.smtlib_proof)) == (
        b.verdict, witness_view(b.witness), canon(b.smtlib_proof))
    # only the workbook identity differs
    assert a.workbook_sha256 != b.workbook_sha256


# ---------------------------------------------------------------- Property 8, stated generally
SWEEP = [
    {"B10": 3000}, {"B10": 4000}, {"B10": 4499}, {"B10": 4500}, {"B10": 0},
    {"B11": 1120}, {"B11": 1121}, {"B11": 2486}, {"B11": 2487},
    {"B8": 12000}, {"B9": 5500},
    {"B18": B18_THRESHOLD150}, {"B19": B19_CAP_ONLY},
    {"B18": "=IF(B5,1500,0)+IF(B4>5000,2000,0)+IF(B6,1000,0)"},
    {"B18": "=IF(B5,1500,0)+IF(B4>100,2000,0)"},
]


@pytest.mark.parametrize("changes", SWEEP, ids=lambda c: ",".join(f"{k}={v}"[:30] for k, v in c.items()))
def test_compiled_result_changes_exactly_when_oracle_failing_set_changes(tmp_path, changes):
    snap = Snapshot(edit(tmp_path, changes))
    base = baseline()
    for pid in POLICIES:
        assert_consistent(snap, pid)
        if snap.oracle[pid] != base.oracle[pid]:
            assert snap.signature(pid) != base.signature(pid), pid
            assert snap.compiled[pid] != base.compiled[pid], pid
        else:
            assert snap.compiled[pid] == base.compiled[pid], pid
            assert snap.results[pid].verdict == base.results[pid].verdict, pid
            assert snap.results[pid].witness.inputs == base.results[pid].witness.inputs, pid


def test_verdict_can_stay_while_witness_and_failing_set_move(tmp_path):
    """Property 8: the verdict alone can stay the same while the result set changes."""
    snap = Snapshot(edit(tmp_path, {"B10": 2500}))
    base = baseline()
    r, b = snap.results["discount_cap"], base.results["discount_cap"]
    assert r.verdict == b.verdict == VIOLATION
    assert snap.compiled["discount_cap"] != base.compiled["discount_cap"]
    assert size(snap.compiled["discount_cap"]) > 4900
