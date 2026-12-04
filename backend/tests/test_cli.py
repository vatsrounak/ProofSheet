"""CLI tests for the verify and preserve commands (tasks 6.6 and the CLI part of 6.8).

Calc is replaced by a fake soffice script that copies prebuilt workbooks, so no
LibreOffice is needed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from compiler.cli import main
from compiler.depgraph import parse_workbook
from compiler.display import cents_to_dollars
from compiler.replay import REPORT_CELLS, evaluate_at_witness
from compiler.ruleset import load_ruleset
from compiler.workbook import load_workbook_snapshot

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "fixtures"
ORIGINAL = FIX / "pricing_rev1_original.xlsx"
CAP_ONLY = FIX / "pricing_rev2_cap_only.xlsx"
REPAIRED = FIX / "pricing_rev3_repaired.xlsx"
GUARDED = FIX / "pricing_rev3_guarded.xlsx"
UNSUPPORTED = FIX / "pricing_unsupported.xlsx"
RULESET = FIX / "pricing_ruleset.json"
RULESET_OBJ = load_ruleset(RULESET)

W101 = {"B4": 101, "B5": True, "B6": True}
W250 = {"B4": 250, "B5": False, "B6": False}
GOOD101 = {"B18": 4500, "B19": 5500, "B20": 4500, "B21": 1120, "B22": 555500, "B24": -100 / 149}
POLICY_CHECKS = ("discount_cap", "margin_floor", "no_div_error_B24")


# ---- helpers ---------------------------------------------------------------

def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def run_entry(*args, env=None):
    return subprocess.run(
        [sys.executable, "-m", "backend.compiler", *map(str, args)],
        cwd=ROOT, capture_output=True, text=True, env=env, timeout=300,
    )


def run_main(capsys, *args):
    capsys.readouterr()
    code = main([str(a) for a in args])
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def load_result(out_dir: Path) -> dict:
    return json.loads((out_dir / "result.json").read_text())


def by_id(result: dict) -> dict:
    return {r["check_id"]: r for r in result["results"]}


def verify_args(wb, out_dir, ruleset=RULESET, *extra):
    return ["verify", "--workbook", wb, "--ruleset", ruleset, "--out-dir", out_dir, *extra]


def cell_map(p: Path):
    out = {}
    wb = load_workbook(p)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if c.value is not None:
                    out[(ws.title, c.coordinate)] = c.value
    return out


def write_ruleset(tmp_path: Path, name: str, *, policies=None, checks=None) -> Path:
    data = json.loads(RULESET.read_text())
    if policies is not None:
        data["policies"] = [p for p in data["policies"] if p["id"] in policies]
    if checks is not None:
        data["checks"] = [c for c in data["checks"] if c["id"] in checks]
    p = tmp_path / name
    p.write_text(json.dumps(data))
    return p


def good_values(inputs) -> dict:
    wb = load_workbook_snapshot(ORIGINAL, "Pricing")
    evals = evaluate_at_witness(wb, parse_workbook(wb), inputs, ruleset=RULESET_OBJ)
    out = {}
    for c in REPORT_CELLS:
        e = evals[c]
        out[c] = float(e.value) if e.defined and not isinstance(e.value, bool) else "#DIV/0!"
    return out


def write_calc(path: Path, values: dict) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Pricing"
    for cell, v in values.items():
        ws[cell] = v
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


@pytest.fixture
def fake_calc(tmp_path, monkeypatch):
    """Returns (soffice_path, prebuilt_dir); prebuilt workbooks are named <stem>.xlsx."""
    pre = tmp_path / "fake_calc_out"
    pre.mkdir()
    script = tmp_path / "fake-soffice"
    script.write_text(
        f"#!{sys.executable}\n"
        "import os, shutil, sys\n"
        "a = sys.argv[1:]\n"
        "outdir = a[a.index('--outdir') + 1]\n"
        "inp = a[-1]\n"
        "stem = os.path.splitext(os.path.basename(inp))[0]\n"
        "src = os.path.join(os.environ['FAKE_CALC_DIR'], stem + '.xlsx')\n"
        "if not os.path.exists(src):\n"
        "    sys.exit(1)\n"
        "shutil.copyfile(src, os.path.join(outdir, stem + '.xlsx'))\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("FAKE_CALC_DIR", str(pre))
    monkeypatch.delenv("PROOFSHEET_SOFFICE", raising=False)
    return script, pre


def b21_mismatch_calc(pre: Path):
    write_calc(pre / "discount_cap_witness.xlsx", GOOD101 | {"B21": 1121})
    write_calc(pre / "margin_floor_witness.xlsx", GOOD101 | {"B21": 1121})
    write_calc(pre / "no_div_error_B24_witness.xlsx", good_values(W250))


@pytest.fixture(scope="module")
def original_run(tmp_path_factory):
    out = tmp_path_factory.mktemp("orig_out")
    before = sha(ORIGINAL)
    proc = run_entry("verify", "--workbook", ORIGINAL, "--ruleset", RULESET, "--out-dir", out)
    assert sha(ORIGINAL) == before
    return proc, out


# ---- real entry point ------------------------------------------------------

def test_entry_verify_original(original_run):
    proc, out = original_run
    assert proc.returncode == 1, proc.stderr
    res = load_result(out)
    r = by_id(res)
    assert set(r) == set(POLICY_CHECKS)
    assert {k: v["verdict"] for k, v in r.items()} == {k: "Violation found" for k in POLICY_CHECKS}
    for cid, inputs in (("discount_cap", W101), ("margin_floor", W101), ("no_div_error_B24", W250)):
        assert r[cid]["witness"]["inputs"] == inputs
    d, m = r["discount_cap"]["witness"], r["margin_floor"]["witness"]
    assert d["cells"]["B19"] == m["cells"]["B19"] == "5500"
    assert d["cells"]["B20"] == "4500" and d["cells"]["B10"] == "4000"
    assert m["cells"]["B21"] == "1120" and m["cells"]["B11"] == "2000"
    assert d["display"]["B19"] == m["display"]["B19"] == "$55.00"
    assert d["display"]["B20"] == "45.0%"
    assert m["display"]["B21"] == "11.2%"
    b = r["no_div_error_B24"]["witness"]
    assert b["cells"]["B24"] is None and b["display"]["B24"] == "undefined"
    assert b["undefined_cell"] == "B24" and b["violation_kind"] == "target_undefined"
    for s in ("$55.00", "45.0%", "11.2%", "B4=101, B5=TRUE, B6=TRUE"):
        assert s in proc.stdout
    for cid in POLICY_CHECKS:
        assert cid in proc.stdout
    assert "exit code 1" in proc.stdout
    assert res["exit_code"] == 1 and res["command"] == "verify"
    assert res["timeout_ms"] == 3000
    assert res["workbook"] == {"name": ORIGINAL.name, "sha256": sha(ORIGINAL)}
    assert res["baseline"] is None
    assert res["ruleset"]["name"] == RULESET.name
    assert res["replay"]["requested"] is False and res["replay"]["available"] is None
    assert res["warnings"] == []
    for x in r.values():
        assert x["replay"] is None and x["original_verdict"] is None
        assert x["smtlib_proof"] is None or isinstance(x["smtlib_proof"], str)


def test_witness_files_only_for_violations_and_differ_only_in_inputs(original_run):
    _, out = original_run
    names = sorted(p.name for p in out.iterdir())
    assert names == sorted(["result.json"] + [f"{c}_witness.xlsx" for c in POLICY_CHECKS])
    src = cell_map(ORIGINAL)
    for cid in POLICY_CHECKS:
        got = cell_map(out / f"{cid}_witness.xlsx")
        keys = set(src) | set(got)
        diff = {k[1] for k in keys if src.get(k) != got.get(k)}
        assert diff <= {"B4", "B5", "B6"}
    w = cell_map(out / "discount_cap_witness.xlsx")
    assert (w[("Pricing", "B4")], w[("Pricing", "B5")], w[("Pricing", "B6")]) == (101, True, True)
    w = cell_map(out / "no_div_error_B24_witness.xlsx")
    assert (w[("Pricing", "B4")], w[("Pricing", "B5")], w[("Pricing", "B6")]) == (250, False, False)


def test_entry_verify_guarded_all_verified(tmp_path):
    before = sha(GUARDED)
    proc = run_entry("verify", "--workbook", GUARDED, "--ruleset", RULESET, "--out-dir", tmp_path / "o")
    assert proc.returncode == 0, proc.stderr
    res = load_result(tmp_path / "o")
    assert len(res["results"]) == 3
    for r in res["results"]:
        assert r["verdict"] == "Verified for the stated inputs"
        assert r["witness"] is None and r["smtlib_proof"]
    assert [p.name for p in (tmp_path / "o").iterdir()] == ["result.json"]
    assert "exit code 0" in proc.stdout
    assert sha(GUARDED) == before


def test_entry_preserve_original_to_repaired(tmp_path):
    hb, hc = sha(ORIGINAL), sha(REPAIRED)
    proc = run_entry("preserve", "--baseline", ORIGINAL, "--candidate", REPAIRED,
                     "--ruleset", RULESET, "--out-dir", tmp_path)
    assert proc.returncode == 0, proc.stderr
    res = load_result(tmp_path)
    assert res["command"] == "preserve"
    assert res["baseline"] == {"name": ORIGINAL.name, "sha256": hb}
    assert res["workbook"] == {"name": REPAIRED.name, "sha256": hc}
    assert res["results"]
    for r in res["results"]:
        assert r["kind"] == "preserve" and r["verdict"] == "Verified for the stated inputs"
    assert [p.name for p in tmp_path.iterdir()] == ["result.json"]
    assert (sha(ORIGINAL), sha(REPAIRED)) == (hb, hc)


def test_preserve_without_out_dir_writes_nothing(tmp_path, capsys):
    code, out, _ = run_main(capsys, "preserve", "--baseline", ORIGINAL, "--candidate", REPAIRED,
                            "--ruleset", RULESET)
    assert code == 0 and "exit code 0" in out
    assert list(tmp_path.iterdir()) == []


def test_cap_only_discount_verified_margin_violated(tmp_path):
    proc = run_entry("verify", "--workbook", CAP_ONLY, "--ruleset", RULESET, "--out-dir", tmp_path)
    assert proc.returncode == 1, proc.stderr
    r = by_id(load_result(tmp_path))
    assert r["discount_cap"]["verdict"] == "Verified for the stated inputs"
    m = r["margin_floor"]
    assert m["verdict"] == "Violation found"
    assert m["witness"]["inputs"] == W101
    assert m["witness"]["display"]["B19"] == "$60.00"
    assert m["witness"]["display"]["B21"] == "18.6%"
    for s in ("$60.00", "18.6%"):
        assert s in proc.stdout


def test_repaired_quote_display():
    assert cents_to_dollars(6105) == "$61.05"


# ---- exit codes ------------------------------------------------------------

def test_exit_2_unsupported_policies_only(tmp_path, capsys):
    rs = write_ruleset(tmp_path, "rs.json", checks=[])
    code, _, _ = run_main(capsys, *verify_args(UNSUPPORTED, tmp_path / "o", rs))
    res = load_result(tmp_path / "o")
    assert [r["verdict"] for r in res["results"]] == ["Unable to verify"] * 2
    assert all(r["affected_cell"] for r in res["results"])
    assert code == 2 and res["exit_code"] == 2


def test_exit_2_unsupported_margin_only(tmp_path, capsys):
    rs = write_ruleset(tmp_path, "rs.json", policies=["margin_floor"], checks=[])
    code, out, _ = run_main(capsys, *verify_args(UNSUPPORTED, tmp_path / "o", rs))
    res = load_result(tmp_path / "o")
    assert [r["verdict"] for r in res["results"]] == ["Unable to verify"]
    assert code == 2 and "exit code 2" in out


def test_exit_2_unsupported_without_b24_check(tmp_path, capsys):
    rs = write_ruleset(tmp_path, "rs.json", checks=[])
    code, _, _ = run_main(capsys, *verify_args(UNSUPPORTED, tmp_path / "o", rs))
    assert code == 2


def test_exit_0_and_1_in_process(tmp_path, capsys):
    assert run_main(capsys, *verify_args(GUARDED, tmp_path / "a"))[0] == 0
    assert run_main(capsys, *verify_args(ORIGINAL, tmp_path / "b"))[0] == 1


def assert_usage_error(code, err, out_dir: Path | None):
    assert code == 64
    assert "error:" in err
    if out_dir is not None:
        assert not (out_dir / "result.json").exists()


def test_64_missing_workbook(tmp_path, capsys):
    code, _, err = run_main(capsys, *verify_args(tmp_path / "nope.xlsx", tmp_path / "o"))
    assert_usage_error(code, err, tmp_path / "o")


def test_64_unreadable_workbook(tmp_path, capsys):
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"not a zip")
    code, _, err = run_main(capsys, *verify_args(bad, tmp_path / "o"))
    assert_usage_error(code, err, tmp_path / "o")


def test_64_missing_ruleset_file(tmp_path, capsys):
    code, _, err = run_main(capsys, *verify_args(ORIGINAL, tmp_path / "o", tmp_path / "nope.json"))
    assert_usage_error(code, err, tmp_path / "o")


def test_64_missing_ruleset_arg(tmp_path, capsys):
    code, _, err = run_main(capsys, "verify", "--workbook", ORIGINAL, "--out-dir", tmp_path / "o")
    assert_usage_error(code, err, tmp_path / "o")


def test_64_unknown_command(tmp_path, capsys):
    code, _, err = run_main(capsys, "frobnicate")
    assert_usage_error(code, err, None)


def test_64_invalid_ruleset_json(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    code, _, err = run_main(capsys, *verify_args(ORIGINAL, tmp_path / "o", bad))
    assert_usage_error(code, err, tmp_path / "o")


def test_64_out_dir_is_file(tmp_path, capsys):
    f = tmp_path / "afile"
    f.write_text("x")
    before = ORIGINAL.read_bytes()
    code, _, err = run_main(capsys, *verify_args(ORIGINAL, f))
    assert_usage_error(code, err, None)
    assert f.read_text() == "x" and ORIGINAL.read_bytes() == before


def test_64_out_dir_would_overwrite_source(tmp_path, capsys):
    d = tmp_path / "d"
    d.mkdir()
    src = d / "discount_cap_witness.xlsx"
    shutil.copyfile(ORIGINAL, src)
    digest = sha(src)
    code, _, err = run_main(capsys, *verify_args(src, d))
    assert_usage_error(code, err, d)
    assert sha(src) == digest
    assert [p.name for p in d.iterdir()] == ["discount_cap_witness.xlsx"]


def test_64_entry_point_usage(tmp_path):
    proc = run_entry("verify", "--workbook", tmp_path / "nope.xlsx", "--ruleset", RULESET,
                     "--out-dir", tmp_path / "o")
    assert proc.returncode == 64 and "error:" in proc.stderr
    assert not (tmp_path / "o" / "result.json").exists()


# ---- stale cache -----------------------------------------------------------

def patch_cached(src: Path, dest: Path, cell: str, value: str) -> None:
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                text = data.decode()
                new, n = re.subn(rf'(<c r="{cell}"[^>]*>(?:<f>[^<]*</f>)?)<v>[^<]*</v>',
                                 rf"\g<1><v>{value}</v>", text)
                assert n == 1
                data = new.encode()
            zout.writestr(item, data)


def test_stale_cache_warning(tmp_path, capsys, original_run):
    stale = tmp_path / "stale.xlsx"
    patch_cached(ORIGINAL, stale, "B19", "9999")
    before = sha(stale)
    code, _, _ = run_main(capsys, *verify_args(stale, tmp_path / "o"))
    res = load_result(tmp_path / "o")
    base = load_result(original_run[1])
    warns = [w for w in res["warnings"] if "stale cached value at B19" in w]
    assert len(warns) == 1 and "cached 9999" in warns[0]
    assert code == base["exit_code"] == 1
    assert {k: v["verdict"] for k, v in by_id(res).items()} == \
        {k: v["verdict"] for k, v in by_id(base).items()}
    assert sha(stale) == before


# ---- replay with injected Calc output --------------------------------------

def test_replay_b21_mismatch_policy_cone(tmp_path, capsys, fake_calc):
    soffice, pre = fake_calc
    b21_mismatch_calc(pre)
    before = sha(ORIGINAL)
    out = tmp_path / "o"
    code, stdout, _ = run_main(capsys, *verify_args(ORIGINAL, out, RULESET, "--replay",
                                                    "--soffice", soffice))
    assert code == 1 and "exit code 1" in stdout
    res = load_result(out)
    r = by_id(res)
    assert res["replay"]["requested"] is True and res["replay"]["available"] is True

    m = r["margin_floor"]
    assert m["verdict"] == "Unable to verify"
    assert m["affected_cell"] == "B21"
    for s in ("B21", "1120", "1121"):
        assert s in m["reason"]
    assert "replay mismatch in dependency cone at B21" in m["reason"]
    assert m["witness"] is None
    assert m["original_verdict"] == "Violation found"
    assert m["original_witness"]["inputs"] == W101
    assert m["original_reason"] is None  # a plain violation carries no reason
    assert m["replay"]["cone_mismatches"] == ["B21"]
    assert m["replay"]["cells"]["B21"]["outcome"] == "mismatch"

    d = r["discount_cap"]
    assert d["verdict"] == "Violation found" and d["original_verdict"] is None
    assert d["witness"]["inputs"] == W101
    assert d["replay"]["cells"]["B21"]["outcome"] == "mismatch"
    assert d["replay"]["cells"]["B21"]["in_policy_cone"] is False
    assert d["replay"]["cone_mismatches"] == []
    assert d["replay"]["mismatches"] == ["B21"]
    assert tuple(d["replay"]["cells"]) == REPORT_CELLS
    assert d["replay"]["recalculated_path"] == "discount_cap_witness_recalc.xlsx"

    b = r["no_div_error_B24"]
    assert b["verdict"] == "Violation found"
    assert b["replay"]["cells"]["B24"]["outcome"] == "match"
    assert b["replay"]["cone_mismatches"] == []

    names = {p.name for p in out.iterdir()}
    assert {f"{c}_witness.xlsx" for c in POLICY_CHECKS} <= names
    assert {f"{c}_witness_recalc.xlsx" for c in POLICY_CHECKS} <= names
    assert sha(ORIGINAL) == before


def test_replay_margin_only_ruleset(tmp_path, capsys, fake_calc):
    soffice, pre = fake_calc
    rs = write_ruleset(tmp_path, "rs.json", policies=["margin_floor"], checks=[])
    assert run_main(capsys, *verify_args(ORIGINAL, tmp_path / "plain", rs))[0] == 1
    write_calc(pre / "margin_floor_witness.xlsx", GOOD101 | {"B21": 1121})
    code, _, _ = run_main(capsys, *verify_args(ORIGINAL, tmp_path / "o", rs, "--replay",
                                               "--soffice", soffice))
    assert code == 2
    res = load_result(tmp_path / "o")
    assert res["exit_code"] == 2
    (m,) = res["results"]
    assert m["verdict"] == "Unable to verify" and m["affected_cell"] == "B21"
    assert m["original_verdict"] == "Violation found"
    assert m["original_witness"]["inputs"] == W101


def test_replay_matching_calc_keeps_verdicts(tmp_path, capsys, fake_calc):
    soffice, pre = fake_calc
    write_calc(pre / "discount_cap_witness.xlsx", GOOD101)
    write_calc(pre / "margin_floor_witness.xlsx", GOOD101)
    write_calc(pre / "no_div_error_B24_witness.xlsx", good_values(W250))
    code, _, _ = run_main(capsys, *verify_args(ORIGINAL, tmp_path / "o", RULESET, "--replay",
                                               "--soffice", soffice))
    assert code == 1
    for r in load_result(tmp_path / "o")["results"]:
        assert r["verdict"] == "Violation found"
        assert r["replay"]["mismatches"] == [] and r["replay"]["unavailable"] == []
        assert all(c["outcome"] == "match" for c in r["replay"]["cells"].values())


def test_replay_calc_failure_for_one_check_leaves_verdict(tmp_path, capsys, fake_calc):
    soffice, pre = fake_calc
    write_calc(pre / "discount_cap_witness.xlsx", GOOD101)  # others: fake exits 1
    code, _, _ = run_main(capsys, *verify_args(ORIGINAL, tmp_path / "o", RULESET, "--replay",
                                               "--soffice", soffice))
    assert code == 1
    r = by_id(load_result(tmp_path / "o"))
    assert all(x["verdict"] == "Violation found" for x in r.values())
    assert all(c["outcome"] == "match" for c in r["discount_cap"]["replay"]["cells"].values())
    assert all(c["outcome"] == "calc_unavailable"
               for c in r["margin_floor"]["replay"]["cells"].values())


def _assert_calc_unavailable(res, out: Path):
    assert res["exit_code"] == 1
    assert res["replay"]["requested"] is True
    assert res["replay"]["available"] is False and res["replay"]["reason"]
    for r in res["results"]:
        assert r["verdict"] == "Violation found" and r["original_verdict"] is None
        assert r["witness"] is not None
        assert tuple(r["replay"]["cells"]) == REPORT_CELLS
        for c in r["replay"]["cells"].values():
            assert c["outcome"] == "calc_unavailable"
        assert r["replay"]["recalculated_path"] is None
        assert r["replay"]["calc_unavailable_reason"]
        assert (out / f"{r['check_id']}_witness.xlsx").exists()
    assert not list(out.glob("*_recalc.xlsx"))


def test_replay_missing_calc_bad_soffice_path(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("PROOFSHEET_SOFFICE", raising=False)
    out = tmp_path / "o"
    code, _, _ = run_main(capsys, *verify_args(ORIGINAL, out, RULESET, "--replay",
                                               "--soffice", tmp_path / "nonexistent"))
    assert code == 1
    _assert_calc_unavailable(load_result(out), out)


def test_replay_missing_calc_empty_path_subprocess(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "PROOFSHEET_SOFFICE"}
    env["PATH"] = str(empty)
    out = tmp_path / "o"
    proc = run_entry(*verify_args(ORIGINAL, out, RULESET, "--replay"), env=env)
    assert proc.returncode == 1, proc.stderr
    _assert_calc_unavailable(load_result(out), out)


def test_replay_unsupported_b22(tmp_path, capsys, fake_calc):
    soffice, pre = fake_calc
    wb_path = tmp_path / "round.xlsx"
    wb = load_workbook(ORIGINAL)
    wb["Pricing"]["B22"] = "=ROUND(B19*B4,0)"
    wb.save(wb_path)
    write_calc(pre / "discount_cap_witness.xlsx", GOOD101)
    write_calc(pre / "margin_floor_witness.xlsx", GOOD101)
    write_calc(pre / "no_div_error_B24_witness.xlsx", good_values(W250))
    out = tmp_path / "o"
    code, _, _ = run_main(capsys, *verify_args(wb_path, out, RULESET, "--replay",
                                               "--soffice", soffice))
    assert code == 1
    r = by_id(load_result(out))
    for cid in ("discount_cap", "margin_floor"):
        assert r[cid]["verdict"] == "Violation found"
        assert r[cid]["witness"]["inputs"] == W101
        cells = r[cid]["replay"]["cells"]
        assert cells["B22"]["outcome"] == "z3_unavailable" and cells["B22"]["reason"]
        for c in ("B18", "B19", "B20", "B21", "B24"):
            assert cells[c]["outcome"] == "match", c
        assert r[cid]["replay"]["unavailable"] == ["B22"]
        assert r[cid]["replay"]["mismatches"] == []


# ---- review fixes: input protection, safe names, directories, stored-value cache ----

def tree_files(d: Path) -> list[str]:
    return sorted(str(p.relative_to(d)) for p in d.rglob("*"))


def test_64_ruleset_copied_to_result_json(tmp_path, capsys):
    d = tmp_path / "d"
    d.mkdir()
    rs = d / "result.json"
    shutil.copyfile(RULESET, rs)
    digest = sha(rs)
    code, _, err = run_main(capsys, *verify_args(ORIGINAL, d, rs))
    assert code == 64
    assert "error: output result.json would overwrite input ruleset result.json" in err
    assert sha(rs) == digest and tree_files(d) == ["result.json"]
    code, _, err = run_main(capsys, "preserve", "--baseline", ORIGINAL, "--candidate", REPAIRED,
                            "--ruleset", rs, "--out-dir", d)
    assert code == 64 and "would overwrite input ruleset" in err
    assert sha(rs) == digest and tree_files(d) == ["result.json"]


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_64_result_json_alias_of_ruleset(tmp_path, capsys, kind):
    store = tmp_path / "store"
    store.mkdir()
    rs = store / "rules.json"
    shutil.copyfile(RULESET, rs)
    digest = sha(rs)
    d = tmp_path / "d"
    d.mkdir()
    if kind == "symlink":
        (d / "result.json").symlink_to(rs)
    else:
        os.link(rs, d / "result.json")
    code, _, err = run_main(capsys, *verify_args(ORIGINAL, d, rs))
    assert code == 64 and "would overwrite input ruleset rules.json" in err
    assert sha(rs) == digest and tree_files(d) == ["result.json"]
    # the ruleset reached through a different spelling of the path is caught too
    code, _, _ = run_main(capsys, *verify_args(ORIGINAL, d, store / ".." / "store" / "rules.json"))
    assert code == 64 and sha(rs) == digest


def slash_ruleset(tmp_path: Path, disc="pricing/discount_cap", marg="pricing/margin_floor") -> Path:
    data = json.loads(RULESET.read_text())
    for p in data["policies"]:
        p["id"] = {"discount_cap": disc, "margin_floor": marg}.get(p["id"], p["id"])
    p = tmp_path / "slash.json"
    p.write_text(json.dumps(data))
    return p


def test_slash_ids_stay_inside_out_dir(tmp_path, capsys, fake_calc):
    soffice, pre = fake_calc
    rs = slash_ruleset(tmp_path)
    for stem in ("pricing_discount_cap_witness", "pricing_margin_floor_witness"):
        write_calc(pre / f"{stem}.xlsx", GOOD101)
    write_calc(pre / "no_div_error_B24_witness.xlsx", good_values(W250))
    out = tmp_path / "o"
    code, _, _ = run_main(capsys, *verify_args(ORIGINAL, out, rs, "--replay", "--soffice", soffice))
    assert code == 1
    res = load_result(out)
    r = by_id(res)
    assert {"pricing/discount_cap", "pricing/margin_floor"} <= set(r)
    names = set()
    for e in res["results"]:
        names.add(e["replay"]["witness_path"])
        names.add(e["replay"]["recalculated_path"])
    assert len(names) == 6
    for n in names:
        assert n and "/" not in n and os.sep not in n and (out / n).is_file(), n
    assert (out / "pricing_discount_cap_witness.xlsx").is_file()
    assert not (out / "pricing").exists() and not (tmp_path / "pricing").exists()
    assert all((out / p).is_file() for p in tree_files(out))  # no subdirectories


def test_safe_component_rules():
    from compiler.cli import _safe_component as sc
    for cid in ("discount_cap", "margin_floor", "no_div_error_B24", "preserve_B19"):
        assert sc(cid) == cid
    assert sc("a/b") == "a_b" and sc("..") == "check" and sc(".") == "check"
    assert sc("../x") == "_x"  # slash replaced, leading dots stripped
    assert sc("") == "check" and len(sc("x" * 500)) == 100


def test_64_check_id_filename_collision(tmp_path, capsys):
    rs = slash_ruleset(tmp_path, disc="a/b", marg="a_b")
    out = tmp_path / "o"
    code, _, err = run_main(capsys, *verify_args(ORIGINAL, out, rs))
    assert code == 64 and "'a/b'" in err and "'a_b'" in err
    assert not out.exists() or tree_files(out) == []
    rs2 = slash_ruleset(tmp_path, disc="Abc", marg="aBC")  # case-insensitive collision
    code, _, err = run_main(capsys, *verify_args(ORIGINAL, out, rs2))
    assert code == 64 and "map to the same output filename" in err
    assert not out.exists() or tree_files(out) == []


def test_64_directory_at_witness_path_subprocess(tmp_path):
    d = tmp_path / "d"
    (d / "discount_cap_witness.xlsx").mkdir(parents=True)
    proc = run_entry(*verify_args(ORIGINAL, d))
    assert proc.returncode == 64
    assert "error:" in proc.stderr and "Traceback" not in proc.stderr
    assert "output path discount_cap_witness.xlsx is a directory" in proc.stderr
    assert tree_files(d) == ["discount_cap_witness.xlsx"]


def test_64_directory_at_result_json(tmp_path, capsys):
    d = tmp_path / "d"
    (d / "result.json").mkdir(parents=True)
    code, _, err = run_main(capsys, *verify_args(ORIGINAL, d))
    assert code == 64 and "output path result.json is a directory" in err
    assert tree_files(d) == ["result.json"]


def test_64_directory_at_recalc_path_only_with_replay(tmp_path, capsys, fake_calc):
    soffice, pre = fake_calc
    d = tmp_path / "d"
    (d / "discount_cap_witness_recalc.xlsx").mkdir(parents=True)
    code, _, err = run_main(capsys, *verify_args(ORIGINAL, d, RULESET, "--replay", "--soffice", soffice))
    assert code == 64 and "output path discount_cap_witness_recalc.xlsx is a directory" in err
    assert tree_files(d) == ["discount_cap_witness_recalc.xlsx"]
    # without --replay that path is not planned, so the run succeeds
    assert run_main(capsys, *verify_args(ORIGINAL, d))[0] == 1


def format_fixture(dest: Path, b21_cached: str | None = None) -> Path:
    """Copy of the original whose B21 has a date number format but the same stored values.

    openpyxl drops cached <v> values on save, so: set the format with openpyxl, then
    re-insert every formula cell's <v> from the original sheet XML (optionally replacing
    B21's stored value). Only the style of B21 differs from the original.
    """
    tmp = dest.with_suffix(".tmp.xlsx")
    wb = load_workbook(ORIGINAL)
    wb["Pricing"]["B21"].number_format = "yyyy-mm-dd"
    wb.save(tmp)
    with zipfile.ZipFile(ORIGINAL) as z:
        orig = z.read("xl/worksheets/sheet1.xml").decode()
    stored = dict(re.findall(r'<c r="(\w+)"[^>]*><f>[^<]*</f><v>([^<]*)</v>', orig))
    if b21_cached is not None:
        stored["B21"] = b21_cached

    def fill(m):
        return f"{m.group(1)}<v>{stored[m.group(2)]}</v>"

    with zipfile.ZipFile(tmp) as zin, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                data = re.sub(r'(<c r="(\w+)"[^>]*><f>[^<]*</f>)<v ?/>', fill, data.decode()).encode()
            zout.writestr(item, data)
    tmp.unlink()
    return dest


@pytest.mark.parametrize("cached,expect_stale", [(None, False), ("5117", True)])
def test_stale_cache_ignores_number_format(tmp_path, capsys, original_run, cached, expect_stale):
    wbp = format_fixture(tmp_path / "fmt.xlsx", cached)
    with zipfile.ZipFile(wbp) as z:
        xml = z.read("xl/worksheets/sheet1.xml").decode()
    assert f"<v>{cached or '5116'}</v>" in re.search(r'<c r="B21".*?</c>', xml).group(0)
    import datetime
    assert isinstance(load_workbook(wbp, data_only=True)["Pricing"]["B21"].value, datetime.datetime)
    code, _, _ = run_main(capsys, *verify_args(wbp, tmp_path / "o"))
    res, base = load_result(tmp_path / "o"), load_result(original_run[1])
    assert code == base["exit_code"] == 1
    assert {k: v["verdict"] for k, v in by_id(res).items()} == \
        {k: v["verdict"] for k, v in by_id(base).items()}
    stale = [w for w in res["warnings"] if "stale cached value" in w]
    if expect_stale:
        assert len(stale) == 1 and "B21" in stale[0] and "cached 5117" in stale[0] \
            and "recomputed 5116" in stale[0]
    else:
        assert stale == []


# ---- output aliases and atomic result.json ---------------------------------


def test_64_result_json_symlink_to_witness_path_subprocess(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    target = d / "discount_cap_witness.xlsx"
    (d / "result.json").symlink_to(target)
    proc = run_entry(*verify_args(ORIGINAL, d))
    assert proc.returncode == 64
    assert "error:" in proc.stderr and "Traceback" not in proc.stderr
    assert "result.json" in proc.stderr and "discount_cap_witness.xlsx" in proc.stderr
    assert os.path.islink(d / "result.json") and os.readlink(d / "result.json") == str(target)
    assert tree_files(d) == ["result.json"]


def test_64_witness_hardlink_to_result_json(tmp_path, capsys):
    d = tmp_path / "d"
    d.mkdir()
    (d / "result.json").write_text("{}\n")
    os.link(d / "result.json", d / "margin_floor_witness.xlsx")
    code, _, err = run_main(capsys, *verify_args(ORIGINAL, d))
    assert code == 64 and "aliases output" in err
    assert (d / "result.json").read_text() == "{}\n"
    assert (d / "margin_floor_witness.xlsx").read_text() == "{}\n"
    assert tree_files(d) == ["margin_floor_witness.xlsx", "result.json"]


def test_rerun_into_fresh_dir_writes_valid_artifacts(tmp_path):
    d = tmp_path / "fresh"
    proc = run_entry(*verify_args(ORIGINAL, d))
    assert proc.returncode == 1, proc.stderr
    assert load_result(d)["exit_code"] == 1
    assert stat.S_IMODE((d / "result.json").stat().st_mode) == 0o600
    expected = {"discount_cap": W101, "margin_floor": W101, "no_div_error_B24": W250}
    for cid, vals in expected.items():
        ws = load_workbook(d / f"{cid}_witness.xlsx")["Pricing"]
        assert (ws["B4"].value, ws["B5"].value, ws["B6"].value) == tuple(vals.values())
    assert not [n for n in tree_files(d) if n.startswith(".result-")]


@pytest.mark.skipif(os.name != "posix", reason="umask/preexec_fn are POSIX only")
def test_result_json_owner_only_under_umask_077_subprocess(tmp_path):
    d = tmp_path / "umask077"
    proc = subprocess.run(
        [sys.executable, "-m", "backend.compiler", *map(str, verify_args(ORIGINAL, d))],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
        preexec_fn=lambda: os.umask(0o077),
    )
    assert proc.returncode == 1, proc.stderr
    assert stat.S_IMODE(os.stat(d / "result.json").st_mode) == 0o600
    assert json.loads((d / "result.json").read_text())["exit_code"] == 1
    expected = {"discount_cap": W101, "margin_floor": W101, "no_div_error_B24": W250}
    for cid, vals in expected.items():
        ws = load_workbook(d / f"{cid}_witness.xlsx")["Pricing"]
        assert (ws["B4"].value, ws["B5"].value, ws["B6"].value) == tuple(vals.values())
    assert not [n for n in tree_files(d) if n.startswith(".result-")]


def test_result_json_write_failure_keeps_old_file(tmp_path, capsys, monkeypatch):
    d = tmp_path / "d"
    d.mkdir()
    old = b'{"old": true}\n'
    (d / "result.json").write_bytes(old)

    real_replace = os.replace

    def boom(src, dst, *a, **k):
        if Path(dst).name == "result.json":  # temp file already written and fsynced
            raise OSError("simulated replace failure")
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(os, "replace", boom)
    code, _, err = run_main(capsys, *verify_args(ORIGINAL, d))
    assert code == 64 and "simulated replace failure" in err
    assert (d / "result.json").read_bytes() == old
    assert not [n for n in tree_files(d) if n.startswith(".result-")]
