"""Tests for the minimal witness search (task 5.3). Requirements 6.1 to 6.13, 7.3, 7.4."""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import openpyxl
import pytest
import z3

from backend.compiler.ruleset import load_ruleset
from backend.compiler.verify import verify_defined, verify_policy
from backend.compiler.workbook import load_workbook_snapshot

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
CAP_ONLY = FIXTURES / "pricing_rev2_cap_only.xlsx"
REV1B = FIXTURES / "pricing_rev1b_threshold150.xlsx"
RULESET = load_ruleset(FIXTURES / "pricing_ruleset.json")
POLICY = {p.id: p for p in RULESET.policies}
DEFINED = RULESET.checks[0]


def load(path):
    return load_workbook_snapshot(path, "Pricing")


def edit(tmp_path, name, changes):
    wb = openpyxl.load_workbook(ORIGINAL)
    ws = wb["Pricing"]
    for k, v in changes.items():
        ws[k] = v
    p = tmp_path / name
    wb.save(p)
    return p


def fresh(text):
    s = z3.Solver()
    s.from_string(text)
    return s


def pin(cell, v):
    return z3.Bool(cell) == v if isinstance(v, bool) else z3.Int(cell) == v


def assert_replays(w):
    """Witness query is sat and pins exact inputs. Below query is unsat."""
    assert fresh(w.smtlib_witness).check() == z3.sat
    for cell, v in w.inputs.items():
        s = fresh(w.smtlib_witness)
        s.add(z3.Not(pin(cell, v)))
        assert s.check() == z3.unsat
    if w.smtlib_below is not None:
        assert fresh(w.smtlib_below).check() == z3.unsat
        s = fresh(w.smtlib_below)
        s.add(z3.Int("B4") >= w.inputs["B4"])
        assert s.check() == z3.unsat
        s = fresh(w.smtlib_witness)
        s.add(z3.Int("B4") == w.inputs["B4"])
        assert s.check() == z3.sat


@pytest.mark.parametrize("pid", ["discount_cap", "margin_floor"])
def test_original_witness(pid):
    r = verify_policy(load(ORIGINAL), RULESET, POLICY[pid])
    w = r.witness
    assert r.verdict == "Violation found"
    assert w.inputs == {"B4": 101, "B5": True, "B6": True}
    assert w.minimal is True and w.minimality_reason is None
    assert w.violation_kind == "policy_false" and w.undefined_cell is None
    key = {"discount_cap": ("B20", 4500), "margin_floor": ("B21", 1120)}[pid]
    assert (w.cells["B19"], w.cells[key[0]]) == (5500, key[1])  # each cone holds only its own target
    assert w.smtlib_below is not None and "(<= B4 100)" in w.smtlib_below
    assert_replays(w)


@pytest.mark.parametrize("pid", ["discount_cap", "margin_floor"])
def test_threshold_150_witness(pid):
    w = verify_policy(load(REV1B), RULESET, POLICY[pid]).witness
    assert w.inputs == {"B4": 151, "B5": True, "B6": True}
    assert w.minimal is True
    assert "(<= B4 150)" in w.smtlib_below
    assert_replays(w)


def test_division_check_witness():
    r = verify_defined(load(ORIGINAL), RULESET, DEFINED)
    w = r.witness
    assert w.inputs == {"B4": 250, "B5": False, "B6": False}
    assert w.violation_kind == "target_undefined" and w.undefined_cell == "B24"
    assert r.affected_cell == "B24" and w.cells["B24"] is None
    assert w.minimal is True and "(<= B4 249)" in w.smtlib_below
    assert_replays(w)


def test_cap_only():
    wb = load(CAP_ONLY)
    assert verify_policy(wb, RULESET, POLICY["discount_cap"]).verdict == "Verified for the stated inputs"
    w = verify_policy(wb, RULESET, POLICY["margin_floor"]).witness
    assert w.inputs == {"B4": 101, "B5": True, "B6": True}
    assert w.cells["B21"] == 1860 and w.minimal is True
    assert_replays(w)


def test_mixed_numeric_failure_comes_first(tmp_path):
    p = edit(tmp_path, "a.xlsx", {"B11": "=2000+0/(B4-250)"})
    r = verify_policy(load(p), RULESET, POLICY["margin_floor"])
    w = r.witness
    assert w.inputs == {"B4": 101, "B5": True, "B6": True}
    assert w.violation_kind == "policy_false" and w.undefined_cell is None
    assert r.affected_cell is None and w.minimal is True
    assert_replays(w)


def test_mixed_undefined_comes_first(tmp_path):
    p = edit(tmp_path, "b.xlsx", {"B11": "=2000+0/(B4-50)"})
    r = verify_policy(load(p), RULESET, POLICY["margin_floor"])
    w = r.witness
    assert w.inputs == {"B4": 50, "B5": False, "B6": False}
    assert w.violation_kind == "target_undefined" and w.undefined_cell == "B11"
    assert r.affected_cell == "B11" and w.cells["B11"] is None
    assert w.minimal is True and "(<= B4 49)" in w.smtlib_below
    assert_replays(w)


STEER_MIN = 3000


def _consts(exprs):
    """Uninterpreted constants (z3 expressions) appearing in the given assertions."""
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


class Unknowing:
    """Delegates to a real solver. Returns unknown on chosen check numbers.

    With ``steer`` the first violation query (the first check at scope depth 1) runs through
    check-with-assumptions ``B4 >= 3000``, so its sat model is far from minimal while the
    asserted state is unchanged. The model of that first sat check is recorded before the
    pop: exact values of the mapped inputs and of every cell/def constant of the compiled
    namespace in the cone.
    """

    def __init__(self, unknown_on=(), reason="scripted reason", steer=True):
        self.s = z3.Solver()
        self.s.set("timeout", 3000)
        self.depth = 0
        self.checks = 0
        self.unknown_on = set(unknown_on)
        self.reason = reason
        self.steer = steer
        self.first_inputs = None
        self.first_cells = None
        self.events: list[tuple[str, int]] = []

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
        if self.checks in self.unknown_on:
            return z3.unknown
        first = self.depth == 1 and self.first_inputs is None
        r = z3.unknown
        if first and self.steer:
            r = self.s.check(z3.Int("B4") >= STEER_MIN)
        if r != z3.sat:
            r = self.s.check()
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


def run_with(unknown_on, policy="margin_floor", steer=True):
    made: list[Unknowing] = []

    def factory():
        made.append(Unknowing(unknown_on, steer=steer))
        return made[0]

    r = verify_policy(load(ORIGINAL), RULESET, POLICY[policy], factory)
    return r, made[0]


@pytest.fixture(scope="module")
def total_checks():
    _, s = run_with(())
    return s.checks


def test_steered_control_still_minimal():
    r, s = run_with(())
    assert s.first_inputs["B4"] >= STEER_MIN  # the first sat model really was non-minimal
    w = r.witness
    assert r.verdict == "Violation found"
    assert w.inputs == {"B4": 101, "B5": True, "B6": True}
    assert w.minimal is True and w.minimality_reason is None
    assert w.smtlib_below is not None
    assert_replays(w)


@pytest.mark.parametrize("step,where", [
    ("binary search B4 <= 2500", "first"),
    ("pinned re-solve", "pinned"),
    ("below-witness query B4 <= 100", "last"),
])
def test_unknown_fallback_returns_first_sat_model(total_checks, step, where):
    n = total_checks
    assert n >= 6  # domain, first violation, search steps, two Booleans, pinned, below
    idx = {"first": 3, "pinned": n - 1, "last": n}[where]
    r, s = run_with({idx})
    w = r.witness
    rec_in, rec_cells = s.first_inputs, s.first_cells
    print(f"first-SAT inputs [{step}]: {rec_in}")
    assert r.verdict == "Violation found"
    assert rec_in["B4"] >= STEER_MIN
    assert w.inputs == rec_in
    assert w.inputs["B4"] >= STEER_MIN and w.inputs["B4"] != 101
    assert "B21" in rec_cells and "B19" in rec_cells
    for cell, v in rec_cells.items():
        assert w.cells[cell] == v and type(w.cells[cell]) is type(v), cell
    assert set(w.cells) >= set(rec_cells)
    assert w.minimal is False and w.smtlib_below is None
    assert step in w.minimality_reason and "scripted reason" in w.minimality_reason
    # reason read inside the scope, before its pop
    ev = s.events
    i = ev.index(("reason_unknown", 1))
    assert ev[i + 1] == ("pop", 1)
    # classification of the recorded cells
    undefined = "B21" if rec_cells["B21"] is None else None
    assert w.undefined_cell == undefined
    assert w.violation_kind == ("target_undefined" if undefined else "policy_false")
    assert undefined is None and rec_cells["B21"] < 2000  # margin_floor fails by value here
    # witness query is sat and pins exactly the recorded inputs
    assert fresh(w.smtlib_witness).check() == z3.sat
    for cell, v in rec_in.items():
        q = fresh(w.smtlib_witness)
        q.add(z3.Not(pin(cell, v)))
        assert q.check() == z3.unsat, cell


def test_unknown_on_boolean_fixing_falls_back(total_checks):
    n = total_checks
    r, s = run_with({n - 3})
    assert r.verdict == "Violation found" and r.witness.minimal is False
    assert "fixing B5 = FALSE" in r.witness.minimality_reason or "fixing B6 = FALSE" in r.witness.minimality_reason
    assert ("reason_unknown", 1) in s.events
    assert r.witness.inputs == s.first_inputs


def test_mixed_type_policy_names_both_operands(tmp_path):
    p = edit(tmp_path, "bool_target.xlsx", {"B20": "=B5"})
    r = verify_policy(load(p), RULESET, POLICY["discount_cap"])
    assert r.verdict == "Unable to verify" and r.affected_cell == "B20"
    assert "B20 (bool)" in r.reason and "B10 (number)" in r.reason and "<=" in r.reason


def test_mixed_type_compile_names_both_operands(tmp_path):
    p = edit(tmp_path, "cmp.xlsx", {"B19": "=IF(B5=1,B8,B8)"})
    r = verify_policy(load(p), RULESET, POLICY["discount_cap"])
    assert r.verdict == "Unable to verify"
    assert "left B5 (bool)" in r.reason and "right 1 (number)" in r.reason
    assert r.affected_cell == "B19"


# --- Boolean tie-breaking (Requirement 6.2) ---------------------------------------------

import json


def tie_case(tmp_path, inputs, formula, extra=None):
    """Tiny workbook plus ruleset (inputs in the given order). Policy: B20 <= B10."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Pricing"
    ws["B4"], ws["B5"], ws["B6"], ws["B10"] = 1, False, False, 0
    for k, v in (extra or {}).items():
        ws[k] = v
    ws["B20"] = formula
    xlsx = tmp_path / "tie.xlsx"
    wb.save(xlsx)
    rs = {
        "sheet": "Pricing",
        "inputs": inputs,
        "policies": [{"id": "p", "description": "d", "target": "B20", "comparison": "<=", "threshold": "B10"}],
        "checks": [{"id": "c", "kind": "defined", "target": "B20"}],
    }
    rpath = tmp_path / "rs.json"
    rpath.write_text(json.dumps(rs))
    ruleset = load_ruleset(rpath)
    return load(xlsx), ruleset, ruleset.policies[0]


def _int(cell, lo, hi, minimize=False):
    return {"cell": cell, "kind": "int", "min": lo, "max": hi, "minimize": minimize}


def _bool(cell):
    return {"cell": cell, "kind": "bool", "min": None, "max": None, "minimize": False}


def test_bool_order_follows_address_not_ruleset_order(tmp_path):
    inputs = [_int("B4", 1, 5000, True), _bool("B6"), _bool("B5")]
    wb, rs, pol = tie_case(tmp_path, inputs, "=IF(B5=B6,0,9999)")
    r = verify_policy(wb, rs, pol)
    w = r.witness
    assert w.inputs == {"B4": 1, "B6": True, "B5": False}
    assert w.minimal is True and w.smtlib_below is None  # B4 is at its domain minimum
    assert_replays(w)
    # (B5=TRUE, B6=FALSE) also violates: with B5 a TRUE literal and only B6 an input
    wb2, rs2, pol2 = tie_case(
        tmp_path, [_int("B4", 1, 5000, True), _bool("B6")], "=IF(B5=B6,0,9999)", extra={"B5": True}
    )
    assert verify_policy(wb2, rs2, pol2).witness.inputs == {"B4": 1, "B6": False}


def test_bool_order_with_below_witness(tmp_path):
    inputs = [_int("B4", 5, 5000, True), _bool("B6"), _bool("B5")]
    wb, rs, pol = tie_case(tmp_path, inputs, "=IF(B4>=7,IF(B5=B6,0,9999),0)")
    w = verify_policy(wb, rs, pol).witness
    assert w.inputs == {"B4": 7, "B6": True, "B5": False}
    assert w.minimal is True and w.smtlib_below is not None and "(<= B4 6)" in w.smtlib_below
    assert fresh(w.smtlib_below).check() == z3.unsat
    wb2, rs2, pol2 = tie_case(
        tmp_path, [_int("B4", 5, 5000, True), _bool("B6")],
        "=IF(B4>=7,IF(B5=B6,0,9999),0)", extra={"B5": True},
    )
    assert verify_policy(wb2, rs2, pol2).witness.inputs == {"B4": 7, "B6": False}


def test_other_integer_stays_symbolic_while_fixing_bools(tmp_path):
    inputs = [_int("B4", 1, 5000, True), _int("C4", 0, 1), _bool("B5"), _bool("B6")]
    wb, rs, pol = tie_case(
        tmp_path, inputs, "=IF(C4=0,IF(B5,0,9999),IF(B5,9999,0))", extra={"C4": 0}
    )
    w = verify_policy(wb, rs, pol).witness
    assert w.inputs == {"B4": 1, "C4": 0, "B5": False, "B6": False}
    assert w.minimal is True
    for cell, bad in [("C4", z3.Int("C4") != 0), ("B5", z3.Bool("B5") != False),  # noqa: E712
                      ("B6", z3.Bool("B6") != False), ("B4", z3.Int("B4") != 1)]:  # noqa: E712
        s = fresh(w.smtlib_witness)
        assert s.check() == z3.sat
        s.add(bad)
        assert s.check() == z3.unsat, cell
    # the other combination (C4=1, B5=TRUE) violates too: fix C4 to 1 in the domain
    wb1, rs1, pol1 = tie_case(
        tmp_path, [_int("B4", 1, 5000, True), _int("C4", 1, 1), _bool("B5"), _bool("B6")],
        "=IF(C4=0,IF(B5,0,9999),IF(B5,9999,0))", extra={"C4": 0},
    )
    w1 = verify_policy(wb1, rs1, pol1).witness
    assert w1.inputs["C4"] == 1 and w1.inputs["B5"] is True
