# Implementation Plan: Excel-to-Z3 Compiler

## Overview

Tasks follow the required order: fixture, parser, dependency graph, Z3 compilation, policy verification, workbook replay, regression tests. Code goes in `backend/compiler/`, tests in `backend/tests/`, fixtures in `fixtures/`. Python 3.12 with z3-solver, openpyxl, pytest, and Hypothesis. Each stage keeps its own tests so a failure points at one stage. Task 7 adds cross-stage regression coverage.

Three themes from the revised design run through the plan:

- Query export. Every reported SMT-LIB query (Witness_Query, Below_Witness_Query, proof query) is captured after its `check()` and before its scope is popped, and is replayed in a fresh Z3 solver in tests.
- Witness safety. The original SAT witness is saved before minimization starts, so a later solver unknown yields "Violation found" with `minimal` false and a Minimality_Reason.
- Replay in two steps. `evaluate_at_witness` (compiler side, per Report_Cell) and `compare_with_calc` (Calc side) are separate, and an in-cone mismatch is handled as a compiler fault.

## Tasks

- [x] 1. Scaffold the project and build the fixtures
  - [x] 1.1 Create the backend package skeleton and test configuration
    - Create `backend/compiler/__init__.py`, `backend/tests/`, a `pyproject.toml` pinning Python 3.12 and dependencies (z3-solver, openpyxl, pytest, hypothesis), and pytest markers `integration` and `slow`
    - _Requirements: 11.7_
  - [x] 1.2 Write the fixture generator `fixtures/build_fixtures.py`
    - Build the Pricing sheet layout, literals, and formulas for original, cap-only, repaired, guarded-B24, unsupported (ROUND in B19), and circular (B18 adds B19\*0) workbooks
    - Add `pricing_rev1b_threshold150.xlsx`: the original revision with B18 `=IF(B5,1500,0)+IF(B4>150,2000,0)+IF(B6,1000,0)` and B19 unchanged
    - Write the baseline scenario B4 = 50, B5 = FALSE, B6 = FALSE and obtain cached values by passing each file through LibreOffice headless conversion
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.6, 1.7_
  - [x] 1.3 Write `fixtures/pricing_ruleset.json`
    - Declare inputs B4 (int 1 to 5000, minimized), B5 and B6 (bool); policies `discount_cap` (B20 <= B10) and `margin_floor` (B21 >= B11); check `no_div_error_B24`
    - _Requirements: 4.2, 5.7, 7.1_
  - [x] 1.4 Write fixture tests in `backend/tests/test_fixtures.py`
    - Assert exact formulas and literals, cached baseline values, and that regenerating the fixtures reproduces the committed contents
    - Assert with a hand calculation using Python `Fraction` that the 101-seat witness gives quotes 5500, 6000, 6105 and margins 1120, 1860, 2000 bp
    - _Requirements: 1.2, 1.4, 1.5, 1.6_
  - [x] 1.5 Write expected-value tests for the threshold-150 fixture in `backend/tests/test_fixture_rev1b.py`
    - Assert the rev1b file differs from the original only in the B18 formula
    - Assert with `Fraction` that at 101, TRUE, TRUE the quote is 7500 cents and margin 3488 bp, and at 151, TRUE, TRUE the quote is 5500 cents, discount 4500 bp, and margin 1120 bp
    - Assert the baseline cached values equal the original revision's cached values
    - _Requirements: 1.7, 1.8, 11.9_

- [x] 2. Workbook loading and formula parser
  - [x] 2.1 Implement `backend/compiler/workbook.py`
    - Load formulas, literals, and cached values with exact `Fraction` conversion, compute SHA-256, raise clear errors for invalid files and missing sheets
    - _Requirements: 2.1, 2.3, 2.5, 2.6_
  - [x] 2.2 Implement `backend/compiler/formula_parser.py`
    - Parse the supported grammar with Excel precedence; produce `Unsupported` nodes with the offending text for ranges, `^`, `%`, `&`, strings, other-sheet references, and unknown functions
    - _Requirements: 2.2, 2.4_
  - [x] 2.3 Write unit tests for loading and parsing
    - Cover precedence, unary minus, `$B$4`, `Pricing!B4`, IF with two and three arguments, MIN and MAX arities, each unsupported shape, hash stability, and source file unchanged after load
    - _Requirements: 2.2, 2.4, 2.5, 2.6_
  - [x] 2.4 Write property test for parser round trip
    - **Property 1: Compiler agrees with oracle (parser stage)**: generated supported formulas parse without `Unsupported` nodes and re-serialize to an equivalent parse
    - **Validates: Requirements 2.2**

- [x] 3. Dependency graph
  - [x] 3.1 Implement `backend/compiler/depgraph.py`
    - Build the graph, compute dependency-first cones that stop at inputs and literals, detect cycles inside the cone, and report unsupported cells in the cone
    - _Requirements: 3.1, 3.2, 3.3_
  - [x] 3.2 Write unit tests for cones, cycles, and independence
    - Assert B24's cone is {B4, B24} and does not include B19, the B19 cone includes B18 and B8 to B11, the circular fixture reports the B18 and B19 cycle, and the unsupported fixture reports B19
    - Assert the policy cones are unaffected by B24 and that B24's check still runs when B19 is unsupported
    - Add regressions for blank and literal handling: a blank mapped input is listed in `absent`, stays in `order` as a leaf, and blocks; an absent target gives `order == (target,)` and `absent == (target,)`; an ordinary blank dependency is listed in `empty`, is counted as 0, and does not block; a text literal in an inactive IF branch is listed in `missing` and blocks under the conservative rule
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5_

- [x] 4. Z3 compilation
  - [x] 4.1 Implement the independent oracle `backend/tests/oracle.py`
    - Write a Fraction-based evaluator with its own small formula reader that does not import `backend/compiler`
    - _Requirements: 11.1_
  - [x] 4.2 Implement `backend/compiler/z3_compile.py`
    - Compile cones into `Term(value, defined, sort)`, exact rationals, integer seats, Boolean flags, per-cell constants with definedness, branch-aware IF, division definedness, and a required keyword-only nonempty `namespace` argument for `compile_cone` (formula symbols `cell__{namespace}__{ref}` and `def__{namespace}__{ref}`, mapped inputs B4, B5, B6 shared) so two workbooks compile over shared inputs
    - Make `evaluate_at` validate that the supplied values cover exactly the declared input cells, that an int input is a Python `int` and not a `bool`, that a bool input is a Python `bool` and not an `int`, and that int inputs lie within their bounds
    - Make unary plus preserve the operand's value, sort, and definedness, and unary minus numeric (a Bool operand coerces to 1 or 0)
    - Add a `capture_query(solver)` helper that returns SMT-LIB text of every active scope, to be called after `check()` and before `pop()`
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7_
  - [x] 4.3 Write unit tests for each compilation rule
    - Cover arithmetic, comparisons, IF with a taken and an untaken division, MIN and MAX error propagation, Boolean/number mismatch unsupported, and exact value of `1221*10000/6105`
    - _Requirements: 4.1, 4.3, 4.4, 4.5_
  - [x] 4.4 Write property test for compiler against oracle
    - **Property 1: Compiler agrees with oracle**
    - **Validates: Requirements 4.1, 4.6, 11.1, 11.2**
  - [x] 4.5 Write property test for definedness tracking
    - **Property 5: Definedness tracking**
    - **Validates: Requirements 4.3, 4.4, 7.1, 7.2**
  - [x] 4.6 Write tests for SMT-LIB capture scope in `backend/tests/test_capture_scope.py`
    - Push a scope, add a violation and a bound, check, and confirm `capture_query` output contains both assertions
    - Confirm that text captured after the pop lacks them, and that the test fails on such a capture
    - _Requirements: 4.7, 11.12_

- [x] 5. Policy verification
  - [x] 5.1 Implement `backend/compiler/ruleset.py`
    - Load and validate the ruleset: one minimized input, int bounds, input cells are literals of the declared kind, well-formed cell addresses
    - Reject missing (blank) mapped inputs, formula-valued inputs, and literals of the wrong declared type (B4 not a whole number, B5 or B6 not Boolean) before policy verification, each yielding Unable to verify with the affected cell and a reason
    - _Requirements: 10.6, 5.4_
  - [x] 5.2 Implement `backend/compiler/verify.py` verdict driver
    - Implement `verify_policy` and `verify_defined` with domain satisfiability, three-second timeout, solver factory seam, and the three verdicts with reasons and affected cells
    - Include workbook SHA-256, rule, domain text, and for Verified results the proof query (the violation condition, unsat), captured before its scope is popped
    - Check the base Domain (domain constraints plus compiled assertions, before the violation condition is added) for satisfiability before any policy query. An unsat base yields Unable to verify with reason "empty domain", and Verified is only possible after a sat base check
    - Treat an undefined target or threshold as an Excel error and never use its numeric value. The policy violation condition is `Not(def_target) ∨ Not(def_threshold) ∨ (def_target ∧ def_threshold ∧ ¬comparison)`, so an unconstrained value of an undefined cell can neither create nor hide a violation. A model with an undefined target or threshold gives Violation found with `violation_kind = target_undefined` and the undefined cell shown (Requirements 5.3, 7.3). A model with both cells defined and a false comparison gives `policy_false`
    - Record the three-second timeout separately in the result (and later in the Proof Receipt), because captured SMT-LIB text does not carry the solver timeout
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 6.9, 7.3_
  - [x] 5.3 Implement the minimal witness search and query export in `verify.py`
    - Immediately after the first violation query returns sat, and before any other query runs, save the original model's exact input values and exact cone cell values in a `SavedSat` record that is never mutated afterwards
    - Render the Witness_Query as SMT-LIB text from the compiled assertions, the Domain, the violation condition, and one equality per saved input value, using a throwaway solver that is never checked. Do not run a second solver check to build it
    - Binary search on `seats <= m`, then fix Boolean inputs in worksheet address order (B5 before B6, FALSE before TRUE) while leaving the remaining integer inputs symbolic
    - Re-solve with the minimized input and Boolean choices fixed to read exact cell values and any remaining integer inputs, then render the final Witness_Query with every declared input pinned
    - Export the Below_Witness_Query with `m <= witness - 1` (omitted at the domain minimum), captured after its `check()` and before its `pop()`
    - For every query after the first sat (binary search, Boolean fixing, pinned re-solve, Below_Witness_Query), read `reason_unknown()` after `check()` and before the matching `pop()`
    - On unknown from any of those queries, return "Violation found" with the saved witness (inputs, cell values, and its Witness_Query), `minimal = false`, a Minimality_Reason naming the query and the captured solver reason, and no Below_Witness_Query
    - _Requirements: 6.1, 6.2, 6.5, 6.6, 6.7, 6.8, 6.10, 6.11, 6.12, 6.13, 6.14, 7.4, 4.7_
  - [x] 5.4 Implement `verify_preserved` and `verify_all`
    - Compile baseline and candidate with distinct revision namespaces (for example "base" and "cand") over shared input symbols, and reject equal namespaces before compiling
    - Check the combined base Domain for satisfiability before the violation query, as in task 5.2
    - Search for the smallest baseline-compliant deal whose quote changes, reporting both quotes
    - _Requirements: 8.3, 8.4, 8.5_
  - [x] 5.5 Write acceptance tests for the verdict matrix in `backend/tests/test_verdict_matrix.py`
    - Original: both policies violated at 101, TRUE, TRUE with $55.00, 45.0%, 11.2%
    - Cap-only: discount verified, margin violated at 101, TRUE, TRUE with $60.00, 40.0%, 18.6%
    - Repaired: both verified, and $61.05 and 20.0% at the original witness
    - Threshold-150: both policies violated at 151, TRUE, TRUE
    - B24: violation at 250 for the unguarded formula, verified for the guarded one
    - Preservation: original to repaired verified, and original to cap-only verified (cap-only changes only deals that violated a policy); a candidate that reprices a compliant deal returns a violation with both quotes
    - _Requirements: 6.1, 6.3, 6.4, 7.1, 7.2, 8.1, 8.2, 8.4, 8.5, 11.9_
  - [x] 5.6 Write tests for Unable to verify paths in `backend/tests/test_unable.py`
    - Unsupported dependency, circular reference, empty domain (min above max), input cell holding a formula, and injected solver `unknown` before any violation is found, each with a non-empty reason and affected cell where applicable
    - Assert independent checks still return verdicts
    - _Requirements: 3.4, 3.5, 5.4, 11.5_
  - [x] 5.7 Write property test for witness validity
    - **Property 2: Witness validity**
    - **Validates: Requirements 6.1, 6.6**
  - [x] 5.8 Write property test for preservation
    - **Property 6: Preservation**
    - **Validates: Requirements 8.3, 8.4**
  - [x] 5.9 Write fresh-solver replay tests for exported queries in `backend/tests/test_query_replay.py`
    - Load each reported query into a new `z3.Solver` separate from the verifier's solver, parsed with `from_string`
    - Witness_Query returns sat and pins 101, TRUE, TRUE (original, both policies), 151, TRUE, TRUE (rev1b), and 250, FALSE, FALSE (unguarded B24)
    - Below_Witness_Query returns unsat with bounds `B4 <= 100`, `B4 <= 150`, and `B4 <= 249` respectively
    - Proof query returns unsat for cap-only discount and repaired margin
    - Confirm each query contains the violation condition and the bound or pins of its own scope
    - Compare the exported proof predicate with an independently constructed predicate over unconstrained cell symbols for policy, definedness, and price-preservation proofs. Confirm the comparison rejects a literal false replacement
    - Confirm rev1b's cell definitions pinned to 101, TRUE, TRUE with the violation asserted return unsat
    - _Requirements: 6.7, 6.8, 6.9, 11.10, 11.12_
  - [x] 5.10 Write tests for solver unknown after the first sat in `backend/tests/test_minimization_unknown.py`
    - Use an injected solver whose scripted answers per query index can be sat, unsat, or unknown, with a scripted `reason_unknown()` text, and which records the scope depth at every `reason_unknown()` call and every `pop()`
    - During minimization: unknown on the second query after the first sat. Confirm "Violation found", the original saved witness, `minimal = false`, a Minimality_Reason naming the query and including the verbatim injected reason, `smtlib_below = None`, and a Witness_Query that replays sat in a fresh solver
    - Final witness handling, pinned re-solve: answer every earlier query normally, then return unknown on the pinned re-solve. Confirm the saved first-sat inputs and cell values are returned, `minimal = false`, `smtlib_below = None`, the Minimality_Reason names the query and includes the verbatim injected reason, and the Witness_Query loads into a fresh solver, returns sat, and pins the saved inputs
    - Final witness handling, below-witness: answer every earlier query normally, then return unknown on the Below_Witness_Query. Confirm the same outcomes as the pinned re-solve case
    - Scope-depth check: in all three cases above, assert every `reason_unknown()` call happened at the query's own scope depth, before the matching `pop()`
    - First-SAT-differs-from-minimized: script the first sat model at 3,000 seats with a later unknown. Confirm the returned witness inputs, cell values, and Witness_Query equal the saved first-sat values and not a recomputed or minimized witness
    - Confirm the Witness_Query is rendered without a further solver check. Count calls on the injected solver and guard `check()` on the separate solver during rendering. Confirm the guard catches an intentionally added call
    - _Requirements: 6.5, 6.10, 6.11, 6.12, 6.13, 11.11, 11.16, 11.17, 11.18, 11.19_
  - [x] 5.11 Write property test for exported query fidelity
    - **Property 11: Exported query fidelity**, including results with `minimal = false`: the saved witness's `smtlib_witness` replays sat and pins the saved inputs, `smtlib_below` is absent, and `minimality_reason` is non-empty, wherever the unknown occurs after the first sat (binary search, Boolean fixing, pinned re-solve, or below-witness query)
    - **Validates: Requirements 4.7, 6.7, 6.8, 6.9, 6.10, 6.11, 6.12, 6.13**

- [x] 6. Workbook replay and CLI
  - [x] 6.1 Implement `backend/compiler/display.py`
    - Cents to dollars and basis points to percent, half-up to one decimal, display only
    - _Requirements: 10.4_
  - [x] 6.2 Implement workbook copy and recalculation in `backend/compiler/replay.py`
    - `write_witness_copy` changes only B4, B5, B6 through openpyxl and refuses an output path equal to the source
    - `recalc_with_calc` runs `soffice --headless --convert-to xlsx` with an argument list and an isolated profile
    - Report replay unavailable when `soffice` is missing, using `PROOFSHEET_SOFFICE` or `PATH`
    - _Requirements: 9.1, 9.2, 9.5_
  - [x] 6.3 Implement `evaluate_at_witness` in `replay.py`
    - For each Report_Cell (B18, B19, B20, B21, B22, B24), compile its own cone, pin the witness inputs, and return a `CellEvaluation` with exact value and definedness
    - Mark a cell `unavailable` with a non-empty reason when its own cone is unsupported or circular, and continue with the other cells
    - Run independently of the checked policy's cone and of the verdict
    - _Requirements: 9.7, 9.8_
  - [x] 6.4 Implement `compare_with_calc` in `replay.py`
    - Compare each available evaluation with the recalculated value and record exactly one outcome per Report_Cell: match, mismatch, z3_unavailable, or calc_unavailable
    - Match an integer Z3 value exactly, a non-integer within relative tolerance 1e-9, and a Z3 undefined value against a Calc error
    - Report every mismatch or unavailable cell individually with its reason, and both values for a mismatch
    - Record `in_policy_cone` per cell. A mismatch or unavailable cell outside the policy cone leaves that policy's Verdict, Witness, and proof unchanged. A mismatch inside the cone is a compiler fault: replace the Verdict with "Unable to verify" naming the cell, the Z3 value, and the Calc value, and keep the original Verdict and Witness
    - When Calc is missing, record calc_unavailable for every cell and leave the Verdict unchanged
    - _Requirements: 9.3, 9.4, 9.5, 9.9, 9.10, 9.11_
  - [x] 6.5 Implement `backend/compiler/cli.py` and `__main__.py`
    - Add `verify` and `preserve` commands, exit codes 0, 1, 2, and 64 computed from the final Verdict after any replay-induced replacement, and witness workbook output
    - Write `result.json` with the fields in requirement 10.3, including per-cell replay outcomes, the original Verdict and Witness when replay replaced the Verdict, and the cached-value warning
    - _Requirements: 10.1, 10.2, 10.3, 10.5, 9.11_
  - [x] 6.6 Write unit tests for display, replay file handling, and CLI
    - Cover `$55.00`, `$61.05`, `11.2%`, `18.6%`, `20.0%`, `45.0%`, witness copy differs only in B4 to B6, source hash unchanged, output path guard, exit codes (including a replay-induced fault changing the exit code), and `result.json` shape
    - _Requirements: 9.1, 9.2, 9.5, 10.2, 10.3, 10.4, 10.5, 10.6_
  - [x] 6.7 Write tests for `evaluate_at_witness` in `backend/tests/test_replay_evaluation.py`
    - At 101, TRUE, TRUE expect B18, B19, B20, B21, B22, B24 equal to 4500, 5500, 4500, 1120, 555500, and −100/149
    - Derive a workbook with an unsupported formula in B22 only (edit a copy of the repaired revision in `tmp_path`) and confirm B22 is `unavailable` with a reason while the other cells evaluate
    - _Requirements: 9.7, 9.8, 11.13, 11.14_
  - [x] 6.8 Write tests for `compare_with_calc` outcomes and fault handling in `backend/tests/test_replay_compare.py`
    - Build recalculated files with openpyxl so no Calc is needed, and cover match, mismatch, z3_unavailable, calc_unavailable, the 1e-9 tolerance, and a Z3 undefined value against a Calc error
    - With B22 unsupported, confirm the discount policy Verdict is unchanged, B22 is z3_unavailable with a reason, and the other cells are still compared
    - Inject a mismatch at B21: the margin policy becomes "Unable to verify" naming B21 and both values with the original Verdict retained in `result.json`, and the discount policy Verdict is unchanged
    - _Requirements: 9.3, 9.4, 9.8, 9.9, 9.10, 9.11, 11.14, 11.15_
  - [x] 6.9 Write Calc integration tests marked `integration`
    - Replay the original witness (B19 = 5500, B20 = 4500, B21 = 1120), the 100 and 101 seat transition, and the 250-seat division case (error value)
    - Add a unary-plus case: a derived workbook with `=+B5` in a report cell, replayed with B5 = TRUE, where Calc returns Boolean TRUE and the compiler evaluation (a Bool operand kept as Bool) matches
    - Report as skipped when `soffice` is absent
    - _Requirements: 9.3, 9.4, 9.6, 11.6_
  - [x] 6.10 Write property test for replay agreement
    - **Property 7: Replay agreement**
    - **Validates: Requirements 9.3, 9.4, 9.6, 9.9**
  - [x] 6.11 Write property test for replay independence
    - **Property 12: Replay independence**
    - **Validates: Requirements 3.5, 9.10**

- [x] 7. Regression tests
  - [x] 7.1 Write exhaustive oracle enumeration tests
    - For each fixture (including `pricing_rev1b_threshold150.xlsx`) and each check, enumerate all 20,000 Domain points with the oracle and confirm verdict, witness, minimality, and verified soundness
    - Confirm Failing_Set sizes: 4,900 points for original and cap-only margin, 0 for cap-only discount and repaired, and 4,850 for rev1b
    - _Requirements: 11.3, 6.1, 6.2, 5.3_
  - [x] 7.2 Write property tests for witness minimality and verified soundness
    - **Property 3: Witness minimality**
    - **Property 4: Verified soundness**
    - **Validates: Requirements 6.1, 6.2, 5.3, 8.1**
  - [x] 7.3 Write edit sensitivity tests in `backend/tests/test_edit_sensitivity.py`
    - Original to cap-only (edit B19 of a copy): the discount policy changes from "Violation found" at 101, TRUE, TRUE (4,900 Failing_Set points) to "Verified for the stated inputs" (empty Failing_Set)
    - Original to `pricing_rev1b_threshold150.xlsx`: both policies stay "Violation found", the smallest Witness moves from 101, TRUE, TRUE to 151, TRUE, TRUE, and the Failing_Set shrinks from 4,900 to 4,850 points
    - Edit B10 and B11 and confirm verdicts change accordingly. Edit B24 and a label cell and confirm the policy Verdicts, Witnesses, and proofs are unchanged
    - Confirm that when an edit changes the oracle Failing_Set, the compiled Failing_Set, smallest Witness, or proof changes
    - **Property 8: Edit sensitivity**
    - **Validates: Requirements 4.6, 11.4, 11.8, 11.9**
  - [x] 7.4 Write Unable to verify completeness and source immutability tests
    - **Property 9: Unable to verify completeness**
    - **Property 10: Source immutability**
    - **Validates: Requirements 3.2, 3.3, 5.4, 2.6, 9.2**
  - [x] 7.5 Confirm the regression suite runs offline
    - Run the full suite with network access disabled and confirm that only the Calc integration tests may be skipped
    - _Requirements: 11.7, 11.5, 11.6_
  - [x] 7.6 Write a fixture-wide exported query sweep in `backend/tests/test_query_sweep.py`
    - Run `verify` over every fixture and load every Witness_Query, Below_Witness_Query, and proof query from `result.json` into a fresh solver, expecting sat, unsat, and unsat respectively
    - **Property 11: Exported query fidelity**
    - **Validates: Requirements 11.10, 11.12, 6.7, 6.8, 6.9**

- [ ] 8. Checkpoint: run the suite and review
  - Run `pytest backend/tests` and the CLI against each fixture, confirm the verdict matrix in `design.md`, and ask the user whether any questions remain before the next spec (API, Auto-Heal, UI, MCP)
  - The full backend suite passed with LibreOffice enabled, and the CLI matrix was verified. The spec handoff remains open.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2", "1.3"] },
    { "id": 2, "tasks": ["1.4", "1.5", "2.1"] },
    { "id": 3, "tasks": ["2.2"] },
    { "id": 4, "tasks": ["2.3", "2.4", "3.1"] },
    { "id": 5, "tasks": ["3.2", "4.1", "4.2"] },
    { "id": 6, "tasks": ["4.3", "4.4", "4.5", "4.6", "5.1"] },
    { "id": 7, "tasks": ["5.2"] },
    { "id": 8, "tasks": ["5.3"] },
    { "id": 9, "tasks": ["5.4", "6.1"] },
    { "id": 10, "tasks": ["5.5", "5.6", "5.7", "5.8", "5.9", "5.10", "5.11", "6.2"] },
    { "id": 11, "tasks": ["6.3"] },
    { "id": 12, "tasks": ["6.4"] },
    { "id": 13, "tasks": ["6.5"] },
    { "id": 14, "tasks": ["6.6", "6.7", "6.8", "6.9", "6.10", "6.11"] },
    { "id": 15, "tasks": ["7.1", "7.2", "7.3", "7.4", "7.6"] },
    { "id": 16, "tasks": ["7.5"] },
    { "id": 17, "tasks": ["8"] }
  ]
}
```

## Notes

- Implementation has not started. This spec stops at review.
- Property test sub-tasks reference the numbered properties in `design.md`. Properties 11 and 12 are covered by tasks 5.11, 7.6, and 6.11.
- LibreOffice is needed to build cached fixture values (task 1.2) and for the integration tests (task 6.9). Without it, the generator cannot produce cached values, so install it before task 1.2.
- Replay tests in tasks 6.7 and 6.8 build their recalculated workbooks with openpyxl, so they run without Calc.
- Out of scope for this spec: HTTP API, Auto-Heal, user interface, MCP server, OpenAI rule translation, Proof Receipt, and repaired workbook export.
