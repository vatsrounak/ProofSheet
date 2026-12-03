"""Load a single worksheet of an .xlsx file as an immutable snapshot.

The snapshot holds, for every non-empty cell, the formula text, the literal
value, and the cached (last calculated) value. Numbers are converted to exact
``Fraction`` values from their decimal text, never through binary float
arithmetic. The SHA-256 of the file bytes identifies the workbook revision.
The source file is only read, never modified.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

import openpyxl
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

__all__ = [
    "CellData",
    "ErrorValue",
    "LoadedWorkbook",
    "WorkbookError",
    "load_workbook_snapshot",
]


class WorkbookError(ValueError):
    """The workbook file or sheet cannot be loaded. The message names the path."""


@dataclass(frozen=True)
class ErrorValue:
    """An Excel error value stored in a cell, for example ``#DIV/0!``."""

    code: str


@dataclass(frozen=True)
class CellData:
    """One non-empty cell.

    ``formula`` is the text starting with ``=`` for formula cells, else None.
    ``literal`` is the stored value of a non-formula cell, else None.
    ``cached`` is the last cached result of the cell, None if absent.
    """

    ref: str
    formula: str | None
    literal: Fraction | bool | str | ErrorValue | None
    cached: Fraction | bool | str | ErrorValue | None


@dataclass(frozen=True)
class LoadedWorkbook:
    """Snapshot of one worksheet: file path, SHA-256 of its bytes, and cells."""

    path: Path
    sha256: str
    sheet: str
    cells: Mapping[str, CellData]


def _convert(value: object, data_type: str) -> Fraction | bool | str | ErrorValue | None:
    """Convert an openpyxl cell value to an exact value."""
    if value is None:
        return None
    if data_type == "e":
        return ErrorValue(str(value))
    if isinstance(value, bool):  # bool is an int subclass: check first
        return value
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, float):
        try:
            return Fraction(repr(value))
        except ValueError:  # inf or nan
            return ErrorValue("#NUM!")
    return str(value)


def _unsupported_formula(value: object) -> str | None:
    """Describe an array or data table formula value, else return None."""
    if isinstance(value, ArrayFormula):
        return f"an array formula (range {value.ref})"
    if isinstance(value, DataTableFormula):
        inputs = ", ".join(
            f"{name}={getattr(value, name)}"
            for name in ("r1", "r2")
            if getattr(value, name, None)
        )
        suffix = f", inputs {inputs}" if inputs else ""
        return f"a data table formula (range {value.ref}{suffix})"
    return None


def _formula_text(value: object) -> str:
    """Return formula text for a plain formula cell value."""
    text = str(value)
    return text if text.startswith("=") else "=" + text


def load_workbook_snapshot(path: Path, sheet: str) -> LoadedWorkbook:
    """Load ``sheet`` of the .xlsx file at ``path``.

    The file is read once. The hash and both openpyxl loads (formulas and
    cached values) use the same bytes.

    Raises:
        WorkbookError: the file is missing, is not a valid .xlsx file, or has
            no sheet named ``sheet``. The message names the path.
    """
    path = Path(path)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        raise WorkbookError(f"{path}: file not found") from None
    except OSError as exc:
        raise WorkbookError(f"{path}: cannot read file ({exc})") from exc

    try:
        wb_f = openpyxl.load_workbook(io.BytesIO(data), data_only=False)
        wb_v = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    except (zipfile.BadZipFile, InvalidFileException, KeyError, OSError, ValueError) as exc:
        raise WorkbookError(f"{path}: not a valid .xlsx file ({exc})") from exc
    except Exception as exc:  # openpyxl raises assorted errors on corrupt XML
        raise WorkbookError(f"{path}: not a valid .xlsx file ({exc})") from exc

    if sheet not in wb_f.sheetnames:
        available = ", ".join(repr(n) for n in wb_f.sheetnames) or "none"
        raise WorkbookError(f"{path}: sheet {sheet!r} not found (available: {available})")

    ws_f = wb_f[sheet]
    ws_v = wb_v[sheet]

    for row in ws_f.iter_rows():
        for cell in row:
            problem = _unsupported_formula(cell.value)
            if problem is not None:
                raise WorkbookError(
                    f"{path}: sheet {sheet!r} cell {cell.coordinate} holds {problem}, "
                    "which is not supported"
                )

    cells: dict[str, CellData] = {}
    for row in ws_f.iter_rows():
        for cell in row:
            if cell.value is None:
                continue
            ref = cell.coordinate
            cached_cell = ws_v[ref]
            cached = _convert(cached_cell.value, cached_cell.data_type)
            if cell.data_type == "f":
                cells[ref] = CellData(ref, _formula_text(cell.value), None, cached)
            else:
                literal = _convert(cell.value, cell.data_type)
                cells[ref] = CellData(ref, None, literal, cached)

    return LoadedWorkbook(
        path=path,
        sha256=hashlib.sha256(data).hexdigest(),
        sheet=sheet,
        cells=MappingProxyType(cells),
    )
