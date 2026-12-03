"""Cell dependency graph and per-target cones.

``build_graph`` records, for each formula cell, the cells its AST references.
``cone_of`` answers, for one target, which cells it depends on (dependencies
first) and whether the cone can be checked. Only the cone is examined, so an
unsupported or circular cell elsewhere in the sheet never affects a target
whose cone does not contain it.

Conventions
-----------
* Cell order tie-break: cells are compared by ``(row, column)``, not by text,
  so ``B9`` precedes ``B10``.
* Mapped input cells and literal cells are leaves. An input cell is never
  expanded, even if it holds a formula. Verifying that an input is a literal
  of its declared type is the ruleset validator's job, not this module's.
* ``order`` is a topological order of the cone's strongly connected
  components, dependencies first. Ties between ready components are broken by
  the smallest ``(row, column)`` cell in the component. Cells of a cycle stay
  in ``order`` as one contiguous run in ``(row, column)`` order. A cone with a
  cycle is not checkable, so downstream code must not compile it.
* Unsupported cells stay in ``order`` as leaves (their AST has no references).
* An ordinary absent referenced cell (not a mapped input, not the target)
  counts as 0 in Excel arithmetic. It is not in ``order`` and not a blocker.
  It is listed in ``ConeReport.empty`` only, and the compiler treats it as
  the constant 0.
* An absent mapped input, or an absent target cell, is a blocker. It stays in
  ``order`` as a leaf, is listed in ``ConeReport.absent`` and never in
  ``empty``. A blank input must not silently shrink the declared domain.
* ``missing`` lists cone cells (other than mapped inputs) whose literal is
  text or an Excel error value. The rule is conservative: every reference to
  such a cell in the cone blocks the check, even if the reference sits in an
  IF branch that is never taken, because a cone does not know how a cell is
  used. Boolean and numeric literals are fine.
"""

from __future__ import annotations

import heapq
import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping

from .formula_parser import (
    Binary,
    BoolLit,
    Call,
    Node,
    Num,
    Ref,
    Unary,
    Unsupported,
    parse_formula,
)
from .workbook import CellData, ErrorValue, LoadedWorkbook

__all__ = ["ConeReport", "DepGraph", "build_graph", "cone_of", "cell_key", "parse_workbook"]

_CELL_RE = re.compile(r"^([A-Z]+)([0-9]+)$")


def cell_key(ref: str) -> tuple[int, int]:
    """Sort key ``(row, column)`` for a normalized reference such as ``B10``."""
    m = _CELL_RE.match(ref)
    if not m:
        raise ValueError(f"not a normalized cell reference: {ref!r}")
    col = 0
    for ch in m.group(1):
        col = col * 26 + (ord(ch) - 64)
    return int(m.group(2)), col


@dataclass(frozen=True)
class DepGraph:
    """Direct references of every parsed formula cell.

    ``deps`` maps each formula cell to its sorted, de-duplicated references.
    ``unsupported`` maps formula cells with an unsupported AST to a reason.
    ``cells`` is the workbook's cell table, used for literal classification.
    """

    deps: Mapping[str, tuple[str, ...]]
    unsupported: Mapping[str, str]
    cells: Mapping[str, CellData]


@dataclass(frozen=True)
class ConeReport:
    """What a target depends on, and whether the cone is checkable.

    ``order``: cone cells, dependencies first (excludes ``empty`` cells).
    ``unsupported``: ``(cell, reason)`` pairs for unsupported formulas.
    ``cycles``: strongly connected groups of cells, each in (row, col) order.
    ``missing``: text or error literal cells referenced in the cone. Any such
    reference blocks, even in an untaken IF branch.
    ``empty``: ordinary absent cells that are neither mapped inputs nor the
    target. They count as 0, are not in ``order`` and do not block.
    ``absent``: mapped input cells or the target cell that do not exist in the
    workbook. They are in ``order`` as leaves, never in ``empty``, and block.
    """

    target: str
    order: tuple[str, ...]
    unsupported: tuple[tuple[str, str], ...]
    cycles: tuple[tuple[str, ...], ...]
    missing: tuple[str, ...]
    empty: tuple[str, ...] = field(default=())
    absent: tuple[str, ...] = field(default=())

    @property
    def checkable(self) -> bool:
        """True iff there is no unsupported, cyclic, missing or absent cell."""
        return not (self.unsupported or self.cycles or self.missing or self.absent)

    @property
    def first_blocker(self) -> str | None:
        """First cell in ``order`` that is absent, unsupported, in a cycle or
        missing. None if checkable. Deterministic, since ``order`` is."""
        blocked = {c for c, _ in self.unsupported} | set(self.missing) | set(self.absent)
        for cyc in self.cycles:
            blocked.update(cyc)
        for ref in self.order:
            if ref in blocked:
                return ref
        return None


def parse_workbook(wb: LoadedWorkbook) -> dict[str, Node]:
    """Parse every formula cell of ``wb`` with ``parse_formula``.

    Returns a mapping from cell reference to AST. Never raises, because
    ``parse_formula`` returns ``Unsupported`` nodes instead.
    """
    return {
        ref: parse_formula(cell.formula, wb.sheet)
        for ref, cell in wb.cells.items()
        if cell.formula is not None
    }


def _refs(node: Node) -> set[str]:
    """Collect referenced cells of a supported AST, iteratively."""
    found: set[str] = set()
    stack: list[Node] = [node]
    while stack:
        n = stack.pop()
        if isinstance(n, Ref):
            found.add(n.cell)
        elif isinstance(n, Unary):
            stack.append(n.operand)
        elif isinstance(n, Binary):
            stack.extend((n.left, n.right))
        elif isinstance(n, Call):
            stack.extend(n.args)
        # Num, BoolLit, Unsupported: no references
    return found


def build_graph(wb: LoadedWorkbook, asts: Mapping[str, Node]) -> DepGraph:
    """Build the dependency graph from parsed formulas.

    A formula cell of ``wb`` that is absent from ``asts`` is recorded as
    unsupported ("formula was not parsed").
    """
    deps: dict[str, tuple[str, ...]] = {}
    unsupported: dict[str, str] = {}
    formula_cells = {r for r, c in wb.cells.items() if c.formula is not None}
    for ref in sorted(formula_cells | set(asts), key=cell_key):
        node = asts.get(ref)
        if node is None:
            deps[ref] = ()
            unsupported[ref] = "formula was not parsed"
        elif isinstance(node, Unsupported):
            deps[ref] = ()
            unsupported[ref] = f"{node.reason} (offending text: {node.text!r})"
        else:
            deps[ref] = tuple(sorted(_refs(node), key=cell_key))
    return DepGraph(MappingProxyType(deps), MappingProxyType(unsupported), wb.cells)


def _sccs(nodes: list[str], edges: Mapping[str, tuple[str, ...]]) -> list[list[str]]:
    """Iterative Tarjan. Returns components, each as a list of cells."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    comps: list[list[str]] = []
    counter = 0
    for root in nodes:
        if root in index:
            continue
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        work: list[tuple[str, int]] = [(root, 0)]
        while work:
            v, i = work.pop()
            succ = edges.get(v, ())
            if i < len(succ):
                work.append((v, i + 1))
                w = succ[i]
                if w not in index:
                    index[w] = low[w] = counter
                    counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    work.append((w, 0))
                elif w in on_stack:
                    low[v] = min(low[v], index[w])
            else:
                if low[v] == index[v]:
                    comp: list[str] = []
                    while True:
                        w = stack.pop()
                        on_stack.discard(w)
                        comp.append(w)
                        if w == v:
                            break
                    comps.append(comp)
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[v])
    return comps


def cone_of(graph: DepGraph, target: str, input_cells: frozenset[str]) -> ConeReport:
    """Compute the cone of ``target``.

    Walks only from ``target``. Cells in ``input_cells`` and cells without a
    formula are leaves. See the module docstring for ordering, cycle, empty
    and missing conventions.
    """
    # 1. Reachable cells. Only formula cells that are not inputs are expanded.
    seen: set[str] = {target}
    todo = [target]
    edges: dict[str, tuple[str, ...]] = {}
    while todo:
        v = todo.pop()
        if v in input_cells or v not in graph.deps:
            continue
        edges[v] = graph.deps[v]
        for w in graph.deps[v]:
            if w not in seen:
                seen.add(w)
                todo.append(w)

    gone = {c for c in seen if c not in graph.cells and c not in graph.deps}
    absent = tuple(
        sorted((c for c in gone if c in input_cells or c == target), key=cell_key)
    )
    empty = tuple(sorted(gone.difference(absent), key=cell_key))
    empty_set = set(empty)
    present = sorted((c for c in seen if c not in empty_set), key=cell_key)
    edges = {v: tuple(w for w in ws if w not in empty_set) for v, ws in edges.items()}

    # 2. Strongly connected components and cycles.
    comps = [sorted(c, key=cell_key) for c in _sccs(present, edges)]
    comp_of = {cell: i for i, comp in enumerate(comps) for cell in comp}
    cycles = tuple(
        tuple(c)
        for c in sorted(comps, key=lambda c: cell_key(c[0]))
        if len(c) > 1 or c[0] in edges.get(c[0], ())
    )

    # 3. Topological order of components (Kahn, smallest cell first).
    users: dict[int, set[int]] = {i: set() for i in range(len(comps))}
    waiting = [0] * len(comps)
    for v, ws in edges.items():
        for w in ws:
            a, b = comp_of[v], comp_of[w]
            if a != b and a not in users[b]:
                users[b].add(a)
                waiting[a] += 1
    heap = [(cell_key(comps[i][0]), i) for i in range(len(comps)) if waiting[i] == 0]
    heapq.heapify(heap)
    order: list[str] = []
    while heap:
        _, i = heapq.heappop(heap)
        order.extend(comps[i])
        for u in users[i]:
            waiting[u] -= 1
            if waiting[u] == 0:
                heapq.heappush(heap, (cell_key(comps[u][0]), u))

    # 4. Unsupported and missing cells inside the cone.
    unsupported = tuple(
        (c, graph.unsupported[c])
        for c in sorted(present, key=cell_key)
        if c in graph.unsupported and c not in input_cells
    )
    missing = tuple(
        c
        for c in sorted(present, key=cell_key)
        if c not in input_cells
        and c not in graph.deps
        and c in graph.cells
        and isinstance(graph.cells[c].literal, (str, ErrorValue))
    )
    return ConeReport(target, tuple(order), unsupported, cycles, missing, empty, absent)
