# ProofSheet by Aletric: Devpost description (DRAFT)

Placeholders in `[PLACEHOLDER: ...]` must be filled in by the submitter. The final Devpost submission is left to the user.

## Tagline

Check an Excel pricing workbook against pricing policies before you release it, with a proof instead of a spot check.

## Inspiration

RevOps and deal-desk leads release pricing workbook revisions after trying a handful of deals. A discount cap or margin floor can still fail at a seat count nobody tried. [PLACEHOLDER: founder's own story, if any]

## What it does

You pick a sample revision or upload an `.xlsx` with a `Pricing` worksheet. ProofSheet compiles the formulas the workbook contains into Z3 and checks two pricing policies (discount cap and margin floor) across the declared domain: 1 to 5,000 whole seats, with annual-billing and referral flags.

Each policy gets one of three verdicts: **Violation found**, **Verified for the stated inputs**, or **Unable to verify**. A violation shows a violating deal. The verification result records whether Z3 proved the deal is the smallest, and the browser tags it "Proven minimal deal" or "Counterexample (minimality not proven)". For the original fixture, the smallest violating deal is 101 seats, annual billing, referral. A separate check reports whether the standalone division in B24 (`=100/(B4-250)`) can fail, which it does at 250 seats.

Results on the three synthetic revisions (from the CLI on the repository fixtures):

| Revision | Discount cap | Margin floor |
| --- | --- | --- |
| original | Violation found at 101 seats, annual, referral (45.0% discount) | Violation found at 101 seats (11.2% margin) |
| cap-only | Verified for the stated inputs | Violation found at 101 seats (18.6% margin) |
| repaired | Verified for the stated inputs | Verified for the stated inputs |

The B24 division check reports a violation at 250 seats on all three revisions.

Witness workbooks are available to download with the violating deal filled in. The browser shows the evaluated cells and lets you inspect and copy the SMT-LIB queries for replay in a fresh Z3 solver.

## How we built it

Python 3.12, openpyxl, and Z3 for the compiler and checks (`backend/compiler/`); FastAPI for one service that serves the browser UI and `POST /api/verify`; React, TypeScript, and Vite for the interface; one Docker image for deployment. The compiler is tested against an independently written exact-arithmetic evaluator. We built the project with Kiro specs, steering files, parallel agents, and a hook; see the Kiro write-up.

## Challenges

- Keeping a valid counterexample when Z3 times out on a follow-up query (documented in `docs/kiro-build-log.md`).
- Keeping exact values (cents, basis points, rationals) through the solver and replay, while rounding only for display.

## What we are proud of

The cap-only worksheet looks like a plausible fix. ProofSheet proves it meets the discount cap and finds the same deal still breaches the margin floor. The repaired worksheet passes both pricing rules across the declared domain. The LibreOffice-enabled backend run passed 1,002 tests, and all five local browser acceptance cases passed.

## What is not built yet

Auto-Heal formula repair, natural-language rule translation, MCP, OpenAI integration, Proof Receipt export, and a full workbook grid are deferred. The web service runs on Z3 alone. LibreOffice Calc replay is available through the CLI.

## Built with

Python, FastAPI, Z3, openpyxl, React, TypeScript, Vite, Docker, Kiro

## Links

- Live demo: [PLACEHOLDER: deployed URL]
- Source repository: [PLACEHOLDER: repository URL]
- Demo video: [PLACEHOLDER: video URL]
- Team: [PLACEHOLDER: names, roles, contact]
- Screenshots: [PLACEHOLDER: original-revision verdicts], [PLACEHOLDER: repaired-revision verdicts], [PLACEHOLDER: witness download]
