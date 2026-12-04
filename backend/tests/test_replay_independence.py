"""Feature: excel-z3-compiler, Property 12: Replay independence.

For any witness, changing the replay outcome of a report cell outside the checked
policy's dependency cone (mismatch or unavailable) leaves that policy's verdict,
witness, and proof unchanged.

**Validates: Requirements 3.5, 9.10**

Calc is replaced by a fake soffice script that copies prebuilt workbooks, so no
LibreOffice is needed.
"""

from __future__ import annotations

import json
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st
from openpyxl import Workbook, load_workbook

from compiler.cli import main
from compiler.depgraph import build_graph, cone_of, parse_workbook
from compiler.ruleset import load_ruleset
from compiler.workbook import load_workbook_snapshot

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "fixtures"
ORIGINAL = FIX / "pricing_rev1_original.xlsx"
RULESET = FIX / "pricing_ruleset.json"

CHECKS = ("discount_cap", "margin_floor", "no_div_error_B24")
REPORT = ("B18", "B19", "B20", "B21", "B22", "B24")
OUT_OF_CONE = {
    "discount_cap": ("B21", "B22", "B24"),
    "margin_floor": ("B20", "B22", "B24"),
    "no_div_error_B24": ("B18", "B19", "B20", "B21", "B22"),
}
GOOD101 = {"B18": 4500, "B19": 5500, "B20": 4500, "B21": 1120, "B22": 555500, "B24": -100 / 149}
GOOD250 = {"B18": 2000, "B19": 8000, "B20": 2000, "B21": 3895, "B22": 2000000, "B24": "#DIV/0!"}
BASE_VALUES = {"discount_cap": GOOD101, "margin_floor": GOOD101, "no_div_error_B24": GOOD250}
KINDS = ("number", "error", "text", "bool", "missing")
IDENTITY_FIELDS = ("verdict", "reason", "affected_cell", "witness", "smtlib_proof")
ORIGINAL_FIELDS = ("original_verdict", "original_witness", "original_reason",
                   "original_affected_cell")

# ---- helpers ---------------------------------------------------------------

def write_calc(path: Path, values: dict) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Pricing"
    for cell, v in values.items():
        ws[cell] = v
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def write_all_calc(pre: Path, overrides: dict[str, dict] | None = None) -> None:
    for cid in CHECKS:
        values = (overrides or {}).get(cid, BASE_VALUES[cid])
        write_calc(pre / f"{cid}_witness.xlsx", values)


def run(workbook: Path, out: Path, soffice: Path, ruleset: Path = RULESET) -> tuple[int, dict]:
    code = main(["verify", "--workbook", str(workbook), "--ruleset", str(ruleset),
                 "--out-dir", str(out), "--replay", "--soffice", str(soffice)])
    return code, json.loads((out / "result.json").read_text())


_LET_VAR = re.compile(r"[?$]x\d+")


def canon(value):
    """Rename Z3's printer-assigned let variables (?x26, $x62) by first occurrence.

    The numbers come from Z3 AST ids, which depend on how many ASTs the process built
    earlier, so the same query prints with different names in different runs.
    """
    if isinstance(value, str):
        names: dict[str, str] = {}
        return _LET_VAR.sub(lambda m: names.setdefault(m.group(0), f"?v{len(names)}"), value)
    if isinstance(value, dict):
        return {k: canon(v) for k, v in value.items()}
    return value


def by_id(res: dict) -> dict:
    return {r["check_id"]: r for r in res["results"]}


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    root = tmp_path_factory.mktemp("replay_independence")
    pre = root / "calc_out"
    pre.mkdir()
    script = root / "fake-soffice"
    script.write_text(
        f"#!{sys.executable}\n"
        "import os, shutil, sys\n"
        "a = sys.argv[1:]\n"
        "outdir = a[a.index('--outdir') + 1]\n"
        "stem = os.path.splitext(os.path.basename(a[-1]))[0]\n"
        f"src = os.path.join({str(pre)!r}, stem + '.xlsx')\n"
        "if not os.path.exists(src):\n"
        "    sys.exit(1)\n"
        "shutil.copyfile(src, os.path.join(outdir, stem + '.xlsx'))\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    write_all_calc(pre)
    code, res = run(ORIGINAL, root / "baseline", script)
    return {"root": root, "pre": pre, "soffice": script, "code": code, "res": res}


# ---- perturbations ---------------------------------------------------------

@st.composite
def perturbation(draw):
    cid = draw(st.sampled_from(CHECKS))
    cells = draw(st.lists(st.sampled_from(OUT_OF_CONE[cid]), min_size=1, unique=True))
    spec = {}
    for cell in cells:
        kind = draw(st.sampled_from(KINDS))
        k = draw(st.integers(1, 10**6))
        sign = draw(st.sampled_from([1, -1]))
        half = draw(st.sampled_from([0, 0.5]))
        text = draw(st.sampled_from(["n/a", "4500", "abc"]))
        err = draw(st.sampled_from(["#VALUE!", "#DIV/0!"]))
        flag = draw(st.booleans())
        spec[cell] = (kind, sign * (k + half), text, err, flag)
    return cid, spec


def perturbed_value(cid: str, cell: str, kind: str, delta, text, err, flag):
    """Return (value, omitted) for the perturbed Calc cell."""
    if kind == "missing":
        return None, True
    if kind == "number":
        return float(BASE_VALUES[cid][cell]) + delta, False
    if kind == "error":
        return err, False
    if kind == "text":
        return text, False
    return flag, False  # bool


def expected_outcome(kind: str) -> str:
    return "calc_unavailable" if kind == "missing" else "mismatch"


def check_independence(env, cid: str, spec: dict) -> None:
    """Perturb out-of-cone report cells for `cid` and assert nothing in-cone moves.

    Resets the fake Calc outputs itself, so it does not depend on other tests.
    """
    baseline = env["res"]
    base = by_id(baseline)

    values = dict(BASE_VALUES[cid])
    for cell, (kind, delta, text, err, flag) in spec.items():
        value, omitted = perturbed_value(cid, cell, kind, delta, text, err, flag)
        if omitted:
            del values[cell]
        else:
            values[cell] = value

    write_all_calc(env["pre"], {cid: values})
    out = Path(tempfile.mkdtemp(prefix="run_", dir=env["root"]))
    code, res = run(ORIGINAL, out / "o", env["soffice"])
    got = by_id(res)

    assert code == env["code"] == res["exit_code"]
    r, b = got[cid], base[cid]
    for f in IDENTITY_FIELDS:
        assert canon(r[f]) == canon(b[f]), f
    for f in ORIGINAL_FIELDS:
        assert r[f] is None, f
    assert r["replay"]["cone_mismatches"] == []
    cells = r["replay"]["cells"]
    for cell in REPORT:
        c = cells[cell]
        if cell in spec:
            assert c["outcome"] == expected_outcome(spec[cell][0]), (cell, spec[cell], c)
            assert c["in_policy_cone"] is False
            assert c["reason"]
        else:
            assert c["outcome"] == "match", (cell, c)
    for other in CHECKS:
        if other != cid:
            assert canon(got[other]) == canon(base[other]), other


# One out-of-cone cell per check. Every cell holds a defined numeric baseline value
# (or "#DIV/0!" is never perturbed here), so all five kinds are meaningful on it.
SINGLE_CELL = {"discount_cap": "B21", "margin_floor": "B20", "no_div_error_B24": "B18"}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("cid", CHECKS)
def test_single_cell_perturbation(env, cid, kind):
    check_independence(env, cid, {SINGLE_CELL[cid]: (kind, 7, "n/a", "#VALUE!", True)})


@settings(derandomize=True, deadline=None, max_examples=40,
          suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(perturbation())
def test_property_12_replay_independence(env, drawn):
    check_independence(env, *drawn)


# ---- baseline / cone sanity ------------------------------------------------

def test_baseline_cones_match_depgraph(env):
    assert env["code"] == 1
    base = by_id(env["res"])
    ruleset = load_ruleset(RULESET)
    wb = load_workbook_snapshot(ORIGINAL, "Pricing")
    graph = build_graph(wb, parse_workbook(wb))
    inputs = frozenset(s.cell for s in ruleset.inputs)
    roots = {p.id: [p.target, p.threshold] for p in ruleset.policies}
    roots |= {c.id: [c.target] for c in ruleset.checks}
    for cid in CHECKS:
        cells = base[cid]["replay"]["cells"]
        assert all(c["outcome"] == "match" for c in cells.values())
        out_of_cone = tuple(c for c in REPORT if not cells[c]["in_policy_cone"])
        assert out_of_cone == OUT_OF_CONE[cid], cid
        cone = set()
        for root in roots[cid]:
            if root in graph.cells or root in graph.deps:
                cone |= set(cone_of(graph, root, inputs).order)
        assert {c for c in REPORT if c in cone} == set(REPORT) - set(OUT_OF_CONE[cid]), cid


# ---- z3_unavailable out-of-cone case ---------------------------------------

def test_z3_unavailable_out_of_cone_keeps_policy_results(env, tmp_path):
    wb_path = tmp_path / "round.xlsx"
    wb = load_workbook(ORIGINAL)
    wb["Pricing"]["B22"] = "=ROUND(B19*B4,0)"
    wb.save(wb_path)
    write_all_calc(env["pre"])
    code, res = run(wb_path, tmp_path / "o", env["soffice"])
    base = by_id(env["res"])
    got = by_id(res)
    assert code == env["code"]
    for cid in ("discount_cap", "margin_floor"):
        assert got[cid]["replay"]["cells"]["B22"]["outcome"] == "z3_unavailable"
        assert got[cid]["replay"]["cells"]["B22"]["in_policy_cone"] is False
        for f in IDENTITY_FIELDS + ORIGINAL_FIELDS:
            assert canon(got[cid][f]) == canon(base[cid][f]), (cid, f)
        assert got[cid]["replay"]["cone_mismatches"] == []


# ---- control: in-cone perturbation changes the verdict ---------------------

def test_control_in_cone_perturbation_changes_verdict(env, tmp_path):
    values = dict(GOOD101)
    values["B21"] = 1121  # B21 is the margin_floor target
    write_all_calc(env["pre"], {"margin_floor": values})
    code, res = run(ORIGINAL, tmp_path / "o", env["soffice"])
    m = by_id(res)["margin_floor"]
    assert m["verdict"] == "Unable to verify"
    assert m["original_verdict"] == "Violation found"
    assert m["replay"]["cone_mismatches"] == ["B21"]
    base = by_id(env["res"])
    for cid in ("discount_cap", "no_div_error_B24"):
        assert by_id(res)[cid]["verdict"] == base[cid]["verdict"]
    write_all_calc(env["pre"])
