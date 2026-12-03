"""Tests for backend.compiler.ruleset (task 5.1). Requirements 10.6, 5.4, 5.8."""
from __future__ import annotations

import json
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import openpyxl
import pytest

from backend.compiler.depgraph import build_graph, cone_of, parse_workbook
from backend.compiler.ruleset import (
    CheckSpec,
    InputIssue,
    InputSpec,
    PolicySpec,
    RulesetError,
    load_ruleset,
    validate_ruleset,
)
from backend.compiler.workbook import load_workbook_snapshot
from backend.compiler.z3_compile import InputSpecLike, compile_cone, domain_constraints, evaluate_at

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
RULESET = FIXTURES / "pricing_ruleset.json"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
SHEET = "Pricing"
SHIPPED = sorted(FIXTURES.glob("pricing_*.xlsx"))


def base_json() -> dict:
    return json.loads(RULESET.read_text())


def write_json(tmp_path: Path, data) -> Path:
    p = tmp_path / "rs.json"
    p.write_text(data if isinstance(data, str) else json.dumps(data))
    return p


def mutated(tmp_path: Path, fn) -> Path:
    data = base_json()
    fn(data)
    return write_json(tmp_path, data)


# ------------------------------------------------------------------ loading


def test_shipped_ruleset_loads_exactly():
    rs = load_ruleset(RULESET)
    assert rs.sheet == "Pricing"
    assert rs.inputs == (
        InputSpec("B4", "int", 1, 5000, True),
        InputSpec("B5", "bool", None, None, False),
        InputSpec("B6", "bool", None, None, False),
    )
    assert rs.policies[0] == PolicySpec(
        "discount_cap", "Effective discount must not exceed the discount cap.", "B20", "<=", "B10"
    )
    assert rs.policies[1].id == "margin_floor"
    assert (rs.policies[1].target, rs.policies[1].comparison, rs.policies[1].threshold) == ("B21", ">=", "B11")
    assert rs.checks == (CheckSpec("no_div_error_B24", "defined", "B24"),)
    assert rs.minimized_input.cell == "B4"


@pytest.mark.parametrize("path", SHIPPED, ids=lambda p: p.name)
def test_shipped_ruleset_valid_for_each_fixture(path):
    assert len(SHIPPED) == 7
    assert validate_ruleset(load_ruleset(RULESET), load_workbook_snapshot(path, SHEET)) == []


def test_min_greater_than_max_is_structurally_valid(tmp_path):
    def f(d):
        d["inputs"][0]["min"], d["inputs"][0]["max"] = 10, 1

    rs = load_ruleset(mutated(tmp_path, f))
    assert (rs.inputs[0].min, rs.inputs[0].max) == (10, 1)
    assert validate_ruleset(rs, load_workbook_snapshot(ORIGINAL, SHEET)) == []


def test_threshold_integer_literals_accepted(tmp_path):
    def f(d):
        d["policies"][0]["threshold"] = "2000"
        d["policies"][1]["threshold"] = "-5"

    rs = load_ruleset(mutated(tmp_path, f))
    assert [p.threshold for p in rs.policies] == ["2000", "-5"]


def test_threshold_parsed_forms(tmp_path):
    def f(d):
        d["policies"][0]["threshold"] = "2000"

    rs = load_ruleset(mutated(tmp_path, f))
    assert (rs.policies[0].threshold_value, rs.policies[0].threshold_cell) == (2000, None)
    assert (rs.policies[1].threshold_value, rs.policies[1].threshold_cell) == (None, "B11")


# ------------------------------------------------------ structural rejections


def reject(tmp_path, fn, *fragments):
    path = mutated(tmp_path, fn)
    with pytest.raises(RulesetError) as ei:
        load_ruleset(path)
    msg = str(ei.value)
    assert str(path) in msg
    for frag in fragments:
        assert frag in msg, msg


def test_invalid_json(tmp_path):
    p = write_json(tmp_path, "{not json")
    with pytest.raises(RulesetError, match="invalid JSON"):
        load_ruleset(p)


def test_missing_file(tmp_path):
    with pytest.raises(RulesetError, match="cannot read"):
        load_ruleset(tmp_path / "nope.json")


def test_top_level_not_object(tmp_path):
    p = write_json(tmp_path, "[]")
    with pytest.raises(RulesetError, match="must be an object"):
        load_ruleset(p)


@pytest.mark.parametrize("key", ["sheet", "inputs", "policies", "checks"])
def test_missing_top_key(tmp_path, key):
    reject(tmp_path, lambda d: d.pop(key), key, "missing")


def test_unknown_top_key(tmp_path):
    reject(tmp_path, lambda d: d.update(extra=1), "extra", "unknown")


def test_bad_sheet_and_empty_inputs(tmp_path):
    reject(tmp_path, lambda d: d.update(sheet=""), "sheet")
    reject(tmp_path, lambda d: d.update(inputs=[]), "inputs", "empty")
    reject(tmp_path, lambda d: d.update(policies={}), "policies", "list")


def test_int_input_missing_bounds(tmp_path):
    reject(tmp_path, lambda d: d["inputs"][0].pop("min"), "inputs[0].min", "missing")
    reject(tmp_path, lambda d: d["inputs"][0].pop("max"), "inputs[0].max", "missing")


@pytest.mark.parametrize("bad", [1.5, 2.0, True, None, "5"])
@pytest.mark.parametrize("key", ["min", "max"])
def test_int_bound_wrong_type(tmp_path, key, bad):
    reject(tmp_path, lambda d: d["inputs"][0].update({key: bad}), f"inputs[0].{key}")


@pytest.mark.parametrize("key", ["min", "max"])
def test_bool_input_with_bounds(tmp_path, key):
    reject(tmp_path, lambda d: d["inputs"][1].update({key: 0}), f"inputs[1].{key}", "null")


def test_bad_kind_and_minimize_type(tmp_path):
    reject(tmp_path, lambda d: d["inputs"][0].update(kind="float"), "inputs[0].kind")
    reject(tmp_path, lambda d: d["inputs"][0].update(minimize=1), "inputs[0].minimize")


def test_no_minimized_input(tmp_path):
    reject(tmp_path, lambda d: d["inputs"][0].update(minimize=False), "inputs", "exactly one")


def test_two_minimized_inputs(tmp_path):
    def f(d):
        d["inputs"].append({"cell": "B7", "kind": "int", "min": 0, "max": 3, "minimize": True})

    reject(tmp_path, f, "exactly one")


def test_minimized_bool_input(tmp_path):
    def f(d):
        d["inputs"][0]["minimize"] = False
        d["inputs"][1]["minimize"] = True

    reject(tmp_path, f, "inputs[1].minimize", "bool")


def test_duplicate_input_cell(tmp_path):
    reject(tmp_path, lambda d: d["inputs"][2].update(cell="B5"), "inputs[2].cell", "duplicate")


def test_duplicate_ids(tmp_path):
    reject(tmp_path, lambda d: d["policies"][1].update(id="discount_cap"), "policies[1].id", "duplicate")
    reject(tmp_path, lambda d: d["checks"][0].update(id="margin_floor"), "checks[0].id", "duplicate")


BAD_ADDRESSES = ["A0", "A" + "9" * 5000, "B" + "1" * 8, "ABCD1", "XFE1", "A1048577", "b4", "$B$4", "B4:B6", "Pricing!B4", "", "B04", 4]


@pytest.mark.parametrize("bad", BAD_ADDRESSES)
def test_bad_addresses_everywhere(tmp_path, bad):
    reject(tmp_path, lambda d: d["inputs"][0].update(cell=bad), "inputs[0].cell")
    reject(tmp_path, lambda d: d["policies"][0].update(target=bad), "policies[0].target")
    reject(tmp_path, lambda d: d["checks"][0].update(target=bad), "checks[0].target")
    if isinstance(bad, str) and bad != "":
        reject(tmp_path, lambda d: d["policies"][0].update(threshold=bad), "policies[0].threshold")


@pytest.mark.parametrize("good", ["A1", "XFD1048576", "Z99", "AA1"])
def test_boundary_addresses_accepted(tmp_path, good):
    rs = load_ruleset(mutated(tmp_path, lambda d: d["policies"][0].update(target=good)))
    assert rs.policies[0].target == good


def test_bad_comparison(tmp_path):
    reject(tmp_path, lambda d: d["policies"][0].update(comparison="=="), "policies[0].comparison")
    reject(tmp_path, lambda d: d["policies"][0].update(comparison="<>"), "policies[0].comparison")


@pytest.mark.parametrize("bad", ["20.5", "", "B4+1", " 5", "+5", 5])
def test_bad_threshold_literal(tmp_path, bad):
    reject(tmp_path, lambda d: d["policies"][0].update(threshold=bad), "policies[0].threshold")


def test_bad_check_kind(tmp_path):
    reject(tmp_path, lambda d: d["checks"][0].update(kind="positive"), "checks[0].kind")


def test_unknown_nested_key(tmp_path):
    reject(tmp_path, lambda d: d["policies"][0].update(extra=1), "policies[0].extra", "unknown")


# ----------------------------------------------- workbook-dependent validation


def edited_workbook(tmp_path: Path, edits: dict[str, object]):
    book = openpyxl.load_workbook(ORIGINAL)
    ws = book[SHEET]
    for ref, v in edits.items():
        ws[ref] = v
    path = tmp_path / "edited.xlsx"
    book.save(path)
    return load_workbook_snapshot(path, SHEET)


RS = load_ruleset(RULESET)


def one_issue(rs, wb, cell, *fragments):
    issues = validate_ruleset(rs, wb)
    assert len(issues) == 1, issues
    assert isinstance(issues[0], InputIssue)
    assert issues[0].cell == cell
    assert str(issues[0]).startswith(f"{cell}: ")
    for frag in fragments:
        assert frag in issues[0].reason
    return issues[0]


def test_blank_inputs(tmp_path):
    one_issue(RS, edited_workbook(tmp_path, {"B4": None}), "B4", "missing or blank")
    one_issue(RS, edited_workbook(tmp_path, {"B6": None}), "B6", "missing or blank")


def test_formula_input(tmp_path):
    one_issue(RS, edited_workbook(tmp_path, {"B4": "=50"}), "B4", "formula", "=50")


def test_formula_input_with_cached_value_is_rejected():
    wb = load_workbook_snapshot(ORIGINAL, SHEET)
    assert wb.cells["B19"].formula is not None and wb.cells["B19"].cached == Fraction(10000)
    rs = replace(RS, inputs=(InputSpec("B19", "int", 1, 5000, True),) + RS.inputs[1:])
    one_issue(rs, wb, "B19", "formula")


@pytest.mark.parametrize(
    "value, fragment",
    [(50.5, "non-integer"), (True, "Boolean"), ("101", "text")],
)
def test_int_input_wrong_type(tmp_path, value, fragment):
    one_issue(RS, edited_workbook(tmp_path, {"B4": value}), "B4", "whole-number", fragment)


@pytest.mark.parametrize("value, fragment", [(1, "number"), (0, "number"), ("TRUE", "text")])
def test_bool_input_wrong_type(tmp_path, value, fragment):
    one_issue(RS, edited_workbook(tmp_path, {"B5": value}), "B5", "TRUE or FALSE", fragment)


def test_error_literal_input(tmp_path):
    one_issue(RS, edited_workbook(tmp_path, {"B4": "#DIV/0!"}), "B4")


def test_int_literal_outside_bounds_is_not_an_issue(tmp_path):
    assert validate_ruleset(RS, edited_workbook(tmp_path, {"B4": 99999})) == []


def test_multiple_issues_in_input_order(tmp_path):
    wb = edited_workbook(tmp_path, {"B6": None, "B4": 50.5, "B5": 1})
    assert [i.cell for i in validate_ruleset(RS, wb)] == ["B4", "B5", "B6"]


def test_sheet_mismatch_is_one_issue_without_cell():
    wb = load_workbook_snapshot(ORIGINAL, SHEET)
    issues = validate_ruleset(replace(RS, sheet="Other"), wb)
    assert len(issues) == 1 and issues[0].cell is None
    assert "Other" in str(issues[0]) and "Pricing" in str(issues[0])


# ------------------------------------------------------ compiler compatibility


def test_inputs_drive_compiler():
    wb = load_workbook_snapshot(ORIGINAL, SHEET)
    rs = load_ruleset(RULESET)
    spec: InputSpecLike = rs.inputs[0]  # static check: InputSpec fits the Protocol
    assert (spec.cell, spec.kind, spec.min, spec.max) == ("B4", "int", 1, 5000)
    asts = parse_workbook(wb)
    cone = cone_of(build_graph(wb, asts), "B21", frozenset(i.cell for i in rs.inputs))
    comp = compile_cone(wb, asts, cone, rs.inputs, namespace="policy")
    assert len(domain_constraints(rs.inputs, comp)) == 2
    assert evaluate_at(comp, "B21", {"B4": 101, "B5": True, "B6": True}) == Fraction(1120)


# ------------------------------------------------- duplicate keys, long values


def raw_with_duplicate(old: str, new: str) -> str:
    text = RULESET.read_text()
    assert text.count(old) >= 1, old
    return text.replace(old, new, 1)


def test_duplicate_key_top_level(tmp_path):
    text = '{"sheet": "Pricing", "sheet": "Other", ' + RULESET.read_text().lstrip()[1:]
    with pytest.raises(RulesetError) as ei:
        load_ruleset(write_json(tmp_path, text))
    assert type(ei.value) is RulesetError
    assert "ruleset" in str(ei.value) and "duplicate key 'sheet'" in str(ei.value)


@pytest.mark.parametrize(
    "section, idx, key, where",
    [("inputs", 0, "min", "inputs[0]"), ("policies", 0, "threshold", "policies[0]"), ("checks", 0, "target", "checks[0]")],
)
def test_duplicate_key_nested(tmp_path, section, idx, key, where):
    data = base_json()
    obj = data[section][idx]
    pairs = list(obj.items()) + [(key, obj[key])]
    body = ", ".join(f"{json.dumps(k)}: {json.dumps(v)}" for k, v in pairs)
    text = RULESET.read_text()
    original = json.dumps(obj)
    data[section][idx] = "@@"
    text = json.dumps(data).replace('"@@"', "{" + body + "}")
    with pytest.raises(RulesetError) as ei:
        load_ruleset(write_json(tmp_path, text))
    assert type(ei.value) is RulesetError
    assert f"{where}: duplicate key {key!r}" in str(ei.value)


LONG_ROWS = ["A" + "9" * 5000, "B" + "1" * 8]


@pytest.mark.parametrize("bad", LONG_ROWS)
def test_overlong_row_everywhere_is_rulesetError(tmp_path, bad):
    cases = [
        (lambda d: d["inputs"][0].update(cell=bad), "inputs[0].cell"),
        (lambda d: d["policies"][1].update(target=bad), "policies[1].target"),
        (lambda d: d["policies"][1].update(threshold=bad), "policies[1].threshold"),
        (lambda d: d["checks"][0].update(target=bad), "checks[0].target"),
    ]
    for fn, field in cases:
        path = mutated(tmp_path, fn)
        with pytest.raises(RulesetError) as ei:
            load_ruleset(path)
        assert type(ei.value) is RulesetError
        assert field in str(ei.value) and "row out of range" in str(ei.value)
        assert len(str(ei.value)) < 400


@pytest.mark.parametrize(
    "bad, reason",
    [("B04", "row has leading zero"), ("A0", "row out of range"), ("ABCD1", "column out of range"),
     ("XFE1", "column out of range"), ("b4", "lowercase"), ("$B$4", "absolute"),
     ("Pricing!B4", "sheet prefix"), ("B4:B6", "range"), ("B", "not an A1")],
)
def test_address_reasons(tmp_path, bad, reason):
    reject(tmp_path, lambda d: d["policies"][1].update(target=bad), "policies[1].target", reason)


@pytest.mark.parametrize("bad", ["9" * 5000, "9" * 19, "-" + "1" * 19, "007", "-007"])
def test_bad_threshold_integer_literals(tmp_path, bad):
    path = mutated(tmp_path, lambda d: d["policies"][0].update(threshold=bad))
    with pytest.raises(RulesetError) as ei:
        load_ruleset(path)
    assert type(ei.value) is RulesetError
    assert "policies[0].threshold" in str(ei.value) and len(str(ei.value)) < 400


def test_threshold_max_digits_accepted(tmp_path):
    rs = load_ruleset(mutated(tmp_path, lambda d: d["policies"][0].update(threshold="9" * 18)))
    assert rs.policies[0].threshold_value == 10**18 - 1


def test_threshold_2000_parsed(tmp_path):
    rs = load_ruleset(mutated(tmp_path, lambda d: d["policies"][0].update(threshold="2000")))
    assert rs.policies[0].threshold_value == 2000
