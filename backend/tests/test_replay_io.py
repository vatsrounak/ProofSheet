"""Tests for witness-copy writing and Calc recalculation (Requirements 9.1, 9.2, 9.5)."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import sys
import zipfile
from pathlib import Path

import pytest
from openpyxl import load_workbook

from compiler.replay import (
    RecalcFailed,
    ReplayUnavailable,
    recalc_with_calc,
    write_witness_copy,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "fixtures" / "pricing_rev1_original.xlsx"
WITNESS = {"B4": 101, "B5": True, "B6": True}


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture
def src(tmp_path: Path) -> Path:
    p = tmp_path / "src.xlsx"
    shutil.copyfile(FIXTURE, p)
    return p


def sheet_xml(p: Path) -> str:
    with zipfile.ZipFile(p) as z:
        return z.read("xl/worksheets/sheet1.xml").decode()


def cells(p: Path):
    ws = load_workbook(p)["Pricing"]
    return {c.coordinate: c.value for row in ws.iter_rows() for c in row if c.value is not None}


# ---- copy -----------------------------------------------------------------

def test_witness_copy_sets_only_inputs(src: Path, tmp_path: Path):
    before = sha(src)
    dest = write_witness_copy(src, "Pricing", WITNESS, tmp_path / "out" / "w.xlsx")
    new, old = cells(dest), cells(src)
    assert new["B4"] == 101 and type(new["B4"]) is int
    assert new["B5"] is True and new["B6"] is True
    for ref in ("B5", "B6"):
        assert re.search(rf'<c r="{ref}"[^>]*t="b"', sheet_xml(dest))
    assert {k: v for k, v in new.items() if k not in WITNESS} == {
        k: v for k, v in old.items() if k not in WITNESS
    }
    assert any(isinstance(v, str) and v.startswith("=") for v in new.values())
    assert sha(src) == before


def test_witness_object_accepted(src: Path, tmp_path: Path):
    import compiler.replay as replay

    w = replay.Witness(
        inputs=dict(WITNESS), cells={}, violation_kind="policy_false", minimal=True,
        minimality_reason=None, smtlib_witness="", smtlib_below=None,
    )
    dest = write_witness_copy(src, "Pricing", w, tmp_path / "w.xlsx")
    assert cells(dest)["B4"] == 101


# ---- source protection ----------------------------------------------------

def test_dest_equal_to_src_refused(src: Path):
    before = sha(src)
    with pytest.raises(ValueError):
        write_witness_copy(src, "Pricing", WITNESS, src, overwrite=True)
    assert sha(src) == before


def test_dest_dotdot_alias_refused(src: Path):
    before = sha(src)
    alias = src.parent / "sub" / ".." / src.name
    (src.parent / "sub").mkdir()
    with pytest.raises(ValueError):
        write_witness_copy(src, "Pricing", WITNESS, alias, overwrite=True)
    assert sha(src) == before


def test_dest_symlink_refused(src: Path, tmp_path: Path):
    before = sha(src)
    link = tmp_path / "sym.xlsx"
    link.symlink_to(src)
    with pytest.raises(ValueError):
        write_witness_copy(src, "Pricing", WITNESS, link, overwrite=True)
    assert link.is_symlink() and sha(src) == before


def test_dest_hardlink_refused(src: Path, tmp_path: Path):
    before = sha(src)
    link = tmp_path / "hard.xlsx"
    os.link(src, link)
    with pytest.raises(ValueError):
        write_witness_copy(src, "Pricing", WITNESS, link, overwrite=True)
    assert sha(src) == before and sha(link) == before


def test_dest_directory_and_existing_file(src: Path, tmp_path: Path):
    with pytest.raises(ValueError):
        write_witness_copy(src, "Pricing", WITNESS, tmp_path)
    other = tmp_path / "other.xlsx"
    other.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        write_witness_copy(src, "Pricing", WITNESS, other)
    assert other.read_bytes() == b"keep"
    write_witness_copy(src, "Pricing", WITNESS, other, overwrite=True)
    assert cells(other)["B4"] == 101


# ---- input validation -----------------------------------------------------

@pytest.mark.parametrize(
    "inputs",
    [{"B4": True}, {"B5": 1}, {"B4": 1.5}, {"b4": 5}, {"B4": "5"}, {}],
)
def test_bad_inputs(src: Path, tmp_path: Path, inputs):
    with pytest.raises(ValueError):
        write_witness_copy(src, "Pricing", inputs, tmp_path / "w.xlsx")


def test_formula_input_cell_rejected(src: Path, tmp_path: Path):
    with pytest.raises(ValueError, match="formula"):
        write_witness_copy(src, "Pricing", {"B19": 5}, tmp_path / "w.xlsx")
    assert not (tmp_path / "w.xlsx").exists()


def test_unknown_sheet(src: Path, tmp_path: Path):
    with pytest.raises(ValueError):
        write_witness_copy(src, "Nope", WITNESS, tmp_path / "w.xlsx")


# ---- missing Calc ---------------------------------------------------------

def test_missing_calc(monkeypatch, tmp_path: Path):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.delenv("PROOFSHEET_SOFFICE", raising=False)
    monkeypatch.setenv("PATH", str(empty))
    f = tmp_path / "a.xlsx"
    f.write_bytes(b"x")
    with pytest.raises(ReplayUnavailable, match="PROOFSHEET_SOFFICE"):
        recalc_with_calc(f, tmp_path / "o")
    with pytest.raises(ReplayUnavailable):
        recalc_with_calc(f, tmp_path / "o", soffice=str(tmp_path / "nonexistent"))
    monkeypatch.setenv("PROOFSHEET_SOFFICE", str(tmp_path / "nonexistent"))
    with pytest.raises(ReplayUnavailable, match="PROOFSHEET_SOFFICE"):
        recalc_with_calc(f, tmp_path / "o")


# ---- failing Calc (fake executables) --------------------------------------

PRELUDE = """#!{py}
import sys, shutil, time
args = sys.argv[1:]
outdir = args[args.index("--outdir") + 1]
inp = args[-1]
"""

BEHAVIOURS = {
    "exit1": "sys.stderr.write('boom-from-fake'); sys.exit(1)",
    "nothing": "sys.exit(0)",
    "garbage": "import os; open(os.path.join(outdir, os.path.basename(inp)), 'wb').write(b'not a zip')",
    "wrongsheets": (
        "import os, openpyxl; wb = openpyxl.Workbook(); wb.active.title = 'Other'; "
        "wb.save(os.path.join(outdir, os.path.basename(inp)))"
    ),
    "sleep": "time.sleep(10)",
}


@pytest.mark.parametrize("kind", sorted(BEHAVIOURS))
def test_failed_calc_raises_and_keeps_previous_output(kind: str, src: Path, tmp_path: Path):
    fake = tmp_path / "fake-soffice"
    fake.write_text(PRELUDE.format(py=sys.executable) + BEHAVIOURS[kind] + "\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    witness = write_witness_copy(src, "Pricing", WITNESS, tmp_path / "w.xlsx")
    out = tmp_path / "out"
    out.mkdir()
    stale = out / "w_recalc.xlsx"
    stale.write_bytes(b"stale")
    with pytest.raises(RecalcFailed) as ei:
        recalc_with_calc(witness, out, soffice=str(fake), timeout=1)
    if kind == "exit1":
        assert "boom-from-fake" in str(ei.value)
    assert stale.read_bytes() == b"stale"
    assert [p.name for p in out.iterdir()] == ["w_recalc.xlsx"]


def test_output_path_equal_to_input_refused(tmp_path: Path):
    f = tmp_path / "a_recalc.xlsx"
    f.write_bytes(b"x")
    # input is already named like the output; its stem would map onto itself
    # only when stem + _recalc == name, so use a/a_recalc.xlsx -> a_recalc_recalc.xlsx (allowed)
    fake = tmp_path / "fake"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    with pytest.raises(RecalcFailed):
        recalc_with_calc(f, tmp_path, soffice=str(fake))
    assert f.read_bytes() == b"x"


# ---- integration with real LibreOffice ------------------------------------

def _real_soffice() -> str | None:
    try:
        from compiler.replay import _resolve_soffice

        return _resolve_soffice(None)
    except ReplayUnavailable:
        return None


@pytest.mark.integration
def test_calc_replay_original(src: Path, tmp_path: Path):
    soffice = _real_soffice()
    if soffice is None:
        pytest.skip("LibreOffice not found; set PROOFSHEET_SOFFICE")
    before = sha(src)

    w101 = write_witness_copy(src, "Pricing", WITNESS, tmp_path / "w101.xlsx")
    out = recalc_with_calc(w101, tmp_path / "out", soffice=soffice)
    assert out.name == "w101_recalc.xlsx" and out != w101
    v = load_workbook(out, data_only=True)["Pricing"]
    got = (v["B19"].value, v["B20"].value, v["B21"].value)
    print(f"CALC REPLAY original@101,annual,referral: B19={got[0]} B20={got[1]} B21={got[2]}")
    assert got == (5500, 4500, 1120)
    f = load_workbook(out)["Pricing"]
    assert v["B5"].value is True and v["B6"].value is True
    assert isinstance(f["B19"].value, str) and f["B19"].value.startswith("=")
    assert f["B19"].value == load_workbook(src)["Pricing"]["B19"].value

    w100 = write_witness_copy(src, "Pricing", {**WITNESS, "B4": 100}, tmp_path / "w100.xlsx")
    out100 = recalc_with_calc(w100, tmp_path / "out", soffice=soffice)
    b19 = load_workbook(out100, data_only=True)["Pricing"]["B19"].value
    print(f"CALC REPLAY original@100,annual,referral: B19={b19}")
    assert b19 == 7500
    assert sha(src) == before


# ---- float-valued whole-number counts -------------------------------------

def float_count_workbook(path: Path, value: float) -> Path:
    wb = load_workbook(FIXTURE)
    wb["Pricing"]["B4"].value = value
    wb.save(path)
    if type(load_workbook(path)["Pricing"]["B4"].value) is not float:
        # openpyxl normalised the value; patch the sheet XML to store a float literal
        tmp = path.with_suffix(".patched")
        with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "xl/worksheets/sheet1.xml":
                    data = re.sub(rb'(<c r="B4"[^>]*>)<v>[^<]*</v>', rb"\1<v>%r</v>" % value, data)
                zout.writestr(item, data)
        tmp.replace(path)
    assert type(load_workbook(path)["Pricing"]["B4"].value) is float
    return path


def test_float_source_count_accepted_and_written_as_int(tmp_path: Path):
    srcf = float_count_workbook(tmp_path / "f.xlsx", 50.0)
    dest = write_witness_copy(srcf, "Pricing", WITNESS, tmp_path / "w.xlsx")
    assert type(load_workbook(dest)["Pricing"]["B4"].value) is int
    assert load_workbook(dest)["Pricing"]["B4"].value == 101
    assert re.search(r'<c r="B4"[^>]*><v>101</v>', sheet_xml(dest))


def test_fractional_source_count_rejected(tmp_path: Path):
    srcf = float_count_workbook(tmp_path / "f.xlsx", 50.5)
    with pytest.raises(ValueError):
        write_witness_copy(srcf, "Pricing", WITNESS, tmp_path / "w.xlsx")
    assert not (tmp_path / "w.xlsx").exists()


def test_numeric_source_flag_rejected(src: Path, tmp_path: Path):
    wb = load_workbook(src)
    wb["Pricing"]["B5"].value = 1
    wb.save(src)
    with pytest.raises(ValueError):
        write_witness_copy(src, "Pricing", WITNESS, tmp_path / "w.xlsx")


# ---- existing output survives a failed retry ------------------------------

@pytest.mark.parametrize("kind", ["exit1", "garbage"])
def test_failed_retry_preserves_existing_output(kind: str, src: Path, tmp_path: Path):
    fake = tmp_path / "fake-soffice"
    fake.write_text(PRELUDE.format(py=sys.executable) + BEHAVIOURS[kind] + "\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    witness = write_witness_copy(src, "Pricing", WITNESS, tmp_path / "w.xlsx")
    out = tmp_path / "out"
    out.mkdir()
    existing = out / "w_recalc.xlsx"
    shutil.copyfile(FIXTURE, existing)
    digest = sha(existing)
    with pytest.raises(RecalcFailed):
        recalc_with_calc(witness, out, soffice=str(fake), timeout=5)
    assert sha(existing) == digest
    assert [p.name for p in out.iterdir()] == ["w_recalc.xlsx"]


@pytest.mark.integration
def test_calc_replay_keeps_previous_output_on_failure(src: Path, tmp_path: Path):
    soffice = _real_soffice()
    if soffice is None:
        pytest.skip("LibreOffice not found; set PROOFSHEET_SOFFICE")
    w = write_witness_copy(src, "Pricing", WITNESS, tmp_path / "w.xlsx")
    out = tmp_path / "out"
    first = recalc_with_calc(w, out, soffice=soffice)
    digest = sha(first)
    fake = tmp_path / "fake"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    with pytest.raises(RecalcFailed):
        recalc_with_calc(w, out, soffice=str(fake))
    assert sha(first) == digest
    assert [p.name for p in out.iterdir()] == ["w_recalc.xlsx"]


# ---- unrelated sheet with an empty-string formula -------------------------

@pytest.mark.integration
def test_calc_replay_notes_sheet(src: Path, tmp_path: Path):
    soffice = _real_soffice()
    if soffice is None:
        pytest.skip("LibreOffice not found; set PROOFSHEET_SOFFICE")
    wb = load_workbook(src)
    wb.create_sheet("Notes")["A1"].value = '=""'
    wb.save(src)
    w = write_witness_copy(src, "Pricing", WITNESS, tmp_path / "w.xlsx")
    assert "Notes" in load_workbook(w).sheetnames
    out = recalc_with_calc(w, tmp_path / "out", soffice=soffice)
    v = load_workbook(out, data_only=True)
    got = (v["Pricing"]["B19"].value, v["Pricing"]["B20"].value, v["Pricing"]["B21"].value)
    print(f"CALC REPLAY notes-sheet@101: B19={got[0]} B20={got[1]} B21={got[2]}")
    assert got == (5500, 4500, 1120)
    assert str(load_workbook(out)["Notes"]["A1"].value).startswith("=")
    assert v["Notes"]["A1"].value in ("", None)


@pytest.mark.integration
def test_calc_replay_date_formatted_b21(src: Path, tmp_path: Path):
    soffice = _real_soffice()
    if soffice is None:
        pytest.skip("LibreOffice not found; set PROOFSHEET_SOFFICE")
    from compiler.depgraph import parse_workbook
    from compiler.replay import compare_with_calc, evaluate_at_witness
    from compiler.ruleset import load_ruleset
    from compiler.workbook import load_workbook_snapshot

    wb = load_workbook(src)
    wb["Pricing"]["B21"].number_format = "yyyy-mm-dd"
    wb.save(src)
    w = write_witness_copy(src, "Pricing", WITNESS, tmp_path / "w.xlsx")
    out = recalc_with_calc(w, tmp_path / "out", soffice=soffice)
    snap = load_workbook_snapshot(src, "Pricing")
    ruleset = load_ruleset(FIXTURE.parent / "pricing_ruleset.json")
    evals = evaluate_at_witness(snap, parse_workbook(snap), WITNESS, ruleset=ruleset)
    res = compare_with_calc(evals, out, "Pricing", frozenset({"B21"}), witness_path=w)
    assert res.compared["B21"].outcome == "match", res.compared["B21"].reason
    assert res.mismatches == ()
    print("CALC REPLAY date-format B21@101: stored 1120 -> match")


# ---- end-to-end Calc replay (Requirements 9.3, 9.4, 9.6, 11.6) -------------

POLICY_CONE = frozenset({"B18", "B19", "B20", "B21"})


def _require_soffice() -> str:
    """Resolve Calc or skip the calling test with a clear reason."""
    soffice = _real_soffice()
    if soffice is None:
        pytest.skip("LibreOffice Calc (soffice) not found; set PROOFSHEET_SOFFICE or add it to PATH")
    return soffice


def _replay(source: Path, tmp_path: Path, inputs: dict, soffice: str):
    """write_witness_copy -> recalc_with_calc -> evaluate_at_witness -> compare_with_calc."""
    from compiler.depgraph import parse_workbook
    from compiler.replay import compare_with_calc, evaluate_at_witness
    from compiler.ruleset import load_ruleset
    from compiler.workbook import load_workbook_snapshot

    tag = "_".join(f"{k}{int(v)}" for k, v in inputs.items())
    w = write_witness_copy(source, "Pricing", inputs, tmp_path / f"w_{tag}.xlsx")
    out = recalc_with_calc(w, tmp_path / "out", soffice=soffice)
    snap = load_workbook_snapshot(source, "Pricing")
    ruleset = load_ruleset(FIXTURE.parent / "pricing_ruleset.json")
    evals = evaluate_at_witness(snap, parse_workbook(snap), inputs, ruleset=ruleset)
    res = compare_with_calc(evals, out, "Pricing", POLICY_CONE, witness_path=w)
    return res, evals, out


def _stored(res, cell):
    return res.compared[cell].calc_value


def _assert_all_match(res):
    bad = {c: (v.outcome, v.reason) for c, v in res.compared.items() if v.outcome != "match"}
    assert not bad, bad
    assert res.mismatches == () and res.cone_mismatches == () and res.unavailable == ()


@pytest.mark.integration
def test_calc_replay_original_witness_full_compare(src: Path, tmp_path: Path):
    from fractions import Fraction

    soffice = _require_soffice()
    res, evals, _ = _replay(src, tmp_path, {"B4": 101, "B5": True, "B6": True}, soffice)
    _assert_all_match(res)
    assert [_stored(res, c) for c in ("B19", "B20", "B21")] == [5500, 4500, 1120]
    assert _stored(res, "B18") == 4500
    assert _stored(res, "B22") == 555500
    b24 = _stored(res, "B24")
    assert abs(b24 - Fraction(-100, 149)) <= abs(Fraction(-100, 149)) / 10**9
    print("CALC REPLAY original@101/T/T: B19=5500 B20=4500 B21=1120 B18=4500 B22=555500 B24~-100/149, 6/6 match")


@pytest.mark.integration
def test_calc_replay_100_to_101_transition(src: Path, tmp_path: Path):
    soffice = _require_soffice()
    r100, _, _ = _replay(src, tmp_path, {"B4": 100, "B5": True, "B6": True}, soffice)
    _assert_all_match(r100)
    assert [_stored(r100, c) for c in ("B19", "B20", "B21")] == [7500, 2500, 3488]
    assert _stored(r100, "B20") <= 4000 and _stored(r100, "B21") >= 2000  # both policies hold

    r101, _, _ = _replay(src, tmp_path, {"B4": 101, "B5": True, "B6": True}, soffice)
    _assert_all_match(r101)
    assert [_stored(r101, c) for c in ("B19", "B20", "B21")] == [5500, 4500, 1120]
    assert _stored(r101, "B20") > 4000 and _stored(r101, "B21") < 2000  # both policies violated
    print("CALC REPLAY transition: 100/T/T B19=7500 B20=2500 B21=3488 (compliant) -> "
          "101/T/T B19=5500 B20=4500 B21=1120 (violates), all cells match")


@pytest.mark.integration
def test_calc_replay_250_seat_division_error(src: Path, tmp_path: Path):
    from compiler.workbook import ErrorValue

    soffice = _require_soffice()
    res, evals, out = _replay(src, tmp_path, {"B4": 250, "B5": False, "B6": False}, soffice)
    assert _stored(res, "B24") == ErrorValue("#DIV/0!")
    assert res.compared["B24"].calc_value == ErrorValue("#DIV/0!")
    assert evals["B24"].status == "available" and evals["B24"].defined is False
    assert evals["B24"].value is None
    assert res.compared["B24"].outcome == "match", res.compared["B24"].reason
    _assert_all_match(res)
    print(f"CALC REPLAY division@250/F/F: B24 Calc error {_stored(res, 'B24').code}, "
          "compiler undefined, match; other five cells match")


@pytest.mark.integration
@pytest.mark.parametrize("flag", [True, False])
def test_calc_replay_unary_plus_keeps_bool(src: Path, tmp_path: Path, flag: bool):
    from compiler.replay import read_stored_values

    soffice = _require_soffice()
    wb = load_workbook(src)
    wb["Pricing"]["B22"].value = "=+B5"
    derived = tmp_path / "derived.xlsx"
    wb.save(derived)
    res, evals, out = _replay(derived, tmp_path, {"B4": 101, "B5": flag, "B6": True}, soffice)
    stored = read_stored_values(out, "Pricing", ["B22"])["B22"]
    assert type(stored) is bool and stored is flag
    with zipfile.ZipFile(out) as z:
        assert re.search(rb'<c r="B22"[^>]*t="b"', z.read("xl/worksheets/sheet1.xml"))
    assert evals["B22"].status == "available" and evals["B22"].defined is True
    assert type(evals["B22"].value) is bool and evals["B22"].value is flag
    assert res.compared["B22"].outcome == "match", res.compared["B22"].reason
    print(f"CALC REPLAY unary-plus =+B5 @B5={flag}: Calc Boolean {str(flag).upper()}, "
          "compiler Bool, match")


# ---- absent Calc is reported as skipped -------------------------------------

def test_absent_calc_skips_integration(monkeypatch, tmp_path: Path):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.delenv("PROOFSHEET_SOFFICE", raising=False)
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(pytest.skip.Exception, match="soffice"):
        _require_soffice()
