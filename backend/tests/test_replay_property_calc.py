"""Property 7: Replay agreement (Requirements 9.3, 9.4, 9.6, 9.9).
Calc half (integration): generated witnesses are written to workbook copies, recalculated by real
LibreOffice, and every cell available on both sides must match Z3; unavailable cells carry reasons.
Non-Calc half: unavailable cells have non-empty reasons without Calc. Skipped when soffice is absent.
"""
from __future__ import annotations
import tempfile
from pathlib import Path
import pytest
from hypothesis import HealthCheck, given, settings, strategies as st
from compiler.depgraph import parse_workbook
from compiler.replay import (
    REPORT_CELLS,
    ReplayUnavailable,
    _resolve_soffice,
    compare_with_calc,
    evaluate_at_witness,
    recalc_with_calc,
    write_witness_copy,
)
from compiler.ruleset import load_ruleset
from compiler.workbook import load_workbook_snapshot

FIX = Path(__file__).resolve().parents[2] / "fixtures"
RULESET = load_ruleset(FIX / "pricing_ruleset.json")
NAMES = [
    "pricing_rev1_original.xlsx",
    "pricing_rev2_cap_only.xlsx",
    "pricing_rev3_repaired.xlsx",
    "pricing_rev3_guarded.xlsx",
    "pricing_rev1b_threshold150.xlsx",
    "pricing_unsupported.xlsx",
    "pricing_circular.xlsx",
]
_LOADED: dict[str, tuple] = {}


def _load(name: str):
    if name not in _LOADED:
        wb = load_workbook_snapshot(FIX / name, "Pricing")
        _LOADED[name] = (wb, parse_workbook(wb))
    return _LOADED[name]


def _soffice() -> str | None:
    try:
        return _resolve_soffice(None)
    except ReplayUnavailable:
        return None


cases = st.tuples(
    st.sampled_from(NAMES),
    st.one_of(st.integers(1, 5000), st.sampled_from([1, 100, 101, 5000])),
    st.booleans(),
    st.booleans(),
)


def _inputs(seats: int, annual: bool, referral: bool) -> dict:
    return {"B4": seats, "B5": annual, "B6": referral}


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(cases)
def test_unavailable_cells_have_reasons_without_calc(case):
    name, seats, annual, referral = case
    wb, asts = _load(name)
    evals = evaluate_at_witness(wb, asts, _inputs(seats, annual, referral), ruleset=RULESET)
    for cell in REPORT_CELLS:
        e = evals[cell]
        if e.status == "unavailable":
            assert e.reason and e.reason.strip(), f"{name} {cell}: unavailable without reason"
        else:
            assert e.reason is None
    # With Calc unavailable, nothing counts as a match and every cell carries a reason.
    result = compare_with_calc(
        evals, None, "Pricing", frozenset(), witness_path=Path("w.xlsx"),
        calc_unavailable_reason="LibreOffice not run",
    )
    assert list(result.compared) == list(REPORT_CELLS)
    for cell, comp in result.compared.items():
        assert comp.outcome == "calc_unavailable"
        assert comp.reason and comp.reason.strip()
    assert set(result.unavailable) == set(REPORT_CELLS)
    assert not any(c.outcome == "match" for c in result.compared.values())


@pytest.mark.integration
@settings(max_examples=6, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(cases)
def test_replay_agreement_with_real_calc(case):
    soffice = _soffice()
    if soffice is None:
        pytest.skip("LibreOffice not found (soffice/libreoffice not on PATH, PROOFSHEET_SOFFICE unset)")
    name, seats, annual, referral = case
    inputs = _inputs(seats, annual, referral)
    wb, asts = _load(name)
    evals = evaluate_at_witness(wb, asts, inputs, ruleset=RULESET)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        copy = write_witness_copy(FIX / name, "Pricing", inputs, tmp / "w.xlsx")
        out = recalc_with_calc(copy, tmp / "out", soffice=soffice)
        result = compare_with_calc(evals, out, "Pricing", frozenset(), witness_path=copy)
    assert list(result.compared) == list(REPORT_CELLS)
    for cell, comp in result.compared.items():
        e = evals[cell]
        if e.status == "available" and comp.outcome != "calc_unavailable":
            assert comp.outcome == "match", f"{name} {inputs} {cell}: {comp.reason}"
        else:
            assert comp.outcome != "match"
            assert comp.reason and comp.reason.strip(), f"{name} {cell}: no reason"
    assert not result.mismatches
