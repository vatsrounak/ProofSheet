"""Workbook replay I/O: write a witness copy and recalculate it in LibreOffice Calc.

Covers Requirements 9.1, 9.2 and 9.5 (design Component 7). Evaluation of report cells
and comparison with Calc are separate steps added later.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import posixpath
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping
from fractions import Fraction
from pathlib import Path

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import z3
from openpyxl import load_workbook

from .depgraph import ConeReport, build_graph, cone_of
from .formula_parser import Node
from .ruleset import Ruleset
from .verify import Witness
from .workbook import ErrorValue, LoadedWorkbook, load_workbook_snapshot
from .z3_compile import CompileError, compile_cone, evaluate_at

SOFFICE_ENV = "PROOFSHEET_SOFFICE"
_A1 = re.compile(r"^[A-Z]{1,3}[1-9][0-9]*$")

# Forces Calc to recalculate every formula on load (0 = always) for OOXML and ODF files,
# so the cached values in the output come from Calc and not from the input file.
_REGISTRY_XCU = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" \
xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Calc/Formula/Load">\
<prop oor:name="OOXMLRecalcMode" oor:op="fuse"><value>0</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Formula/Load">\
<prop oor:name="ODFRecalcMode" oor:op="fuse"><value>0</value></prop></item>
</oor:items>
"""


class ReplayUnavailable(RuntimeError):
    """LibreOffice Calc cannot be found or run, so replay is unavailable."""


class RecalcFailed(RuntimeError):
    """Calc ran (or was started) but did not produce a usable recalculated workbook."""


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _validate_inputs(inputs: Mapping[str, int | bool]) -> dict[str, int | bool]:
    if not inputs:
        raise ValueError("no witness inputs to write")
    out: dict[str, int | bool] = {}
    for ref, value in inputs.items():
        if not isinstance(ref, str) or not _A1.match(ref):
            raise ValueError(f"input key {ref!r} is not an A1 cell address")
        if not isinstance(value, (bool, int)):
            raise ValueError(f"input {ref} must be an exact int or bool, got {type(value).__name__}")
        out[ref] = value
    return out


def _is_whole_number(v: object) -> bool:
    """Same whole-number rule as ruleset.validate_ruleset: an int, or an integral float/Fraction."""
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return True
    if isinstance(v, (float, Fraction)):
        try:
            return Fraction(repr(v) if isinstance(v, float) else v).denominator == 1
        except (ValueError, ZeroDivisionError):
            return False  # nan or inf
    return False


def _check_dest(src: Path, dest: Path, overwrite: bool) -> None:
    if dest.resolve() == src.resolve():
        raise ValueError(f"output path {dest} refers to the source workbook")
    if dest.is_dir():
        raise ValueError(f"output path {dest} is a directory")
    if dest.exists():
        if os.path.samefile(dest, src):
            raise ValueError(f"output path {dest} refers to the source workbook")
        if not overwrite:
            raise FileExistsError(f"output path {dest} exists; pass overwrite=True to replace it")


def write_witness_copy(
    src: Path,
    sheet: str,
    witness_or_inputs: Witness | Mapping[str, int | bool],
    dest: Path,
    *,
    overwrite: bool = False,
) -> Path:
    """Write a copy of ``src`` with the witness input cells set; return ``dest``.

    ``witness_or_inputs`` is a ``verify.Witness`` (its ``.inputs`` are used) or a mapping
    of A1 address to exact ``int`` (counts) or ``bool`` (flags). Only those cells change,
    and an input cell that holds a formula in the source is rejected. Formulas are kept
    verbatim. The source is never modified; ``dest`` may not be the source under any alias
    (relative path, symlink, hard link), may not be a directory, and may not be an existing
    different file unless ``overwrite=True``. The copy is written to a temporary file in
    the destination directory and moved into place atomically.
    """
    src, dest = Path(src), Path(dest)
    raw = witness_or_inputs.inputs if isinstance(witness_or_inputs, Witness) else witness_or_inputs
    inputs = _validate_inputs(raw)
    _check_dest(src, dest, overwrite)

    before = _sha256(src)
    wb = load_workbook(src)  # formulas, not cached values
    if sheet not in wb.sheetnames:
        raise ValueError(f"sheet {sheet!r} not found in {src.name}")
    ws = wb[sheet]
    for ref, value in inputs.items():
        cell = ws[ref]
        if cell.data_type == "f" or (isinstance(cell.value, str) and cell.value.startswith("=")):
            raise ValueError(f"input cell {ref} holds a formula in the source; refusing to overwrite it")
    for ref, value in inputs.items():
        current = ws[ref].value
        # The value kind must match the source literal: no bool in a count, no number in a flag.
        # A count source may be an int or an integral float/Fraction (same rule as ruleset.py).
        if isinstance(current, bool) != isinstance(value, bool) or (
            current is not None and not isinstance(current, bool) and not _is_whole_number(current)
        ) or (isinstance(current, bool) and not isinstance(value, bool)):
            raise ValueError(
                f"input {ref} must keep the source kind ({type(current).__name__}), "
                f"got {type(value).__name__}"
            )
    for ref, value in inputs.items():
        ws[ref].value = value if isinstance(value, bool) else int(value)

    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        wb.save(tmp)
        _check_dest(src, dest, overwrite)  # re-check just before the move
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    if _sha256(src) != before:
        raise RuntimeError(f"source workbook {src} changed during write_witness_copy")
    return dest


def _resolve_soffice(soffice: str | None) -> str:
    if soffice is not None:
        origin, candidate = "the soffice argument", soffice
    elif os.environ.get(SOFFICE_ENV):
        origin, candidate = SOFFICE_ENV, os.environ[SOFFICE_ENV]
    else:
        found = shutil.which("soffice") or shutil.which("libreoffice")
        if found is None:
            raise ReplayUnavailable(
                f"replay unavailable: LibreOffice Calc was not found on PATH; set {SOFFICE_ENV} to soffice"
            )
        return found
    path = Path(candidate)
    if path.is_file() and os.access(path, os.X_OK):
        return str(path)
    found = None if os.sep in candidate else shutil.which(candidate)
    if found:
        return found
    raise ReplayUnavailable(
        f"replay unavailable: {origin} ({candidate!r}) is missing or not executable"
    )


def _tail(text: str, n: int = 800) -> str:
    text = (text or "").strip()
    return text[-n:]


def _validate_recalculated(path: Path, input_path: Path) -> None:
    """Structural checks only: the file exists, is non-empty, loads, and keeps the input's sheets.

    A successful recalc does not guarantee that every cell has a value (an ="" formula
    caches an empty string). Per-report-cell availability is checked in Task 6.4.
    """
    # TODO(task 6.4): require a cached value for each report cell that a check reads.
    if not path.is_file() or path.stat().st_size == 0:
        raise RecalcFailed("Calc produced no output workbook")
    try:
        out_names = load_workbook(path).sheetnames
        in_names = load_workbook(input_path).sheetnames
    except Exception as exc:  # unreadable or corrupt workbook
        raise RecalcFailed(f"Calc output is not a loadable workbook: {exc}") from exc
    if out_names != in_names:
        raise RecalcFailed(f"Calc output sheets {out_names} differ from input sheets {in_names}")


def recalc_with_calc(
    path: Path, out_dir: Path, soffice: str | None = None, timeout: float = 120
) -> Path:
    """Recalculate ``path`` headless in Calc and return ``out_dir/<stem>_recalc.xlsx``.

    soffice is taken from the argument, then ``PROOFSHEET_SOFFICE``, then PATH
    (``soffice``, ``libreoffice``); none found raises ``ReplayUnavailable``. Calc runs with
    an argument list (no shell), a throwaway profile whose registrymodifications.xcu forces
    recalculation on load (OOXMLRecalcMode and ODFRecalcMode = 0), and a fresh output
    staging directory created inside ``out_dir``. The validated output is moved onto the
    destination with ``os.replace``; on any failure an existing destination is left
    untouched and the staging directory is removed. A nonzero exit, timeout, missing,
    empty or unloadable output, or different sheet names raises ``RecalcFailed``; a path
    is returned only for a validated workbook. Success does not guarantee that every
    cell has a value.
    """
    path, out_dir = Path(path), Path(out_dir)
    exe = _resolve_soffice(soffice)
    if not path.is_file():
        raise FileNotFoundError(path)
    final = out_dir / f"{path.stem}_recalc.xlsx"
    if final.resolve() == path.resolve():
        raise ValueError(f"recalculated output {final} would overwrite the input")
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="proofsheet-profile-") as profile_s, \
            tempfile.TemporaryDirectory(prefix=".proofsheet-stage-", dir=out_dir) as work_s:
        profile, work = Path(profile_s), Path(work_s)
        (profile / "user").mkdir()
        (profile / "user" / "registrymodifications.xcu").write_text(_REGISTRY_XCU, encoding="utf-8")
        cmd = [
            exe,
            f"-env:UserInstallation={profile.as_uri()}",
            "--headless", "--norestore", "--nologo", "--nodefault",
            "--convert-to", "xlsx",
            "--outdir", str(work),
            str(path),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise RecalcFailed(f"Calc timed out after {timeout}s: {_tail(str(exc.stderr or ''))}") from exc
        except OSError as exc:
            raise ReplayUnavailable(f"replay unavailable: cannot run {exe}: {exc}") from exc
        if proc.returncode != 0:
            raise RecalcFailed(f"Calc exited {proc.returncode}: {_tail(proc.stderr or proc.stdout)}")
        produced = work / f"{path.stem}.xlsx"
        try:
            _validate_recalculated(produced, path)
        except RecalcFailed as exc:
            raise RecalcFailed(f"{exc}; stderr: {_tail(proc.stderr)}") from exc
        os.replace(produced, final)
    return final


REPORT_CELLS: tuple[str, ...] = ("B18", "B19", "B20", "B21", "B22", "B24")


@dataclass(frozen=True)
class CellEvaluation:
    """Compiler evaluation of one cell at the witness inputs.

    available + defined True: ``value`` is the exact Fraction or bool.
    available + defined False: an Excel error occurs at the witness; ``value`` is None.
    unavailable: the compiler could not evaluate the cell; ``reason`` says why.
    """

    cell: str
    status: Literal["available", "unavailable"]
    value: Fraction | bool | None
    defined: bool | None
    reason: str | None


def _unavailable(cell: str, reason: str) -> CellEvaluation:
    return CellEvaluation(cell, "unavailable", None, None, reason)


def _validate_witness_inputs(ruleset: Ruleset, inputs: Mapping[str, int | bool]) -> None:
    declared = {spec.cell: spec for spec in ruleset.inputs}
    for cell in declared:
        if cell not in inputs:
            raise ValueError(f"missing value for input cell {cell}")
    for cell in inputs:
        if cell not in declared:
            raise ValueError(f"{cell} is not a declared input cell")
    for cell, spec in declared.items():
        v = inputs[cell]
        if spec.kind == "bool":
            if type(v) is not bool:
                raise ValueError(f"input {cell} must be a bool, got {v!r}")
        else:
            if type(v) is not int:
                raise ValueError(f"input {cell} must be an int, got {v!r}")
            if (spec.min is not None and v < spec.min) or (spec.max is not None and v > spec.max):
                raise ValueError(f"input {cell} value {v} outside bounds [{spec.min}, {spec.max}]")


def _blocker_reason(cone: ConeReport) -> str:
    cell = cone.first_blocker
    if cell is None:
        return "cone is not checkable"
    if cell in cone.absent:
        return f"{cell}: cell is absent from the workbook"
    for c, why in cone.unsupported:
        if c == cell:
            return f"{cell}: unsupported formula: {why}"
    for cyc in cone.cycles:
        if cell in cyc:
            return f"{cell}: circular reference: {', '.join(cyc)}"
    if cell in cone.missing:
        return f"{cell}: text or error literal referenced in the cone"
    return f"{cell}: cone is not checkable"


def evaluate_at_witness(
    wb: LoadedWorkbook,
    asts: Mapping[str, Node],
    inputs: Mapping[str, int | bool],
    cells: Sequence[str] = REPORT_CELLS,
    *,
    ruleset: Ruleset,
) -> dict[str, CellEvaluation]:
    """Evaluate ``cells`` with the compiler at exact witness ``inputs``.

    ``inputs`` must hold exactly the ruleset's input cells with exact types
    (int, not bool, for counts; bool for flags) inside the declared bounds;
    otherwise ``ValueError`` names the cell. Cached workbook values are never
    used. Each cell is checked independently of any policy: its own cone is
    computed and compiled (namespace ``replay``; every cell gets a separate
    ``Compiled``, so symbols cannot clash). An unsupported, circular, absent or
    text/error cone, a compile error, or a solver failure makes that cell
    "unavailable" with a reason, and the remaining cells are still evaluated.
    An Excel error at the witness gives available with ``defined`` False. A
    cell requested twice is evaluated once. The result follows request order.
    """
    _validate_witness_inputs(ruleset, inputs)
    graph = build_graph(wb, asts)
    input_cells = frozenset(spec.cell for spec in ruleset.inputs)
    out: dict[str, CellEvaluation] = {}
    for cell in cells:
        if cell in out:
            continue
        cone = cone_of(graph, cell, input_cells)
        if not cone.checkable:
            out[cell] = _unavailable(cell, _blocker_reason(cone))
            continue
        try:
            compiled = compile_cone(wb, asts, cone, ruleset.inputs, namespace="replay")
            value = evaluate_at(compiled, cell, inputs)
        except CompileError as exc:
            out[cell] = _unavailable(cell, exc.reason)
            continue
        except (RuntimeError, z3.Z3Exception) as exc:
            out[cell] = _unavailable(cell, f"solver failure: {exc}")
            continue
        if value is None:
            out[cell] = CellEvaluation(cell, "available", None, False, None)
        else:
            out[cell] = CellEvaluation(cell, "available", value, True, None)
    return out


_REL_TOLERANCE = Fraction(1, 10**9)
_DEFAULT_CALC_REASON = "LibreOffice replay unavailable"


@dataclass(frozen=True)
class CellComparison:
    """Comparison of one report cell: compiler evaluation against the stored Calc result.

    ``evaluation`` is None only when the cell was not in ``evals``. ``calc_value`` is None
    when Calc has no stored value or Calc was unavailable. ``reason`` is set for every
    outcome except "match".
    """

    cell: str
    evaluation: CellEvaluation | None
    calc_value: Fraction | bool | str | ErrorValue | None
    outcome: Literal["match", "mismatch", "z3_unavailable", "calc_unavailable"]
    in_policy_cone: bool
    reason: str | None


@dataclass(frozen=True)
class ReplayResult:
    """Replay outcome: one comparison per report cell, in REPORT_CELLS order."""

    witness_path: Path
    recalculated_path: Path | None
    calc_unavailable_reason: str | None
    compared: dict[str, CellComparison]
    unavailable: tuple[str, ...]
    mismatches: tuple[str, ...]
    cone_mismatches: tuple[str, ...]


def _show(v: object) -> str:
    if isinstance(v, ErrorValue):
        return v.code
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, Fraction):
        return str(v.numerator) if v.denominator == 1 else f"{v.numerator}/{v.denominator}"
    return repr(v)


def _compare_values(z: Fraction | bool | None, defined: bool | None, c: object) -> str | None:
    """Return None on match, else the mismatch reason. ``c`` is a non-None Calc value."""
    if defined is False:
        if isinstance(c, ErrorValue):
            return None
        return f"Z3 undefined (Excel error) vs Calc {_show(c)}"
    if isinstance(c, ErrorValue):
        return f"Z3 {_show(z)} vs Calc error {c.code}"
    if isinstance(z, bool):
        if isinstance(c, bool) and c == z:
            return None
        return f"Z3 {_show(z)} vs Calc {_show(c)}"
    if isinstance(z, Fraction):
        if isinstance(c, Fraction) and not isinstance(c, bool):
            if z.denominator == 1:
                ok = c == z
            else:
                ok = abs(z - c) <= _REL_TOLERANCE * abs(z)
            if ok:
                return None
        return f"Z3 {_show(z)} vs Calc {_show(c)}"
    return f"Z3 {_show(z)} vs Calc {_show(c)}"


_NS_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_NS_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_NS_DOCREL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _si_text(si: ET.Element) -> str:
    """Text of a shared-string item: plain <t> or rich-text runs <r><t>, not phonetic <rPh>."""
    parts = [t.text or "" for t in si.findall(f"{_NS_MAIN}t")]
    for r in si.findall(f"{_NS_MAIN}r"):
        parts.extend(t.text or "" for t in r.findall(f"{_NS_MAIN}t"))
    return "".join(parts)


def _sheet_part(z: zipfile.ZipFile, sheet: str) -> str:
    """Zip member name of the worksheet called ``sheet``."""
    wbx = ET.fromstring(z.read("xl/workbook.xml"))
    rid = None
    for s in wbx.iter(f"{_NS_MAIN}sheet"):
        if s.get("name") == sheet:
            rid = s.get(f"{_NS_DOCREL}id")
            break
    if rid is None:
        raise ValueError(f"sheet {sheet!r} not found")
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    for rel in rels.iter(f"{_NS_REL}Relationship"):
        if rel.get("Id") == rid:
            target = rel.get("Target") or ""
            if target.startswith("/"):
                return target.lstrip("/")
            return posixpath.normpath(posixpath.join("xl", target))
    raise ValueError(f"no relationship {rid} for sheet {sheet!r}")


def _read_stored_values(
    path: Path, sheet: str, cells: Sequence[str]
) -> dict[str, Fraction | bool | str | ErrorValue | None]:
    """Read the stored result of ``cells`` straight from the worksheet XML.

    Display formats and styles are never consulted, so a date or text number format on a
    numeric cell does not change the value. Mapping: no/``n`` type -> exact Fraction of the
    <v> text; ``b`` -> bool; ``e`` -> ErrorValue; ``s`` -> shared string; ``str`` -> text;
    ``inlineStr`` -> its <is> text. A cell with no <v> (or an empty one), or an absent cell,
    maps to None. Raises on an unreadable zip or XML, or a missing sheet.
    """
    wanted = set(cells)
    out: dict[str, Fraction | bool | str | ErrorValue | None] = {c: None for c in wanted}
    with zipfile.ZipFile(path) as z:
        part = _sheet_part(z, sheet)
        root = ET.fromstring(z.read(part))
        shared: list[str] | None = None
        for c in root.iter(f"{_NS_MAIN}c"):
            ref = c.get("r")
            if ref not in wanted:
                continue
            t = c.get("t")
            if t == "inlineStr":
                is_ = c.find(f"{_NS_MAIN}is")
                out[ref] = _si_text(is_) if is_ is not None else None
                continue
            v = c.find(f"{_NS_MAIN}v")
            text = None if v is None else (v.text or "")
            if text is None or text == "":
                continue
            if t in (None, "n"):
                out[ref] = Fraction(text.strip())
            elif t == "b":
                out[ref] = text.strip() == "1"
            elif t == "e":
                out[ref] = ErrorValue(text.strip())
            elif t == "str":
                out[ref] = text
            elif t == "s":
                if shared is None:
                    try:
                        sst = ET.fromstring(z.read("xl/sharedStrings.xml"))
                        shared = [_si_text(si) for si in sst.findall(f"{_NS_MAIN}si")]
                    except KeyError:
                        shared = []
                out[ref] = shared[int(text)]
            else:
                raise ValueError(f"cell {ref} has unsupported type {t!r}")
    return out


def read_stored_values(
    path: Path, sheet: str, cells: Sequence[str]
) -> dict[str, Fraction | bool | str | ErrorValue | None]:
    """Public name for the format-independent stored-value reader (see ``_read_stored_values``)."""
    return _read_stored_values(path, sheet, cells)


def compare_with_calc(
    evals: Mapping[str, CellEvaluation],
    recalculated: Path | None,
    sheet: str,
    policy_cone: frozenset[str],
    *,
    witness_path: Path,
    calc_unavailable_reason: str | None = None,
) -> ReplayResult:
    """Compare compiler evaluations with the results stored in the Calc-recalculated workbook.

    Nothing is recalculated here. Stored values are read directly from the worksheet cell XML
    (``<v>`` text by cell type), so display formats and styles are ignored: a numeric result
    under a date or text number format is still that number. Formula and literal cells are
    treated alike, since both store their value in ``<v>``.

    Exactly one comparison is produced for each cell in ``REPORT_CELLS``, in that order;
    keys of ``evals`` outside the report cells are ignored. Per cell:

    1. Calc unavailable (``recalculated`` is None): every cell is ``calc_unavailable`` with the
       Calc reason (Requirement 9.5), even if its evaluation is missing or unavailable; the
       evaluation (or None) is kept on the comparison. Otherwise a missing or unavailable
       evaluation is ``z3_unavailable``;
    2. no stored Calc value: ``calc_unavailable`` (a missing value is not an error value);
    3. Z3 undefined: match only if Calc holds an Excel error;
    4. Z3 defined: a Calc error is a mismatch. Booleans match only a Calc bool of equal value
       and numbers match only a Calc number (no coercion). Integer Z3 values need exact
       equality. Non-integer values match when ``|z - c| <= 1e-9 * |z|``, computed exactly
       with Fractions and relative to the Z3 value (so z == 0 needs exact equality).

    ``recalculated=None`` means Calc is unavailable (reason: ``calc_unavailable_reason`` or a
    default). A given path that cannot be read as the sheet is treated the same way for cells
    with an available evaluation, with the reason "recalculated workbook unreadable: ...", and
    ``recalculated_path`` keeps the path; there the Z3 side is still reported first.
    """
    stored_values: dict[str, Fraction | bool | str | ErrorValue | None] | None = None
    unavailable_reason: str | None = None
    if recalculated is None:
        unavailable_reason = calc_unavailable_reason or _DEFAULT_CALC_REASON
    else:
        try:
            stored_values = _read_stored_values(Path(recalculated), sheet, REPORT_CELLS)
        except Exception as exc:  # missing file, bad xlsx, missing sheet
            unavailable_reason = f"recalculated workbook unreadable: {exc}"

    compared: dict[str, CellComparison] = {}
    for cell in REPORT_CELLS:
        in_cone = cell in policy_cone
        ev = evals.get(cell)
        if recalculated is None:
            compared[cell] = CellComparison(cell, ev, None, "calc_unavailable", in_cone, unavailable_reason)
            continue
        if ev is None:
            compared[cell] = CellComparison(cell, None, None, "z3_unavailable", in_cone, "not evaluated")
            continue
        if ev.status == "unavailable":
            compared[cell] = CellComparison(
                cell, ev, None, "z3_unavailable", in_cone, ev.reason or "evaluation unavailable"
            )
            continue
        if stored_values is None:
            compared[cell] = CellComparison(cell, ev, None, "calc_unavailable", in_cone, unavailable_reason)
            continue
        stored = stored_values.get(cell)
        if stored is None:
            compared[cell] = CellComparison(
                cell, ev, None, "calc_unavailable", in_cone, f"no stored Calc result for {cell}"
            )
            continue
        why = _compare_values(ev.value, ev.defined, stored)
        compared[cell] = CellComparison(
            cell, ev, stored, "match" if why is None else "mismatch", in_cone, why
        )

    return ReplayResult(
        witness_path=Path(witness_path),
        recalculated_path=None if recalculated is None else Path(recalculated),
        calc_unavailable_reason=unavailable_reason,
        compared=compared,
        unavailable=tuple(
            c for c, v in compared.items() if v.outcome in ("z3_unavailable", "calc_unavailable")
        ),
        mismatches=tuple(c for c, v in compared.items() if v.outcome == "mismatch"),
        cone_mismatches=tuple(
            c for c, v in compared.items() if v.outcome == "mismatch" and v.in_policy_cone
        ),
    )
