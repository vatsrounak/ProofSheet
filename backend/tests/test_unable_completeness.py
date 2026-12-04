"""Unable to verify completeness and source immutability (task 7.4).

Property 9: every blocker in a check's cone gives Unable to verify with a non-empty
reason and the first blocker as the affected cell, never Verified; checks whose cone
does not contain the blocker still return a verdict. A blank ordinary dependency
compiles as 0 and is not a blocker.
Property 10: the SHA-256 of an input workbook is identical before and after a run.

Requirements 3.2, 3.3, 5.4, 2.6, 9.2 (and 3.6 to 3.11, 5.8, 5.9 from Property 9).
All edited workbooks are copies written under tmp_path.
"""
from __future__ import annotations

import dataclasses
import hashlib
import shutil
from pathlib import Path

import openpyxl
import pytest
import z3

from backend.compiler.cli import main as cli_main
from backend.compiler.ruleset import load_ruleset
from backend.compiler.verify import verify_all, verify_preserved
from backend.compiler.workbook import load_workbook_snapshot

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
RULESET_PATH = FIXTURES / "pricing_ruleset.json"
RULESET = load_ruleset(RULESET_PATH)
UNABLE = "Unable to verify"
VERIFIED = "Verified for the stated inputs"
IDS = ["discount_cap", "margin_floor", "no_div_error_B24"]
# Cells in each check's cone (target and threshold, with every transitive dependency).
CONE = {
    "discount_cap": {"B20", "B8", "B19", "B18", "B4", "B5", "B6", "B10"},
    "margin_floor": {"B21", "B19", "B9", "B18", "B8", "B4", "B5", "B6", "B11"},
    "no_div_error_B24": {"B24", "B4"},
}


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


def run(tmp_path, changes, ruleset=RULESET, factory=None):
    wb = load(edit(tmp_path, changes))
    results = verify_all(wb, ruleset) if factory is None else verify_all(wb, ruleset, factory)
    return {r.check_id: r for r in results}


def assert_unable(r, cell, fragment=None):
    assert r.verdict == UNABLE, (r.check_id, r.verdict)
    assert r.verdict != VERIFIED
    assert r.reason and r.reason.strip()
    assert r.witness is None and r.smtlib_proof is None
    assert r.affected_cell == cell
    if fragment:
        assert fragment in r.reason, r.reason


def assert_not_unable(r):
    assert r.verdict in (VERIFIED, "Violation found"), (r.check_id, r.verdict, r.reason)
    assert r.reason in (None, "")


# ---------------------------------------------------------------- Property 9
# (id, edits, {check: (affected cell, reason fragment)}); checks not listed must not be Unable.
UNSUPPORTED_B19 = {c: ("B19", "SUM") for c in ("discount_cap", "margin_floor")}
CASES = [
    ("unsupported_function", {"B19": "=SUM(B8,B9)"}, UNSUPPORTED_B19),
    ("unsupported_operator", {"B18": "=B4^2"},
     {c: ("B18", "'^'") for c in ("discount_cap", "margin_floor")}),
    ("string_literal_in_formula", {"B18": '=IF(B5,"a",0)'},
     {c: ("B18", "string literal") for c in ("discount_cap", "margin_floor")}),
    ("cross_sheet_reference", {"B19": "=Other!A1"},
     {c: ("B19", "another sheet") for c in ("discount_cap", "margin_floor")}),
    ("range_reference", {"B19": "=B8:B9"},
     {c: ("B19", "range") for c in ("discount_cap", "margin_floor")}),
    ("self_cycle", {"B19": "=B19+1"},
     {c: ("B19", "circular") for c in ("discount_cap", "margin_floor")}),
    ("two_cell_cycle", {"B18": "=B19+1"},
     {c: ("B18", "circular") for c in ("discount_cap", "margin_floor")}),
    ("cycle_in_division_cone", {"B24": "=B24+1"}, {"no_div_error_B24": ("B24", "circular")}),
    ("unsupported_in_division_cone", {"B24": "=SUM(B4)"}, {"no_div_error_B24": ("B24", "SUM")}),
    ("referenced_text_literal", {"B8": "abc"},
     {c: ("B8", "text or error literal") for c in ("discount_cap", "margin_floor")}),
    ("referenced_error_literal_cost", {"B9": "#N/A"}, {"margin_floor": ("B9", "error literal")}),
    ("referenced_error_literal_cap", {"B10": "#DIV/0!"}, {"discount_cap": ("B10", "error literal")}),
    ("referenced_text_literal_floor", {"B11": "x"}, {"margin_floor": ("B11", "text or error literal")}),
    ("absent_threshold", {"B10": None}, {"discount_cap": ("B10", "absent")}),
    ("blank_seats_input", {"B4": None}, {c: ("B4", "blank") for c in IDS}),
    ("fractional_seats_input", {"B4": 50.5}, {c: ("B4", "whole-number") for c in IDS}),
    ("text_seats_input", {"B4": "50"}, {c: ("B4", "whole-number") for c in IDS}),
    ("text_flag_input", {"B5": "yes"}, {c: ("B5", "TRUE or FALSE") for c in IDS}),
    ("numeric_flag_input", {"B5": 1}, {c: ("B5", "TRUE or FALSE") for c in IDS}),
    ("blank_flag_input", {"B6": None}, {c: ("B6", "blank") for c in IDS}),
    ("formula_input", {"B4": "=50"}, {c: ("B4", "formula") for c in IDS}),
]


@pytest.mark.parametrize("changes,expected", [c[1:] for c in CASES], ids=[c[0] for c in CASES])
def test_every_blocker_gives_unable_with_reason_and_first_blocker_cell(tmp_path, changes, expected):
    res = run(tmp_path, changes)
    assert list(res) == IDS
    for check_id in IDS:
        if check_id in expected:
            cell, fragment = expected[check_id]
            assert_unable(res[check_id], cell, fragment)
        else:
            assert_not_unable(res[check_id])  # independent checks still run


INJECTIONS = {
    "unsupported": lambda cell: "=SUM(1)",
    "cycle": lambda cell: f"={cell}+1",
    "text": lambda cell: "abc",
    "error": lambda cell: "#N/A",
}


@pytest.mark.parametrize("injection", INJECTIONS)
@pytest.mark.parametrize("cell", ["B8", "B9", "B10", "B11", "B18", "B19", "B20", "B21", "B24", "B22"])
def test_blocker_in_any_cone_cell_is_unable_exactly_for_checks_that_contain_it(tmp_path, cell, injection):
    res = run(tmp_path, {cell: INJECTIONS[injection](cell)})
    for check_id in IDS:
        if cell in CONE[check_id]:
            assert_unable(res[check_id], cell)
        else:
            assert_not_unable(res[check_id])


def test_absent_target_is_unable_and_other_policy_still_verdicts(tmp_path):
    rs = dataclasses.replace(
        RULESET, policies=(dataclasses.replace(RULESET.policies[0], target="Z99"), RULESET.policies[1])
    )
    res = run(tmp_path, {}, rs)
    assert_unable(res["discount_cap"], "Z99", "absent")
    assert_not_unable(res["margin_floor"])
    assert_not_unable(res["no_div_error_B24"])


def test_empty_domain_makes_every_check_unable(tmp_path):
    inputs = (dataclasses.replace(RULESET.inputs[0], min=5001, max=5000), *RULESET.inputs[1:])
    res = run(tmp_path, {}, dataclasses.replace(RULESET, inputs=inputs))
    for check_id in IDS:
        assert_unable(res[check_id], None, "empty domain")


class UnknownSolver:
    """Real solver whose chosen check numbers return unknown."""

    def __init__(self, unknown_on, reason):
        self.s = z3.Solver()
        self.s.set("timeout", 3000)
        self.unknown_on, self.reason, self.checks = set(unknown_on), reason, 0

    def add(self, *a):
        self.s.add(*a)

    def push(self):
        self.s.push()

    def pop(self):
        self.s.pop()

    def check(self):
        self.checks += 1
        return z3.unknown if self.checks in self.unknown_on else self.s.check()

    def model(self):
        return self.s.model()

    def reason_unknown(self):
        return self.reason

    def to_smt2(self):
        return self.s.to_smt2()


@pytest.mark.parametrize("unknown_on", [{1}, {2}], ids=["domain_check", "violation_query"])
def test_solver_unknown_before_any_witness_is_unable_with_solver_reason(tmp_path, unknown_on):
    res = run(tmp_path, {}, factory=lambda: UnknownSolver(unknown_on, "scripted solver reason"))
    for check_id in IDS:
        assert_unable(res[check_id], None, "scripted solver reason")


def test_solver_unknown_on_one_check_leaves_others_alone(tmp_path):
    made = []

    def factory():
        made.append(1)
        return UnknownSolver({2} if len(made) == 1 else (), "scripted solver reason")

    res = run(tmp_path, {}, factory=factory)
    assert_unable(res["discount_cap"], None, "scripted solver reason")
    assert res["margin_floor"].verdict == "Violation found"
    assert res["no_div_error_B24"].verdict == "Violation found"


# A blank ordinary dependency compiles as 0 and is not a blocker.
def test_blank_cost_cell_is_zero_not_unable(tmp_path):
    res = run(tmp_path, {"B9": None})
    assert_not_unable(res["margin_floor"])
    # cost 0 makes the margin 100% for every defined quote, so the floor holds everywhere
    assert res["margin_floor"].verdict == VERIFIED
    assert res["margin_floor"].smtlib_proof
    assert res["discount_cap"].verdict == "Violation found"
    assert res["discount_cap"].witness.inputs == {"B4": 101, "B5": True, "B6": True}


def test_blank_list_price_is_not_unable_but_target_is_undefined(tmp_path):
    res = run(tmp_path, {"B8": None})
    for check_id in ("discount_cap", "margin_floor"):
        assert_not_unable(res[check_id])
        assert res[check_id].verdict == "Violation found"  # B20 divides by the blank B8
    assert res["discount_cap"].witness.violation_kind == "target_undefined"


def test_no_blocker_never_yields_unable(tmp_path):
    for check_id, r in run(tmp_path, {}).items():
        assert_not_unable(r)


# ---------------------------------------------------------------- Property 10
def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot_files(*paths):
    return {p: (sha(p), p.stat().st_mtime_ns, p.stat().st_size) for p in paths}


def copy_fixtures(tmp_path) -> dict[str, Path]:
    out = {}
    src = tmp_path / "src"
    src.mkdir()
    for f in sorted(FIXTURES.glob("*.xlsx")):
        out[f.name] = Path(shutil.copy2(f, src / f.name))
    out["ruleset"] = Path(shutil.copy2(RULESET_PATH, src / RULESET_PATH.name))
    return out


def test_verify_all_does_not_modify_any_input_workbook(tmp_path):
    files = copy_fixtures(tmp_path)
    paths = list(files.values())
    before = snapshot_files(*paths)
    for name, path in files.items():
        if name == "ruleset":
            continue
        wb = load(path)
        assert wb.sha256 == before[path][0]
        verify_all(wb, RULESET)
        assert snapshot_files(path)[path] == before[path]
    assert snapshot_files(*paths) == before
    # the copies still hash to the shipped fixtures
    for name, path in files.items():
        if name != "ruleset":
            assert sha(path) == sha(FIXTURES / name)


def test_verify_preserved_does_not_modify_either_workbook(tmp_path):
    files = copy_fixtures(tmp_path)
    paths = [p for n, p in files.items() if n != "ruleset"]
    before = snapshot_files(*paths)
    names = [n for n in files if n != "ruleset"]
    for base in names:
        for cand in names:
            if base != cand:
                verify_preserved(load(files[base]), load(files[cand]), RULESET)
    assert snapshot_files(*paths) == before


def test_unable_paths_do_not_modify_the_workbook(tmp_path):
    for i, changes in enumerate(({"B19": "=SUM(B8,B9)"}, {"B19": "=B19+1"}, {"B4": None})):
        path = edit(tmp_path, changes, f"unable{i}.xlsx")
        before = snapshot_files(path)
        res = verify_all(load(path), RULESET)
        assert any(r.verdict == UNABLE for r in res)
        assert snapshot_files(path) == before


@pytest.mark.parametrize("name", [p.name for p in sorted(FIXTURES.glob("*.xlsx"))])
def test_cli_verify_does_not_modify_the_workbook(tmp_path, name, capsys):
    files = copy_fixtures(tmp_path)
    src = files[name]
    before = snapshot_files(src, files["ruleset"])
    code = cli_main([
        "verify", "--workbook", str(src), "--ruleset", str(files["ruleset"]),
        "--out-dir", str(tmp_path / "out"),
    ])
    capsys.readouterr()
    assert code in (0, 1, 2, 3, 4, 5)
    assert snapshot_files(src, files["ruleset"]) == before
    assert (tmp_path / "out" / "result.json").exists()


@pytest.mark.parametrize("baseline,candidate", [
    ("pricing_rev1_original.xlsx", "pricing_rev3_repaired.xlsx"),
    ("pricing_rev1_original.xlsx", "pricing_rev2_cap_only.xlsx"),
    ("pricing_rev1_original.xlsx", "pricing_unsupported.xlsx"),
    ("pricing_rev3_repaired.xlsx", "pricing_rev1_original.xlsx"),
])
def test_cli_preserve_does_not_modify_either_workbook(tmp_path, baseline, candidate, capsys):
    files = copy_fixtures(tmp_path)
    base, cand = files[baseline], files[candidate]
    before = snapshot_files(base, cand, files["ruleset"])
    cli_main([
        "preserve", "--baseline", str(base), "--candidate", str(cand),
        "--ruleset", str(files["ruleset"]), "--out-dir", str(tmp_path / "out"),
    ])
    capsys.readouterr()
    assert snapshot_files(base, cand, files["ruleset"]) == before
