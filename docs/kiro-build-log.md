# Kiro build log

## Preserving a valid witness when Z3 times out

Kiro's Design-First spec proposed running a second solver check and asserting `sat` after Z3 had already found a violating deal. Codex review caught that a timeout could turn a valid finding into a crash. Kiro revised the spec to preserve the original witness and export its replay query without requiring another successful check.

Evidence so far: the revised design, requirements, and regression-test plan in `.kiro/specs/excel-z3-compiler/`.

- Design: [Minimal witness search](../.kiro/specs/excel-z3-compiler/design.md#minimal-witness-search), [Property 11: Exported query fidelity](../.kiro/specs/excel-z3-compiler/design.md#property-11-exported-query-fidelity), [Error Handling](../.kiro/specs/excel-z3-compiler/design.md#error-handling)
- Requirements: [Requirement 6: Smallest violating witness](../.kiro/specs/excel-z3-compiler/requirements.md#requirement-6-smallest-violating-witness) (6.5, 6.11 to 6.13), with regression criteria 11.16 to 11.19 in Requirement 11
- Tasks: [5.3 witness search and query export](../.kiro/specs/excel-z3-compiler/tasks.md), [5.10 unknown-after-first-sat tests](../.kiro/specs/excel-z3-compiler/tasks.md), [5.11 Property 11](../.kiro/specs/excel-z3-compiler/tasks.md)

The implemented tests steer the first SAT model to at least 3,000 seats. They inject `unknown` during binary search, the final pinned re-solve, and the below-witness query. Each result preserves the recorded model's exact inputs and cell values, and its pinned query replays as SAT. With no injected timeout, the same setup finds the 101-seat minimum. [Timeout regressions](../backend/tests/test_verify_minimization.py#L244)

## Preserving Boolean inputs during fixture recalculation

Task 1 used the Design-First spec to define the pricing workbooks, their input types, and their expected results. Kiro's first fixture run produced formula workbooks without cached results. Codex review reproduced the LibreOffice export issue on a temporary copy. Calc populated the caches and rewrote the two Boolean input cells as formulas, breaking the input contract in eight tests.

Kiro revised the generator to recalculate a temporary copy in LibreOffice, then transfer the formula caches and their result types into the original workbook. The finished fixtures retain Boolean literals in B5 and B6. Review also found that a formula-only run could overwrite the shipped fixtures and leave stale cache metadata behind. Kiro added an output-directory guard and regression tests that verify the existing fixture files are preserved.

The final suite passed **59 tests with zero failures or skips** with LibreOffice enabled. Independent Calc checks on temporary copies also reproduced the original, cap-only, repaired, and threshold-150 pricing outcomes. [Fixture generator](../fixtures/build_fixtures.py) · [Cache and regeneration tests](../backend/tests/test_fixtures.py) · [Output-directory regression tests](../backend/tests/test_build_fixtures_cli.py) · [Cache metadata](../fixtures/fixture_cache_info.json)

## Building the workbook loader and parser in parallel

The Design-First spec gave the workbook loader and formula parser separate interfaces. Kiro delegated the two implementations to parallel subagents with separate file ownership, then delegated the unit and property tests and reviewed the combined result. This let the two parts progress together while keeping a single definition of the supported grammar. [Task 2 in the compiler spec](../.kiro/specs/excel-z3-compiler/tasks.md#tasks)

Kiro's tests exposed two parser bugs. Lowercase Boolean literals were treated as unknown names, and an unmatched closing parenthesis escaped as a tokenizer exception. Kiro corrected both and retained regression tests. The parser also has two Hypothesis properties for syntax-tree round trips and spelling variants. [Parser unit tests](../backend/tests/test_formula_parser.py) · [Parser property tests](../backend/tests/test_parser_properties.py)

Codex review reproduced two further gaps. The loader flattened array-formula anchors into scalar formulas, and the parser accepted cells outside Excel's grid. Kiro added worksheet-level rejection for array and data-table formulas and validated cell bounds before returning a reference. The full suite independently passed with LibreOffice enabled at **169 passed, 0 failed, 0 skipped**. [Workbook loader tests](../backend/tests/test_workbook.py) · [Cell-reference tests](../backend/tests/test_formula_parser.py)

## Reviewing missing inputs and targets in the dependency graph

Kiro reviewed Task 3 after the initial suite passed 237 tests. It reproduced two gaps on small workbooks. A blank mapped input fell into the same category as an ordinary blank dependency, and a missing policy target was reported as checkable. The review report captures the state before the fixes. [Kiro review report](../semantic-review/2026-12-04-020427-pr-local-task3-depgraph.md)

Kiro revised the graph to report an absent input or target as a blocker and name the affected cell. An ordinary blank dependency still evaluates to zero in supported arithmetic. It added regressions for those cases and updated the compiler spec to validate mapped inputs and check both the policy output and its threshold before solving. A fresh run with LibreOffice confirmed **247 passed, 0 failed, 0 skipped**. [Dependency graph](../backend/compiler/depgraph.py) · [Regression tests](../backend/tests/test_depgraph.py) · [Verification design](../.kiro/specs/excel-z3-compiler/design.md#check-driver)

## Keeping workbook revisions separate in one solver

Kiro's review of the first Task 4 implementation reproduced a false-proof risk. Two workbook revisions could reuse the same Z3 formula symbols and make a price-preservation query unsatisfiable before the policy was even checked. The review also found that witness evaluation accepted invalid inputs and that generated tests rarely reached division errors. [Kiro review report before the fixes](../semantic-review/2026-12-04-024013-pr-local-task4-z3-compile.md)

Kiro made the formula namespace mandatory, kept the deal inputs shared across revisions, and added strict witness input validation. The regression compiles the original and cap-only workbooks in one solver. At 101 seats with annual billing and a referral, both revisions coexist and give quotes of $55.00 and $60.00 per seat. Kiro also expanded the compiler-versus-oracle tests and corrected unary plus in both implementations so `=+B5` preserves the Boolean value. [Compiler](../backend/compiler/z3_compile.py) · [Compiler regressions](../backend/tests/test_z3_compile.py) · [Compiler-versus-oracle tests](../backend/tests/test_compiler_oracle_property.py)

A fresh run with LibreOffice enabled confirmed **372 passed, 0 failed, 0 skipped**. The spec now matches the compiler interface and carries the base-domain satisfiability check into Task 5. Task 6 tracks the Calc replay regression for Boolean unary plus. [Compiler design](../.kiro/specs/excel-z3-compiler/design.md#component-4-z3_compilepy) · [Task plan](../.kiro/specs/excel-z3-compiler/tasks.md)

## Validating the pricing rule before asking Z3

Kiro implemented the ruleset loader and workbook input checks. The loaded input specs feed the existing compiler directly. On the original fixture, the integration test evaluates B21 to exactly 1,120 basis points at 101 seats with annual billing and a referral. The validator reports missing, formula-valued, and wrong-type inputs with the affected cell and reason. [Ruleset implementation](../backend/compiler/ruleset.py) · [Ruleset tests](../backend/tests/test_ruleset.py)

Review reproduced two ways malformed rulesets could reach the verifier. A repeated `threshold` key silently replaced the intended threshold, and oversized row or threshold text could cause an integer conversion error. Kiro added field-specific errors and regressions for duplicate keys and oversized values. Reversed bounds still reach the verifier so it can report an empty domain. The full suite passed with LibreOffice enabled at **473 passed, 0 failed, 0 skipped**. [Ruleset design](../.kiro/specs/excel-z3-compiler/design.md#component-5-rulesetpy)

## Producing replayable verdicts from workbook formulas

Kiro implemented policy and definedness verdicts. The driver checks that the base domain is satisfiable before asking Z3 for a violation. It exports the first exact counterexample with its inputs pinned, or captures the proof query while the violation assertion is still active. Fresh solvers replay the pinned witness as SAT and the proof query as UNSAT. The full suite passed with LibreOffice enabled at **486 passed, 0 failed, 0 skipped**. [Verifier](../backend/compiler/verify.py) · [Verdict and query replay tests](../backend/tests/test_verify.py)

Review found that a pricing failure and an undefined threshold could occur at different seat counts. Kiro clarified the spec so Task 5.3 searches across both kinds of violation and classifies the result using the returned deal. An undefined threshold at 250 seats therefore cannot displace a smaller pricing failure at 101 seats. If a later solver query returns `unknown`, the original witness remains available and its minimality stays unproven. [Witness requirements](../.kiro/specs/excel-z3-compiler/requirements.md#requirement-6-smallest-violating-witness) · [Check driver](../.kiro/specs/excel-z3-compiler/design.md#check-driver)

## Proving which deal fails first

Kiro implemented the smallest-witness search and exported the solver query that proves no smaller seat count violates the same rule. The original pricing workbook returns 101 seats with annual billing and a referral. Moving the volume discount threshold moves the first failure to 151 seats. The original division check returns 250 seats with both flags false. Each pinned witness replays as SAT, and the corresponding below-witness query replays as UNSAT. [Minimality design](../.kiro/specs/excel-z3-compiler/design.md#minimal-witness-search) · [Witness regressions](../backend/tests/test_verify_minimization.py#L65)

Review reproduced two ways to choose the wrong flags at the right seat count. Reordering the JSON input list could reverse Boolean priority, and pinning an extra integer early could rule out a smaller Boolean combination. Kiro switched to worksheet address order and left other integers free until the Boolean choices were fixed. The regressions confirm the correct witness and replay its exact inputs. The full suite passed with LibreOffice enabled at **504 passed, 0 failed, 0 skipped**. [Tie-breaking regressions](../backend/tests/test_verify_minimization.py#L319)

## Checking that a repair keeps compliant quotes

Kiro added a preservation check that compiles the baseline and candidate together with separate formula symbols and shared deal inputs. The repaired and cap-only candidates preserve the original workbook's compliant quotes. A candidate that raises the quote by one cent at 50 seats produces a minimal witness with quotes of $100.00 and $100.01 per seat. The result carries both workbook hashes and the exact quotes. A fresh solver replays the witness as SAT and the below-witness query as UNSAT. [Preservation design](../.kiro/specs/excel-z3-compiler/design.md#price-preservation-verifypreserved) · [Preservation tests](../backend/tests/test_preservation.py)

Review also confirmed that changing the candidate's margin floor cannot exempt a deal that qualified in the baseline. Kiro added diagnostics that name the workbook and cell when a quote is Boolean, with the baseline reported first when both quotes are Boolean. The full suite passed with LibreOffice enabled at **520 passed, 0 failed, 0 skipped**. [Preservation verifier](../backend/compiler/verify.py) · [Quote diagnostics tests](../backend/tests/test_preservation.py#L157)

## Locking down the demo verdicts and failure paths

Kiro added 19 acceptance tests against the shipped workbooks. At the original failing deal, 101 seats with annual billing and a referral, the original quotes $55.00 with 11.2% margin. The cap-only revision quotes $60.00 and passes the discount rule, but its 18.6% margin still falls short. The full repair quotes $61.05 at 20.0% margin, passes both pricing rules, and preserves prices on previously compliant deals. The numeric assertions use exact cents and basis points evaluated from the workbook formulas. [Verdict matrix](../backend/tests/test_verdict_matrix.py)

Kiro added 16 failure-path tests covering unsupported and circular dependencies, invalid mapped inputs, empty domains, and solver `unknown` before a witness exists. They check the reason and affected cell where applicable. An unsupported pricing formula can block both pricing checks while the independent B24 check still returns its 250-seat error witness. All 35 new tests passed, and the full suite with LibreOffice enabled finished at **555 passed, 0 failed, 0 skipped**. [Failure-path tests](../backend/tests/test_unable.py)

## Checking proof artifacts independently

Kiro used two subagents to work on the oracle properties and solver replay in parallel. The Fraction oracle evaluates generated workbook variants to check that reported witnesses really violate their rules and that eligible baseline deals keep their quotes. The replay tests load the exported queries into fresh solvers and check the inputs, bounds, and verdicts. [Oracle properties](../backend/tests/test_policy_properties.py) · [SMT-LIB replay tests](../backend/tests/test_query_replay.py)

Review replaced the exported violation predicate with `false` in memory. The initial replay tests still passed because the result was UNSAT. Kiro added a predicate-equivalence check over unconstrained cell symbols, and the false replacement now fails it. A second regression catches a `check()` call on the separate witness-rendering solver, so the timeout fallback is tested even if that solver is called directly. Both negative controls failed as expected, and the full suite with LibreOffice enabled finished at **611 passed, 0 failed, 0 skipped**. [Proof predicate tests](../backend/tests/test_query_replay.py#L328) · [Renderer guard tests](../backend/tests/test_minimization_unknown.py#L111)

## Rechecking pricing verdicts as replay work begins

Kiro added display formatting for exact cents and basis points. The formatter uses integer arithmetic for half-up rounding, including values just below a rounding boundary. The 32 display tests cover the demo prices, negative values, and the undefined-cell label. The full suite passed with LibreOffice enabled at **643 passed, 0 failed, 0 skipped**. [Display formatter](../backend/compiler/display.py) · [Display tests](../backend/tests/test_display.py)

The `proofsheet-verdict-smoke` workspace hook runs the verdict matrix and verification failure tests after a spec task completes. The first configuration used legacy fields and was rejected by the IDE. Kiro replaced it with the v1 schema, and the project owner confirmed an automatic run in the IDE. A separate direct run of the saved command passed all 35 tests. [Workspace hook](../.kiro/hooks/proofsheet-verdict-smoke.json)

## Recalculating the first violating deal in LibreOffice

Kiro implemented witness copies that preserve the source workbook and write the solver's inputs into a separate file. At 101 seats with annual billing and a referral, LibreOffice reproduced the quote of 5,500 cents per seat, the discount of 4,500 basis points, and the margin of 1,120 basis points. At 100 seats with the same flags, Calc quoted 7,500 cents per seat. [Replay implementation](../backend/compiler/replay.py) · [Calc integration tests](../backend/tests/test_replay_io.py#L229)

Review exercised workbooks with a whole-number input stored as `50.0` and an unrelated empty-string formula. Kiro fixed both replay paths and staged the Calc output so a failed retry preserves the previous workbook byte for byte. The project owner confirmed seeing the verdict hook run in Kiro chat during Task 6.2. All **30 replay tests passed**, and the full suite with LibreOffice enabled finished at **673 passed, 0 failed, 0 skipped**. [Replay regressions](../backend/tests/test_replay_io.py#L258) · [Workspace hook](../.kiro/hooks/proofsheet-verdict-smoke.json)

## Evaluating each report cell at the witness

Kiro split Tasks 6.3 and 6.7 between two subagents, one implementing report-cell evaluation and the other writing the tests. The Fraction oracle confirmed the exact values at the original 101-seat witness, including a $55.00 quote per seat and 11.2% gross margin. At 250 seats, the division cell reports an evaluated division error. An unsupported formula makes its own cell unavailable while independent cells remain evaluable. [Report-cell regressions](../backend/tests/test_replay_evaluation.py#L40)

Review also confirmed that a solver `unknown` for one report cell leaves the others available. During Tasks 6.3 and 6.7, the `proofsheet-verdict-smoke` hook automatically reran regression tests for discount and margin verdicts, preservation of compliant quotes, division errors, and cases that must return “Unable to verify.” A separate full-suite run with LibreOffice enabled finished at **685 passed, 0 failed, 0 skipped**, including all 12 report-cell tests. [Report-cell tests](../backend/tests/test_replay_evaluation.py) · [Workspace hook](../.kiro/hooks/proofsheet-verdict-smoke.json)

## Comparing solver results with LibreOffice Calc

Kiro used two subagents for Task 6.4 and the comparator tests in Task 6.8. One implemented the comparison and the other tested the four per-cell outcomes. The tests inject the same mismatch at B21 for both policies and show that only the margin policy depends on that cell. Task 6.8 remains open for the CLI test that checks the final verdict and confirms that `result.json` retains the original verdict and witness. [Comparison tests](../backend/tests/test_replay_compare.py) · [Task plan](../.kiro/specs/excel-z3-compiler/tasks.md#L183)

Review found that date formatting on B21 could turn Calc's stored value of 1,120 basis points into a date string and falsely flag a mismatch. Kiro changed the comparator to read the stored cell value directly. A real LibreOffice replay at the 101-seat witness matched 1,120 with the date format applied, and a separate regression confirmed that 1,121 still mismatches. Kiro also fixed the missing-Calc path so all six cells report `calc_unavailable` while retaining each cell's Z3 evaluation details when present. With LibreOffice enabled, **60 focused tests passed** and the full suite finished at **715 passed, 0 failed, 0 skipped**. [Date-format integration test](../backend/tests/test_replay_io.py#L358) · [Missing Calc regression](../backend/tests/test_replay_compare.py#L222)

## Testing verification and replay through the CLI

Kiro used two subagents for Tasks 6.5, 6.6, and 6.8. One implemented the `verify` and `preserve` commands, and the other tested the command-line contract. The injected B21 mismatch changed the margin verdict to “Unable to verify” and preserved the original verdict and witness in `result.json`. The discount verdict stayed unchanged. When margin was the only check, the same mismatch changed the exit code from 1 to 2. [CLI verdict regressions](../backend/tests/test_cli.py#L399)

Review found an output alias that let `result.json` overwrite a witness workbook. Kiro added preflight checks for input and output aliases, validated witness filenames and destinations, and made the JSON report an atomic, owner-only write. The CLI now also compares stored cache values independently of display formatting. A real LibreOffice run under `umask 077` produced six valid workbooks, matched all 18 cell comparisons, and returned exit 1 with a mode `0600` report. All **44 CLI tests passed**, and the full suite finished at **759 passed, 0 failed, 0 skipped**. [Artifact regressions](../backend/tests/test_cli.py#L729) · [Report permissions regression](../backend/tests/test_cli.py#L768)

## Checking real Calc replay and policy independence

Kiro split Tasks 6.9 and 6.11 between two subagents. The real Calc tests compare all six report cells with Z3 at the 100-to-101 seat transition, require the exact `#DIV/0!` error at 250 seats, and verify that `=+B5` preserves Boolean values. The replay-independence tests change cells outside the checked policy's dependencies and verify that its verdict, witness, and proof fields stay the same. As a control, changing B21 for the margin policy does change its verdict. [Calc integration tests](../backend/tests/test_replay_io.py#L437) · [Replay-independence tests](../backend/tests/test_replay_independence.py#L205)

Review reproduced a failure when a coverage test ran by itself. Kiro replaced the shared counters with 15 explicit cases covering every check and perturbation type, alongside the generated property. The property passed on its own. With LibreOffice enabled, **56 focused tests passed** and the full suite finished at **784 passed, 0 failed, 0 skipped**. With LibreOffice unavailable, **47 focused tests passed and 9 real Calc cases skipped** with an explicit reason. [Coverage cases](../backend/tests/test_replay_independence.py#L203) · [Division-error regression](../backend/tests/test_replay_io.py#L453)

## Running the pricing checks in a browser

Kiro assigned the API, browser UI, deployment material, and compiler regressions to separate agents. The exhaustive oracle tests check the full 20,000-point domain for the supported revisions, including the guarded workbook. A fixture-wide sweep replayed all 28 exported queries in fresh Z3 solvers. The final backend run with LibreOffice passed **1,002 tests with zero failures and zero skips**, including Task 6.10. [Oracle tests](../backend/tests/test_exhaustive_oracle.py) · [Query sweep](../backend/tests/test_query_sweep.py) · [Calc replay property](../backend/tests/test_replay_property_calc.py)

The API runs the existing compiler against uploaded workbooks or three sample revisions. The browser displays the failing deal, distinguishes proven minimal deals from other counterexamples, and exposes the SMT-LIB queries and downloadable witness workbooks. Review exercised the upload cap with streamed requests and verified that a valid workbook succeeds while an oversized body receives HTTP 413. The frontend build and all six unit tests passed. [API tests](../backend/tests/test_web_api.py)

All five Playwright cases passed against both the local Docker container and the public custom domain. The public run confirmed the verdicts for Original, Cap-only, and Repaired, accepted an uploaded workbook, and verified that the downloaded witness contained 101 seats with annual billing and a referral. [Live ProofSheet app](https://proofsheet.aletric.com/) · [Browser acceptance tests](../frontend/e2e/acceptance.e2e.ts)
