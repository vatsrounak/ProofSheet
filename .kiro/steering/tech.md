---
inclusion: always
---

# Stack and repository conventions

Use Python 3.12, FastAPI, openpyxl, Z3, pytest, and Hypothesis for the backend. Use React, TypeScript, and Vite for the frontend. Serve the API and built frontend from one Docker deployment. Use OpenAI for structured rule translation and candidate formula generation. Read credentials from server-side environment variables.

Keep workbook parsing, formula compilation, and solver checks in backend/compiler/. Keep compiler tests in backend/tests/, the interface in frontend/, and synthetic workbooks in fixtures/. Track project steering, specs, and hooks under the root .kiro/ directory.

The first release supports a single Pricing worksheet. The demo domain is 1–5,000 whole seats with Boolean annual-billing and referral flags. Use cents and basis points in the fixture. Preserve exact numeric values for solver checks and counterexample replay. Round percentages for display.

Read cached formula values for display. If an unsupported formula or circular reference affects a checked result, return Unable to verify and show the affected cell. Checks with independent dependencies can still run.

Apply the approved formula change to a copy of the workbook. Reopen and recheck the exported bytes. Record the workbook hash, changed formula, rule, domain, verdict, and replayable SMT-LIB query in the Proof Receipt.
