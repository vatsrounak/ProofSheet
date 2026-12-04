# ProofSheet by Aletric

[Open the live ProofSheet demo](https://proofsheet.aletric.com/)

ProofSheet checks an Excel pricing workbook against pricing policies before a revision is released. It compiles the formulas the workbook actually contains into Z3, then reports one of three verdicts per policy: **Violation found**, **Verified for the stated inputs**, or **Unable to verify**. A violation comes with a violating deal. The verification result (`result.json`) records whether Z3 proved that deal is the smallest (`minimal`, plus a `minimality_reason` when it is not proven). The browser shows the deal and tags it "Proven minimal deal" or "Counterexample (minimality not proven)". For the original fixture, the smallest violating deal is 101 seats, annual billing, referral. Every reported SMT-LIB query can be replayed in a fresh Z3 solver.

## What is implemented

- Workbook loader, formula parser, dependency graph, and Z3 compiler in `backend/compiler/` (`.kiro/specs/excel-z3-compiler`).
- Pricing policy verification, violating-deal search with minimality proof when possible, price-preservation check between revisions, and a CLI (`python -m backend.compiler verify|preserve`).
- A single web service: `POST /api/verify`, `GET /api/health`, and the built browser UI at `/` (`backend/web/`, `frontend/`).
- Browser inspection of evaluated witness cells and exported SMT-LIB queries, plus witness workbook downloads.
- Three synthetic revisions of one `Pricing` worksheet in `fixtures/`: `original`, `cap-only`, `repaired`.

Not implemented yet: Auto-Heal, natural-language rule translation, the MCP server, OpenAI integration, and Proof Receipt export. Calc (LibreOffice) replay is optional and is off in the web service, so the web report never claims Calc agreement.

## Run locally

Requirements: Python 3.12, Node 20+.

```sh
python3.12 -m venv .venv
.venv/bin/pip install z3-solver openpyxl fastapi uvicorn python-multipart pytest hypothesis
cd frontend && npm ci && npm run build && cd ..
.venv/bin/python -m uvicorn backend.web.app:app --host 0.0.0.0 --port 8000
```

Open http://localhost:8000. Health check: `curl http://localhost:8000/api/health`.

Frontend dev server (UI only, hot reload): `cd frontend && npm run dev`. See `frontend/` for its proxy settings.

### API

`POST /api/verify` takes multipart form data with either an uploaded `.xlsx` or a sample ID (`original`, `cap-only`, `repaired`). It returns `{"report": <result.json>, "downloads": [{"filename", "content_base64"}]}`. A workbook that violates a policy is a normal 200 response. Invalid input returns a clear HTTP error. The form fields are `file` (the upload) and `sample`; send exactly one of them. Downloads are the `*_witness.xlsx` workbooks written by the CLI.

Environment variables (optional):

| Variable | Default | Meaning |
| --- | --- | --- |
| `PORT` | `8000` | Port used by the Docker image |
| `PROOFSHEET_MAX_UPLOAD_BYTES` | 5 MiB | Upload size limit |
| `PROOFSHEET_VERIFY_TIMEOUT_S` | 60 | Per-request verification timeout |
| `PROOFSHEET_FRONTEND_DIST` | `frontend/dist` | Built frontend directory |

## Run with Docker

```sh
docker build -t proofsheet .
docker run --rm -p 8000:8000 proofsheet
# another port:
docker run --rm -e PORT=9000 -p 9000:9000 proofsheet
```

The image is two-stage (Node builds `frontend/dist`, Python 3.12 runs `uvicorn backend.web.app:app --host 0.0.0.0 --port $PORT`). It works with Z3 alone and does not install LibreOffice. Hosting platforms that set `PORT` need no extra configuration.

## CLI

```sh
.venv/bin/python -m backend.compiler verify \
  --workbook fixtures/pricing_rev1_original.xlsx \
  --ruleset fixtures/pricing_ruleset.json \
  --out-dir /tmp/proofsheet-out
```

Exit code: 1 if any verdict is Violation found, else 2 if any is Unable to verify, else 0; 64 for usage errors. Add `--replay` (with `--soffice PATH` or `PROOFSHEET_SOFFICE`) to recalculate witnesses in LibreOffice Calc. `preserve --baseline W1 --candidate W2 --ruleset R` checks that deals that satisfied the policies keep their quoted price.

## Tests

```sh
.venv/bin/python -m pytest backend/tests -q
```

Tests that need LibreOffice are skipped when it is absent; with LibreOffice installed (or `PROOFSHEET_SOFFICE` set) none are skipped.

Verification results:

- Earlier checkpoints (before the latest fixes): 984 backend tests with LibreOffice enabled; 991 passed and 11 skipped (all Calc) on a machine without LibreOffice.
- Latest independent full run with LibreOffice enabled: 1,002 passed, 0 failed, 0 skipped, with one dependency deprecation warning.
- The frontend build and all six unit tests passed. All five Playwright cases passed against the local Docker container and [proofsheet.aletric.com](https://proofsheet.aletric.com/), including a real workbook upload and witness download.

## Built with Kiro

- The [Design-First compiler spec](.kiro/specs/excel-z3-compiler/) defined the expected verdicts, exact witnesses, and Calc replay before implementation.
- Kiro used exact rational arithmetic, checked that the input domain was satisfiable, and tracked division errors on active branches. [File-scoped steering](.kiro/steering/z3-safety.md)
- The [post-task hook](.kiro/hooks/proofsheet-verdict-smoke.json) reran the pricing verdict matrix and the verification failure tests as spec tasks progressed.

See the [Kiro workspace](.kiro/), [Kiro build log](docs/kiro-build-log.md), and [Kiro write-up](docs/submission/kiro-writeup.md) for the implementation and test evidence.

## Submission material

The [Devpost description](docs/submission/devpost-description.md), [demo script](docs/submission/demo-script.md), and [Kiro write-up](docs/submission/kiro-writeup.md) are in `docs/submission/`.
