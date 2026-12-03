"""Load and validate the ruleset that maps workbook cells to checks.

``load_ruleset`` reads the JSON file and rejects structural problems with
``RulesetError``. ``validate_ruleset`` checks the mapped input cells against a
workbook snapshot and returns ``InputIssue`` records, each of which becomes an
Unable to verify verdict with the affected cell and a reason.

Choices
-------
* Types are frozen dataclasses with tuples for sequences. ``InputSpec`` has the
  attributes ``cell``, ``kind``, ``min`` and ``max``, so it can be passed
  directly to ``compile_cone`` and ``domain_constraints``.
* Unknown keys, at any level, are rejected.
* Every input has all five keys. Bool inputs have ``min`` and ``max`` null and
  ``minimize`` false. Exactly one input is minimized, and it is an int input.
* Policy and check ids must be unique across policies and checks together.
* ``min > max`` is not an error here. The domain is then empty, and the
  verdict driver reports Unable to verify with the reason "empty domain".
* A sheet name mismatch between ruleset and workbook is reported as an
  ``InputIssue`` with ``cell=None``. When it occurs, no cell is checked,
  because the cells would come from a different sheet.
* Duplicate JSON keys are rejected at any depth. ``json`` keeps the last
  duplicate, so the loader parses with an ``object_pairs_hook`` that records
  duplicates, then walks the tree top-down to name the path of the first one
  (``ruleset: duplicate key 'sheet'``, ``inputs[0]: duplicate key 'min'``).
* Cell addresses are classified by text before any integer conversion, so an
  overlong row such as ``A`` followed by 5000 nines never reaches ``int()``.
  The error names the field and one reason: not a string, sheet prefix, range,
  absolute reference, lowercase, not an A1 cell address, column out of range
  (more than 3 letters or beyond XFD), row has leading zero, row out of range
  (zero, more than 7 digits, or beyond 1048576).
* A threshold is either a cell address or an integer literal. A literal is
  ``-?(0|[1-9][0-9]*)`` with at most 18 digits (it fits in 64 bits). Leading
  zeros ("007", "-007") are rejected, matching the row rule. The field stays a
  string. ``PolicySpec.threshold_cell`` and ``threshold_value`` expose the
  parsed form, one of which is None.
* Validation only reads the snapshot. The cached value of a formula cell is
  never used.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

from .workbook import LoadedWorkbook

__all__ = [
    "CheckSpec",
    "InputIssue",
    "InputSpec",
    "PolicySpec",
    "Ruleset",
    "RulesetError",
    "is_cell_address",
    "load_ruleset",
    "validate_ruleset",
]

COMPARISONS = ("<=", ">=", "<", ">", "=")
_CELL_RE = re.compile(r"([A-Z]{1,3})([1-9][0-9]*)")
MAX_COLUMN = 16384  # XFD
MAX_ROW = 1048576


class RulesetError(ValueError):
    """The ruleset file is structurally invalid. The message names the path and field."""


@dataclass(frozen=True)
class InputSpec:
    cell: str
    kind: Literal["int", "bool"]
    min: int | None
    max: int | None
    minimize: bool


@dataclass(frozen=True)
class PolicySpec:
    id: str
    description: str
    target: str
    comparison: Literal["<=", ">=", "<", ">", "="]
    threshold: str  # cell reference or integer literal string

    @property
    def threshold_cell(self) -> str | None:
        return None if _LITERAL_RE.fullmatch(self.threshold) else self.threshold

    @property
    def threshold_value(self) -> int | None:
        return int(self.threshold) if _LITERAL_RE.fullmatch(self.threshold) else None


@dataclass(frozen=True)
class CheckSpec:
    id: str
    kind: Literal["defined"]
    target: str


@dataclass(frozen=True)
class Ruleset:
    sheet: str
    inputs: tuple[InputSpec, ...]
    policies: tuple[PolicySpec, ...]
    checks: tuple[CheckSpec, ...]

    @property
    def minimized_input(self) -> InputSpec:
        return next(i for i in self.inputs if i.minimize)


@dataclass(frozen=True)
class InputIssue:
    """A problem with a mapped input. ``cell`` is None for a sheet mismatch."""

    cell: str | None
    reason: str

    def __str__(self) -> str:
        return f"{self.cell}: {self.reason}" if self.cell else self.reason


def is_cell_address(text: object) -> bool:
    """True for a plain uppercase A1 address within A1:XFD1048576."""
    return address_problem(text) is None


_LITERAL_RE = re.compile(r"-?[0-9]+")
_ADDR_PARTS_RE = re.compile(r"([A-Za-z]+)([0-9]+)")
MAX_LITERAL_DIGITS = 18
_MAX_ROW_DIGITS = len(str(MAX_ROW))
_MAX_COL_LETTERS = 3


def address_problem(text: object) -> str | None:
    """Return why ``text`` is not a plain A1 address, or None if it is one.

    Never converts a long digit run to int.
    """
    if not isinstance(text, str):
        return "must be a string"
    if "!" in text:
        return "sheet prefix is not allowed"
    if ":" in text:
        return "range is not allowed"
    if "$" in text:
        return "absolute reference is not allowed"
    m = _ADDR_PARTS_RE.fullmatch(text)
    if m is None:
        return "not an A1 cell address"
    col, row = m.groups()
    if col != col.upper():
        return "lowercase column letters"
    if len(col) > _MAX_COL_LETTERS:
        return "column out of range"
    n = 0
    for ch in col:
        n = n * 26 + ord(ch) - 64
    if n > MAX_COLUMN:
        return "column out of range"
    if len(row) > 1 and row[0] == "0":
        return "row has leading zero"
    if len(row) > _MAX_ROW_DIGITS or int(row) < 1 or int(row) > MAX_ROW:
        return "row out of range"
    return None


def _literal_problem(text: str) -> str | None:
    digits = text[1:] if text.startswith("-") else text
    if len(digits) > 1 and digits[0] == "0":
        return "integer literal has leading zero"
    if len(digits) > MAX_LITERAL_DIGITS:
        return f"integer literal has more than {MAX_LITERAL_DIGITS} digits"
    return None


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


class _Reader:
    def __init__(self, path: Path) -> None:
        self.path = path

    def err(self, field: str, problem: str) -> RulesetError:
        return RulesetError(f"{self.path}: {field}: {problem}")

    def obj(self, value: Any, field: str, keys: tuple[str, ...]) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise self.err(field, "must be an object")
        for k in keys:
            if k not in value:
                raise self.err(f"{field}.{k}" if field != "ruleset" else k, "missing")
        for k in value:
            if k not in keys:
                raise self.err(f"{field}.{k}" if field != "ruleset" else k, "unknown key")
        return value

    def text(self, value: Any, field: str) -> str:
        if not isinstance(value, str) or not value:
            raise self.err(field, "must be a nonempty string")
        return value

    def cell(self, value: Any, field: str) -> str:
        problem = address_problem(value)
        if problem is not None:
            shown = value if not isinstance(value, str) or len(value) <= 40 else value[:37] + "..."
            raise self.err(field, f"{shown!r} is not a plain cell address: {problem}")
        return value

    def items(self, value: Any, field: str, nonempty: bool = False) -> list[Any]:
        if not isinstance(value, list):
            raise self.err(field, "must be a list")
        if nonempty and not value:
            raise self.err(field, "must not be empty")
        return value


def _parse_input(r: _Reader, raw: Any, i: int) -> InputSpec:
    f = f"inputs[{i}]"
    d = r.obj(raw, f, ("cell", "kind", "min", "max", "minimize"))
    cell = r.cell(d["cell"], f"{f}.cell")
    kind = d["kind"]
    if kind not in ("int", "bool"):
        raise r.err(f"{f}.kind", f"{kind!r} must be 'int' or 'bool'")
    if not isinstance(d["minimize"], bool):
        raise r.err(f"{f}.minimize", "must be true or false")
    for k in ("min", "max"):
        v = d[k]
        if kind == "int" and not _is_int(v):
            raise r.err(f"{f}.{k}", f"{v!r} must be an integer for an int input")
        if kind == "bool" and v is not None:
            raise r.err(f"{f}.{k}", "must be null for a bool input")
    if kind == "bool" and d["minimize"]:
        raise r.err(f"{f}.minimize", "a bool input cannot be minimized")
    return InputSpec(cell, kind, d["min"], d["max"], d["minimize"])


def _parse_policy(r: _Reader, raw: Any, i: int) -> PolicySpec:
    f = f"policies[{i}]"
    d = r.obj(raw, f, ("id", "description", "target", "comparison", "threshold"))
    pid = r.text(d["id"], f"{f}.id")
    if not isinstance(d["description"], str):
        raise r.err(f"{f}.description", "must be a string")
    target = r.cell(d["target"], f"{f}.target")
    if d["comparison"] not in COMPARISONS:
        raise r.err(f"{f}.comparison", f"{d['comparison']!r} must be one of {', '.join(COMPARISONS)}")
    th = d["threshold"]
    if not isinstance(th, str):
        raise r.err(f"{f}.threshold", "must be a string (cell address or integer literal)")
    if _LITERAL_RE.fullmatch(th):
        problem = _literal_problem(th)
        if problem is not None:
            shown = th if len(th) <= 40 else th[:37] + "..."
            raise r.err(f"{f}.threshold", f"{shown!r}: {problem}")
    else:
        r.cell(th, f"{f}.threshold")
    return PolicySpec(pid, d["description"], target, d["comparison"], th)


def _parse_check(r: _Reader, raw: Any, i: int) -> CheckSpec:
    f = f"checks[{i}]"
    d = r.obj(raw, f, ("id", "kind", "target"))
    cid = r.text(d["id"], f"{f}.id")
    if d["kind"] != "defined":
        raise r.err(f"{f}.kind", f"{d['kind']!r} must be 'defined'")
    return CheckSpec(cid, "defined", r.cell(d["target"], f"{f}.target"))


class _TrackedDict(dict):
    """A parsed JSON object that remembers keys that appeared more than once."""

    duplicates: list[str]


def _pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    d = _TrackedDict()
    d.duplicates = []
    for k, v in pairs:
        if k in d:
            d.duplicates.append(k)
        d[k] = v
    return d


def _find_duplicate(value: Any, path: str) -> tuple[str, str] | None:
    """Return (path, key) of the first duplicate key, searching top-down."""
    if isinstance(value, _TrackedDict):
        if value.duplicates:
            return path, value.duplicates[0]
        for k, v in value.items():
            hit = _find_duplicate(v, k if path == "ruleset" else f"{path}.{k}")
            if hit:
                return hit
    elif isinstance(value, list):
        for i, v in enumerate(value):
            hit = _find_duplicate(v, f"{path}[{i}]")
            if hit:
                return hit
    return None


def load_ruleset(path: Path) -> Ruleset:
    """Load and structurally validate the ruleset at ``path``.

    Raises:
        RulesetError: the file is unreadable, is not valid JSON, or breaks a
            structural rule. The message names the path and the field.
    """
    path = Path(path)
    r = _Reader(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_pairs_hook)
    except OSError as exc:
        raise RulesetError(f"{path}: cannot read file ({exc})") from exc
    except ValueError as exc:  # includes JSONDecodeError and bad UTF-8
        raise RulesetError(f"{path}: invalid JSON ({exc})") from exc

    dup = _find_duplicate(data, "ruleset")
    if dup is not None:
        raise r.err(dup[0], f"duplicate key {dup[1]!r}")

    top = r.obj(data, "ruleset", ("sheet", "inputs", "policies", "checks"))
    sheet = r.text(top["sheet"], "sheet")
    inputs = tuple(
        _parse_input(r, raw, i) for i, raw in enumerate(r.items(top["inputs"], "inputs", nonempty=True))
    )
    policies = tuple(_parse_policy(r, raw, i) for i, raw in enumerate(r.items(top["policies"], "policies")))
    checks = tuple(_parse_check(r, raw, i) for i, raw in enumerate(r.items(top["checks"], "checks")))

    seen_cells: set[str] = set()
    for i, spec in enumerate(inputs):
        if spec.cell in seen_cells:
            raise r.err(f"inputs[{i}].cell", f"duplicate input cell {spec.cell}")
        seen_cells.add(spec.cell)
    minimized = [i for i, spec in enumerate(inputs) if spec.minimize]
    if len(minimized) != 1:
        raise r.err("inputs", f"exactly one input must have minimize true, found {len(minimized)}")

    seen_ids: set[str] = set()
    for field, group in (("policies", policies), ("checks", checks)):
        for i, item in enumerate(group):
            if item.id in seen_ids:
                raise r.err(f"{field}[{i}].id", f"duplicate id {item.id!r}")
            seen_ids.add(item.id)
    return Ruleset(sheet, inputs, policies, checks)


def validate_ruleset(rs: Ruleset, wb: LoadedWorkbook) -> list[InputIssue]:
    """Check the mapped input cells against ``wb``. An empty list means valid.

    Issues come in declared input order. The literal is not compared with
    ``min`` and ``max``: the symbolic input replaces it, and the bounds define
    the domain.
    """
    if rs.sheet != wb.sheet:
        return [InputIssue(None, f"ruleset sheet {rs.sheet!r} does not match workbook sheet {wb.sheet!r}")]
    issues: list[InputIssue] = []
    for spec in rs.inputs:
        data = wb.cells.get(spec.cell)
        if data is None:
            issues.append(InputIssue(spec.cell, "missing or blank mapped input"))
            continue
        if data.formula is not None:
            issues.append(InputIssue(spec.cell, f"mapped input holds a formula ({data.formula})"))
            continue
        lit = data.literal
        if spec.kind == "int":
            if not (isinstance(lit, Fraction) and lit.denominator == 1):
                issues.append(
                    InputIssue(spec.cell, f"int input must be a whole-number literal, found {_describe(lit)}")
                )
        elif not isinstance(lit, bool):
            issues.append(
                InputIssue(spec.cell, f"bool input must be a TRUE or FALSE literal, found {_describe(lit)}")
            )
    return issues


def _describe(lit: object) -> str:
    if isinstance(lit, bool):
        return "a Boolean"
    if isinstance(lit, Fraction):
        return f"the number {lit.numerator}" if lit.denominator == 1 else f"the non-integer {float(lit)}"
    if isinstance(lit, str):
        return f"text {lit!r}"
    if lit is None:
        return "no value"
    return f"an error value {getattr(lit, 'code', lit)}"
