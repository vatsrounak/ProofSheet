"""Command line for the compiler: ``verify`` and ``preserve`` (Requirement 10, Task 6.5).

    python -m backend.compiler verify   --workbook W --ruleset R --out-dir D [--replay] [--soffice PATH]
    python -m backend.compiler preserve --baseline W1 --candidate W2 --ruleset R [--out-dir D] [--target-cell B19]

``main`` returns the exit code and never calls ``sys.exit`` itself. Exit codes come
from the FINAL verdicts, after any replay-induced replacement (Requirement 9.11):
1 if any is "Violation found", else 2 if any is "Unable to verify", else 0. Usage
errors (argparse errors included), unreadable files, an invalid ``--out-dir``, an
output path that is a source workbook, or a source that changed during the run give 64,
a one-line ``error: ...`` on stderr, and no ``result.json``.

Display strings (``display`` fields and the summary) come from ``display.py``. The
``REPORT_UNITS`` mapping below is specific to the enterprise pricing milestone (cents
for B19 and B22, basis points for B18, B20 and B21). It is for people only and never
feeds a check; every check uses the exact values.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any, Sequence

from .depgraph import build_graph, cone_of, parse_workbook
from .display import UNDEFINED_DISPLAY, bp_to_percent, cents_to_dollars
from .replay import (
    REPORT_CELLS,
    ReplayUnavailable,
    RecalcFailed,
    _compare_values,
    _show,
    compare_with_calc,
    evaluate_at_witness,
    read_stored_values,
    recalc_with_calc,
    write_witness_copy,
)
from .ruleset import Ruleset, RulesetError, load_ruleset, validate_ruleset
from .verify import CheckResult, Witness, verify_all, verify_preserved
from .workbook import ErrorValue, LoadedWorkbook, WorkbookError, load_workbook_snapshot

__all__ = ["main", "REPORT_UNITS"]

EXIT_USAGE = 64

# Milestone-specific display units for the report cells. Display only.
REPORT_UNITS = {
    "B18": "bp",
    "B19": "cents",
    "B20": "bp",
    "B21": "bp",
    "B22": "cents",
    "B24": "exact",
}


class _Fatal(Exception):
    """A usage or file error: exit 64 with ``error: <message>``."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # type: ignore[override]
        raise _Fatal(f"{self.prog}: {message}")


def _build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="python -m backend.compiler", description="ProofSheet workbook checker")
    sub = p.add_subparsers(dest="command", required=True)
    v = sub.add_parser("verify", help="check every policy and definedness check")
    v.add_argument("--workbook", required=True, type=Path)
    v.add_argument("--ruleset", required=True, type=Path)
    v.add_argument("--out-dir", required=True, type=Path)
    v.add_argument("--replay", action="store_true", help="recalculate witnesses in LibreOffice Calc")
    v.add_argument("--soffice", default=None, help="path to soffice (overrides PROOFSHEET_SOFFICE)")
    q = sub.add_parser("preserve", help="check that baseline-compliant deals keep their quote")
    q.add_argument("--baseline", required=True, type=Path)
    q.add_argument("--candidate", required=True, type=Path)
    q.add_argument("--ruleset", required=True, type=Path)
    q.add_argument("--out-dir", default=None, type=Path)
    q.add_argument("--target-cell", default="B19")
    return p


# ---------------------------------------------------------------- JSON helpers


def _exact(v: Any) -> Any:
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, Fraction):
        return str(v.numerator) if v.denominator == 1 else f"{v.numerator}/{v.denominator}"
    return str(v)


def _calc_json(v: Any) -> Any:
    if isinstance(v, ErrorValue):
        return {"error": v.code}
    if isinstance(v, str):
        return {"text": v}
    return _exact(v)


def _display(cell: str, value: Any) -> str:
    if value is None:
        return UNDEFINED_DISPLAY
    bare = cell.split("!")[-1]
    unit = REPORT_UNITS.get(bare)
    if isinstance(value, Fraction) and not isinstance(value, bool):
        if unit == "cents":
            return cents_to_dollars(value)
        if unit == "bp":
            return bp_to_percent(value)
    return _show(value)


def _witness_json(w: Witness | None) -> dict | None:
    if w is None:
        return None
    display = {c: _display(c, v) for c, v in w.cells.items() if c.split("!")[-1] in REPORT_UNITS}
    preserve = w.violation_kind in ("quote_changed", "quote_undefined")
    if preserve:
        display["baseline_quote"] = _display("B19", w.baseline_quote)
        display["candidate_quote"] = _display("B19", w.candidate_quote)
    return {
        "inputs": dict(w.inputs),
        "cells": {c: _exact(v) for c, v in w.cells.items()},
        "display": display,
        "violation_kind": w.violation_kind,
        "undefined_cell": w.undefined_cell,
        "minimal": w.minimal,
        "minimality_reason": w.minimality_reason,
        "smtlib_witness": w.smtlib_witness,
        "smtlib_below": w.smtlib_below,
        "baseline_quote": _exact(w.baseline_quote),
        "candidate_quote": _exact(w.candidate_quote),
    }


def _replay_json(rr) -> dict:
    cells = {}
    for cell, cmp in rr.compared.items():
        ev = cmp.evaluation
        cells[cell] = {
            "outcome": cmp.outcome,
            "z3_value": _exact(ev.value) if ev is not None else None,
            "z3_defined": ev.defined if ev is not None else None,
            "z3_status": ev.status if ev is not None else None,
            "calc_value": _calc_json(cmp.calc_value),
            "in_policy_cone": cmp.in_policy_cone,
            "reason": cmp.reason,
        }
    return {
        "witness_path": rr.witness_path.name,
        "recalculated_path": rr.recalculated_path.name if rr.recalculated_path else None,
        "calc_unavailable_reason": rr.calc_unavailable_reason,
        "cells": cells,
        "mismatches": list(rr.mismatches),
        "cone_mismatches": list(rr.cone_mismatches),
        "unavailable": list(rr.unavailable),
    }


# ---------------------------------------------------------------- loading


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _same_file(a: Path, b: Path) -> bool:
    try:
        if a.exists() and b.exists():
            return os.path.samefile(a, b)
    except OSError:
        pass
    return a.resolve() == b.resolve()


def _load(ruleset_path: Path, *workbooks: Path) -> tuple[Ruleset, list[LoadedWorkbook]]:
    try:
        ruleset = load_ruleset(ruleset_path)
        return ruleset, [load_workbook_snapshot(w, ruleset.sheet) for w in workbooks]
    except (WorkbookError, RulesetError, OSError) as exc:
        raise _Fatal(str(exc)) from exc


def _prepare_out_dir(out_dir: Path | None) -> None:
    if out_dir is not None and out_dir.exists() and not out_dir.is_dir():
        raise _Fatal(f"{out_dir}: output directory path is a file")


# ---------------------------------------------------------------- stale caches


def _stale_warnings(wb: LoadedWorkbook, ruleset: Ruleset, prefix: str = "") -> list[str]:
    """Requirement 10.5: recompute report cells at the stored inputs and compare with the cache."""
    if validate_ruleset(ruleset, wb):
        return []
    inputs: dict[str, int | bool] = {}
    for spec in ruleset.inputs:
        lit = wb.cells[spec.cell].literal
        inputs[spec.cell] = int(lit) if spec.kind == "int" else lit  # type: ignore[arg-type]
    try:
        evals = evaluate_at_witness(wb, parse_workbook(wb), inputs, REPORT_CELLS, ruleset=ruleset)
    except ValueError:
        return []  # stored inputs outside the declared bounds
    try:
        # Stored <v> text from the sheet XML: independent of number formats and styles.
        stored = read_stored_values(wb.path, ruleset.sheet, REPORT_CELLS)
    except Exception:
        return []
    out = []
    for cell, ev in evals.items():
        cached = stored.get(cell)
        if ev.status != "available" or cached is None:
            continue
        if _compare_values(ev.value, ev.defined, cached) is not None:
            z = _show(ev.value) if ev.defined else "undefined"
            out.append(f"{prefix}stale cached value at {cell}: cached {_show(cached)}, recomputed {z}")
    return out


# ---------------------------------------------------------------- replay


def _policy_cone(wb: LoadedWorkbook, ruleset: Ruleset, graph, check_id: str) -> frozenset[str]:
    input_cells = frozenset(i.cell for i in ruleset.inputs)
    cells: set[str] = set()
    for p in ruleset.policies:
        if p.id == check_id:
            cells.update(cone_of(graph, p.target, input_cells).order)
            if p.threshold_cell is not None:
                cells.update(cone_of(graph, p.threshold_cell, input_cells).order)
    for c in ruleset.checks:
        if c.id == check_id:
            cells.update(cone_of(graph, c.target, input_cells).order)
    return frozenset(cells)


def _entry(res: CheckResult, kind: str) -> dict:
    return {
        "check_id": res.check_id,
        "kind": kind,
        "rule": res.rule_text,
        "verdict": res.verdict,
        "reason": res.reason,
        "affected_cell": res.affected_cell,
        "witness": _witness_json(res.witness),
        "smtlib_proof": res.smtlib_proof,
        "timeout_ms": res.timeout_ms,
        "warnings": list(res.warnings),
        "replay": None,
        "original_verdict": None,
        "original_witness": None,
        "original_reason": None,
        "original_affected_cell": None,
    }


def _rank(verdicts: list[str]) -> int:
    if "Violation found" in verdicts:
        return 1
    if "Unable to verify" in verdicts:
        return 2
    return 0


_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")
_MAX_COMPONENT = 100


def _safe_component(check_id: str) -> str:
    """One safe filename component for a check id (never contains a path separator)."""
    s = _UNSAFE.sub("_", check_id).lstrip(".")[:_MAX_COMPONENT]
    return s if s not in ("", ".", "..") else "check"


def _witness_path(out_dir: Path, check_id: str) -> Path:
    return out_dir / f"{_safe_component(check_id)}_witness.xlsx"


def _recalc_path(out_dir: Path, check_id: str) -> Path:
    # recalc_with_calc names its output <witness stem>_recalc.xlsx.
    return out_dir / f"{_safe_component(check_id)}_witness_recalc.xlsx"


def _preflight(
    out_dir: Path, results: list[CheckResult], replay: bool, inputs: list[tuple[str, Path]]
) -> None:
    """Validate every planned output path before anything is written (exit 64 on failure)."""
    seen: dict[str, str] = {}
    for r in results:
        key = _safe_component(r.check_id).lower()
        if key in seen and seen[key] != r.check_id:
            raise _Fatal(
                f"check ids {seen[key]!r} and {r.check_id!r} map to the same output filename {key!r}"
            )
        seen[key] = r.check_id
    planned = [out_dir / "result.json"]
    for r in results:
        if r.verdict == "Violation found":
            planned.append(_witness_path(out_dir, r.check_id))
            if replay:
                planned.append(_recalc_path(out_dir, r.check_id))
    for out in planned:
        for role, src in inputs:
            if _same_file(out, src):
                raise _Fatal(f"output {out.name} would overwrite input {role} {src.name}")
    # Aliases between planned outputs: symlink chains (resolved even when the target does
    # not exist yet) and hard links. A symlink that points elsewhere outside out_dir and
    # is not an input or another planned output is fine: writes replace the link itself
    # (witnesses via a temp file and os.replace, result.json via _write_json).
    for i, a in enumerate(planned):
        for b in planned[i + 1:]:
            alias = a.resolve(strict=False) == b.resolve(strict=False)
            if not alias and a.exists() and b.exists():
                try:
                    alias = os.path.samefile(a, b)
                except OSError:
                    alias = False
            if alias:
                raise _Fatal(f"output {a.name} aliases output {b.name}")
    for out in planned:
        if out.is_dir():
            raise _Fatal(f"output path {out.name} is a directory")
        if out.exists() and not out.is_file():
            raise _Fatal(f"output path {out.name} is not a regular file")


def _check_sources_unchanged(wbs: list[LoadedWorkbook]) -> None:
    for wb in wbs:
        if _sha(wb.path) != wb.sha256:
            raise _Fatal(f"source workbook {wb.path} changed during the run")


# ---------------------------------------------------------------- summary


def _witness_line(w: Witness) -> str:
    return "at " + ", ".join(
        f"{c}={('TRUE' if v else 'FALSE') if isinstance(v, bool) else v}" for c, v in w.inputs.items()
    )


def _summary(entries: list[dict], warnings: list[str], replay_info: dict) -> list[str]:
    lines = []
    for w in warnings:
        lines.append(f"warning: {w}")
    for e in entries:
        lines.append(f"{e['check_id']}: {e['verdict']}")
        wit = e["witness"]
        if e["verdict"] == "Violation found" and wit is not None:
            if wit["violation_kind"] in ("quote_changed", "quote_undefined"):
                d = wit["display"]
                lines.append(
                    f"  quote changed at {', '.join(f'{c}={_fmt(v)}' for c, v in wit['inputs'].items())}: "
                    f"baseline {d['baseline_quote']}, candidate {d['candidate_quote']}"
                )
            else:
                parts = [f"{c} {wit['display'][c]}" for c in ("B19", "B20", "B21") if c in wit["display"]]
                line = "  " + ", ".join(f"{c}={_fmt(v)}" for c, v in wit["inputs"].items())
                lines.append("  at " + line.strip() + (f" ({'; '.join(parts)})" if parts else ""))
                if wit["undefined_cell"]:
                    lines.append(f"  undefined cell: {wit['undefined_cell']}")
        elif e["verdict"] == "Unable to verify":
            cell = f" (affected cell {e['affected_cell']})" if e["affected_cell"] else ""
            lines.append(f"  reason: {e['reason']}{cell}")
        for w in e["warnings"]:
            lines.append(f"  warning: {w}")
        rp = e["replay"]
        if rp is not None:
            n = len(rp["cells"])
            if rp["recalculated_path"] is None:
                lines.append(f"  replay: unavailable ({rp['calc_unavailable_reason']})")
            else:
                lines.append(
                    f"  replay: {n} cells, {len(rp['mismatches'])} mismatches, "
                    f"{len(rp['unavailable'])} unavailable"
                )
            for c in rp["mismatches"] + rp["unavailable"]:
                lines.append(f"    {c}: {rp['cells'][c]['outcome']}: {rp['cells'][c]['reason']}")
        if e["original_verdict"] is not None:
            lines.append(f"  original verdict before replay: {e['original_verdict']}")
    return lines


def _fmt(v: Any) -> str:
    return ("TRUE" if v else "FALSE") if isinstance(v, bool) else str(v)


# ---------------------------------------------------------------- commands


def _write_json(path: Path, doc: dict) -> None:
    """Write ``path`` atomically: serialize first, write a temp file in the same directory,
    fsync, then os.replace. os.replace swaps a symlink itself, never writing through it.
    result.json holds pricing data and exact witness inputs, so it stays owner-only: the
    0o600 mode from mkstemp is kept through os.replace and is deliberately not widened."""
    data = (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".result-", suffix=".json.tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _cmd_verify(args) -> tuple[dict, list[str]]:
    _prepare_out_dir(args.out_dir)
    ruleset, (wb,) = _load(args.ruleset, args.workbook)
    results = verify_all(wb, ruleset)
    policy_ids = {p.id for p in ruleset.policies}
    out_dir: Path = args.out_dir
    _preflight(out_dir, results, args.replay, [("workbook", wb.path), ("ruleset", args.ruleset)])
    out_dir.mkdir(parents=True, exist_ok=True)

    asts = parse_workbook(wb)
    graph = build_graph(wb, asts)
    entries = [_entry(r, "policy" if r.check_id in policy_ids else "defined") for r in results]
    replay_state = {"available": None, "reason": None}

    for res, entry in zip(results, entries):
        if res.verdict != "Violation found" or res.witness is None:
            continue
        witness_path = write_witness_copy(
            wb.path, ruleset.sheet, res.witness, _witness_path(out_dir, res.check_id), overwrite=True
        )
        if not args.replay:
            continue
        evals = evaluate_at_witness(wb, asts, res.witness.inputs, REPORT_CELLS, ruleset=ruleset)
        recalculated, why = None, None
        try:
            recalculated = recalc_with_calc(witness_path, out_dir, args.soffice)
            if replay_state["available"] is None:
                replay_state["available"] = True
        except (ReplayUnavailable, RecalcFailed) as exc:
            why = str(exc)
            replay_state["available"] = False
            replay_state["reason"] = replay_state["reason"] or why
        rr = compare_with_calc(
            evals,
            recalculated,
            ruleset.sheet,
            _policy_cone(wb, ruleset, graph, res.check_id),
            witness_path=witness_path,
            calc_unavailable_reason=why,
        )
        entry["replay"] = _replay_json(rr)
        if rr.cone_mismatches:
            cell = rr.cone_mismatches[0]
            cmp = rr.compared[cell]
            ev = cmp.evaluation
            z = _show(ev.value) if ev is not None and ev.defined else "undefined"
            entry.update(
                original_verdict=entry["verdict"],
                original_witness=entry["witness"],
                original_reason=entry["reason"],
                original_affected_cell=entry["affected_cell"],
                verdict="Unable to verify",
                reason=f"replay mismatch in dependency cone at {cell}: "
                f"Z3 {z} vs Calc {_show(cmp.calc_value)} (compiler fault)",
                affected_cell=cell,
                witness=None,
            )

    warnings = _stale_warnings(wb, ruleset)
    _check_sources_unchanged([wb])
    doc = _document("verify", wb, None, args.ruleset, results, entries, warnings, args.replay, replay_state)
    _write_json(out_dir / "result.json", doc)
    return doc, _summary(entries, warnings, replay_state)


def _cmd_preserve(args) -> tuple[dict, list[str]]:
    _prepare_out_dir(args.out_dir)
    ruleset, (base, cand) = _load(args.ruleset, args.baseline, args.candidate)
    res = verify_preserved(base, cand, ruleset, args.target_cell)
    out_dir: Path | None = args.out_dir
    if out_dir is not None:
        _preflight(
            out_dir, [res], False,
            [("baseline", base.path), ("candidate", cand.path), ("ruleset", args.ruleset)],
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        if res.verdict == "Violation found" and res.witness is not None:
            write_witness_copy(
                cand.path, ruleset.sheet, res.witness, _witness_path(out_dir, res.check_id), overwrite=True
            )
    entries = [_entry(res, "preserve")]
    warnings = _stale_warnings(cand, ruleset) + _stale_warnings(base, ruleset, "baseline workbook: ")
    _check_sources_unchanged([base, cand])
    replay_state = {"available": None, "reason": None}
    doc = _document("preserve", cand, base, args.ruleset, [res], entries, warnings, False, replay_state)
    if out_dir is not None:
        _write_json(out_dir / "result.json", doc)
    return doc, _summary(entries, warnings, replay_state)


def _document(command, wb, base, ruleset_path, results, entries, warnings, replay, replay_state) -> dict:
    return {
        "command": command,
        "workbook": {"name": wb.path.name, "sha256": wb.sha256},
        "baseline": {"name": base.path.name, "sha256": base.sha256} if base is not None else None,
        "ruleset": {"name": Path(ruleset_path).name},
        "domain": results[0].domain_text if results else "",
        "timeout_ms": results[0].timeout_ms if results else 3000,
        "replay": {"requested": replay, **replay_state},
        "warnings": warnings,
        "results": entries,
        "exit_code": _rank([e["verdict"] for e in entries]),
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return the exit code."""
    try:
        args = _build_parser().parse_args(list(argv) if argv is not None else None)
        doc, lines = _cmd_verify(args) if args.command == "verify" else _cmd_preserve(args)
    except SystemExit as exc:  # argparse --help
        return exc.code if isinstance(exc.code, int) else 0
    except _Fatal as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    code = doc["exit_code"]
    for line in lines:
        print(line)
    print(f"exit code {code}")
    return code
