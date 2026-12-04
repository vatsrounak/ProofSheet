"""Unit tests for backend.compiler.z3_compile (task 4.3). Requirements 4.1, 4.3, 4.4, 4.5."""
from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Literal

import openpyxl
import pytest
import z3

from backend.compiler import z3_compile
from backend.compiler.depgraph import build_graph, cone_of, parse_workbook
from backend.compiler.workbook import load_workbook_snapshot
from backend.compiler.z3_compile import (
    SOLVER_TIMEOUT_MS,
    CompileError,
    compile_cone,
    domain_constraints,
    evaluate_at,
    new_solver,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
SHEET = "Pricing"
ORIGINAL = FIXTURES / "pricing_rev1_original.xlsx"
GUARDED = FIXTURES / "pricing_rev3_guarded.xlsx"
UNSUPPORTED = FIXTURES / "pricing_unsupported.xlsx"
CIRCULAR = FIXTURES / "pricing_circular.xlsx"


@dataclass(frozen=True)
class InputSpec:
    cell: str
    kind: Literal["int", "bool"]
    min: int | None = None
    max: int | None = None


SPECS = [InputSpec("B4", "int", 1, 5000), InputSpec("B5", "bool"), InputSpec("B6", "bool")]
DEFAULT_PINS: dict[str, int | bool] = {"B4": 1, "B5": False, "B6": False}


def pipeline(wb, target, specs=SPECS, namespace="rev"):
    asts = parse_workbook(wb)
    graph = build_graph(wb, asts)
    cone = cone_of(graph, target, frozenset(s.cell for s in specs))
    return cone, compile_cone(wb, asts, cone, specs, namespace=namespace)


def load(path):
    return load_workbook_snapshot(path, SHEET)


def make_wb(tmp_path: Path, cells: dict[str, object], name: str = "t.xlsx"):
    """Workbook with default inputs B4, B5, B6. A None value omits the cell."""
    values: dict[str, object] = {"B4": 1, "B5": False, "B6": False}
    values.update(cells)
    book = openpyxl.Workbook()
    ws = book.active
    ws.title = SHEET
    for ref, v in values.items():
        if v is not None:
            ws[ref] = v
    path = tmp_path / name
    book.save(path)
    return load(path)


def run(tmp_path, formula, pins=None, extra=None, target="D1"):
    """Compile ``formula`` in D1 and evaluate it with all inputs pinned."""
    wb = make_wb(tmp_path, {target: formula, **(extra or {})})
    _, comp = pipeline(wb, target)
    return evaluate_at(comp, target, {**DEFAULT_PINS, **(pins or {})})


# ---------------------------------------------------------------- arithmetic


@pytest.mark.parametrize(
    "formula, expected",
    [
        ("=2+3*4-1", Fraction(13)),
        ("=7/2", Fraction(7, 2)),
        ("=1/3", Fraction(1, 3)),
        ("=-B4+1", Fraction(-4)),
        ("=+B4", Fraction(5)),
        ("=B4*B4-B4/2", Fraction(45, 2)),
    ],
)
def test_arithmetic_is_exact(tmp_path, formula, expected):
    assert run(tmp_path, formula, {"B4": 5}) == expected


def test_one_third_is_a_z3_rational_not_a_float(tmp_path):
    wb = make_wb(tmp_path, {"D1": "=1/3"})
    _, comp = pipeline(wb, "D1")
    s = new_solver()
    s.add(comp.solver_assertions)
    s.add(3 * comp.cells["D1"].value != 1)
    assert s.check() == z3.unsat


def test_exact_value_1221_times_10000_over_6105(tmp_path):
    assert run(tmp_path, "=1221*10000/6105") == Fraction(2000)
    assert run(tmp_path, "=1221/6105") == Fraction(1, 5)
    assert run(tmp_path, "=B4*1221/6105", {"B4": 5}) == Fraction(1)


@pytest.mark.parametrize(
    "formula, expected",
    [
        ("=3<=3", True), ("=3<3", False), ("=4>3", True), ("=3>=4", False),
        ("=2=2", True), ("=2=3", False), ("=2<>2", False), ("=2<>3", True),
    ],
)
def test_comparisons(tmp_path, formula, expected):
    assert run(tmp_path, formula) is expected


def test_comparison_with_input(tmp_path):
    assert run(tmp_path, "=B4>100", {"B4": 100}) is False
    assert run(tmp_path, "=B4>100", {"B4": 101}) is True


# ---------------------------------------------------------------- IF


def test_if_taken_division_is_undefined_when_denominator_zero(tmp_path):
    f = "=IF(B4>1,5,1/0)"
    assert run(tmp_path, f, {"B4": 1}) is None
    assert run(tmp_path, f, {"B4": 2}) == 5


def test_if_untaken_division_does_not_affect_definedness(tmp_path):
    f = "=IF(B4=1,0,10/(B4-1))"
    assert run(tmp_path, f, {"B4": 1}) == 0
    assert run(tmp_path, f, {"B4": 3}) == 5


def test_if_condition_undefined_makes_result_undefined(tmp_path):
    assert run(tmp_path, "=IF(1/(B4-1)>0,1,2)", {"B4": 1}) is None
    assert run(tmp_path, "=IF(1/(B4-1)>0,1,2)", {"B4": 2}) == 1


def test_numeric_if_condition_is_coerced_not_equal_zero(tmp_path):
    assert run(tmp_path, "=IF(B4-3,10,20)", {"B4": 3}) == 20
    assert run(tmp_path, "=IF(B4,10,20)", {"B4": 3}) == 10
    assert run(tmp_path, "=IF(B4-1,10,20)", {"B4": 1}) == 20


def test_two_argument_if_false_branch_is_false(tmp_path):
    assert run(tmp_path, "=IF(B5,TRUE)", {"B5": False}) is False
    assert run(tmp_path, "=IF(B5,TRUE)", {"B5": True}) is True
    assert run(tmp_path, "=IF(B5,B6)", {"B5": True, "B6": True}) is True


def test_two_argument_if_with_numeric_branch_is_unsupported(tmp_path):
    wb = make_wb(tmp_path, {"D1": "=IF(B5,5)"})
    with pytest.raises(CompileError) as ei:
        pipeline(wb, "D1")
    assert ei.value.cell == "D1" and "FALSE" in ei.value.reason


def test_if_branches_with_different_sorts_are_unsupported(tmp_path):
    wb = make_wb(tmp_path, {"D1": "=IF(B5,1,TRUE)"})
    with pytest.raises(CompileError, match="different sorts"):
        pipeline(wb, "D1")


# ---------------------------------------------------------------- MIN / MAX


def test_min_max_values(tmp_path):
    assert run(tmp_path, "=MIN(B4,10/(B4-1),7)", {"B4": 3}) == 3
    assert run(tmp_path, "=MAX(B4,10/(B4-1),7)", {"B4": 3}) == 7
    assert run(tmp_path, "=MIN(4,2,9)") == 2
    assert run(tmp_path, "=MAX(4,2,9)") == 9


@pytest.mark.parametrize("fn", ["MIN", "MAX"])
def test_min_max_undefined_if_any_argument_undefined(tmp_path, fn):
    # 100 would be the largest and 0 the smallest, so the failing argument is
    # never the selected value in at least one of the two cases.
    f = f"={fn}(0,100,10/(B4-1))"
    assert run(tmp_path, f, {"B4": 1}) is None
    assert run(tmp_path, f, {"B4": 2}) is not None


def test_min_max_with_boolean_argument_is_unsupported(tmp_path):
    wb = make_wb(tmp_path, {"D1": "=MIN(B5,3)"})
    with pytest.raises(CompileError, match="not supported"):
        pipeline(wb, "D1")


# ---------------------------------------------------------------- sorts and coercion


def test_bool_number_comparison_is_unsupported(tmp_path):
    for f in ("=B5=1", "=1<B5", "=TRUE<>0"):
        wb = make_wb(tmp_path, {"D1": f})
        with pytest.raises(CompileError) as ei:
            pipeline(wb, "D1")
        assert ei.value.cell == "D1" and "mixes Boolean and number" in ei.value.reason


def test_bool_coerces_in_arithmetic(tmp_path):
    assert run(tmp_path, "=B5+1", {"B5": True}) == 2
    assert run(tmp_path, "=B5+1", {"B5": False}) == 1
    assert run(tmp_path, "=B5*5", {"B5": True}) == 5
    assert run(tmp_path, "=-B5", {"B5": True}) == -1
    assert run(tmp_path, "=TRUE+TRUE") == 2


def test_bool_comparisons(tmp_path):
    assert run(tmp_path, "=B5=B6", {"B5": True, "B6": True}) is True
    assert run(tmp_path, "=B5<>B6", {"B5": True, "B6": False}) is True
    assert run(tmp_path, "=B5<B6", {"B5": False, "B6": True}) is True
    assert run(tmp_path, "=B5<B6", {"B5": True, "B6": False}) is False


def test_sorts_int_for_seats_bool_for_flags_real_for_numbers(tmp_path):
    wb = make_wb(tmp_path, {"D1": "=B4*2", "D2": "=B5", "D3": "=D1>1"})
    _, comp = pipeline(wb, "D3")
    _, comp2 = pipeline(wb, "D2")
    assert comp.inputs["B4"].sort() == z3.IntSort()
    assert comp.inputs["B5"].sort() == z3.BoolSort()
    assert comp.inputs["B6"].sort() == z3.BoolSort()
    assert comp.cells["B4"].value.sort() == z3.RealSort() and comp.cells["B4"].sort == "num"
    assert comp.cells["D1"].value.sort() == z3.RealSort() and comp.cells["D1"].sort == "num"
    assert comp.cells["D3"].value.sort() == z3.BoolSort() and comp.cells["D3"].sort == "bool"
    assert comp2.cells["B5"].sort == "bool"


# ---------------------------------------------------------------- literals, inputs, blanks


def test_decimal_literal_is_exact(tmp_path):
    assert run(tmp_path, "=C1", extra={"C1": 0.1}) == Fraction(1, 10)
    assert run(tmp_path, "=C1*10", extra={"C1": 0.1}) == 1
    assert run(tmp_path, "=0.1+0.2") == Fraction(3, 10)


def test_only_declared_inputs_are_symbolic(tmp_path):
    wb = make_wb(tmp_path, {"C1": 7, "D1": "=C1+B4"})
    _, comp = pipeline(wb, "D1")
    assert set(comp.inputs) == {"B4", "B5", "B6"}
    assert z3.is_rational_value(z3.simplify(comp.cells["C1"].value))
    s = new_solver()
    s.add(comp.solver_assertions)
    s.add(comp.inputs["B4"] == 4)
    s.add(comp.cells["D1"].value != 11)
    assert s.check() == z3.unsat  # the literal C1 cannot take another value


def test_blank_dependency_compiles_as_zero(tmp_path):
    wb = make_wb(tmp_path, {"D1": "=Z9+1"})
    cone, comp = pipeline(wb, "D1")
    assert cone.empty == ("Z9",)
    assert evaluate_at(comp, "D1", DEFAULT_PINS) == 1
    assert evaluate_at(comp, "Z9", DEFAULT_PINS) == 0


# ---------------------------------------------------------------- prefix, domain, timeout


def test_namespace_shares_inputs_and_separates_cells(tmp_path):
    wa = make_wb(tmp_path, {"D1": "=B4+1"}, "a.xlsx")
    wb_ = make_wb(tmp_path, {"D1": "=B4+2"}, "b.xlsx")
    _, a = pipeline(wa, "D1", namespace="a")
    _, b = pipeline(wb_, "D1", namespace="b")
    for cell in ("B4", "B5", "B6"):
        assert a.inputs[cell].eq(b.inputs[cell])
    assert a.cells["D1"].value.decl().name() == "cell__a__D1"
    assert b.cells["D1"].value.decl().name() == "cell__b__D1"
    assert a.cells["D1"].defined.decl().name() == "def__a__D1"
    assert b.cells["D1"].defined.decl().name() == "def__b__D1"
    s = new_solver()
    s.add(a.solver_assertions + b.solver_assertions)
    assert s.check() == z3.sat
    s.add(a.cells["D1"].value == b.cells["D1"].value)
    assert s.check() == z3.unsat  # same B4, so the two D1 values differ by 1


def test_domain_constraints_bound_int_inputs_only(tmp_path):
    wb = make_wb(tmp_path, {"D1": "=B4"})
    _, comp = pipeline(wb, "D1")
    cons = domain_constraints(SPECS, comp)
    assert len(cons) == 2
    b4 = comp.inputs["B4"]
    for value, ok in [(0, False), (1, True), (5000, True), (5001, False)]:
        s = new_solver()
        s.add(cons)
        s.add(b4 == value)
        assert (s.check() == z3.sat) is ok, value


def test_domain_constraints_one_sided_bounds(tmp_path):
    wb = make_wb(tmp_path, {"D1": "=B4"})
    _, comp = pipeline(wb, "D1")
    assert len(domain_constraints([InputSpec("B4", "int", None, 9)], comp)) == 1
    assert domain_constraints([InputSpec("B5", "bool")], comp) == []


def test_every_solver_has_three_second_timeout(tmp_path, monkeypatch):
    assert SOLVER_TIMEOUT_MS == 3000
    calls: list[tuple] = []
    original = z3.Solver.set

    def recording_set(self, *args, **kwargs):
        calls.append((args, tuple(sorted(kwargs.items()))))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(z3.Solver, "set", recording_set)
    new_solver()
    assert calls == [(("timeout", 3000), ())]
    calls.clear()
    wb = make_wb(tmp_path, {"D1": "=B4"})
    _, comp = pipeline(wb, "D1")
    evaluate_at(comp, "D1", DEFAULT_PINS)
    assert calls == [(("timeout", 3000), ())]


# ---------------------------------------------------------------- no demo-specific logic


def _shift(ref_text: str, dcol: int, drow: int) -> str:
    def sub(m):
        col = 0
        for ch in m.group(1):
            col = col * 26 + ord(ch) - 64
        return openpyxl.utils.get_column_letter(col + dcol) + str(int(m.group(2)) + drow)

    return re.sub(r"\b([A-Z]{1,2})([0-9]+)\b", sub, ref_text)


def test_shifted_workbook_compiles_equivalently(tmp_path):
    src = load(ORIGINAL)
    book = openpyxl.Workbook()
    ws = book.active
    ws.title = SHEET
    for ref, cell in src.cells.items():
        if cell.formula is not None:
            ws[_shift(ref, 3, 30)] = _shift(cell.formula, 3, 30)
        elif isinstance(cell.literal, Fraction):
            lit = cell.literal
            ws[_shift(ref, 3, 30)] = int(lit) if lit.denominator == 1 else float(lit)
        elif isinstance(cell.literal, (bool, str)):
            ws[_shift(ref, 3, 30)] = cell.literal
    path = tmp_path / "shifted.xlsx"
    book.save(path)
    shifted = load(path)
    s_specs = [InputSpec("E34", "int", 1, 5000), InputSpec("E35", "bool"), InputSpec("E36", "bool")]
    for target in ("B19", "B21", "B24"):
        _, c0 = pipeline(src, target)
        _, c1 = pipeline(shifted, _shift(target, 3, 30), s_specs)
        for seats in (1, 100, 101, 250, 5000):
            for annual in (False, True):
                for ref in (False, True):
                    p0 = {"B4": seats, "B5": annual, "B6": ref}
                    p1 = {"E34": seats, "E35": annual, "E36": ref}
                    assert evaluate_at(c0, target, p0) == evaluate_at(
                        c1, _shift(target, 3, 30), p1
                    )


# ---------------------------------------------------------------- checkpoints


def test_checkpoint_original_101_annual_referral(record_property):
    wb = load(ORIGINAL)  # B20 is not in the cone of B21, so compile each target
    pins = {"B4": 101, "B5": True, "B6": True}
    b19, b20, b21 = (evaluate_at(pipeline(wb, t)[1], t, pins) for t in ("B19", "B20", "B21"))
    assert (b19, b20, b21) == (Fraction(5500), Fraction(4500), Fraction(1120))
    assert all(isinstance(v, Fraction) for v in (b19, b20, b21))
    line = "CHECKPOINT original@101,annual,referral: B19=5500 cents, B20=4500 bp, B21=1120 bp"
    print(line)
    record_property("checkpoint", line)


def test_checkpoint_b24_at_250(record_property):
    pins = {"B4": 250, "B5": False, "B6": False}
    _, unguarded = pipeline(load(ORIGINAL), "B24")
    assert evaluate_at(unguarded, "B24", pins) is None
    s = new_solver()
    s.add(unguarded.solver_assertions)
    s.add(unguarded.inputs["B4"] == 250)
    assert s.check() == z3.sat
    assert z3.is_false(s.model().eval(unguarded.cells["B24"].defined, model_completion=True))

    _, guarded = pipeline(load(GUARDED), "B24")
    g = evaluate_at(guarded, "B24", pins)
    assert g == 0
    s = new_solver()
    s.add(guarded.solver_assertions)
    s.add(guarded.inputs["B4"] == 250)
    assert s.check() == z3.sat
    assert z3.is_true(s.model().eval(guarded.cells["B24"].defined, model_completion=True))
    line = "CHECKPOINT B24@250: unguarded undefined (def__rev__B24=false); guarded defined, value 0"
    print(line)
    record_property("checkpoint", line)


def test_checkpoint_blocked_cone_not_compiled(tmp_path, record_property):
    absent_target = make_wb(tmp_path, {"D1": "=B4"}, "absent.xlsx")
    blank_input = make_wb(tmp_path, {"B6": None, "D1": "=IF(B6,1,2)"}, "blank.xlsx")
    cases = [
        ("unsupported", load(UNSUPPORTED), "B21", "B19"),
        ("circular", load(CIRCULAR), "B21", "B18"),
        ("absent target", absent_target, "Z99", "Z99"),
        ("blank mapped input", blank_input, "D1", "B6"),
    ]
    lines = []
    for label, wb, target, blocker in cases:
        asts = parse_workbook(wb)
        cone = cone_of(build_graph(wb, asts), target, frozenset(s.cell for s in SPECS))
        assert not cone.checkable
        assert cone.first_blocker == blocker
        compiled = None
        with pytest.raises(CompileError) as ei:
            compiled = compile_cone(wb, asts, cone, SPECS, namespace="rev")
        assert compiled is None
        assert ei.value.cell == cone.first_blocker
        assert ei.value.reason.strip()
        lines.append(f"CHECKPOINT blocked {label}: blocker {ei.value.cell} ({ei.value.reason})")
    for line in lines:
        print(line)
    record_property("checkpoint", " | ".join(lines))


# ---------------------------------------------------------------- namespaces


@pytest.mark.parametrize("bad", ["", "a__b", "1x", "x-y", "a_", "_a", "a b"])
def test_bad_namespace_raises_value_error(tmp_path, bad):
    wb = make_wb(tmp_path, {"D1": "=B4"})
    with pytest.raises(ValueError):
        pipeline(wb, "D1", namespace=bad)


def test_namespace_is_required(tmp_path):
    wb = make_wb(tmp_path, {"D1": "=B4"})
    asts = parse_workbook(wb)
    cone = cone_of(build_graph(wb, asts), "D1", frozenset(s.cell for s in SPECS))
    with pytest.raises(TypeError):
        compile_cone(wb, asts, cone, SPECS)  # type: ignore[call-arg]


def test_two_revisions_in_one_solver():
    _, orig = pipeline(load(ORIGINAL), "B19", namespace="orig")
    _, cap = pipeline(load(FIXTURES / "pricing_rev2_cap_only.xlsx"), "B19", namespace="cap")
    s = new_solver()
    s.add(orig.solver_assertions + cap.solver_assertions)
    s.add(domain_constraints(SPECS, orig))
    assert s.check() == z3.sat
    for cell in ("B4", "B5", "B6"):
        assert orig.inputs[cell].eq(cap.inputs[cell])
        assert orig.inputs[cell].decl() == cap.inputs[cell].decl()
    a, b = orig.cells["B19"].value, cap.cells["B19"].value
    assert not a.eq(b) and a.decl().name() != b.decl().name()
    s.add(orig.inputs["B4"] == 101, orig.inputs["B5"] == True, orig.inputs["B6"] == True)  # noqa: E712
    assert s.check() == z3.sat
    m = s.model()
    assert m.eval(a).as_fraction() == 5500
    assert m.eval(b).as_fraction() == 6000


def test_closest_legal_namespaces_do_not_collide(tmp_path):
    wb = make_wb(tmp_path, {"D1": "=B4"})
    _, x = pipeline(wb, "D1", namespace="X")
    _, xb = pipeline(wb, "D1", namespace="XB")
    n_x, n_xb = x.cells["D1"].value.decl().name(), xb.cells["D1"].value.decl().name()
    assert (n_x, n_xb) == ("cell__X__D1", "cell__XB__D1")
    assert x.cells["D1"].defined.decl().name() != xb.cells["D1"].defined.decl().name()


def test_input_symbols_cannot_collide_with_formula_symbols(tmp_path):
    wb = make_wb(tmp_path, {"D1": "=B4"})
    _, comp = pipeline(wb, "D1")
    inputs = {e.decl().name() for e in comp.inputs.values()}
    assert inputs.isdisjoint({comp.cells["D1"].value.decl().name(), comp.cells["D1"].defined.decl().name()})
    with pytest.raises(ValueError):
        pipeline(wb, "D1", specs=[InputSpec("cell__rev__D1", "int")])


# ---------------------------------------------------------------- evaluate_at validation


@pytest.mark.parametrize(
    "pins, cell",
    [
        ({"B4": True}, "B4"),
        ({"B5": 1}, "B5"),
        ({"B6": 0}, "B6"),
        ({"B4": 99999}, "B4"),
        ({"B4": 0}, "B4"),
        ({"B4": 1.0}, "B4"),
        ({"Z1": 3}, "Z1"),
    ],
)
def test_evaluate_at_rejects_bad_pins(tmp_path, pins, cell):
    wb = make_wb(tmp_path, {"D1": "=B4"})
    _, comp = pipeline(wb, "D1")
    with pytest.raises(ValueError, match=cell):
        evaluate_at(comp, "D1", {**DEFAULT_PINS, **pins})


def test_evaluate_at_rejects_missing_input(tmp_path):
    wb = make_wb(tmp_path, {"D1": "=B4"})
    _, comp = pipeline(wb, "D1")
    with pytest.raises(ValueError, match="B6"):
        evaluate_at(comp, "D1", {"B4": 1, "B5": False})
    assert evaluate_at(comp, "D1", {"B4": 7, "B5": True, "B6": False}) == 7


# ---------------------------------------------------------------- unary plus


def test_unary_plus_preserves_operand(tmp_path):
    assert run(tmp_path, "=+B5", {"B5": True}) is True
    assert run(tmp_path, "=+B5", {"B5": False}) is False
    assert run(tmp_path, "=+B4", {"B4": 5}) == 5
    assert run(tmp_path, "=+(1/(B4-250))", {"B4": 250}) is None
    assert run(tmp_path, "=+(1/(B4-250))", {"B4": 251}) == 1
    assert run(tmp_path, "=-B5", {"B5": True}) == -1
    wb = make_wb(tmp_path, {"D1": "=+B5"})
    _, comp = pipeline(wb, "D1")
    assert comp.cells["D1"].sort == "bool"
