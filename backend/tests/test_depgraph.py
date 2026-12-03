"""Unit tests for backend.compiler.depgraph (task 3.2). Requirements 3.1-3.5."""
from __future__ import annotations

import json
from pathlib import Path

import openpyxl
import pytest

from backend.compiler.depgraph import build_graph, cone_of, parse_workbook
from backend.compiler.workbook import load_workbook_snapshot

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
RULESET = json.loads((FIXTURES / "pricing_ruleset.json").read_text())
SHEET = RULESET["sheet"]
INPUTS = frozenset(i["cell"] for i in RULESET["inputs"])
POLICY_TARGETS = [p["target"] for p in RULESET["policies"]]
DEFINED_TARGETS = [c["target"] for c in RULESET["checks"]]

ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
REPAIRED = FIXTURES / "pricing_rev3_repaired.xlsx"
CIRCULAR = FIXTURES / "pricing_circular.xlsx"
UNSUPPORTED = FIXTURES / "pricing_unsupported.xlsx"
ALL_FIXTURES = sorted(FIXTURES.glob("pricing_*.xlsx"))


def graph_of(path: Path):
    wb = load_workbook_snapshot(path, SHEET)
    return wb, build_graph(wb, parse_workbook(wb))


def cone(path: Path, target: str, inputs: frozenset[str] = INPUTS):
    _, g = graph_of(path)
    return cone_of(g, target, inputs)


def make_wb(tmp_path: Path, cells: dict[str, object], name: str = "t.xlsx"):
    wbk = openpyxl.Workbook()
    ws = wbk.active
    ws.title = SHEET
    for ref, value in cells.items():
        ws[ref] = value
    path = tmp_path / name
    wbk.save(path)
    wb = load_workbook_snapshot(path, SHEET)
    return wb, build_graph(wb, parse_workbook(wb))


def assert_topological(report, graph):
    """Every in-cone dependency of a cell precedes it, except inside a cycle."""
    pos = {c: i for i, c in enumerate(report.order)}
    cyc = {c for cycle in report.cycles for c in cycle}
    for cell, i in pos.items():
        for dep in graph.deps.get(cell, ()):
            if dep in pos and not (cell in cyc and dep in cyc):
                assert pos[dep] < i, f"{dep} must precede {cell}"


# -- ruleset sanity ----------------------------------------------------------


def test_ruleset_inputs_and_targets():
    assert INPUTS == {"B4", "B5", "B6"}
    assert POLICY_TARGETS == ["B20", "B21"]
    assert DEFINED_TARGETS == ["B24"]


# -- B24 independence (3.1, 3.4, 3.5) ----------------------------------------


@pytest.mark.parametrize("path", ALL_FIXTURES, ids=lambda p: p.stem)
def test_b24_cone_is_b4_then_b24_in_every_fixture(path):
    report = cone(path, "B24")
    assert report.order == ("B4", "B24")
    assert report.checkable
    assert report.unsupported == ()
    assert report.cycles == ()
    assert report.missing == ()
    assert "B19" not in report.order


# -- circular fixture (3.2) ---------------------------------------------------


@pytest.mark.parametrize("target", ["B19", "B20", "B21", "B22"])
def test_circular_fixture_reports_b18_b19_cycle(target):
    report = cone(CIRCULAR, target)
    assert report.cycles == (("B18", "B19"),)
    assert not report.checkable
    assert report.first_blocker == "B18"


# -- unsupported fixture (3.3, 3.4) -------------------------------------------


@pytest.mark.parametrize("target", ["B19", "B20", "B21", "B22"])
def test_unsupported_fixture_pricing_checks_blocked_b24_checkable(target):
    """Pricing checks blocked, B24 checkable."""
    report = cone(UNSUPPORTED, target)
    assert not report.checkable
    assert [c for c, _ in report.unsupported] == ["B19"]
    assert "ROUND" in report.unsupported[0][1]
    assert report.first_blocker == "B19"
    assert cone(UNSUPPORTED, "B24").checkable


# -- exact orders --------------------------------------------------------------


@pytest.mark.parametrize(
    "target, expected",
    [
        ("B19", ("B4", "B5", "B6", "B8", "B18", "B19")),
        ("B20", ("B4", "B5", "B6", "B8", "B18", "B19", "B20")),
        ("B21", ("B4", "B5", "B6", "B8", "B9", "B18", "B19", "B21")),
        ("B22", ("B4", "B5", "B6", "B8", "B18", "B19", "B22")),
    ],
)
def test_original_revision_exact_order(target, expected):
    report = cone(ORIGINAL, target)
    assert report.order == expected
    assert report.checkable


def test_repaired_b19_cone_includes_policy_constants():
    report = cone(REPAIRED, "B19")
    assert report.order == ("B4", "B5", "B6", "B8", "B9", "B10", "B11", "B18", "B19")
    assert {"B8", "B9", "B10", "B11", "B18"} <= set(report.order)


@pytest.mark.parametrize("path", ALL_FIXTURES, ids=lambda p: p.stem)
@pytest.mark.parametrize("target", ["B19", "B20", "B21", "B22", "B24"])
def test_order_is_topological_in_every_fixture(path, target):
    _, g = graph_of(path)
    assert_topological(cone_of(g, target, INPUTS), g)


# -- policy cones unaffected by B24 (3.5) --------------------------------------


@pytest.mark.parametrize("target", POLICY_TARGETS)
def test_policy_cones_do_not_contain_b24(target):
    for path in ALL_FIXTURES:
        assert "B24" not in cone(path, target).order


def test_editing_b24_to_unsupported_leaves_policy_cones_identical(tmp_path):
    wbk = openpyxl.load_workbook(ORIGINAL)
    wbk[SHEET]["B24"] = "=ROUND(100/(B4-250),2)"
    edited = tmp_path / "edited.xlsx"
    wbk.save(edited)
    for target in POLICY_TARGETS:
        assert cone(edited, target) == cone(ORIGINAL, target)
    b24 = cone(edited, "B24")
    assert not b24.checkable
    assert [c for c, _ in b24.unsupported] == ["B24"]


# -- (row, column) ordering ------------------------------------------------------


def test_b9_precedes_b10(tmp_path):
    _, g = make_wb(tmp_path, {"B9": 1, "B10": 2, "D1": "=B10+B9"})
    assert cone_of(g, "D1", frozenset()).order == ("B9", "B10", "D1")


def test_row_major_tiebreak_aa1_before_a2_before_b2(tmp_path):
    _, g = make_wb(tmp_path, {"A2": 1, "B2": 2, "AA1": 3, "D5": "=B2+A2+AA1"})
    assert cone_of(g, "D5", frozenset()).order == ("AA1", "A2", "B2", "D5")


# -- determinism -------------------------------------------------------------------


def test_graph_build_is_deterministic_including_reversed_asts():
    wb = load_workbook_snapshot(CIRCULAR, SHEET)
    asts = parse_workbook(wb)
    reversed_asts = dict(reversed(list(asts.items())))
    g1 = build_graph(wb, asts)
    g2 = build_graph(wb, asts)
    g3 = build_graph(wb, reversed_asts)
    for target in ["B19", "B20", "B21", "B22", "B24"]:
        r1 = cone_of(g1, target, INPUTS)
        assert r1 == cone_of(g2, target, INPUTS)
        assert r1 == cone_of(g3, target, INPUTS)


# -- inputs are leaves (3.1) ----------------------------------------------------------


def test_cone_stops_at_input_cell_even_if_it_holds_a_formula(tmp_path):
    _, g = make_wb(tmp_path, {"B4": "=C1", "C1": 7, "D1": "=B4+1"})
    report = cone_of(g, "D1", frozenset({"B4"}))
    assert report.order == ("B4", "D1")
    assert "C1" not in report.order
    assert "C1" not in report.empty
    assert report.checkable


# -- cycles (3.2, 3.5) -----------------------------------------------------------------


def test_self_loop_is_reported_as_cycle(tmp_path):
    _, g = make_wb(tmp_path, {"A1": "=A1+1"})
    report = cone_of(g, "A1", frozenset())
    assert report.cycles == (("A1",),)
    assert not report.checkable
    assert report.first_blocker == "A1"


def test_cycle_outside_cone_does_not_affect_target(tmp_path):
    _, g = make_wb(
        tmp_path,
        {"D1": "=D2+1", "D2": 5, "X1": "=X2+1", "X2": "=X3+1", "X3": "=X1+1"},
    )
    clean = cone_of(g, "D1", frozenset())
    assert clean.order == ("D2", "D1")
    assert clean.checkable
    assert clean.cycles == ()
    broken = cone_of(g, "X1", frozenset())
    assert broken.cycles == (("X1", "X2", "X3"),)
    assert not broken.checkable


# -- empty and text cells -----------------------------------------------------------------


def test_empty_referenced_cell_is_empty_not_missing(tmp_path):
    _, g = make_wb(tmp_path, {"D1": "=C1+1"})
    report = cone_of(g, "D1", frozenset())
    assert report.empty == ("C1",)
    assert report.missing == ()
    assert report.order == ("D1",)
    assert report.checkable


def test_text_literal_is_missing_and_blocks(tmp_path):
    _, g = make_wb(tmp_path, {"C1": "abc", "D1": "=C1+1"})
    report = cone_of(g, "D1", frozenset())
    assert report.missing == ("C1",)
    assert not report.checkable
    assert report.first_blocker == "C1"


# -- long chain ------------------------------------------------------------------------------


def test_long_chain_does_not_hit_recursion_limit(tmp_path):
    n = 3000
    cells: dict[str, object] = {f"C{i}": f"=C{i + 1}+1" for i in range(1, n)}
    cells[f"C{n}"] = 1
    _, g = make_wb(tmp_path, cells)
    report = cone_of(g, "C1", frozenset())
    assert len(report.order) == n
    assert report.order[0] == f"C{n}"
    assert report.order[-1] == "C1"
    assert report.checkable


# -- regressions: absent inputs/targets, empty cells, literal kinds ---------------


@pytest.mark.parametrize("target", ["B20", "B24"])
def test_blank_mapped_input_is_absent_leaf_and_blocks(tmp_path, target):
    wbk = openpyxl.load_workbook(ORIGINAL)
    wbk[SHEET]["B4"] = None
    path = tmp_path / "blank_b4.xlsx"
    wbk.save(path)
    _, g = graph_of(path)
    report = cone_of(g, target, INPUTS)
    assert "B4" in report.order
    assert report.order.index("B4") < report.order.index(target)
    assert report.absent == ("B4",)
    assert "B4" not in report.empty
    assert not report.checkable
    assert report.first_blocker == "B4"


def test_absent_target_is_absent_and_blocks():
    _, g = graph_of(ORIGINAL)
    report = cone_of(g, "Z9", INPUTS)
    assert report.order == ("Z9",)
    assert report.absent == ("Z9",)
    assert report.empty == ()
    assert not report.checkable
    assert report.first_blocker == "Z9"


def test_ordinary_blank_dependency_is_empty_and_checkable(tmp_path):
    _, g = make_wb(tmp_path, {"D1": "=C1+1"})
    report = cone_of(g, "D1", frozenset())
    assert report.empty == ("C1",)
    assert "C1" not in report.order
    assert report.absent == ()
    assert report.checkable
    assert report.first_blocker is None


def test_text_literal_in_inactive_if_branch_still_blocks_conservatively(tmp_path):
    """Intentional: a cone does not know which IF branch runs, so text blocks."""
    _, g = make_wb(tmp_path, {"B4": 50, "C1": "abc", "D1": "=IF(B4>1,1,C1)"})
    report = cone_of(g, "D1", frozenset({"B4"}))
    assert report.missing == ("C1",)
    assert not report.checkable
    assert report.first_blocker == "C1"


def test_error_value_literal_is_missing_and_blocks(tmp_path):
    _, g = make_wb(tmp_path, {"C1": "#DIV/0!", "D1": "=C1+1"})
    report = cone_of(g, "D1", frozenset())
    assert report.missing == ("C1",)
    assert not report.checkable
    assert report.first_blocker == "C1"


def test_boolean_literal_is_not_missing(tmp_path):
    _, g = make_wb(tmp_path, {"C1": True, "D1": "=IF(C1,1,2)"})
    report = cone_of(g, "D1", frozenset())
    assert report.missing == ()
    assert report.order == ("C1", "D1")
    assert report.checkable


def test_unsupported_cell_and_cycle_both_reported_deterministically(tmp_path):
    cells = {
        "D1": "=A1+B1",
        "A1": "=A2+1",
        "A2": "=A1+1",
        "B1": "=ROUND(1.234,2)",
    }
    _, g = make_wb(tmp_path, cells)
    first = cone_of(g, "D1", frozenset())
    assert first.cycles == (("A1", "A2"),)
    assert [c for c, _ in first.unsupported] == ["B1"]
    assert not first.checkable
    assert first.first_blocker == "A1"
    for _ in range(3):
        assert cone_of(g, "D1", frozenset()) == first


def test_cycle_cells_are_contiguous_in_order(tmp_path):
    cells = {
        "A1": 1,
        "C1": 2,
        "E1": 3,
        "B1": "=B2+C1",
        "B2": "=B3+A1",
        "B3": "=B1+E1",
        "T1": "=B1+A1+C1+E1",
    }
    _, g = make_wb(tmp_path, cells)
    report = cone_of(g, "T1", frozenset())
    assert report.cycles == (("B1", "B2", "B3"),)
    idx = sorted(report.order.index(c) for c in ("B1", "B2", "B3"))
    assert idx == list(range(idx[0], idx[0] + 3))
    assert_topological(report, g)


def test_absent_input_outside_cone_is_not_reported(tmp_path):
    _, g = make_wb(tmp_path, {"B4": 5, "D1": "=B4+1"})
    report = cone_of(g, "D1", frozenset({"B4", "B5", "B6"}))
    assert report.absent == ()
    assert report.order == ("B4", "D1")
    assert report.checkable
