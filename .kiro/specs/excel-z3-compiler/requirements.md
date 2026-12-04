# Requirements Document

## Introduction

This feature is the first ProofSheet milestone: a local command that reads a real `.xlsx` pricing workbook, compiles the formulas it actually contains into Z3, finds the smallest seat count that violates a pricing policy, and writes the witness inputs into a workbook copy that LibreOffice Calc can recalculate, then compares each report cell with the compiler's own evaluation. Every reported SMT-LIB query can be replayed in a fresh Z3 solver. It is derived from `design.md` in this spec directory.

The demo uses one synthetic `Pricing` worksheet. B4 is seats (1 to 5,000 whole seats), B5 is annual billing, B6 is referral, B8 is list price in cents (10000), B9 is cost in cents (4884), B10 is the discount cap in basis points (4000), and B11 is the margin floor in basis points (2000). B18 sums discounts of 1500 bp for annual billing, 2000 bp above 100 seats, and 1000 bp for a referral. B19 is the quoted price per seat in cents, B20 is the effective discount from the actual quote, B21 is the gross margin from the actual quote, B22 is the total price, and B24 holds the separate division check `=100/(B4-250)`.

Out of scope, scheduled in later specs: the HTTP API, Auto-Heal, the user interface (including workbook grid replay and Logic X-Ray), the MCP server, OpenAI rule translation, the Proof Receipt document, and export of an approved repaired workbook.

## Glossary

- **Compiler**: the code in `backend/compiler/` that parses workbook formulas and translates them into Z3 terms.
- **Cone**: the set of cells a target cell depends on, directly or indirectly.
- **Domain**: the declared input ranges: B4 whole seats from 1 to 5,000, and B5 and B6 each TRUE or FALSE.
- **Ruleset**: the JSON file declaring the domain, the policies (target cell, comparison, threshold cell), and the definedness checks.
- **Policy**: a comparison between a target cell and a threshold, such as discount cap (B20 ≤ B10) and margin floor (B21 ≥ B11).
- **Witness**: a set of input values in the Domain at which a check is violated.
- **Verdict**: one of "Violation found", "Verified for the stated inputs", or "Unable to verify".
- **Calc**: LibreOffice Calc, run headless to recalculate a workbook copy.
- **Oracle**: the independently written Fraction-based formula evaluator used in tests.
- **Failing_Set**: the set of Domain points at which the policy target is undefined, the threshold is undefined, or the comparison fails with both operands defined.
- **Report_Cell**: one of B18, B19, B20, B21, B22, and B24, the cells evaluated and compared during replay.
- **Witness_Query**: the SMT-LIB query containing the cell definitions, the Domain, the violation condition, and one equality per input pinning it to the returned Witness value.
- **Below_Witness_Query**: the SMT-LIB query containing the cell definitions, the Domain, the violation condition, and the bound that the minimized input is at most the Witness value minus one.
- **Minimality_Reason**: the text naming the solver query and the solver's reason when minimality of a Witness is not proven.
- **Mapped_Input**: a cell named as an input in the Ruleset (B4, B5, and B6 in the demo).
- **Blocker**: a cell that makes a Cone not checkable. A Blocker is an absent check target, an absent Mapped_Input, an unsupported cell, a cell in a cycle, or a cell holding a referenced text or Excel-error literal.
- **Blank_Dependency**: a cell referenced in a Cone that does not exist in the workbook and is neither a Mapped_Input nor the check target.
- **First_Blocker**: the first Blocker in the Cone's dependency-first order, where ties are broken by (row, column).

## Requirements

### Requirement 1: Synthetic fixture workbooks

**User Story:** As a developer, I want real `.xlsx` fixtures with the exact demo layout and revisions, so that every later stage is tested against files rather than in-memory stand-ins.

#### Acceptance Criteria

1. THE fixture set SHALL contain real `.xlsx` files in `fixtures/` for the original revision, the cap-only revision, the repaired revision, the repaired revision with a guarded B24, the threshold-150 revision (`pricing_rev1b_threshold150.xlsx`), a workbook with an unsupported function in the B19 cone, and a workbook with a circular reference through B18 and B19.
2. THE fixture workbooks SHALL contain one worksheet named Pricing with the cell layout, literals (B8 = 10000, B9 = 4884, B10 = 4000, B11 = 2000), and formulas specified in `design.md`.
3. THE original revision SHALL calculate B19 as list price times (10000 minus B18) divided by 10000. THE cap-only revision SHALL apply MIN(B18, B10) in place of B18. THE repaired revision SHALL also apply MAX against the price floor B9\*10000/(10000−B11).
4. THE fixtures SHALL store cached formula values for the baseline scenario B4 = 50, B5 = FALSE, B6 = FALSE.
5. WHEN B4 = 101, B5 = TRUE, and B6 = TRUE, THE original, cap-only, and repaired revisions SHALL quote 5500, 6000, and 6105 cents respectively, with gross margins of 1120, 1860, and 2000 basis points.
6. THE fixtures SHALL be generated by a script in `fixtures/` so that they can be rebuilt and compared with the committed files.
7. THE threshold-150 revision SHALL equal the original revision except that B18 is `=IF(B5,1500,0)+IF(B4>150,2000,0)+IF(B6,1000,0)`.
8. WHEN B4 = 101, B5 = TRUE, and B6 = TRUE, THE threshold-150 revision SHALL quote 7500 cents with a gross margin of 3488 basis points, and WHEN B4 = 151, B5 = TRUE, and B6 = TRUE, THE threshold-150 revision SHALL quote 5500 cents with a gross margin of 1120 basis points.

### Requirement 2: Workbook loading and formula parsing

**User Story:** As a deal-desk lead, I want the tool to read the formulas actually stored in my workbook, so that results reflect what the workbook does.

#### Acceptance Criteria

1. WHEN a path to an `.xlsx` file and a sheet name are given, THE Compiler SHALL load every cell's formula text, literal value, and cached value from that sheet.
2. THE Compiler SHALL parse numeric and Boolean literals, same-sheet single-cell references (with or without `$` and the sheet prefix), unary plus and minus, the operators `+ - * /`, the comparisons `= <> < <= > >=`, parentheses, and the functions IF, MIN, and MAX, using Excel operator precedence.
3. THE Compiler SHALL convert numeric values to exact rational numbers from their decimal text and SHALL NOT use binary floating-point values in any compiled term.
4. IF a formula contains a construct outside the supported grammar, THEN THE Compiler SHALL mark that cell as unsupported with the offending text and SHALL NOT stop loading other cells.
5. IF the file is not a valid `.xlsx` or the sheet is missing, THEN THE Compiler SHALL report an error naming the problem.
6. THE Compiler SHALL compute the SHA-256 of the workbook bytes and SHALL NOT modify the source file.

### Requirement 3: Dependency graph

**User Story:** As a deal-desk lead, I want each check to depend only on the cells it needs, so that an unrelated broken cell does not block it.

#### Acceptance Criteria

1. WHEN a target cell is given, THE Compiler SHALL compute its Cone in dependency-first order, stopping at mapped input cells and literal cells.
2. IF the Cone contains a cycle, THEN THE Compiler SHALL report the circular reference and the cells in the cycle.
3. IF the Cone contains an unsupported cell, THEN THE Compiler SHALL report that cell and the reason.
4. WHILE one check's Cone is unsupported or circular, THE Compiler SHALL still run every check whose Cone is independent of the affected cells.
5. THE Compiler SHALL ignore unsupported or circular cells outside a check's Cone when producing that check's Verdict.
6. IF the check target cell is absent from the workbook, THEN THE Compiler SHALL report the Cone as not checkable with the target cell as the Blocker.
7. IF a Mapped_Input referenced in a Cone is absent from the workbook, THEN THE Compiler SHALL report that Mapped_Input as a Blocker and SHALL NOT treat it as 0.
8. WHEN a Blank_Dependency is referenced in a Cone, THE Compiler SHALL treat its value as 0 and SHALL NOT report it as a Blocker.
9. IF a Cone references a cell holding a text or Excel-error literal, THEN THE Compiler SHALL report that cell as a Blocker, regardless of whether the reference is used in arithmetic or sits in an IF branch that is never selected.
10. WHEN a Cone has one or more Blockers, THE Compiler SHALL report the First_Blocker, so that the same workbook always yields the same affected cell.
11. WHEN a policy threshold is a cell reference, THE Compiler SHALL compute the Cone of the threshold cell as well as the Cone of the target cell, and SHALL treat a Blocker in either Cone as a Blocker of the policy check.

### Requirement 4: Z3 compilation

**User Story:** As a developer, I want formulas compiled into exact Z3 terms with explicit error tracking, so that solver answers match Excel semantics.

#### Acceptance Criteria

1. THE Compiler SHALL represent numeric cell values as exact rationals, seats as an integer constrained to the Domain, and annual-billing and referral as Booleans.
2. THE Compiler SHALL treat only the cells named as inputs in the Ruleset as symbolic and SHALL treat other literal cells as constants.
3. THE Compiler SHALL track, for each compiled expression, whether an Excel error can occur, and WHEN a division is compiled THE Compiler SHALL mark the result undefined wherever the denominator is zero.
4. WHEN compiling IF, THE Compiler SHALL count an error in a branch only where that branch is selected, and WHEN compiling MIN or MAX THE Compiler SHALL count an error in any argument.
5. IF a comparison mixes a Boolean and a number, THEN THE Compiler SHALL treat the cell as unsupported.
6. THE Compiler SHALL compile the formulas present in the workbook and SHALL NOT contain demo-specific formula logic.
7. THE Compiler SHALL emit SMT-LIB text for each query it reports, so that the query can be replayed with a Z3 binary, and SHALL capture that text from the solver after the query's check and before the query's scope is popped.

### Requirement 5: Policy verification and verdicts

**User Story:** As a RevOps lead, I want a clear verdict for each policy over the whole declared domain, so that I know whether a revision is safe to release.

#### Acceptance Criteria

1. WHEN a policy is checked, THE Compiler SHALL first check that the Domain is satisfiable.
2. THE Compiler SHALL report each check as exactly one of "Violation found", "Verified for the stated inputs", or "Unable to verify".
3. THE Compiler SHALL report "Verified for the stated inputs" only WHEN the Domain is satisfiable, the target and threshold cells are defined at every Domain point, and no Domain point violates the comparison.
4. IF a check has a Blocker (an absent target, an absent Mapped_Input, an unsupported cell, a circular reference, or a referenced text or Excel-error literal), a Mapped_Input is invalid under criterion 5.8, the Domain is empty, or the solver returns unknown or reaches the three-second timeout, THEN THE Compiler SHALL report "Unable to verify", a non-empty reason (including the solver's reason for unknown), and the affected cell when one exists, where the affected cell for a Blocker is the First_Blocker.
5. THE Compiler SHALL apply a three-second timeout to every solver query.
6. WHEN the Verdict is "Verified for the stated inputs", THE Compiler SHALL report the workbook SHA-256, the policy, and the Domain.
7. THE Compiler SHALL check the discount policy (B20 ≤ B10) and the margin policy (B21 ≥ B11) as separate checks with separate Verdicts.
8. WHEN a check starts, THE Compiler SHALL validate every Mapped_Input before computing any Cone or building any solver query, and IF a Mapped_Input is absent, holds a formula, or holds a literal of a type other than its declared type (whole number for an int input, Boolean for a bool input), THEN THE Compiler SHALL report "Unable to verify" with that cell as the affected cell and a reason naming the problem.
9. WHEN the Mapped_Inputs are valid, THE Compiler SHALL compute the Cone of every cell the check depends on and SHALL report "Unable to verify" for any Blocker before compiling any cell or building any solver query.

### Requirement 6: Smallest violating witness

**User Story:** As a deal-desk lead, I want the smallest violating deal, so that I can reproduce and understand the failure.

#### Acceptance Criteria

1. WHEN a violation exists, THE Compiler SHALL return the smallest B4 at which a violation exists in the Domain.
2. WHEN several Boolean combinations violate at that seat count, THE Compiler SHALL return the one that is smallest with FALSE before TRUE, in the order B5 then B6.
3. WHEN the original revision is checked, THE Compiler SHALL return B4 = 101, B5 = TRUE, B6 = TRUE for both policies, with a quote of 5500 cents ($55.00), an effective discount of 4500 bp (45.0%), and a gross margin of 1120 bp (11.2%).
4. WHEN the cap-only revision is checked, THE Compiler SHALL report the discount policy as verified and the margin policy as violated at B4 = 101, B5 = TRUE, B6 = TRUE with a quote of 6000 cents ($60.00), a discount of 40.0%, and a margin of 18.6%.
5. IF any solver query run after the first violation query returned sat (binary search, Boolean fixing, pinned re-solve, or Below_Witness_Query) returns unknown, THEN THE Compiler SHALL report "Violation found" with the saved original Witness, with minimal set to false, and with a Minimality_Reason naming the query and the solver's reason.
6. THE Compiler SHALL store witness values as exact rationals and SHALL round only for display.
7. WHEN a Witness is claimed minimal and is above the Domain minimum, THE Compiler SHALL include the Below_Witness_Query, and a fresh Z3 solver loading that query SHALL return unsat.
8. WHEN a violation is found, THE Compiler SHALL include the Witness_Query pinning every input to the exact returned value, and a fresh Z3 solver loading that query SHALL return sat.
9. IF the Verdict is "Verified for the stated inputs", THEN THE Compiler SHALL include the SMT-LIB query for the violation condition, and a fresh Z3 solver loading that query SHALL return unsat.
10. IF minimal is false, THEN THE Compiler SHALL omit the Below_Witness_Query and SHALL still include the Witness_Query of the original Witness.
11. WHEN the first violation query returns sat, THE Compiler SHALL save the exact input values and the exact cone cell values from that model before running any other query, and SHALL leave the saved values unchanged for the rest of the check.
12. THE Compiler SHALL build each Witness_Query as SMT-LIB text from the compiled assertions and the saved or final input values, without requiring a further successful solver check.
13. WHEN a solver query returns unknown, THE Compiler SHALL read the solver's reason for unknown before the scope of that query is popped.
14. WHEN a policy check has violating points of more than one kind (undefined target, undefined threshold, or failed comparison with both defined), THE Compiler SHALL apply the ordering of criteria 6.1 and 6.2 across all kinds together, and WHEN criterion 6.5 returns the saved first-sat Witness, THE Compiler SHALL classify that Witness under Requirement 7.4.

### Requirement 7: Division checks

**User Story:** As a pricing analyst, I want to know whether a division in the workbook can produce an error, so that a quote never shows `#DIV/0!`.

#### Acceptance Criteria

1. WHEN B24 contains `=100/(B4-250)`, THE Compiler SHALL report "Violation found" for the B24 definedness check with witness B4 = 250.
2. WHEN B24 contains `=IF(B4=250,0,100/(B4-250))`, THE Compiler SHALL report "Verified for the stated inputs" for the B24 definedness check.
3. IF a policy's target cell or threshold cell is undefined at any Domain point, THEN THE Compiler SHALL count that point as a violation of the policy and SHALL NOT report "Verified for the stated inputs" for that policy, and the Witness SHALL be the smallest violating deal under Requirement 6 across undefined-target points, undefined-threshold points, and failed-comparison points together.
4. WHEN a policy check returns a Witness, THE Compiler SHALL classify the Witness as target_undefined and name the undefined cell (the target before the threshold) IF the target or threshold is undefined at that Witness, and SHALL otherwise classify the Witness as policy_false.

### Requirement 8: Repair verification and price preservation

**User Story:** As a RevOps lead, I want proof that a repaired revision satisfies both policies and keeps prices that were already compliant, so that I can release it without repricing good deals.

#### Acceptance Criteria

1. WHEN the repaired revision is checked, THE Compiler SHALL report "Verified for the stated inputs" for both the discount policy and the margin policy across the whole Domain.
2. WHEN the repaired revision is evaluated at B4 = 101, B5 = TRUE, B6 = TRUE, THE quote SHALL be 6105 cents ($61.05) and THE gross margin SHALL be 2000 bp (20.0%).
3. WHEN a baseline workbook and a candidate workbook are compared, THE Compiler SHALL check whether every Domain point at which the baseline satisfies both policies and quotes a defined price has the same quoted price in the candidate.
4. WHEN the original and repaired revisions are compared, THE Compiler SHALL report "Verified for the stated inputs".
5. IF a baseline-compliant deal has a different quote in the candidate, THEN THE Compiler SHALL report "Violation found" with the smallest such deal and both quotes.

### Requirement 9: Workbook replay in LibreOffice Calc

**User Story:** As a deal-desk lead, I want the witness written into a workbook I can open and recalculate, so that a second engine confirms the violation.

#### Acceptance Criteria

1. WHEN a violation is found, THE Compiler SHALL write a copy of the workbook in which B4, B5, and B6 hold the witness values and all formulas are unchanged.
2. THE Compiler SHALL leave the source workbook's bytes unchanged and SHALL refuse an output path equal to the source path.
3. WHEN replay is requested and Calc is available, THE Compiler SHALL recalculate the copy headless and compare each Report_Cell that has a Z3 evaluation with the Calc value, recording exactly one outcome per Report_Cell: match, mismatch, z3_unavailable, or calc_unavailable.
4. THE Compiler SHALL treat a comparison as matching WHEN an integer Z3 value equals the Calc value exactly, a non-integer Z3 value is within a relative tolerance of 1e-9, or a Z3 undefined value corresponds to a Calc error.
5. IF Calc is not found, THEN THE Compiler SHALL report that replay is unavailable, SHALL record calc_unavailable for every Report_Cell, SHALL NOT report a match, and SHALL leave the Verdict unchanged.
6. WHEN the original revision's witness is replayed, THE Calc values SHALL be 5500, 4500, and 1120 for B19, B20, and B21. WHEN the B24 witness at 250 seats is replayed, THE Calc result SHALL be an error value.
7. WHEN replay is requested, THE Compiler SHALL evaluate each Report_Cell at the Witness inputs from its own Cone, as a step separate from the Verdict and independent of the checked policy's Cone.
8. IF a Report_Cell's own Cone is unsupported or circular, THEN THE Compiler SHALL record that cell as z3_unavailable with a non-empty reason and SHALL continue evaluating and comparing the other Report_Cells.
9. WHEN a Report_Cell outcome is mismatch, z3_unavailable, or calc_unavailable, THE Compiler SHALL report that cell individually with its reason and, for a mismatch, both the Z3 value and the Calc value.
10. IF a Report_Cell outside the checked policy's Cone is a mismatch or unavailable, THEN THE Compiler SHALL leave that policy's Verdict, Witness, and proof unchanged.
11. IF a Report_Cell inside the checked policy's Cone is a mismatch, THEN THE Compiler SHALL treat the mismatch as a compiler fault, SHALL report "Unable to verify" with a reason naming the cell, the Z3 value, and the Calc value, and SHALL retain the original Verdict and Witness in `result.json`.

### Requirement 10: Command line and reporting

**User Story:** As a developer, I want one local command with clear output, so that I can run checks without any service.

#### Acceptance Criteria

1. THE CLI SHALL provide a `verify` command taking a workbook, a Ruleset, an output directory, and an optional replay flag, and a `preserve` command taking a baseline workbook, a candidate workbook, and a Ruleset.
2. THE CLI SHALL exit with 0 WHEN every final Verdict is "Verified for the stated inputs", 1 WHEN any final Verdict is "Violation found", 2 WHEN any final Verdict is "Unable to verify" and none is "Violation found", and 64 for usage or file errors, where the final Verdict is the Verdict after any replay-induced replacement under Requirement 9.11.
3. THE CLI SHALL write a `result.json` containing the workbook name and SHA-256, the Domain, and for each check the final Verdict, reason, affected cell, Witness, minimal flag, Minimality_Reason, Witness_Query, Below_Witness_Query, proof query, per-cell replay outcomes, the original Verdict and Witness when replay replaced the Verdict, and warnings.
4. THE CLI SHALL display cents as dollars with two decimals and basis points as percentages with one decimal rounded half up, and SHALL NOT use rounded values in any check.
5. IF the recomputed baseline value of a cell differs from its cached value, THEN THE CLI SHALL report a warning and SHALL NOT change the Verdict.
6. THE Ruleset loader SHALL reject a ruleset without exactly one minimized input.

### Requirement 11: Regression testing

**User Story:** As a developer, I want a regression suite tied to the acceptance cases, so that compiler changes cannot silently change a verdict.

#### Acceptance Criteria

1. THE test suite SHALL include an Oracle in `backend/tests/` that evaluates formulas with exact fractions and does not import the Compiler.
2. THE test suite SHALL use Hypothesis to compare compiled Z3 evaluation with the Oracle on generated supported formulas and inputs.
3. THE test suite SHALL enumerate all 20,000 Domain points with the Oracle for each fixture and confirm every Verdict, witness, and minimality result.
4. WHEN a formula in a policy's Cone is edited so that the Oracle's Failing_Set changes, THE test suite SHALL confirm that the compiled Failing_Set, smallest Witness, or proof changes, and WHEN a cell outside the Cone is edited THE test suite SHALL confirm the policy's Verdict, Witness, and proof are unchanged.
5. THE test suite SHALL cover unsupported dependency, circular reference, empty Domain, and injected solver unknown, each returning "Unable to verify" with a reason.
6. THE test suite SHALL replay the 100-to-101 seat transition and the 250-seat division case in Calc, and WHEN Calc is absent THE tests SHALL be reported as skipped.
7. THE test suite SHALL run without network access.
8. WHEN the original revision is compared with the cap-only revision, THE test suite SHALL confirm the discount policy changes from "Violation found" at 101 seats, TRUE, TRUE (4,900 Failing_Set points) to "Verified for the stated inputs" (empty Failing_Set).
9. WHEN the original revision is compared with the threshold-150 revision, THE test suite SHALL confirm that both policies remain "Violation found", that the smallest Witness moves from 101, TRUE, TRUE to 151, TRUE, TRUE, and that the Failing_Set shrinks from 4,900 to 4,850 points.
10. THE test suite SHALL load every reported Witness_Query, Below_Witness_Query, and proof query into a fresh Z3 solver that is separate from the verifier's solver, and SHALL confirm sat, unsat, and unsat respectively.
11. WHEN an injected solver returns unknown on a query after the first violation was found, THE test suite SHALL confirm the result is "Violation found" with the original Witness, minimal false, a non-empty Minimality_Reason, no Below_Witness_Query, and a Witness_Query that replays sat.
12. THE test suite SHALL confirm that every reported query contains the violation condition and the bound or pins of its own scope, so that a query captured after its scope was popped fails the test.
13. WHEN replay evaluation is tested at B4 = 101, B5 = TRUE, B6 = TRUE, THE test suite SHALL confirm B18, B19, B20, B21, B22, and B24 evaluate to 4500, 5500, 4500, 1120, 555500, and −100/149.
14. WHEN a workbook has an unsupported formula in B22 only, THE test suite SHALL confirm the discount policy Verdict is unchanged, B22 is reported z3_unavailable with a reason, and the other Report_Cells are still compared.
15. WHEN a mismatch is injected at B21, THE test suite SHALL confirm the margin policy Verdict becomes "Unable to verify" with the original Verdict retained in `result.json`, and SHALL confirm the same mismatch leaves the discount policy Verdict unchanged.
16. WHEN an injected solver returns unknown on the pinned re-solve after every earlier query succeeded, THE test suite SHALL confirm the result is "Violation found" with the saved first-sat Witness inputs and cell values, minimal false, no Below_Witness_Query, a non-empty Minimality_Reason equal to the injected reason, and a Witness_Query that returns sat in a fresh Z3 solver and pins the saved inputs.
17. WHEN an injected solver returns unknown on the Below_Witness_Query after every earlier query succeeded, THE test suite SHALL confirm the same outcomes as in criterion 11.16.
18. WHEN the injected solver records the scope depth at each call to the solver's reason for unknown, THE test suite SHALL confirm every call in criteria 11.11, 11.16, and 11.17 occurred before the matching pop of that query's scope.
19. WHEN the first sat model differs from the minimized Witness (for example first sat at 3,000 seats) and a later query returns unknown, THE test suite SHALL confirm the returned Witness equals the saved first-sat Witness and not a recomputed one.
