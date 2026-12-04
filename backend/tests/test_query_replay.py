"""Fresh-solver replay of exported queries (task 5.9) and Property 11 (task 5.11).

Requirements 4.7, 6.7, 6.8, 6.9, 6.10, 6.11, 6.12, 6.13, 11.10, 11.12.

Every exported text is loaded with ``z3.Solver().from_string`` into a new solver, separate
from the verifier's. Extra constraints are written over the declared symbols (``B4``, ``B5``,
``B6``, ``cell__policy__<ref>``, ``def__policy__<ref>``) and the policy semantics are stated
independently in ``holds`` below, from the literal thresholds of the fixtures.

Scope of each export, which the tests rely on (assertion order in the text):
  proof    = definitions, domain, violation
  witness  = definitions, domain, violation, pins
  below    = definitions, domain, violation, bound ``B4 <= s-1``
Timeouts: every result records ``timeout_ms == 3000`` (asserted here). The solver timeout
itself is covered by ``test_z3_compile.py::test_every_solver_has_three_second_timeout``.
"""
from __future__ import annotations

import pytest
import z3
from hypothesis import HealthCheck, given, settings, strategies as st
from hypothesis import event

from backend.compiler.verify import verify_preserved
from backend.tests._solver_scripts import (
    CAP_ONLY,
    DEFINED,
    GUARDED,
    ORIGINAL,
    POLICY,
    REPAIRED,
    REV1B,
    RULESET,
    assert_pins,
    fresh,
    load,
    pin,
    plan,
    run_check,
)
from backend.compiler.verify import verify_defined, verify_policy

TT = {"B4": 101, "B5": True, "B6": True}


def holds(kind: str, cid: str) -> z3.BoolRef:
    """The policy (or definedness check) stated independently over the exported symbols."""
    if kind == "defined":
        return z3.Bool("def__policy__B24")
    if cid == "discount_cap":  # B20 <= 4000 basis points
        return z3.And(z3.Bool("def__policy__B20"), z3.Real("cell__policy__B20") <= 4000)
    return z3.And(z3.Bool("def__policy__B21"), z3.Real("cell__policy__B21") >= 2000)  # B21 >= 2000


def check_of(path, kind, cid):
    wb = load(path)
    if kind == "defined":
        return verify_defined(wb, RULESET, RULESET.checks[0])
    return verify_policy(wb, RULESET, POLICY[cid])


def with_extra(text: str, *extra, drop_last: int = 0) -> z3.Solver:
    s = fresh(text)
    kept = s.assertions()[: len(s.assertions()) - drop_last]
    s2 = z3.Solver()
    s2.add(kept)
    s2.add(*extra)
    return s2


# ------------------------------------------------------------------ Witness_Query

WITNESS_CASES = [
    (ORIGINAL, "policy", "discount_cap", {"B4": 101, "B5": True, "B6": True}, 100),
    (ORIGINAL, "policy", "margin_floor", {"B4": 101, "B5": True, "B6": True}, 100),
    (REV1B, "policy", "discount_cap", {"B4": 151, "B5": True, "B6": True}, 150),
    (REV1B, "policy", "margin_floor", {"B4": 151, "B5": True, "B6": True}, 150),
    (ORIGINAL, "defined", "no_div_error_B24", {"B4": 250, "B5": False, "B6": False}, 249),
]
IDS = [f"{p.stem[-12:]}-{c}" for p, _, c, _, _ in WITNESS_CASES]


@pytest.mark.parametrize("path,kind,cid,pins,bound", WITNESS_CASES, ids=IDS)
def test_witness_query_replays_sat_and_pins(path, kind, cid, pins, bound):
    r = check_of(path, kind, cid)
    w = r.witness
    assert r.verdict == "Violation found" and r.timeout_ms == 3000
    assert w.inputs == pins and w.minimal is True
    assert_pins(w.smtlib_witness, pins)
    # The text contains the violation: with the policy stated as holding, it is unsat.
    assert with_extra(w.smtlib_witness, holds(kind, cid)).check() == z3.unsat
    # The text carries the pins of its own scope as its last assertions.
    s = fresh(w.smtlib_witness)
    tail = {str(a) for a in s.assertions()[-len(pins):]}
    assert tail == {f"{v} == {c}" if c == "B4" else f"{c} == {v}" for c, v in pins.items()}
    # Without its pins, a policy violation also exists at other seats (the pins are what fix
    # the witness). The division violation exists only at 250 seats, so skip it there.
    if kind == "policy":
        other = with_extra(w.smtlib_witness, z3.Int("B4") != pins["B4"], drop_last=len(pins))
        assert other.check() == z3.sat


# --------------------------------------------------------------- Below_Witness_Query

@pytest.mark.parametrize("path,kind,cid,pins,bound", WITNESS_CASES, ids=IDS)
def test_below_witness_query_unsat_with_own_bound(path, kind, cid, pins, bound):
    r = check_of(path, kind, cid)
    w = r.witness
    s0 = pins["B4"]
    assert s0 == bound + 1
    assert w.smtlib_below is not None and f"(<= B4 {bound})" in w.smtlib_below
    assert fresh(w.smtlib_below).check() == z3.unsat
    # last assertion is exactly the bound of this scope
    assert str(fresh(w.smtlib_below).assertions()[-1]) == f"B4 <= {bound}"
    # Without the bound, the violation and definitions are still there:
    #   B4 == s is sat (the witness seats), B4 <= s-1 is unsat, B4 == s-1 is unsat.
    B4 = z3.Int("B4")
    assert with_extra(w.smtlib_below, B4 == s0, drop_last=1).check() == z3.sat
    assert with_extra(w.smtlib_below, B4 <= bound, drop_last=1).check() == z3.unsat
    assert with_extra(w.smtlib_below, B4 == bound, drop_last=1).check() == z3.unsat
    # The violation condition is present: stating that the policy holds contradicts it.
    assert with_extra(w.smtlib_below, holds(kind, cid), drop_last=1).check() == z3.unsat
    # Pinned to the witness inputs with the bound dropped it is sat, and the witness
    # Booleans are consistent with the below text.
    pinned = [pin(c, v) for c, v in pins.items()]
    assert with_extra(w.smtlib_below, *pinned, drop_last=1).check() == z3.sat
    assert r.timeout_ms == 3000


def test_rev1b_definitions_pinned_to_101_with_violation_are_unsat():
    """rev1b's cell definitions plus its violation (from its Below_Witness_Query text with
    the bound removed) pinned to 101/TRUE/TRUE are unsat. At 151/TRUE/TRUE they are sat."""
    for pid in ("discount_cap", "margin_floor"):
        w = verify_policy(load(REV1B), RULESET, POLICY[pid]).witness
        pins101 = [pin(c, v) for c, v in TT.items()]
        pins151 = [pin(c, v) for c, v in {**TT, "B4": 151}.items()]
        assert with_extra(w.smtlib_below, *pins101, drop_last=1).check() == z3.unsat, pid
        assert with_extra(w.smtlib_below, *pins151, drop_last=1).check() == z3.sat, pid
        # the exported Witness_Query itself rejects 101/TRUE/TRUE
        s = fresh(w.smtlib_witness)
        s.add(z3.Int("B4") == 101)
        assert s.check() == z3.unsat, pid


# --------------------------------------------------------------------------- Proof

PROOF_CASES = [
    (CAP_ONLY, "policy", "discount_cap"),
    (REPAIRED, "policy", "discount_cap"),
    (REPAIRED, "policy", "margin_floor"),
    (GUARDED, "policy", "discount_cap"),
    (GUARDED, "policy", "margin_floor"),
    (GUARDED, "defined", "no_div_error_B24"),
]


@pytest.mark.parametrize("path,kind,cid", PROOF_CASES, ids=[f"{p.stem[12:]}-{c}" for p, _, c in PROOF_CASES])
def test_proof_query_unsat(path, kind, cid):
    r = check_of(path, kind, cid)
    assert r.verdict == "Verified for the stated inputs" and r.timeout_ms == 3000
    assert fresh(r.smtlib_proof).check() == z3.unsat
    # The violation is the last assertion: dropping it leaves a satisfiable domain
    # (so the unsat comes from the violation), and the policy stated independently as
    # failing is unsat against the same definitions.
    assert with_extra(r.smtlib_proof, drop_last=1).check() == z3.sat
    assert with_extra(r.smtlib_proof, z3.Not(holds(kind, cid)), drop_last=1).check() == z3.unsat
    assert with_extra(r.smtlib_proof, holds(kind, cid), drop_last=1).check() == z3.sat
    # the domain bounds are in the text
    assert "(>= B4 1)" in r.smtlib_proof and "(<= B4 5000)" in r.smtlib_proof


@pytest.mark.parametrize("cand", [CAP_ONLY, GUARDED, REPAIRED], ids=lambda p: p.stem[12:])
def test_preservation_proof_unsat(cand):
    r = verify_preserved(load(ORIGINAL), load(cand), RULESET)
    assert r.verdict == "Verified for the stated inputs" and r.timeout_ms == 3000
    assert fresh(r.smtlib_proof).check() == z3.unsat
    assert with_extra(r.smtlib_proof, drop_last=1).check() == z3.sat
    assert "def__base__B19" in r.smtlib_proof and "def__cand__B19" in r.smtlib_proof


# ------------------------------------------------------------------ Property 11

VIOLATING = [(p, k, c) for p, k, c, _, _ in WITNESS_CASES]
ALL_CASES = VIOLATING + PROOF_CASES
_PLANS: dict = {}
SEEN: set[str] = set()


def get_plan(case):
    if case not in _PLANS:
        _PLANS[case] = plan(*case)
    return _PLANS[case]


@st.composite
def scenarios(draw):
    case = draw(st.sampled_from(ALL_CASES))
    if case not in VIOLATING:
        return case, "proof", None
    p = get_plan(case)
    kind = draw(st.sampled_from(["binary", "boolean", "pinned", "below", "none"]))
    if kind == "none":
        return case, kind, None
    return case, kind, draw(st.integers(0, p.count(kind) - 1))


@settings(max_examples=120, derandomize=True, deadline=None,
          suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
@given(scenarios())
def prop_exported_query_fidelity(sc):
    """Feature: excel-z3-compiler, Property 11: Exported query fidelity

    **Validates: Requirements 4.7, 6.7, 6.8, 6.9, 6.10, 6.11, 6.12, 6.13**
    """
    case, kind, nth = sc
    path, ckind, cid = case
    event(f"step kind: {kind}")
    SEEN.add(kind)
    if kind == "proof":
        r = check_of(*case)
        assert r.verdict == "Verified for the stated inputs"
        assert fresh(r.smtlib_proof).check() == z3.unsat
        return
    p = get_plan(case)
    normal = p.result.witness
    if kind == "none":
        assert normal.minimal and normal.minimality_reason is None
        assert_pins(normal.smtlib_witness, normal.inputs)
        assert fresh(normal.smtlib_below).check() == z3.unsat
        return
    idx = p.index_of(kind, nth)
    reason = f"injected {idx}"
    r, s = run_check(path, ckind, cid, script={idx: "unknown"}, reason=reason)
    w = r.witness
    assert r.verdict == "Violation found" and w.minimal is False
    assert w.inputs == s.first_inputs  # the saved first-sat model, not a recomputed one
    assert_pins(w.smtlib_witness, w.inputs)
    assert w.smtlib_below is None
    assert w.minimality_reason and reason in w.minimality_reason
    assert p.steps[idx - 3][1] in w.minimality_reason
    assert s.checks == idx  # no check after the unknown, none to render the query


def test_property_exported_query_fidelity():
    SEEN.clear()
    prop_exported_query_fidelity()
    assert SEEN == {"binary", "boolean", "pinned", "below", "none", "proof"}


# ------------------------------------------- Exported violation predicate equivalence
#
# How the predicate is found: verify.py asserts, in order, the cell definitions, the domain
# and then (``S.push(); S.add(violation)``) the violation, so the violation is the LAST
# assertion of a proof text. Checked here: it is the last assertion, it is the only
# assertion that mentions a check-specific shape (dropping it makes the text sat while the
# rest is the unchanged definitions and domain; see ``test_proof_query_unsat``), and the
# XOR below pins its exact meaning. The expected predicate is built independently from the
# documented symbol names and from literals read out of the workbook snapshots.

_CMP = {"<=": lambda x, y: x <= y, ">=": lambda x, y: x >= y}


def exported_violation(text: str) -> z3.BoolRef:
    s = fresh(text)
    asserted = s.assertions()
    last = asserted[-1]
    # robust identification: nothing else equals it, and without it the rest is satisfiable
    assert sum(1 for a in asserted if a.eq(last)) == 1
    rest = z3.Solver()
    rest.add(list(asserted)[:-1])
    assert rest.check() == z3.sat
    # the domain bounds are the assertions right before it, so it is not a definition
    assert str(asserted[-2]) == "B4 <= 5000"
    return last


def _lit(wb, ref: str) -> z3.RatNumRef:
    cell = wb.cells[ref]
    assert cell.formula is None and cell.literal is not None, ref
    return z3.RealVal(f"{cell.literal.numerator}/{cell.literal.denominator}")


def expected_policy(wb, policy, ns="policy", *, flip=False, drop_def_threshold=False):
    t = z3.Real(f"cell__{ns}__{policy.target}")
    dt = z3.Bool(f"def__{ns}__{policy.target}")
    th = _lit(wb, policy.threshold_cell)  # literal threshold cell: constant, always defined
    cmp = _CMP[policy.comparison](t, th)
    if flip:
        cmp = z3.Not(cmp)
    d_th = z3.BoolVal(True)
    parts = [z3.Not(dt)]
    if not drop_def_threshold:
        parts.append(z3.Not(d_th))
    parts.append(z3.And(dt, d_th, z3.Not(cmp)))
    return z3.Or(*parts)


def expected_defined(check, ns="policy"):
    return z3.Not(z3.Bool(f"def__{ns}__{check.target}"))


def expected_preserved(base_wb, quote="B19", *, drop_policy=False):
    q_b = z3.Real(f"cell__base__{quote}")
    q_c = z3.Real(f"cell__cand__{quote}")
    ok = [z3.Bool(f"def__base__{quote}")]
    for p in RULESET.policies[: (1 if drop_policy else None)]:
        t = z3.Real(f"cell__base__{p.target}")
        ok.append(z3.And(z3.Bool(f"def__base__{p.target}"), z3.BoolVal(True),
                         _CMP[p.comparison](t, _lit(base_wb, p.threshold_cell))))
    return z3.And(*ok, z3.Not(z3.And(z3.Bool(f"def__cand__{quote}"), q_c == q_b)))


def equivalent(a, b) -> bool:
    """True iff a and b are equivalent as formulas over free symbols (XOR is unsat)."""
    s = z3.Solver()
    s.add(z3.Xor(a, b))
    r = s.check()
    assert r in (z3.sat, z3.unsat)
    return r == z3.unsat


def _expected_for(case):
    path, kind, cid = case
    wb = load(path)
    return expected_defined(DEFINED) if kind == "defined" else expected_policy(wb, POLICY[cid])


@pytest.mark.parametrize("case", PROOF_CASES, ids=[f"{p.stem[12:]}-{c}" for p, _, c in PROOF_CASES])
def test_exported_proof_predicate_is_the_intended_violation(case):
    r = check_of(*case)
    assert r.verdict == "Verified for the stated inputs"
    exported = exported_violation(r.smtlib_proof)
    expected = _expected_for(case)
    assert equivalent(exported, expected)
    # controls: a false predicate and subtly wrong expectations are all rejected
    assert not equivalent(z3.BoolVal(False), expected)
    assert not equivalent(exported, z3.BoolVal(False))
    if case[1] == "policy":
        pol, wb = POLICY[case[2]], load(case[0])
        assert not equivalent(exported, expected_policy(wb, pol, flip=True))
        # a literal threshold is always defined, so dropping Not(def_th) changes nothing
        assert equivalent(exported, expected_policy(wb, pol, drop_def_threshold=True))
        other = POLICY["margin_floor" if case[2] == "discount_cap" else "discount_cap"]
        assert not equivalent(exported, expected_policy(wb, other))
    else:
        assert not equivalent(exported, z3.Not(expected))


@pytest.mark.parametrize("cand", [CAP_ONLY, GUARDED, REPAIRED], ids=lambda p: p.stem[12:])
def test_exported_preservation_predicate_is_the_intended_violation(cand):
    base = load(ORIGINAL)
    r = verify_preserved(base, load(cand), RULESET)
    assert r.verdict == "Verified for the stated inputs"
    exported = exported_violation(r.smtlib_proof)
    expected = expected_preserved(base)
    assert equivalent(exported, expected)
    assert not equivalent(z3.BoolVal(False), expected)
    assert not equivalent(exported, z3.BoolVal(False))
    assert not equivalent(exported, expected_preserved(base, drop_policy=True))
    assert not equivalent(exported, z3.Not(expected))
