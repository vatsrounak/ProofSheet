"""Fixture-wide exported query sweep (task 7.6, Property 11: exported query fidelity).

Runs the real CLI (``python -m backend.compiler verify``) in a subprocess over every
fixture, writing into ``tmp_path``. Every exported Witness_Query, Below_Witness_Query and
proof query in ``result.json`` is loaded into a fresh ``z3.Solver`` and must answer sat,
unsat and unsat respectively. Requirements 11.10, 11.12, 6.7, 6.8, 6.9.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import z3

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "fixtures"
RULESET = FIX / "pricing_ruleset.json"
FIXTURES = sorted(FIX.glob("*.xlsx"))
EXPECTED = {"smtlib_witness": z3.sat, "smtlib_below": z3.unsat, "smtlib_proof": z3.unsat}


def fresh_check(text: str):
    solver = z3.Solver()
    solver.set("timeout", 10000)
    solver.from_string(text)
    return solver.check()


def exported_queries(result: dict):
    """Yield (check_id, field, text) for every non-null exported query."""
    for res in result["results"]:
        for field in ("smtlib_witness", "smtlib_below"):
            text = (res.get("witness") or {}).get(field)
            if text is not None:
                yield res["check_id"], field, text
        if res.get("smtlib_proof") is not None:
            yield res["check_id"], "smtlib_proof", res["smtlib_proof"]


def test_fixture_directory_is_not_empty():
    assert len(FIXTURES) >= 7


@pytest.mark.parametrize("fixture", FIXTURES, ids=lambda p: p.stem)
def test_exported_queries_replay_in_fresh_solver(fixture: Path, tmp_path: Path):
    out_dir = tmp_path / "out"
    proc = subprocess.run(
        [sys.executable, "-m", "backend.compiler", "verify", "--workbook", str(fixture),
         "--ruleset", str(RULESET), "--out-dir", str(out_dir)],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
    )
    assert proc.returncode in (0, 1, 2), proc.stderr
    result = json.loads((out_dir / "result.json").read_text())

    checked = 0
    for check_id, field, text in exported_queries(result):
        assert fresh_check(text) == EXPECTED[field], f"{fixture.name} {check_id} {field}"
        checked += 1

    # Every violation exports a witness and a below query; every verified result a proof.
    for res in result["results"]:
        if res["verdict"] == "Violation found":
            assert res["witness"]["smtlib_witness"], (fixture.name, res["check_id"])
            assert res["witness"]["smtlib_below"], (fixture.name, res["check_id"])
        elif res["verdict"] == "Verified for the stated inputs":
            assert res["smtlib_proof"], (fixture.name, res["check_id"])
    expected = sum(
        2 if r["verdict"] == "Violation found" else 1 if r["verdict"].startswith("Verified") else 0
        for r in result["results"]
    )
    assert checked == expected
