# Design Document: Excel-to-Z3 Compiler (Local Check and Replay)

## Overview

This milestone delivers a local command that reads a real `.xlsx` file, compiles the formulas actually stored in the single `Pricing` worksheet into Z3 terms, and checks pricing policies across a declared input domain. For each violated policy it finds the smallest violating seat count and writes the witness inputs (B4, B5, B6) into a copy of the workbook. LibreOffice Calc recalculates that copy, so a second engine reproduces the witness.

The compiler never hard-codes the demo formulas. Changing a formula in an uploaded workbook changes the verdict when the edit affects the checked policy. Verdicts use the three product terms: **Violation found**, **Verified for the stated inputs**, and **Unable to verify**. Every Unable to verify result carries a reason and, where applicable, the affected cell.

Language: Python 3.12 (per `tech.md`). Backend code lives in `backend/compiler/`, tests in `backend/tests/`, synthetic workbooks in `fixtures/`. Signatures below describe the intended interfaces. No implementation is written in this spec phase.

### Scope

In scope: fixture workbooks, formula parsing, dependency graph, Z3 compilation, policy and division verification, minimal-witness search, workbook replay through LibreOffice, a two-revision price-preservation check, and regression tests.

Out of scope (scheduled in later specs):

- HTTP API (FastAPI endpoints, upload handling)
- Auto-Heal (LLM-generated formula repair; the repaired revision here is a hand-authored fixture)
- React/Vite user interface, workbook grid replay, Logic X-Ray
- MCP server
- OpenAI rule translation (the ruleset is a hand-written JSON file)
- Proof Receipt document and exporting an approved repaired workbook (this milestone records the input workbook hash and SMT-LIB queries in the result JSON only)
- Multiple worksheets, ranges, SUM, ROUND-family functions, lookups

## Fixture Consistency Check

All numbers from the request were recomputed with exact fractions. They are consistent.

| Revision | Witness: 101 seats, annual, referral | Quote (cents) | Effective discount | Gross margin |
|---|---|---|---|---|
| 1 original | raw discount 1500+2000+1000 = 4500 bp | 10000 × (10000−4500)/10000 = 5500 ($55.00) | 4500 bp (45%) | (5500−4884)/5500 = 616/5500 = 11.2% (1120 bp) |
| 2 cap only | MIN(4500, 4000) = 4000 bp | 6000 ($60.00) | 4000 bp (40%) | 1116/6000 = 18.6% (1860 bp) |
| 3 repaired | MAX(6000, 6105) | 6105 ($61.05) | 3895 bp (38.95%) | 1221/6105 = 20.0% (2000 bp) |

Derivation of the repair. A margin of at least `B11` bp requires quote ≥ cost × 10000 / (10000 − B11). With cost 4884 and floor 2000 bp that is 4884 × 10000 / 8000 = 6105 exactly, and 1221/6105 = 0.2 exactly. So the repaired formula is the capped quote with a cost-based price floor:

`B19 = MAX(B8*(10000-MIN(B18,B10))/10000, B9*10000/(10000-B11))`

Price preservation follows from the formula shape. A revision-1 deal that satisfies both policies has raw discount ≤ 4000 bp, so MIN(B18, B10) = B18 and the cap changes nothing. It also has margin ≥ 2000 bp, so its quote is ≥ 6105 and MAX returns the original quote. The price is unchanged. Only deals that violated a policy in revision 1 change price. The solver proves this across the domain instead of relying on this argument (see the `preserve` check).

The only seat counts where policy outcomes change are at the 100/101 boundary. Raw discount at ≤ 100 seats is at most 1500 + 1000 = 2500 bp. At ≥ 101 seats the combinations are annual only (3500), referral only (3000), neither (2000), and both (4500). Only "annual and referral" exceeds the 4000 bp cap, so 101 seats with both flags is the unique smallest violating deal in revisions 1 and 2 (margin).

### Witness-shift fixture (same verdict, different smallest witness)

`pricing_rev1b_threshold150.xlsx` is revision 1 with the volume-discount threshold in B18 moved from 100 to 150 seats: `=IF(B5,1500,0)+IF(B4>150,2000,0)+IF(B6,1000,0)`. B19 is the revision 1 formula. B18 is in the cone of both policies, so this edit affects them.

Recomputed with exact fractions:

| Deal (seats, annual, referral) | Raw discount | Quote (cents) | Discount | Margin | Revision 1 | Revision 1b |
|---|---|---|---|---|---|---|
| 101, TRUE, TRUE | 1500+2000+1000 = 4500 (rev 1); 1500+0+1000 = 2500 (rev 1b) | 5500 (rev 1); 7500 (rev 1b) | 4500 (rev 1); 2500 (rev 1b) | 616/5500 = 1120 bp (rev 1); 2616/7500 = 3488 bp (rev 1b) | both policies violated | both policies hold |
| 150, TRUE, TRUE | same as the 101 row for rev 1b | 7500 | 2500 | 3488 bp | violated | holds |
| 151, TRUE, TRUE | 4500 in both | 5500 | 4500 (45.0%) | 1120 bp (11.2%) | violated | violated |

Other combinations never violate in either revision. Above the threshold, annual only gives 3500 bp (quote 6500, margin 1616/6500 = 2486.15… bp) and referral only gives 3000 bp (quote 7000, margin 2116/7000 = 3022.86… bp). Both are within the 4000 bp cap and above the 2000 bp floor.

Results: revision 1 has the smallest violating deal 101, TRUE, TRUE (unchanged). Revision 1b has 151, TRUE, TRUE. Both policies return Violation found in both revisions, so the verdict is the same while the witness changes. The failing set for each policy is {seats ≥ 101, TRUE, TRUE} in revision 1 (5000 − 101 + 1 = 4900 points) and {seats ≥ 151, TRUE, TRUE} in revision 1b (4850 points). The unsat bound query is `B4 ≤ 100` for revision 1 and `B4 ≤ 150` for revision 1b. The baseline scenario (50, FALSE, FALSE) gives the same cached values as revision 1. B24 is outside both policy cones and still returns Violation found at 250.

### Expected verdict matrix (acceptance baseline)

| Workbook | Discount policy (B20 ≤ B10) | Margin policy (B21 ≥ B11) | Division check (B24) |
|---|---|---|---|
| `pricing_rev1_original.xlsx` | Violation found: 101, TRUE, TRUE | Violation found: 101, TRUE, TRUE | Violation found: 250, FALSE, FALSE |
| `pricing_rev2_cap_only.xlsx` | Verified | Violation found: 101, TRUE, TRUE | Violation found: 250 |
| `pricing_rev3_repaired.xlsx` | Verified | Verified | Violation found: 250 |
| `pricing_rev3_guarded.xlsx` | Verified | Verified | Verified (no reachable division error) |
| `pricing_rev1b_threshold150.xlsx` | Violation found: 151, TRUE, TRUE | Violation found: 151, TRUE, TRUE | Violation found: 250, FALSE, FALSE |

## Architecture

```mermaid
graph TD
    CLI[cli.py: verify / preserve / replay] --> RS[ruleset.py: load + validate JSON]
    CLI --> WB[workbook.py: load formulas, cached values, SHA-256]
    WB --> FP[formula_parser.py: tokens to AST]
    FP --> DG[depgraph.py: cone, cycles, unsupported cells]
    DG --> ZC[z3_compile.py: AST to Z3 Term value+defined]
    RS --> VF[verify.py: domain, policy, division, preserve]
    ZC --> VF
    VF --> SOL[(Z3 Solver, 3 s timeout)]
    VF --> RES[Result model + SMT-LIB text]
    RES --> RP[replay.py: write witness copy, LibreOffice recalc, compare]
    RP --> LO[(soffice headless)]
    RES --> DSP[display.py: cents, bp, percent formatting]
    DSP --> CLI
```

Data flow per check: load workbook, parse every formula cell, build the dependency cone for the check's target cell, reject the check as Unable to verify if the cone has an unsupported construct or a cycle, compile the cone to Z3, assert the domain, then query.

Design decisions:

| Decision | Choice | Reason |
|---|---|---|
| Numeric sort | Z3 `Real` with exact rational literals; `Int` only for the seat input, converted with `ToReal` | Matches `z3-safety.md`. No floating point anywhere in Z3. |
| Literal parsing | `fractions.Fraction` built from the decimal text of the cell value, never from a float | Preserves exact witness values. |
| Division | Compile each expression to a `Term(value, defined)` pair | Z3 real division is total, so Excel `#DIV/0!` must be tracked explicitly. |
| IF | Branch-aware definedness | Only the taken branch's errors count, as in Excel. MIN and MAX evaluate all arguments. |
| Minimal witness | Binary search on a monotone bound, not Z3 `Optimize` | "A violation exists with seats ≤ m" is monotone in m. Each query is plain satisfiability with a 3 s timeout, and the unsat bound query doubles as minimality evidence. |
| Rounding | None in this milestone | See Rounding and Numeric Agreement. |
| Policy thresholds | Cell references (B10, B11) | The user confirms cell, comparison, and threshold. Editing the threshold cell changes the verdict. |
| Replay engine | LibreOffice Calc headless conversion | Independent calculation engine. |

## Workbook Layout (Pricing sheet)

| Cell | Role | Content |
|---|---|---|
| B4 | input, whole seats | literal; domain 1 to 5000 |
| B5 | input, annual billing | literal Boolean |
| B6 | input, referral | literal Boolean |
| B8 | list price, cents | literal 10000 |
| B9 | cost per seat, cents | literal 4884 |
| B10 | discount cap, bp | literal 4000 |
| B11 | margin floor, bp | literal 2000 |
| B18 | total discount, bp | `=IF(B5,1500,0)+IF(B4>100,2000,0)+IF(B6,1000,0)` |
| B19 | quoted price per seat, cents | revision-specific, see below |
| B20 | effective discount, bp | `=(B8-B19)*10000/B8` |
| B21 | gross margin, bp | `=(B19-B9)*10000/B19` |
| B22 | total price, cents | `=B19*B4` |
| B24 | division check | `=100/(B4-250)`; guarded variant `=IF(B4=250,0,100/(B4-250))` |

B19 per revision:

- Revision 1: `=B8*(10000-B18)/10000`
- Revision 2: `=B8*(10000-MIN(B18,B10))/10000`
- Revision 3: `=MAX(B8*(10000-MIN(B18,B10))/10000,B9*10000/(10000-B11))`

B20 and B21 are computed from the actual quote B19, not from B18, so a repair that changes B19 flows into both policy targets. Column A holds text labels. Rows not listed are empty. The saved baseline scenario is B4=50, B5=FALSE, B6=FALSE, which gives cached values B18=0, B19=10000, B20=0, B21=5116, B22=500000, B24=−0.5.

B8 to B11 are supported literal cells and are treated as constants. Only cells named as inputs in the ruleset are symbolic. Mapped inputs must hold literals in the workbook. If one holds a formula the check returns Unable to verify.

### Additional fixtures for negative cases

| File | Difference from revision 3 | Purpose |
|---|---|---|
| `pricing_rev3_guarded.xlsx` | B24 guarded | no reachable division error |
| `pricing_unsupported.xlsx` | B19 wrapped in `ROUND(...,0)` | unsupported function in the policy cone |
| `pricing_circular.xlsx` | B18 additionally adds `B19*0` | cycle B18 → B19 → B18 |
| `pricing_rev1b_threshold150.xlsx` | Revision 1 with B18 using `B4>150` instead of `B4>100` | same verdict, different smallest witness (edit sensitivity) |

## Ruleset File (`fixtures/pricing_ruleset.json`)

A hand-written JSON file stands in for the LLM-translated, user-confirmed rule of later specs.

```python
@dataclass(frozen=True)
class InputSpec:
    cell: str                       # "B4"
    kind: Literal["int", "bool"]
    min: int | None                 # int only
    max: int | None                 # int only
    minimize: bool                  # exactly one input is the minimized input (B4)

@dataclass(frozen=True)
class PolicySpec:
    id: str                         # "discount_cap"
    description: str
    target: str                     # "B20"
    comparison: Literal["<=", ">=", "<", ">", "="]
    threshold: str                  # validated cell address or integer literal text

    @property
    def threshold_cell(self) -> str | None: ...

    @property
    def threshold_value(self) -> int | None: ...

@dataclass(frozen=True)
class CheckSpec:
    id: str                         # "no_div_error_B24"
    kind: Literal["defined"]
    target: str                     # "B24": must be defined across the domain

@dataclass(frozen=True)
class Ruleset:
    sheet: str                      # "Pricing"
    inputs: tuple[InputSpec, ...]
    policies: tuple[PolicySpec, ...]
    checks: tuple[CheckSpec, ...]

    @property
    def minimized_input(self) -> InputSpec: ...   # the one input with minimize true
```

The types are frozen dataclasses with tuple fields, so a loaded ruleset is immutable. A validated `InputSpec` has the attributes `cell`, `kind`, `min`, and `max`, so it satisfies the compiler's attribute-based `InputSpecLike` and can be passed directly to `compile_cone` and `domain_constraints`.

Policies: `discount_cap` is `B20 <= B10`. `margin_floor` is `B21 >= B11`. Check: `no_div_error_B24` targets `B24`. Because the thresholds are cell references, editing B10 or B11 in an uploaded workbook changes the result.

## Components and Interfaces

### Component 1: workbook.py

**Purpose**: Load a workbook twice with openpyxl, once for formulas and once for cached values, and compute the file's SHA-256.

```python
@dataclass(frozen=True)
class CellData:
    ref: str                         # "B19"
    formula: str | None              # text starting with "=", or None
    literal: Fraction | bool | str | None   # for non-formula cells
    cached: Fraction | bool | str | ErrorValue | None   # last cached result, None if absent

@dataclass(frozen=True)
class LoadedWorkbook:
    path: Path
    sha256: str
    sheet: str
    cells: Mapping[str, CellData]

def load_workbook_snapshot(path: Path, sheet: str) -> LoadedWorkbook: ...
```

**Responsibilities**:
- Fail with a clear error if the sheet is missing or the file is not a valid `.xlsx`.
- Convert numeric cell values to `Fraction` through their shortest decimal text (`repr` of the openpyxl value), not through binary float arithmetic.
- Hash the raw bytes. The hash identifies the workbook revision in every result.
- Never modify the source file.

### Component 2: formula_parser.py

**Purpose**: Turn a formula string into an AST using openpyxl's tokenizer and a precedence-climbing parser.

```python
Node = Num | BoolLit | Ref | Unary | Binary | Call | Unsupported

@dataclass(frozen=True)
class Num:      value: Fraction
class BoolLit:  value: bool
class Ref:      cell: str                     # normalized, "$" removed, same-sheet prefix removed
class Unary:    op: Literal["-", "+"]; operand: Node
class Binary:   op: Literal["+","-","*","/","=","<>","<","<=",">",">="]; left: Node; right: Node
class Call:     name: Literal["IF","MIN","MAX"]; args: tuple[Node, ...]
class Unsupported: text: str; reason: str     # function, range, other-sheet ref, ^, %, &, strings, etc.

def parse_formula(formula: str, sheet: str) -> Node: ...
```

Supported grammar (milestone): numeric and Boolean literals, same-sheet single-cell references (`B4`, `$B$4`, `Pricing!B4`), unary minus and plus, `+ - * /`, comparisons, parentheses, and the functions IF (2 or 3 arguments), MIN, MAX (one or more arguments, each a single value). Operator precedence follows Excel: unary sign, then `* /`, then `+ -`, then comparisons, all left-associative. Anything else parses to an `Unsupported` node that records the offending text. The parser does not raise on unsupported input, so one bad cell only affects checks whose cone contains it. An IF with two arguments returns FALSE when the condition is false, as in Excel.

### Component 3: depgraph.py

**Purpose**: Build the cell dependency graph and answer, for a target, which cells it depends on and whether the cone is checkable.

```python
@dataclass(frozen=True)
class ConeReport:
    target: str
    order: tuple[str, ...]            # dependencies first, deterministic topological order; ties by (row, column)
    unsupported: tuple[tuple[str, str], ...]   # (cell, reason)
    cycles: tuple[tuple[str, ...], ...]        # each cycle lists its cells in (row, column) order
    missing: tuple[str, ...]          # referenced cells holding a text or Excel-error literal
    empty: tuple[str, ...] = ()       # absent ordinary dependencies, compiled as 0
    absent: tuple[str, ...] = ()      # absent mapped inputs or an absent target: blockers
    # checkable: True iff unsupported, cycles, missing and absent are all empty
    # first_blocker: first cell in order that is absent, unsupported, in a cycle, or missing; None if checkable

def build_graph(wb: LoadedWorkbook, asts: Mapping[str, Node]) -> DepGraph: ...
def cone_of(graph: DepGraph, target: str, input_cells: frozenset[str]) -> ConeReport: ...
```

**Responsibilities**:
- Walk only the cone of the target. Cells outside it never block the check (independent checks still run).
- Stop at mapped input cells and at literal cells.
- Detect cycles with strongly connected components, restricted to the cone.
- Report the first affected cell through `first_blocker`, which supplies the affected cell for Unable to verify reasons.
- An absent (blank) referenced cell that is not a mapped input and not the target counts as 0 in supported arithmetic, as in Excel. It is listed in `empty`, is not in `order`, and does not block.
- An absent mapped input is a blocker. It stays in `order` as a leaf, is listed in `absent`, and is excluded from `empty`. Treating it as 0 would shrink the declared Domain.
- An absent check target is a blocker: `order` is `(target,)` and `absent` is `(target,)`.
- Conservative literal rule: any referenced text or Excel-error literal in the cone is listed in `missing` and blocks the check, even if it is not used in arithmetic or sits in an IF branch that is never taken. The result is Unable to verify, never a false pass. Precise use-sensitive handling is deferred.
- Mapped inputs are never expanded, even if they hold a formula. Ruleset validation (Component 5, task 5.1) rejects that case before policy verification.

### Component 4: z3_compile.py

**Purpose**: Compile the cone into Z3 expressions with explicit definedness.

```python
@dataclass(frozen=True)
class Term:
    value: z3.ExprRef         # Real or Bool
    defined: z3.BoolRef       # TRUE when no Excel error occurs on the active path
    sort: Literal["num", "bool"]

@dataclass
class Compiled:
    solver_assertions: list[z3.BoolRef]   # cell definitions: cell__{namespace}__{ref} == value, def__{namespace}__{ref} == defined
    cells: dict[str, Term]                # per-cell Terms (value symbol, definedness symbol)
    inputs: dict[str, z3.ExprRef]         # Int and Bool constants for B4, B5, B6, shared across namespaces

def compile_cone(wb: LoadedWorkbook, asts: Mapping[str, Node], cone: ConeReport,
                 inputs: Sequence[InputSpec], *, namespace: str) -> Compiled: ...
def domain_constraints(inputs: Sequence[InputSpec], compiled: Compiled) -> list[z3.BoolRef]: ...
def evaluate_at(compiled: Compiled, target: str, input_values: Mapping[str, int | bool]) -> Fraction | bool | None: ...
```

`namespace` is a required, keyword-only, nonempty string. Omitting it or passing an empty string raises an error, so two compilations can never silently share cell symbols.

Naming scheme:
- Formula-cell value symbol: `cell__{namespace}__{ref}` (for example `cell__rev1__B19`).
- Formula-cell definedness symbol: `def__{namespace}__{ref}` (for example `def__rev1__B19`).
- Mapped input symbols (`B4`, `B5`, `B6`) carry no namespace. Two compilations over the same inputs therefore share them, which is what lets the preservation check compare two revisions at the same deal.

`evaluate_at` returns the exact value of one compiled cell at the given input values when the cell is defined, and None when it is undefined. It validates the values before evaluating: the keys must be exactly the declared input cells (no missing and no extra keys), an `int` input must hold a Python `int` that is not a `bool`, a `bool` input must hold a Python `bool` (an `int` such as 1 is rejected), and an `int` input must lie within its declared bounds. A violation raises an error and no evaluation happens.

Compilation rules:

| Construct | Value | Defined |
|---|---|---|
| Number literal | `RealVal(Fraction)` | true |
| TRUE / FALSE | Bool constant | true |
| Input cell (int) | `ToReal(Int const)` | true |
| Input cell (bool) | Bool const | true |
| Other literal cell | constant of its exact value | true |
| Formula cell | fresh Real/Bool const `cell__{namespace}__{ref}`, asserted equal to its expression; `def__{namespace}__{ref}` asserted equal to its definedness | `def__{namespace}__{ref}` |
| Unary `+a` | operand unchanged: same value, same sort (a Bool stays Bool), same definedness | `da` |
| Unary `-a` | numeric negation (a Bool operand coerces to 1 or 0); result sort is `num` | `da` |
| `a + b`, `a - b`, `a * b` | arithmetic on Reals (Bool operands coerce to 1 or 0) | `da ∧ db` |
| `a / b` | `a / b` | `da ∧ db ∧ b ≠ 0` |
| Comparison | Real comparison, Bool result; Bool vs number is unsupported | `da ∧ db` |
| `IF(c, t, e)` | `If(c, t, e)`; a numeric condition is coerced as `≠ 0` | `dc ∧ If(c, dt, de)` |
| `MIN(a,b,…)`, `MAX(a,b,…)` | nested `If` | conjunction of all argument definedness |

Using fresh named constants per cell keeps the SMT-LIB output readable and lets the model give a value for every cell on the witness path. A cell is "defined across the domain" when its `def__{namespace}__{ref}` symbol holds for every domain point. The `namespace` argument separates the cells of each compiled workbook so the preservation check can compile two revisions over shared input symbols.

### Component 5: ruleset.py

```python
def load_ruleset(path: Path) -> Ruleset: ...
def validate_ruleset(rs: Ruleset, wb: LoadedWorkbook) -> list[InputIssue]: ...   # empty list means valid

class RulesetError(ValueError): ...   # raised by load_ruleset; the message names the path and the field

@dataclass(frozen=True)
class InputIssue:
    cell: str | None     # None for a sheet mismatch
    reason: str
    # str(issue) is "B4: reason", or the reason alone when cell is None
```

`load_ruleset` raises `RulesetError` for structural problems, including unreadable files, invalid JSON, duplicate JSON keys, unknown or missing fields, and invalid field values. It requires exactly one minimized integer input and integer bounds for each integer input. Errors identify the ruleset file, the reason, and the offending field where applicable. The loader validates cell addresses against the Excel grid and checks row length before converting the row number.

The loader validates threshold text and stores it as a string. An integer literal may have a leading minus sign and up to 18 decimal digits. Leading zeros are rejected. The verifier reads `policy.threshold_cell` for a cell reference or `policy.threshold_value` for the exact integer. A zero threshold is valid, so use `is not None` to distinguish it from an absent literal.

A sheet mismatch between the ruleset and the workbook produces exactly one issue with `cell=None`, and no cell checks run. The verifier (Component 6, step (a) of the check driver) turns the first issue into Unable to verify, using `issue.cell` as the affected cell (None for a sheet mismatch) and `issue.reason` as the reason.

`validate_ruleset` checks mapped inputs against the workbook snapshot. Missing or blank inputs, formula-valued inputs, and literals of the wrong declared type each produce an `InputIssue`. An integer input requires a whole-number literal and a Boolean input requires a Boolean literal. The verifier runs these checks before building cones or querying Z3. Structurally valid bounds with `min > max` reach the verifier, which reports Unable to verify with reason "empty domain".

### Component 6: verify.py

```python
Verdict = Literal["Violation found", "Verified for the stated inputs", "Unable to verify"]

@dataclass(frozen=True)
class Witness:
    inputs: dict[str, int | bool]         # {"B4": 101, "B5": True, "B6": True}
    cells: dict[str, Fraction | bool | None]   # exact values on the witness, None means error
    violation_kind: Literal["policy_false", "target_undefined", "quote_changed", "quote_undefined"]   # target_undefined when the target or threshold is undefined at this witness, else policy_false; computed from this witness's own cell definedness. quote_changed and quote_undefined are used only by verify_preserved
    undefined_cell: str | None            # target or threshold cell undefined at the witness (target first); for quote_undefined, the quote cell; None for policy_false and quote_changed
    minimal: bool                         # True only when the below-witness query was proven unsat (or the witness is at the domain minimum)
    minimality_reason: str | None         # set when minimal is False: the query name and the solver's reason_unknown(), read before that query's scope was popped
    smtlib_witness: str                   # Witness_Query, rendered from the saved input values and the compiled assertions (cell definitions, domain, violation, one equality per input). Built as text, not captured from a successful check. Replays as sat
    smtlib_below: str | None              # Below_Witness_Query: cell definitions, domain, violation, and minimized input <= witness-1; captured after its check and before its pop; replays as unsat. None when minimal is False or the witness is at the domain minimum
    baseline_quote: Fraction | None = None    # preservation only (None for policy checks); exact baseline quote at the witness, always defined because only baseline-compliant deals can violate
    candidate_quote: Fraction | None = None   # preservation only; exact candidate quote at the witness. None means the candidate quote is undefined (an Excel error)

@dataclass(frozen=True)
class SavedSat:
    inputs: dict[str, int | bool]         # exact input values read from the model of the first sat query (seats, annual, referral)
    cells: dict[str, Fraction | bool | None]   # exact cone cell values from that same model
    # Saved immediately after the first violation query returns sat, before any other query runs.
    # Never mutated afterwards. It is the fallback witness whenever a later query returns unknown.

@dataclass(frozen=True)
class CheckResult:
    check_id: str
    verdict: Verdict
    workbook_sha256: str
    workbook_name: str
    rule_text: str                        # e.g. "B20 <= B10" or "B24 is defined"
    domain_text: str                      # "B4 in [1, 5000]; B5 in {FALSE, TRUE}; B6 in {FALSE, TRUE}"
    timeout_ms: int                       # per-query timeout, recorded separately from SMT-LIB
    witness: Witness | None
    reason: str | None                    # required when verdict is Unable to verify
    affected_cell: str | None
    smtlib_proof: str | None              # for Verified: the unsat query
    warnings: tuple[str, ...] = ()        # for example cached value differs from recomputed value
    baseline_sha256: str | None = None    # preservation only (None for policy checks)
    baseline_name: str | None = None      # preservation only (None for policy checks)

def verify_policy(wb, ruleset, policy, solver_factory=default_solver) -> CheckResult: ...
def verify_defined(wb, ruleset, check, solver_factory=default_solver) -> CheckResult: ...
def verify_preserved(base_wb, cand_wb, ruleset, target_cell="B19", solver_factory=default_solver,
                     *, base_namespace="base", cand_namespace="cand") -> CheckResult: ...
def verify_all(wb, ruleset, solver_factory=default_solver) -> list[CheckResult]: ...
```

For a preservation result, `baseline_name` and `baseline_sha256` identify the baseline workbook, and `workbook_name` and `workbook_sha256` identify the candidate. All four are set on every preservation verdict, including Unable to verify. `baseline_name` and `baseline_sha256` are None on policy and definedness results. Per-cell witness values for preservation are keyed `baseline!<cell>` and `candidate!<cell>`. For an undefined candidate quote, the witness has `candidate_quote` None, `violation_kind` `quote_undefined`, and `undefined_cell` set to the quote cell.

`verify_preserved` raises `ValueError` before workbook validation or compilation if either namespace is invalid or the two namespaces are equal. Distinct valid namespaces keep the formula symbols for the two revisions separate.

`solver_factory` is a seam. Production code returns a `z3.Solver` with `timeout=3000`. Tests inject a solver that returns `unknown` to exercise that path.

### Component 7: replay.py

Replay is two separate steps that run after the verdict is computed: (1) evaluate the report cells at the witness inputs with the compiler, (2) compare each available evaluation with Calc. The report cells are B18, B19, B20, B21, B22, and B24.

```python
REPORT_CELLS = ("B18", "B19", "B20", "B21", "B22", "B24")

@dataclass(frozen=True)
class CellEvaluation:
    cell: str
    status: Literal["available", "unavailable"]
    value: Fraction | bool | None         # exact value when available and defined, else None
    defined: bool | None                  # True or False when available (False = an evaluated Excel error, value None); None when unavailable
    reason: str | None                    # non-empty when unavailable (unsupported, circular, ...); None when available

@dataclass(frozen=True)
class CellComparison:
    cell: str
    evaluation: CellEvaluation | None     # None only when the cell was not evaluated
    calc_value: Fraction | bool | str | ErrorValue | None   # None = no stored value or Calc unavailable
    outcome: Literal["match", "mismatch", "z3_unavailable", "calc_unavailable"]
    in_policy_cone: bool                  # cell is in the caller's policy_cone
    reason: str | None                    # non-empty for mismatch, z3_unavailable, calc_unavailable; None for match

@dataclass(frozen=True)
class ReplayResult:
    witness_path: Path                    # workbook copy with witness inputs
    recalculated_path: Path | None        # LibreOffice output; None when Calc was unavailable
    calc_unavailable_reason: str | None   # why Calc results could not be read; None when they were read
    compared: dict[str, CellComparison]   # exactly one entry per REPORT_CELLS cell, in that order
    unavailable: tuple[str, ...]          # cells with z3_unavailable or calc_unavailable, in REPORT_CELLS order
    mismatches: tuple[str, ...]           # cells with outcome mismatch, in REPORT_CELLS order
    cone_mismatches: tuple[str, ...]      # mismatches with in_policy_cone = True, in REPORT_CELLS order: compiler fault

def evaluate_at_witness(wb: LoadedWorkbook, asts: Mapping[str, Node], inputs: Mapping[str, int | bool],
                        cells: Sequence[str] = REPORT_CELLS, *, ruleset: Ruleset) -> dict[str, CellEvaluation]: ...
def write_witness_copy(src: Path, sheet: str, witness_or_inputs: Witness | Mapping[str, int | bool],
                       dest: Path, *, overwrite: bool = False) -> Path: ...
def recalc_with_calc(path: Path, out_dir: Path, soffice: str | None = None, timeout: float = 120) -> Path: ...
def compare_with_calc(evals: Mapping[str, CellEvaluation], recalculated: Path | None, sheet: str,
                      policy_cone: frozenset[str], *, witness_path: Path,
                      calc_unavailable_reason: str | None = None) -> ReplayResult: ...
```

`write_witness_copy` preserves the source workbook and formula text. `recalc_with_calc` uses a fresh profile and a staging directory inside the output folder. It checks that the generated workbook opens and retains the input's sheet list before replacing the previous `*_recalc.xlsx` atomically. Failed conversion leaves earlier output intact. Calc-value availability is checked per report cell during comparison.

`compare_with_calc` produces exactly one `CellComparison` per `REPORT_CELLS` cell, in that order. Keys of `evals` that are not report cells are ignored. When Calc is unavailable, the caller passes `recalculated=None` and optionally a `calc_unavailable_reason` (default `"LibreOffice replay unavailable"`). All six report cells then get `calc_unavailable` with that reason (requirement 9.5), including cells whose Z3 evaluation is unavailable or missing. Each comparison keeps its `CellEvaluation` (or `None` when the cell was not evaluated). There are no matches, mismatches, or cone mismatches in this case. When the recalculated workbook is readable, a cell whose evaluation is unavailable or missing is still `z3_unavailable`, and the other cells are compared. An unreadable recalculated file (corrupt zip, bad XML, or missing sheet) is reported as `calc_unavailable` with the reason `"recalculated workbook unreadable: ..."` for every cell whose evaluation is available, while a cell whose evaluation is unavailable or missing stays `z3_unavailable`. `recalculated_path` keeps the given path. Nothing is recalculated during comparison.

Stored Calc results are read from the recalculated workbook's cell XML: the `<v>` value and the cell's `t` type attribute. Cell number formats do not affect the reading, so a number formatted as a date (for example `yyyy-mm-dd`) is still compared as its stored number. Numbers parse to exact `Fraction` values from their decimal text. `t="b"` is a Boolean, `t="e"` is a Calc error, and shared, inline, and formula strings keep their existing handling. A missing `<v>` is a missing value and is `calc_unavailable`; it is distinct from a Calc error. The comparison rules are:

- Z3 undefined matches a Calc error and mismatches any other Calc value.
- A defined Z3 value against a Calc error is a mismatch.
- Booleans compare only with Booleans, and numbers only with numbers, with no numeric coercion either way.
- An integer Z3 value requires exact equality.
- A non-integer Z3 value matches when `|z - c| <= 1e-9 · |z|`, computed in exact Fraction arithmetic.
- Display formats are ignored.
- Every mismatch reason includes both values.

`in_policy_cone` is membership of the cell in the caller's `policy_cone`. `cone_mismatches` are the mismatches inside it. `unavailable`, `mismatches`, and `cone_mismatches` follow `REPORT_CELLS` order.

`evaluate_at_witness` takes `ruleset` as a required keyword-only argument. It validates `inputs` once against `ruleset.inputs` (exact keys, exact Python types, declared bounds), and a bad mapping raises `ValueError` naming the cell. It builds the dependency graph once and evaluates each requested cell from its own cone, compiled with namespace `"replay"`, pinning the inputs to the witness values and reading the exact value and definedness from the model. A blocked cone (unsupported or circular), a `CompileError`, or a solver failure makes only that cell `unavailable` with a reason, and evaluation continues with the remaining cells. Results follow the requested order, and a duplicate cell is evaluated once. Cached workbook values are never read. None of this affects other report cells or the verdict. Evaluation is independent of the checked policy's cone: B22 and B24 are evaluated even for the discount policy, whose cone excludes them.

Effect on the verdict:
- A mismatch or unavailable cell outside the checked policy's cone is reported with its reason and never changes that policy's verdict.
- A mismatch at a cell inside the cone (`cone_mismatches` non-empty) means the compiled model disagrees with Calc on a cell the verdict depends on. This is a compiler fault, so the verdict is replaced with Unable to verify, the reason names the cell and both values, and the original verdict and witness are kept in the result for diagnosis.
- An unsupported or circular cell inside the policy cone blocks verification before replay. A missing Calc value is recorded as `calc_unavailable` for the affected report cell.
- WHEN Calc is missing, every cell is `calc_unavailable` and the verdict is unchanged.

### Component 8: display.py and cli.py

```python
# display.py: display only. Never feed these strings back into a check, witness, or query.
UNDEFINED_DISPLAY = "undefined"
def cents_to_dollars(v: int | Fraction | None) -> str: ...  # 6105 -> "$61.05"; None -> "undefined"
def bp_to_percent(v: int | Fraction | None) -> str: ...      # 1120 -> "11.2%"; None -> "undefined"

# cli.py
def main(argv: Sequence[str] | None = None) -> int: ...      # returns the exit code, never calls sys.exit

# python -m backend.compiler verify   --workbook W --ruleset R --out-dir D [--replay] [--soffice PATH]
# python -m backend.compiler preserve --baseline W1 --candidate W2 --ruleset R [--out-dir D] [--target-cell B19]
```

`display.py` accepts `int` or `Fraction` (never `float`, `bool`, `Decimal`, or `str`, which raise `TypeError`) and rounds half away from zero with integer arithmetic. Cents print with two decimals and basis points print as a percent with one decimal. A negative value prints with a leading minus, and a negative value that rounds to zero prints without a sign.

`REPORT_UNITS` in `cli.py` maps the report cells to a display unit (B19 and B22 in cents, B18, B20 and B21 in basis points, B24 exact). The mapping is specific to the enterprise pricing milestone, is used only to build `display` strings and the summary, and never feeds a check.

`--soffice PATH` overrides the `PROOFSHEET_SOFFICE` environment variable for locating LibreOffice Calc.

#### Exit codes

The exit code comes from the final verdicts, after any replay replacement:

| Code | Condition |
| --- | --- |
| 1 | Any final verdict is Violation found |
| 2 | No violation, and any final verdict is Unable to verify |
| 0 | Every final verdict is Verified for the stated inputs |
| 64 | Usage or file error, including unreadable inputs, invalid output paths, output aliases or filename collisions (see Output preflight), write failures, and a source workbook changing during the run |

On 64, the command prints one `error: ...` line to stderr. Preflight failures produce no artifacts. A later write failure can leave artifacts already written. On 0, 1 or 2 it prints a human summary (warnings, then each check's verdict, witness or reason, replay line, and original pre-replay verdict) followed by `exit code N`. `--help` exits 0.

#### Artifacts

- `verify` writes `D/result.json`, and `D/<name>_witness.xlsx` for each check whose verdict from the solver is Violation found, where `<name>` is the safe filename component of the check ID (see Witness filenames). A witness workbook is written even when `--replay` is off.
- `verify --replay` also writes `D/<name>_witness_recalc.xlsx`, the Calc recalculation of that witness workbook.
- `preserve` without `--out-dir` writes nothing and prints the summary only. With `--out-dir`, it writes `result.json`, and on a violation `preserve_<target>_witness.xlsx` (for example `preserve_B19_witness.xlsx`), built from the candidate workbook. `preserve` never replays.
- Existing regular witness files in `D` are overwritten. A directory or other non-regular file at a planned artifact path is an error (see Output preflight).
- Every artifact lives directly inside `D`. `result.json` keeps the original check IDs, and its witness and recalc references use the same safe filenames as the files on disk.
- `result.json` is written to an owner-only temporary file in `D`, then moved into place atomically. A failed replacement leaves the previous report intact and cleans up the temporary file.

#### Output preflight

Before writing anything, the CLI plans every output path: `result.json`, each witness copy, and, when `--replay` is given, each recalc path. It then validates the plan. Any failure exits 64 with one `error: ...` line, and nothing is written (no `result.json`, no witness file, no recalc file).

1. **Input collision.** Each planned output path is compared with every input path: the workbook (or baseline and candidate for `preserve`) and the ruleset. Two paths collide when their resolved paths are equal, or when both exist and refer to the same file (`os.path.samefile`, which covers symlinks and hard links). The error names the output path and the input path.
2. **Occupied path.** If a planned artifact path exists and is a directory or any other non-regular file, the command exits 64 naming that path.
3. **Filename collision.** Two check IDs that map to the same witness filename, compared case-insensitively, exit 64 naming both IDs.
4. **Output alias.** Two planned outputs that resolve to the same path or refer to the same existing file exit 64 naming both outputs. This covers a symlink to a witness path before the witness exists.

The same planned paths are used for writing, Calc replay, and the JSON references, so the preflight describes exactly what the run writes.

#### Witness filenames

The CLI derives one safe filename component from each check ID:

1. Replace every character outside `[A-Za-z0-9._-]` with `_`.
2. Strip leading dots.
3. Cap the length at a fixed maximum, chosen so the `_witness.xlsx` and `_witness_recalc.xlsx` suffixes still fit in a filename.
4. If the result is empty, `.`, or `..`, use `check`.

The component never contains a path separator, so every artifact stays directly inside `D`. The same component is used for preflight, writing, Calc replay, and the JSON references. Check IDs that already consist of safe characters keep their existing filenames, so the shipped check IDs (`discount_cap`, `margin_floor`, `no_div_error_B24`) still produce `discount_cap_witness.xlsx` and so on. `preserve_<target>_witness.xlsx` is built from the validated target cell reference and follows the same rules.

#### Replay and verdict replacement

With `--replay`, each Violation found check is replayed against its own witness. The command evaluates the six report cells (B18, B19, B20, B21, B22, B24) at the witness inputs, recalculates the witness workbook in Calc, and compares the two using the replay comparison rules. A cell is checked against the check's dependency cone:

- Policy checks: the cone of the policy target plus the cone of its threshold cell, when the policy has one.
- Definedness checks: the cone of the check target.

Outcomes:

- A mismatch on a cell inside the cone replaces the final verdict with Unable to verify. The reason names the cell and both exact values (`replay mismatch in dependency cone at <cell>: Z3 <value> vs Calc <value> (compiler fault)`), `affected_cell` is that cell, and `witness` is null. The entry keeps `original_verdict`, `original_witness`, `original_reason`, and `original_affected_cell`.
- A mismatch on a cell outside the cone, `z3_unavailable`, and `calc_unavailable` leave the verdict unchanged. The replay record still lists them, and the summary prints them.
- When Calc is missing or fails, `replay.available` is false with the first reason, and every cell of each replayed check is `calc_unavailable`.

#### Stale-cache warnings

For each workbook, the command recomputes the report cells at the workbook's stored input literals and compares each result with the stored cell value of the source workbook. The stored value comes from the same format-independent reader that reads the recalculated workbook for Calc replay (`read_stored_values` in `replay.py`), not from `CellData.cached`, so a display number format on a cell (for example a date format on B21) does not create a false warning. Comparison uses the replay comparison rules, and a genuinely different stored value still warns. Each difference adds a top-level warning of the form `stale cached value at <cell>: cached <v>, recomputed <v>`. Warnings never change a verdict. The check is skipped when the workbook does not validate against the ruleset or the stored inputs are outside the declared bounds. For `preserve`, both workbooks are checked, the candidate first, and baseline warnings are prefixed `baseline workbook: `.

## Data Models

### Result JSON (`result.json`)

```python
class ResultJson(TypedDict):
    command: Literal["verify", "preserve"]
    workbook: dict            # {"name", "sha256"}; the candidate workbook for preserve
    baseline: dict | None     # {"name", "sha256"} for preserve, else null
    ruleset: dict             # {"name"}
    domain: str               # domain text of the first result, "" when there are no results
    timeout_ms: int           # per-query timeout of the first result, 3000 when there are no results
    replay: dict              # {"requested": bool, "available": bool | None, "reason": str | None}
    warnings: list[str]       # stale-cache warnings
    results: list[ResultEntry]
    exit_code: int            # 0, 1 or 2; matches the process exit code

class ResultEntry(TypedDict):
    check_id: str             # preserve uses "preserve_<target>"
    kind: Literal["policy", "defined", "preserve"]
    rule: str
    verdict: str              # final verdict, after any replay replacement
    reason: str | None
    affected_cell: str | None
    witness: WitnessJSON | None
    smtlib_proof: str | None
    timeout_ms: int
    warnings: list[str]       # per-check warnings
    replay: ReplayJSON | None # null unless --replay replayed this check
    original_verdict: str | None          # set only when replay replaced the verdict
    original_witness: WitnessJSON | None
    original_reason: str | None
    original_affected_cell: str | None

class WitnessJSON(TypedDict):
    inputs: dict[str, int | bool]
    cells: dict[str, str | bool | None]   # exact "num" or "num/den" strings, JSON booleans, null for undefined
    display: dict[str, str]               # display strings, for people only
    violation_kind: str       # policy_false, target_undefined, quote_changed, quote_undefined
    undefined_cell: str | None
    minimal: bool
    minimality_reason: str | None
    smtlib_witness: str
    smtlib_below: str | None
    baseline_quote: str | None            # exact; set for preserve witnesses
    candidate_quote: str | None

class ReplayJSON(TypedDict):
    witness_path: str                     # file name inside the output directory
    recalculated_path: str | None         # null when Calc was unavailable
    calc_unavailable_reason: str | None
    cells: dict[str, ReplayCell]          # all six report cells: B18, B19, B20, B21, B22, B24
    mismatches: list[str]
    cone_mismatches: list[str]            # mismatches inside the check's dependency cone
    unavailable: list[str]

class ReplayCell(TypedDict):
    outcome: Literal["match", "mismatch", "z3_unavailable", "calc_unavailable"]
    z3_value: str | bool | None
    z3_defined: bool | None
    z3_status: str | None
    calc_value: str | bool | dict | None  # exact value | {"error": code} | {"text": s} | null
    in_policy_cone: bool
    reason: str | None
```

`witness.cells` holds the cells of that check's compiled dependency cone, not all report cells. In a `preserve` witness the keys carry a `baseline!` or `candidate!` prefix. `display` holds entries for the report cells present in `cells` (prefixed the same way), plus `baseline_quote` and `candidate_quote` for preserve witnesses.

Validation rules:
- `verdict` is exactly one of the three product strings.
- Unable to verify always has a non-empty `reason`. It has `affected_cell` when a cell caused it.
- Violation found always has a witness whose SMT-LIB query reproduces `sat` when run under the `z3` binary.
- Exact values are stored as fractions (`"5500"`, `"-1/2"`). Display strings are separate fields.
- An entry whose `original_verdict` is set has verdict Unable to verify, a null `witness`, and an `affected_cell` listed in `replay.cone_mismatches`.
- `exit_code` equals the process exit code and is derived from the final `verdict` values.

## Rounding and Numeric Agreement

Representation rules that make Z3 and LibreOffice agree:

1. **Units.** Money is whole cents. Rates are whole basis points. Seats are whole numbers. The fixture contains no percent literals and no dollar literals.
2. **No rounding functions in this milestone.** ROUND, ROUNDUP, ROUNDDOWN, INT, TRUNC, and CEILING are unsupported. A policy cone containing them returns Unable to verify with that cell named. This is deliberate. Supporting Excel's ROUND (half away from zero, applied to the binary double) in Z3 would need a documented model of double arithmetic that a later milestone can add.
3. **Z3 side.** Every number is an exact rational. `10000*(10000-4500)/10000` is exactly 5500, `1116*10000/6000` is exactly 1860, and `1221*10000/6105` is exactly 2000. Witness values are stored as `Fraction`.
4. **Calc side.** Calc uses IEEE doubles. In the fixture the quote is an integer number of cents for every domain point, because the price floor `4884*10000/8000` is exactly 6105 and the other quote values are `10000 − d` for integer `d`. Calc's division is correctly rounded, so any quotient that is an integer (B20 = 4500, B21 = 2000) is computed exactly.
5. **Boundary comparisons.** For non-integer quotients such as B21 at a quote of 6500 (2486.1538… bp), Z3 and Calc can disagree only if the true value lies within double rounding error (about 1e-12) of the threshold without equaling it. For integer cent quotes `p` and an integer threshold `T`, a non-equal margin differs from `T` by at least `1/p`, which is at least 1e-4. Agreement follows. This guarantee holds only while quotes are whole cents. If a workbook edit makes quotes fractional, the compiler adds a warning "quotes may be fractional cents; Calc replay is approximate".
6. **Replay comparison.** Calc values are read from the stored cell XML, so display formats are ignored. A Z3 value that is an integer must equal the Calc value exactly. Other values match when `|z − c| ≤ 1e-9·|z|`, computed in exact `Fraction` arithmetic, where `z` is the Z3 value. The tolerance is relative to the Z3 value, so a zero Z3 value requires exact equality. Booleans never coerce to or from numbers. A Z3 undefined value matches a Calc error (`#DIV/0!`). A defined Z3 value against a Calc error is a mismatch.
7. **Display only.** Percentages are `bp / 100`, rounded half-up to one decimal place with `Decimal`, so 1120 bp shows 11.2%, 1860 bp shows 18.6%, 2000 bp shows 20.0%, 4500 bp shows 45.0%. Cents are shown as dollars with two decimals (6105 → $61.05). Rounded values are never fed back into any check or comparison.

## Algorithmic Pseudocode

### Check driver

```pascal
ALGORITHM verifyPolicy(wb, ruleset, policy)
INPUT: loaded workbook, ruleset, one policy
OUTPUT: CheckResult

BEGIN
  // (a) Validate mapped inputs first. No cone, compilation, or solver query yet.
  issues ← validateRuleset(ruleset, wb)               // list of InputIssue, in declared input order
  IF issues is not empty THEN
    issue ← issues[0]
    RETURN unable(reason ← issue.reason, cell ← issue.cell)   // issue.cell is None for a sheet mismatch
  END IF

  asts ← parseAllFormulas(wb)
  graph ← buildGraph(wb, asts)
  inputCells ← {i.cell FOR i IN ruleset.inputs}

  // (b) One cone for the target, one for the threshold when it is a cell reference.
  reports ← [coneOf(graph, policy.target, inputCells)]
  IF policy.threshold is a cell reference THEN
    reports ← reports + [coneOf(graph, policy.threshold, inputCells)]
  END IF

  // (c) Any blocker stops the check before compilation.
  FOR each report IN reports DO
    IF NOT report.checkable THEN
      b ← report.first_blocker
      RETURN unable(reason ← blockerReason(report, b), cell ← b)
      // blockerReason: b in absent → "target cell is absent" or "mapped input is absent"
      //                b in unsupported → the unsupported reason and offending text
      //                b in a cycle → "circular reference: " + cells of that cycle
      //                b in missing → "text or error literal referenced in the cone"
    END IF
  END FOR

  IF domainIsEmpty(ruleset.inputs) THEN
    RETURN unable(reason ← "empty domain")
  END IF

  // (d) Only now compile and solve. Blank dependencies (report.empty) compile as the constant 0.
  cone ← union of the reports' cells in dependency-first order
  compiled ← compileCone(wb, asts, cone, ruleset.inputs, namespace ← "policy")
  S ← newSolver(timeout ← 3000 ms)
  S.add(compiled.assertions ∪ domainConstraints)

  status ← S.check()                                  // domain satisfiability
  IF status = unsat THEN RETURN unable("empty domain")
  IF status = unknown THEN RETURN unable("solver unknown: " + S.reason_unknown())

  // An undefined cell is an Excel error. Its numeric value is never used: the value of an
  // undefined cell is unconstrained in the model and must neither create nor hide a violation.
  violation ← NOT(definedTarget) OR NOT(definedThreshold)
              OR (definedTarget AND definedThreshold AND NOT comparison(target, threshold))
  // One rule (Requirements 6.14, 7.3, 7.4): the formula above already contains all three
  // violation cases (undefined target, undefined threshold, failed comparison), so
  // minimization selects the smallest deal across them with no preference for error points.
  // Classification is applied afterwards to the returned witness (the minimal one, or the saved
  // first-sat fallback): if the target or threshold is undefined there, violation_kind =
  // target_undefined and undefined_cell names it (target first); otherwise policy_false.
  // Example: the margin first falls below the floor at 101 seats and the threshold becomes
  // undefined at 250 seats. The primary witness is the 101-seat margin failure (policy_false).
  // The 250-seat point is not reported as the primary witness. If a later query returns unknown,
  // the saved first-sat witness is returned with minimal = false and classified by the same
  // rule; that is the 250-seat point if it was the first model.
  // The domain-satisfiability check above ran on the domain and compiled assertions only,
  // so Verified is reachable only after that check returned sat.
  RETURN findMinimalWitness(S, compiled, ruleset, violation)
END
```

**Preconditions:**
- `wb` loaded successfully and sheet exists.
- The ruleset is well formed (exactly one minimized input, well-formed cell addresses). Mapped-input presence, literal-ness, and type are checked by step (a) of the driver, not assumed.

**Postconditions:**
- Verdict is exactly one of the three terms.
- Unable to verify carries a reason.
- Steps (a) to (c) return before any compilation or solver query. No Z3 term is built for a check with an invalid mapped input or a blocker.
- The affected cell for a blocker is `first_blocker` of the first report that is not checkable, reports taken in the order target, threshold.
- An absent mapped input or absent target is never compiled as 0. An absent ordinary dependency compiles as 0 and does not block.
- A text or Excel-error literal anywhere in the cone blocks, even when never used in arithmetic or in an untaken IF branch.
- Verified is returned only when the domain is satisfiable and `violation` is unsat for the whole domain.
- Target and threshold definedness are part of `violation`, so a policy whose target or threshold can be undefined is never Verified.
- The primary witness is the smallest violating deal across undefined-target, undefined-threshold, and failed-comparison points together.

### Minimal witness search

```pascal
ALGORITHM findMinimalWitness(S, compiled, ruleset, violation)
INPUT: solver holding cell definitions and domain, violation formula
OUTPUT: CheckResult

BEGIN
  m ← minimizedInput(ruleset)                         // B4, range [lo, hi]
  lo ← m.min
  hi ← m.max

  S.push(); S.add(violation)
  status ← S.check()                                  // any violation in the full domain?
  proofText ← S.to_smt2()                             // capture BEFORE the pop; used as the proof when unsat
  reasonText ← IF status = unknown THEN S.reason_unknown() ELSE null   // read BEFORE the pop
  IF status = sat THEN
    // Save the original SAT model and its exact input values as soon as the first query succeeds.
    M ← S.model()
    saved ← SavedSat(inputs ← exactInputValues(M), cells ← exactCellValues(M))
  END IF
  S.pop()

  IF status = unsat THEN RETURN verified(proof ← proofText)
  IF status = unknown THEN RETURN unable("solver unknown: " + reasonText)

  // Build the Witness_Query from the saved values. No solver check is needed:
  // the saved inputs already satisfied cell definitions, domain, and violation in the first query.
  savedQuery ← renderPinnedQuery(compiled.assertions, domainConstraints, violation, saved.inputs)
  // violation_kind and undefined_cell come from saved.cells (definedness of target, then threshold).
  original ← Witness(saved.inputs, saved.cells, minimal ← false, smtlib_witness ← savedQuery, smtlib_below ← null)

  // From here on, every query run after the first sat is guarded. When one returns unknown,
  // its reason is read before its scope is popped, and the result is `original`
  // with minimal ← false and that reason as the Minimality_Reason.
  // Invariant: a violation exists with m ≤ hi; none exists with m < lo
  WHILE lo < hi DO
    mid ← (lo + hi) DIV 2
    S.push(); S.add(violation); S.add(m ≤ mid)
    status ← S.check()
    reasonText ← IF status = unknown THEN S.reason_unknown() ELSE null   // read BEFORE the pop
    S.pop()

    IF status = sat THEN
      hi ← mid
    ELSE IF status = unsat THEN
      lo ← mid + 1
    ELSE
      RETURN unprovenResult(original, reason ← "solver unknown on m ≤ " + mid + ": " + reasonText)
    END IF
  END WHILE

  // lo = smallest seat count with a violation; call it s
  s ← lo
  fixed ← [m = s]
  // Booleans are fixed in worksheet order of their input cell addresses (row, then column),
  // so B5 comes before B6. This order does not depend on the order of inputs in the ruleset JSON.
  // Other (non-minimized) integer inputs stay symbolic here: they are only bounded by the domain.
  FOR each Boolean input b IN ascending order of cell address (row, then column) DO
    S.push(); S.add(violation); S.add(fixed); S.add(b = FALSE)    // FALSE is tried first
    status ← S.check()
    reasonText ← IF status = unknown THEN S.reason_unknown() ELSE null   // read BEFORE the pop
    S.pop()
    IF status = sat THEN
      fixed ← fixed ∪ [b = FALSE]
    ELSE IF status = unsat THEN
      fixed ← fixed ∪ [b = TRUE]                      // a violation exists at s, so TRUE must be feasible
    ELSE
      RETURN unprovenResult(original, reason ← "solver unknown fixing " + b + " = FALSE: " + reasonText)
    END IF
  END FOR

  // Pinned re-solve: violation, m = s, and every Boolean fixed. The model gives exact cell values
  // and the values of the remaining integer inputs. Those integers are not minimized; they are
  // whatever satisfying value this model returns.
  S.push(); S.add(violation); S.add(fixed)
  status ← S.check()
  reasonText ← IF status = unknown THEN S.reason_unknown() ELSE null     // read BEFORE the pop
  IF status = sat THEN
    M2 ← S.model()
    finalCells ← exactCellValues(M2)
    finalInputs ← fixed values ∪ exactInputValues(M2) restricted to the remaining integer inputs
  END IF
  S.pop()
  IF status ≠ sat THEN
    RETURN unprovenResult(original, reason ← "pinned witness query returned " + status + ": " + reasonText)
  END IF

  // Build the final Witness_Query as text with every declared input pinned to its exact returned
  // value (minimized input, every Boolean, every other integer). No further check is run.
  finalQuery ← renderPinnedQuery(compiled.assertions, domainConstraints, violation, finalInputs)

  IF lo = m.min THEN
    below ← null                                      // nothing below the domain minimum
  ELSE
    S.push(); S.add(violation); S.add(m ≤ lo − 1)
    status ← S.check()
    below ← S.to_smt2()                               // capture BEFORE the pop
    reasonText ← IF status = unknown THEN S.reason_unknown() ELSE null   // read BEFORE the pop
    S.pop()
    IF status = unknown THEN
      RETURN unprovenResult(original, reason ← "solver unknown on below-witness query: " + reasonText)
    END IF
    IF status ≠ unsat THEN
      RETURN unprovenResult(original, reason ← "below-witness query returned " + status)
    END IF
  END IF
  // violation_kind and undefined_cell are computed from finalCells, not from the first model.
  // The search never prefers an error point over a smaller comparison failure: it minimizes
  // over the whole violation formula.
  RETURN violationResult(witness ← Witness(finalInputs, finalCells, smtlib_witness ← finalQuery), minimal ← true, smtlib_below ← below)
END

ALGORITHM unprovenResult(original, reason)
BEGIN
  // original.inputs, original.cells, and original.smtlib_witness are the saved first-sat values.
  RETURN violationResult(witness ← original, minimal ← false, minimality_reason ← reason, smtlib_below ← null)
END

ALGORITHM renderPinnedQuery(assertions, domain, violation, inputValues)
BEGIN
  // Text construction only. No check() is run and no model is read.
  T ← newSolver()                                     // throwaway, never checked
  T.add(assertions ∪ domain ∪ [violation])
  FOR each input v IN inputValues DO T.add(v = inputValues[v]) END FOR   // exact saved values
  RETURN T.to_smt2()
END
```

**Preconditions:**
- Domain is satisfiable.
- `violation` mentions only compiled cells and domain inputs.

**Postconditions:**
- On `minimal = true`, no domain point with a smaller minimized input violates the policy, and among points with that seat count, the Boolean inputs are the lexicographically smallest violating combination (FALSE before TRUE, in worksheet order of their cell addresses: row, then column, so B5 before B6). Other integer inputs are not minimized; they take the value from the pinned model, and minimality is claimed only over seats, then Booleans.
- The returned witness satisfies the `violation` formula exactly.
- `smtlib_witness` contains the cell definitions, the domain, the violation, and one equality per input pinned to the returned value. It is rendered as text from the saved values and the compiled assertions, so it does not depend on a second successful solver check. A fresh Z3 solver loading it returns sat.
- The original SAT model's inputs and cell values are saved as soon as the first violation query returns sat, before any other query runs, and are never mutated.
- When `minimal = true` and the witness is above the domain minimum, `smtlib_below` contains the cell definitions, the domain, the violation, and `m ≤ witness − 1`. A fresh Z3 solver loading it returns unsat.
- The Below_Witness_Query and proof text are taken from the solver after the query's `check()` and before the matching `pop()`. Taking them after the pop would drop the scoped assertions and export the wrong query.
- `reason_unknown()` is read after the query's `check()` and before the matching `pop()` for every query. Reading it after the pop can return the reason of a different query.
- When any query after the first sat returns unknown (binary search, Boolean fixing, the pinned re-solve, or the below-witness query), the result is Violation found with the saved witness (inputs, model values, and its Witness_Query), `minimal = false`, `smtlib_below = None`, and `minimality_reason` naming the query and the captured solver reason. The report states "violation found, not proven minimal".
- At most `ceil(log2(hi − lo + 1)) + 3 + (number of other inputs × domain size)` solver queries, which is about 22 for the demo domain (one initial check, one pinned re-solve for cell values, one below-witness check, plus minimization).

**Loop Invariants:**
- Binary search: a violation exists with `m ≤ hi` and none with `m ≤ lo − 1`.
- Lexicographic fixing: `violation ∧ fixed` is satisfiable.
- `original` is unchanged throughout minimization.

### Division check (`verifyDefined`)

```pascal
ALGORITHM verifyDefined(wb, ruleset, check)
BEGIN
  // Same as verifyPolicy, steps (a) to (d), with: reports ← [coneOf(graph, check.target, inputCells)]
  // (no threshold cone), and violation ← NOT defined(check.target)
  // Witness kind is target_undefined.
END
```

For `=100/(B4-250)`, `defined(B24)` is `B4 − 250 ≠ 0`, so the smallest violating seat count is 250 and the flags are FALSE, FALSE. For `=IF(B4=250,0,100/(B4-250))`, `defined(B24)` is `If(B4 = 250, true, B4 − 250 ≠ 0)`, which is a tautology, so the query is unsat and the verdict is Verified.

### Price preservation (`verifyPreserved`)

```pascal
ALGORITHM verifyPreserved(base, cand, ruleset)
BEGIN
  REQUIRE valid, distinct namespaces (for example "base" and "cand"); otherwise raise ValueError
  run steps (a) to (c) of the check driver for base and for cand, with reports for
  the B19 target and for both policies' targets and cell thresholds in base;
  a blocker or invalid mapped input in either workbook returns Unable to verify
  naming the workbook (base or candidate), the first blocker, and the reason
  compile base and cand with their respective namespaces, sharing the mapped input symbols
  IF the quote cell compiles to a nonnumeric (Boolean) sort in either workbook THEN
    RETURN Unable to verify with the quote cell as affected cell and a reason naming the workbook
    ("baseline workbook: ..." or "candidate workbook: ..."), checking the baseline first;
    this happens before any solver is created
  END IF
  check base domain satisfiability (domain constraints and both compiled assertion sets, before the violation);
    unsat gives Unable to verify (empty domain)
  bothOK ← defined(base.B19) AND policyHolds(base, discount_cap) AND policyHolds(base, margin_floor)
  violation ← bothOK AND NOT(defined(cand.B19) AND cand.B19 = base.B19)
  // Verified means every deal that already satisfied both policies keeps its quoted price
  run the same minimal-witness search with this violation
END
```

**Postconditions:**
- Verified means every deal with a defined baseline quote that satisfies both baseline policies has the same defined quote in the candidate.
- A Violation found witness is a compliant baseline deal whose quote changed or whose candidate quote is undefined.
- A nonnumeric quote (Boolean sort) in either workbook returns Unable to verify with the quote cell as affected cell and a reason prefixed "baseline workbook: " or "candidate workbook: ", baseline first, before any solver is created.
- Workbook-specific failures identify the baseline or candidate. An empty domain or solver `unknown` before a witness is found applies to the combined check and has no workbook prefix.

### Replay

```pascal
ALGORITHM replayWitness(src, sheet, witness, outDir)
BEGIN
  copy ← loadWithOpenpyxl(src)                        // formulas preserved
  copy[sheet][B4] ← witness.B4; copy[sheet][B5] ← witness.B5; copy[sheet][B6] ← witness.B6
  save copy to outDir/<check_id>_witness.xlsx          // no cached values, so Calc must calculate
  run soffice --headless --convert-to xlsx --outdir outDir/recalc witness.xlsx
  values ← read recalculated file with data_only = true
  // Step 1: compiler evaluation at the witness inputs, independent of the verdict
  evals ← evaluateAtWitness(wb, asts, witness.inputs, REPORT_CELLS)
  // Step 2: compare each available evaluation with Calc
  FOR each cell IN REPORT_CELLS DO
    IF evals[cell].status = unavailable THEN record z3_unavailable with reason
    ELSE IF values[cell] is missing THEN record calc_unavailable with reason
    ELSE compare values[cell] with evals[cell] per the Rounding rules; record match or mismatch
    END IF
  END FOR
  cone_mismatches ← mismatches whose cell ∈ cone of the checked policy
  IF cone_mismatches ≠ ∅ THEN replace the verdict with Unable to verify (compiler fault, name the cell)
  RETURN ReplayResult
END
```

**Postconditions:**
- Every report cell has exactly one outcome and a reason when not a match.
- Cells outside the checked policy's cone never change that policy's verdict.
- The source workbook bytes and hash are unchanged.
- The copy differs from the source only in B4, B5, B6 values and in whatever openpyxl normalizes in the synthetic file.
- If `soffice` is not found, replay returns "replay unavailable: LibreOffice not found" and does not claim a match. The path comes from `PROOFSHEET_SOFFICE` or the `soffice` name on `PATH`.

## Example Usage

```python
# Original workbook: both policies violated at 101 seats, annual, referral
#   $ python -m backend.compiler verify --workbook fixtures/pricing_rev1_original.xlsx \
#       --ruleset fixtures/pricing_ruleset.json --out-dir build/rev1 --replay
#   discount_cap  Violation found   B4=101 B5=TRUE B6=TRUE   quote $55.00  discount 45.0%  margin 11.2%
#   margin_floor  Violation found   B4=101 B5=TRUE B6=TRUE   quote $55.00  discount 45.0%  margin 11.2%
#   no_div_error_B24  Violation found  B4=250 B5=FALSE B6=FALSE  B24 = #DIV/0!
#   replay: Calc matches Z3 on B18 B19 B20 B21 B22 B24

# Repaired workbook preserves prices of deals that were already compliant
#   $ python -m backend.compiler preserve --baseline fixtures/pricing_rev1_original.xlsx \
#       --candidate fixtures/pricing_rev3_repaired.xlsx --ruleset fixtures/pricing_ruleset.json
#   preserve_B19  Verified for the stated inputs
```

## Correctness Properties

Each property is universally quantified over the declared domain D = {B4 ∈ [1, 5000], B5, B6 ∈ Bool} unless stated otherwise.

### Property 1: Compiler agrees with oracle

For any supported formula cone and any input assignment in D, the value and definedness of every cell obtained by evaluating the compiled Z3 terms under that assignment equal the value and error status of an independently written Fraction-based evaluator.

**Validates: Requirements 4.1, 4.6, 11.1**

### Property 2: Witness validity

At a policy witness, the oracle finds an undefined target, an undefined threshold, or a failed comparison between defined values. At a definedness-check witness, the oracle finds an Excel error in the target.

**Validates: Requirements 6.1, 6.6, 6.14, 7.3, 7.4**

### Property 3: Witness minimality

For any `Violation found` result with `minimal = true`, the oracle finds no violating point with a smaller minimized input, checked by exhaustive enumeration over the 1–5,000 seats and four flag combinations.

**Validates: Requirements 6.1, 6.2**

### Property 4: Verified soundness

For any `Verified for the stated inputs` result on the fixtures, exhaustive oracle enumeration over all 20,000 domain points finds no violation and no undefined target.

**Validates: Requirements 5.3, 8.1**

### Property 5: Definedness tracking

For any division `a / b`, the compiled definedness is false exactly when `b` evaluates to 0 on the active IF path. A division in an untaken IF branch does not make the cell undefined.

**Validates: Requirements 4.3, 4.4, 7.1, 7.2**

### Property 6: Preservation

For any deal in D that satisfies both policies in revision 1, revision 3's B19 equals revision 1's B19. The same holds for revision 2, so `preserve` from the original to the cap-only revision also returns Verified for the stated inputs.

**Validates: Requirements 8.3, 8.4**

### Property 7: Replay agreement

For any witness and any report cell among B18–B22 and B24 that is available on both sides, the value Calc calculates in the witness copy matches the compiler's evaluation at the witness inputs per the Rounding rules. A cell that is unavailable on either side is reported individually with a reason and is not counted as a match.

**Validates: Requirements 9.3, 9.4, 9.6, 9.7, 9.8, 9.9, 9.10, 9.11**

### Property 8: Edit sensitivity

For any edit to a cell in a policy's cone that changes the oracle-evaluated failing set of that policy (the set of domain points at which the policy is violated or its target is undefined), the compiled result set changes: the failing set, the smallest witness, or the proof (verified versus a violation) differs. The verdict alone can stay the same. For any edit that leaves the oracle failing set unchanged, the witness is unchanged. An edit to a cell outside the cone leaves that policy's result set unchanged.

Concrete cases:
- Original to cap-only, discount policy: Violation found (101, TRUE, TRUE) becomes Verified. The failing set goes from 4900 points to empty.
- Original to `pricing_rev1b_threshold150.xlsx`, both policies: Violation found in both. The witness changes from 101, TRUE, TRUE to 151, TRUE, TRUE, and the failing set shrinks from 4900 to 4850 points. The verdict does not change.

**Validates: Requirements 4.6, 11.4, 11.8, 11.9**

### Property 11: Exported query fidelity

For any result with a witness, loading `smtlib_witness` into a fresh Z3 solver returns sat, and every input equality in the text equals the returned witness input. The text is rendered from saved input values and the compiled assertions, so this holds even when no later solver query succeeded. When `minimal = true` and the witness is above the domain minimum, loading `smtlib_below` into a fresh solver returns unsat. For any Verified result, loading `smtlib_proof` returns unsat. When `minimal = false`, the returned witness is the original saved SAT witness, its `smtlib_witness` replays as sat, `smtlib_below` is absent, and `minimality_reason` is non-empty and holds the solver reason read before the failing query's scope was popped. This holds wherever the unknown occurs after the first sat: binary search, Boolean fixing, the pinned re-solve, or the below-witness query.

**Validates: Requirements 4.7, 6.7, 6.8, 6.9, 6.10**

### Property 12: Replay independence

For any witness, changing the replay outcome of a report cell outside the checked policy's cone (mismatch or unavailable) leaves that policy's verdict, witness, and proof unchanged.

**Validates: Requirements 9.10, 9.11, 3.5**

### Property 9: Unable to verify completeness

For any unsupported construct, cycle, absent target, absent or invalid mapped input, referenced text or Excel-error literal, empty domain, or solver `unknown` in a check's cone, the verdict is Unable to verify with a non-empty reason and the first blocker as the affected cell where a cell exists. It is never Verified. For any blank ordinary dependency, the cell compiles as 0 and does not by itself change the verdict to Unable to verify.

**Validates: Requirements 3.2, 3.3, 3.6, 3.7, 3.8, 3.9, 3.10, 3.11, 5.4, 5.8, 5.9**

### Property 10: Source immutability

For any run, the SHA-256 of the input workbook file before and after is identical.

**Validates: Requirements 2.6, 9.2**

## Error Handling

| Scenario | Condition | Response | Recovery |
|---|---|---|---|
| Unsupported formula | Cone contains a function, operator, range, text, or other-sheet reference outside the grammar | Unable to verify, reason names the construct, `affected_cell` is the first blocker | Checks with independent cones still run |
| Circular reference | Cycle inside the cone | Unable to verify, reason "circular reference", first cell in the cycle shown | None needed. The user fixes the workbook. |
| Empty domain | `min > max`, or the domain query is unsat | Unable to verify, reason "empty domain" | None |
| Solver unknown or timeout | Query exceeds 3 s or returns `unknown` | Unable to verify with `reason_unknown()` text. If a violation was already found, Violation found with `minimal = false`. | Re-run with the same query via SMT-LIB |
| Input cell absent, holds a formula, or has the wrong type | Mapped input fails step (a) of the check driver | Unable to verify before any cone, compilation, or query. The reason names the problem and the cell. An absent input is never treated as 0. | None |
| Absent check target | Target cell does not exist | Unable to verify, reason "target cell is absent", target shown | None |
| Text or Excel-error literal referenced | Any cone cell holds a text or error literal, used or not | Unable to verify, reason names the literal cell (conservative rule) | User replaces the literal |
| Blank ordinary dependency | A referenced cell is absent and is neither a mapped input nor the target | Treated as 0, no verdict change, listed in the cone's `empty` set | None |
| Missing sheet or invalid file | Load failure | CLI exits 64 with message | None |
| Stale cache | Recomputed value differs from the source workbook's stored value, read with the format-independent reader | Warning in the result. Exit code unchanged. Verdict is unaffected, because verdicts use formulas. | User recalculates in Excel |
| LibreOffice missing | `soffice` not found | Replay reports unavailable, verdicts still emitted | Set `PROOFSHEET_SOFFICE` |
| LibreOffice mismatch outside the policy cone | Calc value differs from the compiler's evaluation of a report cell the policy does not depend on | Cell reported as mismatch with both values. Verdict unchanged. | Investigate with the SMT-LIB query |
| LibreOffice mismatch inside the policy cone | Calc value differs on a cell the verdict depends on | Compiler fault: verdict becomes Unable to verify, reason names the cell and both values, original verdict and witness retained in `result.json`. The CLI exit code is computed from the final verdict (2 unless another check is Violation found, which gives 1) | Fix the compiler, re-run |
| Policy target or threshold undefined at some Domain point | The target or threshold cell is an Excel error at one or more Domain points | Violation found, never Verified. The witness is the smallest violating deal across undefined and failed-comparison points. It is classified target_undefined with `undefined_cell` (target first) only when the target or threshold is undefined at that witness, else policy_false (Requirements 7.3, 7.4, 6.14) | User fixes the formula |
| Report cell unavailable | A report cell's own cone is unsupported or circular, or Calc has no value | Cell listed as unavailable with its reason. Other cells still compared. | None for the verdict |
| Solver unknown during minimization | A query after the first sat returns unknown | Violation found with the original saved witness, `minimal = false`, and `minimality_reason` holding `reason_unknown()` read before that query's scope was popped | Re-run the exported queries with a longer timeout |
| Solver unknown during final witness handling | The pinned re-solve or the below-witness query returns unknown | Same as above. The saved witness and its Witness_Query (rendered from saved values, replays sat) are returned, `smtlib_below = None` | Re-run the exported Witness_Query with a longer timeout |

## Testing Strategy

### Unit testing

- Parser: precedence, unary minus, `$B$4`, `Pricing!B4`, IF with two and three arguments, MIN/MAX arities, and every unsupported shape (range, `^`, `%`, `&`, string, `SUM`, `ROUND`, other-sheet reference).
- Dependency graph: cone ordering, cycle detection, independence of B24 from B19.
- Compiler: each construct from the compilation table, and branch-aware definedness for the guarded and unguarded division.
- Verification: the full verdict matrix above, empty domain, solver `unknown` via the injected solver, edit sensitivity, and independent checks still running when another cone is unsupported.
- Display: `$55.00`, `$61.05`, `11.2%`, `18.6%`, `20.0%`, `45.0%`.
- Exported SMT-LIB replay (fresh `z3.Solver`, no reuse of the verifier's solver, text parsed with `from_string`):
  - Revision 1, both policies: `smtlib_witness` is sat and pins B4 = 101, B5 = TRUE, B6 = TRUE. `smtlib_below` (B4 ≤ 100) is unsat.
  - Revision 1b, both policies: `smtlib_witness` is sat and pins 151, TRUE, TRUE. `smtlib_below` (B4 ≤ 150) is unsat. Pinning revision 1b's cell definitions to the revision 1 witness (101, TRUE, TRUE) with the violation asserted is unsat.
  - B24 unguarded: the witness query at 250, FALSE, FALSE is sat, and `smtlib_below` (B4 ≤ 249) is unsat.
  - Verified results (cap-only discount, repaired margin): `smtlib_proof` is unsat.
  - Capture scope: a test that a query captured at the final scope contains the violation and the bound assertion (guards against capturing after the pop).
- Unknown during minimization: an injected solver returns unknown on the second query after the first sat. The result is Violation found with the original witness, `minimal = false`, a non-empty `minimality_reason`, `smtlib_below = None`, and `smtlib_witness` replays as sat.
- Unknown during final witness handling: an injected solver answers every query through minimization, then returns unknown on the pinned re-solve (run 1), and in a second run on the below-witness query (run 2). In both runs the result is Violation found with the saved first-sat witness inputs and values, a `smtlib_witness` that loads into a fresh solver and returns sat and pins the saved inputs, `minimal = false`, `smtlib_below = None`, and a non-empty `minimality_reason` equal to the injected `reason_unknown()` text. The injected solver records the scope depth at which `reason_unknown()` is called and the test asserts the call happened before the matching `pop()`. A further test makes the first sat model differ from the final minimized witness (for example first sat at 3,000 seats) and confirms the returned witness is the saved one, not a recomputed one.
- Replay evaluation: evaluate B18–B22 and B24 at 101, TRUE, TRUE and expect 4500, 5500, 4500, 1120, 555500, and −100/149. A fixture with an unsupported formula in B22 only: the discount policy verdict is unchanged, B22 is reported unavailable with its reason, and the other cells are still compared. A forced mismatch injected at B21 for the margin policy changes its verdict to Unable to verify. The same forced mismatch for the discount policy only reports the mismatch.
- Edit sensitivity: original to `pricing_rev1b_threshold150.xlsx` gives the same Violation found verdicts for both policies, witness 101 → 151, failing sets of 4900 → 4850 points, and quotes at the witness of 5500 in both.

### Property-based testing

**Library**: Hypothesis with pytest.

- Generate random supported formula trees over a small set of cells and compare the Z3 evaluation under random inputs against the independent oracle (Property 1, 5).
- Draw random inputs from D and assert the policy outcome from the oracle matches the verdict implied by the witness (Properties 2, 6).
- Exhaustive tests over all 20,000 domain points for each fixture establish minimality and verified soundness (Properties 3, 4, 6).

The oracle lives in `backend/tests/oracle.py`. It is written separately from `backend/compiler/` and does not import it. It reads formulas through its own small evaluator.

### Integration testing

- LibreOffice replay tests run `soffice --headless` on witness copies for the 100/101 seat transition and the 250-seat division case. They are marked `integration` and are reported as skipped, never as passed, when LibreOffice is absent.
- A fixture-generation test checks that the committed `.xlsx` files contain the exact formulas listed above and cached values for the baseline scenario.
- CLI tests check exit codes and the JSON result shape.

## Performance Considerations

The target cone has under 10 cells and the domain has 20,000 points. Each query involves a few `ite` terms over one integer and two Booleans, so queries finish far under the 3 s timeout. The minimal witness search costs about 13 binary-search queries, plus up to 4 for the flags. Each policy compiles only its own cone.

## Security Considerations

- The CLI reads local files only. It never executes workbook content. openpyxl does not evaluate formulas, and formulas are parsed as text.
- The `soffice` call uses an argument list, never a shell string, and writes only to the output directory. A fresh LibreOffice user profile directory (`-env:UserInstallation`) isolates it from the user's profile.
- Witness copies never overwrite the source file. The output path must differ from the input path.
- No credentials are used in this milestone. OpenAI access arrives with a later spec and will read server-side environment variables.

## Dependencies

- Python 3.12, `z3-solver`, `openpyxl`, `pytest`, `hypothesis`
- LibreOffice Calc (`soffice`) for replay and integration tests, an external tool and optional at runtime
- No network access required
