"""Property tests for witness validity (task 5.7) and preservation (task 5.8).

Feature: excel-z3-compiler, Property 2: Witness validity
Feature: excel-z3-compiler, Property 6: Preservation

Workbook variants are written with openpyxl from the original fixture layout with
generated literals, tier boundaries and an optional undefined threshold formula.
Every claim is checked against the independent Fraction oracle in ``oracle.py``,
never against the compiler. Domains are narrow (at most 350 seats) in the
witness-validity property, so minimality and verified results are checked by
exhaustive enumeration. Domains wider than 400 seats use boundary points plus a
stride, which is complete for these formulas because they change only at the
tier threshold and the division point.
"""

from __future__ import annotations

import json
import operator
import tempfile
from collections import Counter
from fractions import Fraction
from pathlib import Path

import openpyxl
from hypothesis import HealthCheck, event, example, given, settings
from hypothesis import strategies as st

from backend.compiler.ruleset import load_ruleset
from backend.compiler.verify import verify_defined, verify_policy, verify_preserved
from backend.compiler.workbook import load_workbook_snapshot

from .oracle import OracleError, evaluate_cell, load_cells

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
CAP_ONLY = FIXTURES / "pricing_rev2_cap_only.xlsx"
REPAIRED = FIXTURES / "pricing_rev3_repaired.xlsx"
RULESET_JSON = json.loads((FIXTURES / "pricing_ruleset.json").read_text())

VIOLATION = "Violation found"
VERIFIED = "Verified for the stated inputs"

CMP = {"<=": operator.le, ">=": operator.ge, "<": operator.lt, ">": operator.gt, "=": operator.eq}
BOOLS = [(False, False), (False, True), (True, False), (True, True)]

# Aggregated coverage, filled by the property tests.
VERDICT_KINDS: Counter = Counter()
PRES_COMBOS: Counter = Counter()
PRES_SIDES: Counter = Counter()
PRES_RESULTS: Counter = Counter()

FIXTURE_PARAMS = dict(
    lo=1, hi=5000, lst=10000, cost=4884, cap=4000, floor=2000, thr=100,
    ann=1500, vol=2000, ref=1000, k24=250, guard=False, floor_k=None,
)


# ------------------------------------------------------------------ builders


def write_workbook(path: Path, p: dict, variant: str, bump: tuple | None = None) -> None:
    """Write one Pricing sheet. ``variant``: orig, cap (MIN) or rep (MIN and MAX).

    ``bump`` = (k, b5, b6) adds 1 cent to B19 at exactly that deal.
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Pricing"
    ws["B4"], ws["B5"], ws["B6"] = max(p["lo"], 1), False, False
    ws["B8"], ws["B9"], ws["B10"] = p["lst"], p["cost"], p["cap"]
    ws["B11"] = (
        f"={p['floor']}+0/(B4-{p['floor_k']})" if p["floor_k"] is not None else p["floor"]
    )
    ws["B18"] = f"=IF(B5,{p['ann']},0)+IF(B4>{p['thr']},{p['vol']},0)+IF(B6,{p['ref']},0)"
    disc = {"orig": "B18", "cap": "MIN(B18,B10)", "rep": "MIN(B18,B10)"}[variant]
    quote = f"B8*(10000-{disc})/10000"
    if variant == "rep":
        quote = f"MAX({quote},B9*10000/(10000-B11))"
    if bump is not None:
        k, b5, b6 = bump
        quote += f"+IF(B4={k},IF(B5={'TRUE' if b5 else 'FALSE'},IF(B6={'TRUE' if b6 else 'FALSE'},1,0),0),0)"
    ws["B19"] = "=" + quote
    ws["B20"] = "=(B8-B19)*10000/B8"
    ws["B21"] = "=(B19-B9)*10000/B19"
    ws["B22"] = "=B19*B4"
    k = p["k24"]
    ws["B24"] = f"=IF(B4={k},0,100/(B4-{k}))" if p["guard"] else f"=100/(B4-{k})"
    wb.save(path)


def write_ruleset(path: Path, lo: int, hi: int):
    rs = json.loads(json.dumps(RULESET_JSON))
    rs["inputs"][0]["min"], rs["inputs"][0]["max"] = lo, hi
    path.write_text(json.dumps(rs))
    return load_ruleset(path)


# -------------------------------------------------------------------- oracle


def inputs_of(s: int, b5: bool, b6: bool) -> dict:
    return {"B4": Fraction(s), "B5": b5, "B6": b6}


def policy_outcome(cells, inputs, pol):
    """Oracle verdict for one deal: None if the policy holds, else (kind, undefined cell)."""
    t = evaluate_cell(cells, pol.target, inputs)
    thr = Fraction(pol.threshold_value) if pol.threshold_cell is None else evaluate_cell(cells, pol.threshold_cell, inputs)
    if isinstance(t, OracleError):
        return ("target_undefined", pol.target)
    if isinstance(thr, OracleError):
        return ("target_undefined", pol.threshold_cell)
    return None if CMP[pol.comparison](t, thr) else ("policy_false", None)


def defined_violation(cells, inputs, check) -> bool:
    return isinstance(evaluate_cell(cells, check.target, inputs), OracleError)


def seat_points(lo: int, hi: int, extra=()) -> list[int]:
    """All seats in [lo, hi], or boundaries plus a stride when the range is wide."""
    if hi < lo:
        return []
    if hi - lo <= 600:
        return list(range(lo, hi + 1))
    pts = {lo, hi, *range(lo, hi + 1, 41), *extra}
    return sorted(s for s in pts if lo <= s <= hi)


def assert_witness_cells(cells, w):
    inputs = inputs_of(w.inputs["B4"], w.inputs["B5"], w.inputs["B6"])
    for ref, val in w.cells.items():
        o = evaluate_cell(cells, ref, inputs)
        if isinstance(o, OracleError):
            assert val is None, (ref, val, o)
        else:
            assert val is not None, (ref, o)
            assert isinstance(val, bool) == isinstance(o, bool), (ref, val, o)
            assert val == o, (ref, val, o)


def assert_inputs(w, lo, hi):
    assert type(w.inputs["B4"]) is int and lo <= w.inputs["B4"] <= hi
    assert type(w.inputs["B5"]) is bool and type(w.inputs["B6"]) is bool


def assert_minimal(violates, w, lo, extra=()):
    """No smaller deal violates: fewer seats, or at s a FALSE-first smaller (B5, B6)."""
    s, b5, b6 = w.inputs["B4"], w.inputs["B5"], w.inputs["B6"]
    for s2 in seat_points(lo, s - 1, extra):
        for c5, c6 in BOOLS:
            assert not violates(s2, c5, c6), f"smaller violating deal ({s2},{c5},{c6}) than {w.inputs}"
    for c5, c6 in BOOLS:
        if (c5, c6) < (b5, b6):
            assert not violates(s, c5, c6), f"smaller flags ({c5},{c6}) violate at {s}; witness {w.inputs}"


# ---------------------------------------------------------------- strategies


@st.composite
def cases(draw):
    lo = draw(st.integers(1, 60))
    hi = draw(st.integers(lo, lo + 349))
    seat = st.integers(0, hi + 5)
    disc = st.one_of(st.sampled_from([0, 1000, 1500, 2000, 2500, 5000]), st.integers(0, 5000))
    p = dict(
        lo=lo,
        hi=hi,
        lst=draw(st.sampled_from([10000, 5000, 1])) if draw(st.booleans()) else draw(st.integers(1, 20000)),
        cost=draw(st.one_of(st.just(4884), st.integers(0, 12000))),
        cap=draw(st.one_of(st.sampled_from([0, 4000, 10000, 10**6]), st.integers(0, 12000))),
        floor=draw(st.one_of(st.sampled_from([2000, 0, -10**9, 10000]), st.integers(-3000, 9000))),
        thr=draw(seat),
        ann=draw(disc),
        vol=draw(disc),
        ref=draw(disc),
        k24=draw(seat),
        guard=draw(st.booleans()),
        floor_k=draw(st.one_of(st.none(), seat)),
    )
    return p, draw(st.sampled_from(["orig", "cap", "rep"]))


PROFILE = dict(
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)


# ------------------------------------------------------- Property 2 (task 5.7)


@settings(max_examples=45, **PROFILE)
@given(case=cases())
@example(case=(FIXTURE_PARAMS, "orig"))
@example(case=(FIXTURE_PARAMS, "cap"))
@example(case=(FIXTURE_PARAMS, "rep"))
@example(case=({**FIXTURE_PARAMS, "guard": True, "hi": 400}, "rep"))
@example(case=({**FIXTURE_PARAMS, "hi": 120, "floor_k": 7, "cap": 10**6, "floor": -10**9}, "orig"))
@example(case=({**FIXTURE_PARAMS, "hi": 120, "lo": 100}, "orig"))
@example(case=({**FIXTURE_PARAMS, "hi": 200, "ann": 5000, "vol": 5000, "ref": 0, "cap": 10**6, "floor": -10**9}, "orig"))
def test_witness_validity(case):
    """Feature: excel-z3-compiler, Property 2: Witness validity

    **Validates: Requirements 6.1, 6.6, 6.14, 7.3, 7.4**
    """
    p, variant = case
    lo, hi = p["lo"], p["hi"]
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        write_workbook(d / "w.xlsx", p, variant)
        rs = write_ruleset(d / "r.json", lo, hi)
        wb = load_workbook_snapshot(d / "w.xlsx", "Pricing")
        cells = load_cells(d / "w.xlsx")
        results = [(pol, verify_policy(wb, rs, pol)) for pol in rs.policies]
        results += [(chk, verify_defined(wb, rs, chk)) for chk in rs.checks]

    extra = [p["thr"] - 1, p["thr"], p["thr"] + 1, p["k24"], p["floor_k"] or 0]
    domain = [(s, b5, b6) for s in seat_points(lo, hi, extra) for b5, b6 in BOOLS]

    for spec, res in results:
        is_policy = hasattr(spec, "comparison")
        assert res.verdict in (VIOLATION, VERIFIED), (spec.id, res.verdict, res.reason)

        def outcome(s, b5, b6, spec=spec, is_policy=is_policy):
            ins = inputs_of(s, b5, b6)
            if is_policy:
                return policy_outcome(cells, ins, spec)
            return ("target_undefined", spec.target) if defined_violation(cells, ins, spec) else None

        if res.verdict == VERIFIED:
            kind = "verified" if is_policy else "defined_verified"
            VERDICT_KINDS[kind] += 1
            event(kind)
            assert res.witness is None
            for pt in domain:
                assert outcome(*pt) is None, f"{spec.id} verified but {pt} violates"
            continue

        w = res.witness
        assert w is not None
        assert_inputs(w, lo, hi)
        s, b5, b6 = w.inputs["B4"], w.inputs["B5"], w.inputs["B6"]
        exp = outcome(s, b5, b6)
        assert exp is not None, f"{spec.id}: oracle finds no violation at {w.inputs}"
        assert_witness_cells(cells, w)
        if is_policy:
            kind = exp[0]
            assert w.violation_kind == kind, (w.violation_kind, exp)
            assert w.undefined_cell == exp[1]
            assert res.affected_cell == exp[1]
        else:
            kind = "defined_violation"
            assert w.undefined_cell == spec.target
        VERDICT_KINDS[kind] += 1
        event(kind)
        if w.minimal:
            assert_minimal(lambda a, b, c: outcome(a, b, c) is not None, w, lo, extra)


def test_witness_validity_coverage():
    """Feature: excel-z3-compiler, Property 2: Witness validity (coverage of verdict kinds)"""
    if not VERDICT_KINDS:
        test_witness_validity()
    for kind in ("policy_false", "target_undefined", "verified"):
        assert VERDICT_KINDS[kind] >= 1, dict(VERDICT_KINDS)
    print("verdict kind counts:", dict(VERDICT_KINDS))


# ------------------------------------------------------- Property 6 (task 5.8)


def sweep_preserved(base_path, cand_path, rs, lo, hi, thr, extra_seats=()):
    """Oracle sweep: every baseline-compliant deal keeps its exact quote."""
    base, cand = load_cells(base_path), load_cells(cand_path)
    named = [1, 2, thr - 1, thr, thr + 1, thr + 2, 250, 4999, 5000, lo, hi]
    seats = sorted({s for s in [*named, *extra_seats] if lo <= s <= hi})
    for s in seats:
        for b5, b6 in BOOLS:
            ins = inputs_of(s, b5, b6)
            bq = evaluate_cell(base, "B19", ins)
            if isinstance(bq, OracleError):
                continue
            if any(policy_outcome(base, ins, pol) is not None for pol in rs.policies):
                continue
            PRES_COMBOS[(b5, b6)] += 1
            PRES_SIDES["above" if s > thr else "at_or_below"] += 1
            cq = evaluate_cell(cand, "B19", ins)
            assert cq == bq and not isinstance(cq, OracleError), f"quote changed at {(s, b5, b6)}: {bq} -> {cq}"


def test_preservation_fixtures():
    """Feature: excel-z3-compiler, Property 6: Preservation

    **Validates: Requirements 8.3, 8.4**
    """
    rs = load_ruleset(FIXTURES / "pricing_ruleset.json")
    base_wb = load_workbook_snapshot(ORIGINAL, "Pricing")
    for cand in (CAP_ONLY, REPAIRED):
        res = verify_preserved(base_wb, load_workbook_snapshot(cand, "Pricing"), rs)
        assert res.verdict == VERIFIED, (cand.name, res.verdict, res.reason, res.witness)
        sweep_preserved(ORIGINAL, cand, rs, 1, 5000, 100, extra_seats=[50, 99, 101, 150, 249, 251, 1000])


@st.composite
def preserve_cases(draw):
    lo = draw(st.integers(1, 120))
    hi = draw(st.integers(lo, 5000))
    disc = st.one_of(st.sampled_from([0, 500, 1000, 1500, 2000, 3000]), st.integers(0, 4000))
    p = dict(
        lo=lo,
        hi=hi,
        lst=draw(st.one_of(st.just(10000), st.integers(1, 20000))),
        cost=draw(st.one_of(st.just(4884), st.integers(0, 10000))),
        cap=draw(st.one_of(st.just(4000), st.integers(0, 9000))),
        floor=draw(st.one_of(st.just(2000), st.integers(-3000, 9000))),
        thr=draw(st.one_of(st.integers(1, 200), st.integers(1, 5000))),
        ann=draw(disc),
        vol=draw(disc),
        ref=draw(disc),
        k24=250,
        guard=False,
        floor_k=None,
    )
    seats = draw(st.lists(st.integers(lo, hi), max_size=6))
    return p, draw(st.sampled_from(["cap", "rep"])), seats


@settings(max_examples=30, **PROFILE)
@given(case=preserve_cases())
@example(case=(FIXTURE_PARAMS, "cap", [50, 150]))
@example(case=(FIXTURE_PARAMS, "rep", [50, 150]))
@example(case=({**FIXTURE_PARAMS, "lo": 90, "hi": 110}, "rep", [100, 101]))
def test_preservation_generated(case):
    """Feature: excel-z3-compiler, Property 6: Preservation

    **Validates: Requirements 8.3, 8.4**
    """
    p, variant, seats = case
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        write_workbook(d / "base.xlsx", p, "orig")
        write_workbook(d / "cand.xlsx", p, variant)
        rs = write_ruleset(d / "r.json", p["lo"], p["hi"])
        res = verify_preserved(
            load_workbook_snapshot(d / "base.xlsx", "Pricing"),
            load_workbook_snapshot(d / "cand.xlsx", "Pricing"),
            rs,
        )
        assert res.verdict == VERIFIED, (res.verdict, res.reason, res.witness)
        PRES_RESULTS[res.verdict] += 1
        event(f"preserved:{variant}")
        before = Counter(PRES_COMBOS)
        sweep_preserved(d / "base.xlsx", d / "cand.xlsx", rs, p["lo"], p["hi"], p["thr"], seats)
        event("eligible" if PRES_COMBOS != before else "no eligible deal")


def test_preservation_coverage():
    """Feature: excel-z3-compiler, Property 6: Preservation (sweep is not vacuous)"""
    if not PRES_COMBOS:
        test_preservation_fixtures()
        test_preservation_generated()
    assert set(PRES_COMBOS) == set(BOOLS), dict(PRES_COMBOS)
    assert PRES_SIDES["above"] >= 1 and PRES_SIDES["at_or_below"] >= 1, dict(PRES_SIDES)
    print("preservation combos:", dict(PRES_COMBOS), "sides:", dict(PRES_SIDES))


@st.composite
def bump_cases(draw):
    p = dict(FIXTURE_PARAMS)
    lo = draw(st.integers(1, 30))
    hi = draw(st.integers(lo, 400))
    p.update(
        lo=lo,
        hi=hi,
        cost=draw(st.one_of(st.just(4884), st.integers(0, 10000))),
        cap=draw(st.one_of(st.just(4000), st.integers(0, 9000))),
        floor=draw(st.one_of(st.just(2000), st.integers(-3000, 9000))),
        thr=draw(st.integers(1, 200)),
        ann=draw(st.integers(0, 4000)),
        vol=draw(st.integers(0, 4000)),
        ref=draw(st.integers(0, 4000)),
    )
    k = draw(st.integers(max(lo - 2, 1), hi + 2))
    return p, k, draw(st.booleans()), draw(st.booleans())


@settings(max_examples=35, **PROFILE)
@given(case=bump_cases())
@example(case=({**FIXTURE_PARAMS, "hi": 200}, 50, False, False))  # compliant deal repriced
@example(case=({**FIXTURE_PARAMS, "hi": 200}, 150, True, True))  # violating deal repriced, no effect
def test_preservation_detects_repriced_deal(case):
    """Feature: excel-z3-compiler, Property 6: Preservation (negative property)

    **Validates: Requirements 8.3, 8.4**
    """
    p, k, b5, b6 = case
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        write_workbook(d / "base.xlsx", p, "orig")
        write_workbook(d / "cand.xlsx", p, "orig", bump=(k, b5, b6))
        rs = write_ruleset(d / "r.json", p["lo"], p["hi"])
        res = verify_preserved(
            load_workbook_snapshot(d / "base.xlsx", "Pricing"),
            load_workbook_snapshot(d / "cand.xlsx", "Pricing"),
            rs,
        )
        base = load_cells(d / "base.xlsx")
    ins = inputs_of(k, b5, b6)
    bq = evaluate_cell(base, "B19", ins)
    compliant = (
        p["lo"] <= k <= p["hi"]
        and not isinstance(bq, OracleError)
        and all(policy_outcome(base, ins, pol) is None for pol in rs.policies)
    )
    if not compliant:
        event("not compliant")
        assert res.verdict == VERIFIED, (res.verdict, res.reason, res.witness)
        return
    event("compliant")
    assert res.verdict == VIOLATION, (res.verdict, res.reason)
    w = res.witness
    assert w.inputs == {"B4": k, "B5": b5, "B6": b6}, w.inputs
    assert w.minimal
    assert w.violation_kind == "quote_changed"
    assert w.baseline_quote == bq and w.candidate_quote == bq + 1
