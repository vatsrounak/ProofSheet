# How we used Kiro (DRAFT)

Every example below points at a file in this repository. Placeholders in `[PLACEHOLDER: ...]` need real values.

## Specs

The compiler was built from a spec in `.kiro/specs/excel-z3-compiler/`: `requirements.md`, `design.md`, and `tasks.md`. The requirements fix the demo workbook (B4 seats 1 to 5,000, B19 quoted price in cents, B21 margin in basis points, B24 the `=100/(B4-250)` division check) and mark HTTP API, Auto-Heal, UI, MCP, OpenAI, and Proof Receipt as out of scope for that milestone. `tasks.md` tracks each step as a checkbox task with numbered sub-tasks. `docs/kiro-build-log.md` records spec-driven changes, for example a design revision that preserves a valid witness when Z3 times out on a follow-up query (the regression tests are in `backend/tests/test_verify_minimization.py`).

## Steering

Three steering files in `.kiro/steering/`:

- `product.md` (always included): the product, the three verdicts, and the demo scenario.
- `tech.md`: the stack and repository layout (where the compiler, tests, and fixtures live).
- `z3-safety.md` (included when `backend/compiler/**/*.py` is open): exact rational arithmetic, a domain-satisfiability check before each policy, a three-second solver timeout mapped to Unable to verify, and division-by-zero tracking. These rules are enforced by tests such as `backend/tests/test_unable.py` and `backend/tests/test_definedness_property.py`.

## Parallel agents

`docs/kiro-build-log.md` ("Building the workbook loader and parser in parallel") documents delegating the loader and the formula parser to parallel subagents with separate file ownership, then delegating the tests. Tests exposed two parser bugs that were fixed and kept as regression tests. For the web and submission phase, agents owned the API (`backend/web/`), browser UI (`frontend/`), deployment material (`Dockerfile`, `README.md`, `docs/submission/`), and distinct regression test files. The API and UI agents worked from the same upload and response contract, which let the UI agent write acceptance tests while the API was being built. The merged browser tests exercised all three sample revisions, a real upload, and a witness download.

## Tests

Results, from the repository root (`.venv/bin/python -m pytest backend/tests -q`):

- Earlier checkpoint (LibreOffice not installed): 973 passed, 11 skipped, 1 warning.
- Earlier checkpoints: 984 backend tests with LibreOffice enabled; 991 passed and 11 skipped (all Calc) without LibreOffice.
- Latest independent full run with LibreOffice enabled: 1,002 passed, 0 failed, 0 skipped, with one dependency deprecation warning.
- All five Playwright cases passed against the rebuilt local Docker container after the upload-limit fix. The current frontend passed all six unit tests and all five local browser cases. Public deployment verification is pending.

The compiler is checked against an independently written evaluator (`backend/tests/oracle.py`) with unit tests, Hypothesis property tests (for example `test_compiler_oracle_property.py`, `test_policy_properties.py`), and solver query replay tests (`test_query_replay.py`).

Minimality wording: ProofSheet returns a violating deal. The verification result records whether Z3 proved it is the smallest, and the browser tags it "Proven minimal deal" or "Counterexample (minimality not proven)". For the original fixture, the smallest violating deal is 101 seats, annual billing, referral.
## Hook

`.kiro/hooks/proofsheet-verdict-smoke.json` defines the `proofsheet-verdict-smoke` hook. After a task execution (`PostTaskExec`) it runs:

```
.venv/bin/python -m pytest -q -p no:cacheprovider backend/tests/test_verdict_matrix.py backend/tests/test_unable.py
```

These two files check the verdicts across the fixture revisions and the Unable to verify cases, so a task that changes a verdict fails immediately.

## Not covered

Auto-Heal, natural-language rule translation, MCP, and OpenAI were deferred from this milestone.
