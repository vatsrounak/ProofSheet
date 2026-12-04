"""Web service: serves the built browser UI and ``POST /api/verify``.

Verification runs the existing CLI (``python -m backend.compiler verify``) in a child
process per request, inside its own temporary directory. A timeout kills the child, so a
stuck solver never holds a worker. Replay in Calc is never requested, so the main flow
needs Z3 alone and the report never claims Calc agreement.

Run: ``.venv/bin/python -m uvicorn backend.web.app:app --host 0.0.0.0 --port 8000``
Env: PROOFSHEET_MAX_UPLOAD_BYTES (default 5 MiB), PROOFSHEET_VERIFY_TIMEOUT_S (default 60),
PROOFSHEET_FRONTEND_DIST (default <repo>/frontend/dist).
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Request
from starlette.datastructures import UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "fixtures"
RULESET = FIXTURES / "pricing_ruleset.json"
SAMPLES = {
    "original": FIXTURES / "pricing_rev1_original.xlsx",
    "cap-only": FIXTURES / "pricing_rev2_cap_only.xlsx",
    "repaired": FIXTURES / "pricing_rev3_repaired.xlsx",
}
DEFAULT_MAX_UPLOAD = 5 * 1024 * 1024
DEFAULT_TIMEOUT_S = 60.0
BODY_OVERHEAD = 64 * 1024  # multipart framing allowance on top of the file-size limit
EXIT_USAGE = 64

ArgvBuilder = Callable[[Path, Path, Path], list[str]]


def default_argv(workbook: Path, ruleset: Path, out_dir: Path) -> list[str]:
    return [
        sys.executable, "-m", "backend.compiler", "verify",
        "--workbook", str(workbook), "--ruleset", str(ruleset), "--out-dir", str(out_dir),
    ]


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return default


def _safe_name(name: str | None) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]", "_", Path(name or "").name).lstrip(".")[:100]
    if not base.lower().endswith(".xlsx"):
        base = (base or "workbook") + ".xlsx"
    return base


class BodyTooLarge(Exception):
    """Raised from the wrapped ASGI receive once the request body passes the cap."""


class BodyCapMiddleware:
    """Counts request-body bytes as they arrive and aborts past the cap, so a request
    without Content-Length cannot be buffered or parsed beyond the limit."""

    def __init__(self, app, *, limit: int, path: str):
        self.app, self.limit, self.path = app, limit, path

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != self.path or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        seen = 0

        async def capped():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.limit:
                    scope["proofsheet.body_too_large"] = True
                    raise BodyTooLarge()
            return message

        try:
            await self.app(scope, capped, send)
        except BodyTooLarge:
            await JSONResponse({"detail": _too_large(self.limit)}, status_code=413)(
                scope, receive, send)


def _too_large(max_bytes: int) -> str:
    return f"upload exceeds the {max_bytes}-byte limit"


def create_app(
    *,
    max_upload_bytes: int | None = None,
    timeout_s: float | None = None,
    build_argv: ArgvBuilder = default_argv,
    frontend_dist: Path | None = None,
) -> FastAPI:
    max_bytes = max_upload_bytes if max_upload_bytes is not None else _env_int(
        "PROOFSHEET_MAX_UPLOAD_BYTES", DEFAULT_MAX_UPLOAD)
    timeout = timeout_s if timeout_s is not None else _env_float(
        "PROOFSHEET_VERIFY_TIMEOUT_S", DEFAULT_TIMEOUT_S)
    app = FastAPI(title="ProofSheet", docs_url=None, redoc_url=None)
    app.add_middleware(BodyCapMiddleware, limit=max_bytes + BODY_OVERHEAD, path="/api/verify")

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        return JSONResponse({"detail": "invalid request: send multipart/form-data with "
                             "either 'file' (.xlsx) or 'sample'"}, status_code=400)

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    @app.post("/api/verify")
    async def verify(request: Request):
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > max_bytes + BODY_OVERHEAD:
            raise HTTPException(413, _too_large(max_bytes))
        try:
            form = await request.form()
        except Exception:
            if request.scope.get("proofsheet.body_too_large"):
                raise HTTPException(413, _too_large(max_bytes))
            raise HTTPException(400, "send multipart/form-data with 'file' or 'sample'")
        file, sample = form.get("file"), form.get("sample")
        has_file = isinstance(file, UploadFile) and bool(file.filename or file.size)
        has_sample = isinstance(sample, str) and bool(sample)
        if has_file == has_sample:
            raise HTTPException(400, "send exactly one of 'file' or 'sample'")
        with tempfile.TemporaryDirectory(prefix="proofsheet-") as tmp:
            tmp_dir = Path(tmp)
            in_dir, out_dir = tmp_dir / "in", tmp_dir / "out"
            in_dir.mkdir()
            if has_sample:
                src = SAMPLES.get(sample or "")
                if src is None:
                    raise HTTPException(400, f"unknown sample {sample!r}; "
                                        f"choose one of {', '.join(SAMPLES)}")
                workbook = in_dir / src.name
                shutil.copyfile(src, workbook)  # copy: fixtures are never touched
            else:
                assert isinstance(file, UploadFile)
                data = await file.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise HTTPException(413, _too_large(max_bytes))
                if not data or not zipfile.is_zipfile(io.BytesIO(data)):
                    raise HTTPException(400, "the upload is not a valid .xlsx workbook")
                workbook = in_dir / _safe_name(file.filename)
                workbook.write_bytes(data)
            return await _run(workbook, out_dir, build_argv, timeout)

    dist = frontend_dist if frontend_dist is not None else Path(
        os.environ.get("PROOFSHEET_FRONTEND_DIST", REPO_ROOT / "frontend" / "dist"))
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="ui")
    return app


async def _run(workbook: Path, out_dir: Path, build_argv: ArgvBuilder, timeout: float):
    argv = build_argv(workbook, RULESET, out_dir)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(
        [str(REPO_ROOT / "backend"), str(REPO_ROOT)])}
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=REPO_ROOT, env=env, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        _kill(proc)
        await proc.wait()
        raise HTTPException(504, f"verification exceeded the {timeout:g}-second limit")
    except BaseException:
        _kill(proc)
        raise
    text = stderr.decode("utf-8", "replace").strip()
    if proc.returncode == EXIT_USAGE:
        msg = text.removeprefix("error:").strip() or "the workbook could not be read"
        raise HTTPException(400, msg)
    result = out_dir / "result.json"
    if proc.returncode not in (0, 1, 2) or not result.is_file():
        raise HTTPException(500, "verification failed unexpectedly")
    report = json.loads(result.read_text(encoding="utf-8"))
    downloads = [
        {"filename": p.name, "content_base64": base64.b64encode(p.read_bytes()).decode("ascii")}
        for p in sorted(out_dir.glob("*_witness.xlsx"))
    ]
    return {"report": report, "downloads": downloads}


def _kill(proc: asyncio.subprocess.Process) -> None:
    import signal
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


app = create_app()
