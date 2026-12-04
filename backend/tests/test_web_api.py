"""API tests for the web service (backend/web/app.py). Z3 only: Calc is never needed."""
from __future__ import annotations

import base64
import io
import os
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from web import app as web_app
from web.app import create_app

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "fixtures"
INPUTS = {"B4": 101, "B5": True, "B6": True}
VERIFIED = "Verified for the stated inputs"


@pytest.fixture(scope="module")
def client():
    return TestClient(create_app())


def _verdicts(body):
    return {r["check_id"]: r["verdict"] for r in body["report"]["results"]}


def _post_sample(client, name):
    r = client.post("/api/verify", data={"sample": name})
    assert r.status_code == 200, r.text
    return r.json()


def _assert_witness(body, check_id):
    res = next(r for r in body["report"]["results"] if r["check_id"] == check_id)
    assert res["witness"]["inputs"] == INPUTS


def _err(r, status, fragment):
    assert r.status_code == status, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, str) and fragment in detail


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_sample_original(client):
    body = _post_sample(client, "original")
    v = _verdicts(body)
    assert v["discount_cap"] == v["margin_floor"] == "Violation found"
    _assert_witness(body, "discount_cap")
    _assert_witness(body, "margin_floor")
    kinds = {r["check_id"]: r["kind"] for r in body["report"]["results"]}
    assert kinds["discount_cap"] == kinds["margin_floor"] == "policy"
    assert kinds["no_div_error_B24"] == "defined"  # separate from the pricing policies
    assert v["no_div_error_B24"] == "Violation found"
    assert body["report"]["workbook"]["name"] == "pricing_rev1_original.xlsx"


def test_sample_cap_only(client):
    body = _post_sample(client, "cap-only")
    v = _verdicts(body)
    assert v["discount_cap"] == VERIFIED
    assert v["margin_floor"] == "Violation found"
    _assert_witness(body, "margin_floor")
    assert "no_div_error_B24" in v


def test_sample_repaired(client):
    body = _post_sample(client, "repaired")
    v = _verdicts(body)
    assert v["discount_cap"] == v["margin_floor"] == VERIFIED
    assert "no_div_error_B24" in v
    policies = [r for r in body["report"]["results"] if r["kind"] == "policy"]
    assert len(policies) == 2 and all(r["witness"] is None for r in policies)


def test_no_calc_claim(client):
    body = _post_sample(client, "original")
    assert body["report"]["replay"]["requested"] is False
    assert all(r["replay"] is None for r in body["report"]["results"])


def test_downloads_are_valid_xlsx(client):
    body = _post_sample(client, "original")
    names = {d["filename"] for d in body["downloads"]}
    assert names == {"discount_cap_witness.xlsx", "margin_floor_witness.xlsx",
                     "no_div_error_B24_witness.xlsx"}
    for d in body["downloads"]:
        wb = load_workbook(io.BytesIO(base64.b64decode(d["content_base64"])))
        assert "Pricing" in wb.sheetnames
    disc = next(d for d in body["downloads"] if d["filename"] == "discount_cap_witness.xlsx")
    ws = load_workbook(io.BytesIO(base64.b64decode(disc["content_base64"])))["Pricing"]
    assert ws["B4"].value == 101


def test_repaired_has_no_policy_witness_downloads(client):
    names = {d["filename"] for d in _post_sample(client, "repaired")["downloads"]}
    assert "discount_cap_witness.xlsx" not in names
    assert "margin_floor_witness.xlsx" not in names


def test_real_upload(client):
    data = (FIX / "pricing_rev2_cap_only.xlsx").read_bytes()
    r = client.post("/api/verify", files={"file": ("my quote (v2).xlsx", data)})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["report"]["workbook"]["name"] == "my_quote__v2_.xlsx"
    assert _verdicts(body)["discount_cap"] == VERIFIED
    assert _verdicts(body)["margin_floor"] == "Violation found"


def test_requests_do_not_modify_fixtures(client):
    paths = sorted(FIX.iterdir())
    before = {p: p.read_bytes() for p in paths if p.is_file()}
    _post_sample(client, "original")
    client.post("/api/verify", files={"file": ("a.xlsx", before[FIX / "pricing_rev1_original.xlsx"])})
    assert sorted(FIX.iterdir()) == paths
    assert {p: p.read_bytes() for p in paths if p.is_file()} == before


def test_both_inputs(client):
    data = (FIX / "pricing_rev1_original.xlsx").read_bytes()
    _err(client.post("/api/verify", data={"sample": "original"}, files={"file": ("a.xlsx", data)}),
         400, "exactly one")


def test_neither_input(client):
    _err(client.post("/api/verify", data={}), 400, "exactly one")
    r = client.post("/api/verify")
    assert r.status_code == 400 and isinstance(r.json()["detail"], str)


def test_unknown_sample(client):
    _err(client.post("/api/verify", data={"sample": "../etc/passwd"}), 400, "unknown sample")


def test_not_xlsx(client):
    _err(client.post("/api/verify", files={"file": ("a.xlsx", b"not a workbook")}),
         400, "not a valid .xlsx")


def test_xlsx_without_pricing_sheet(client):
    wb = Workbook()
    wb.active.title = "Other"
    buf = io.BytesIO()
    wb.save(buf)
    r = client.post("/api/verify", files={"file": ("other.xlsx", buf.getvalue())})
    assert r.status_code == 400
    assert isinstance(r.json()["detail"], str) and r.json()["detail"]


def test_oversize():
    small = TestClient(create_app(max_upload_bytes=1000))
    data = (FIX / "pricing_rev1_original.xlsx").read_bytes()
    assert len(data) > 1000
    _err(small.post("/api/verify", files={"file": ("a.xlsx", data)}), 413, "limit")


def test_timeout_returns_504(tmp_path):
    marker = tmp_path / "child-pid"
    script = tmp_path / "sleeper.py"
    script.write_text(
        f"import os,time\nopen({str(marker)!r},'w').write(str(os.getpid()))\ntime.sleep(60)\n")
    app = create_app(timeout_s=1.0, build_argv=lambda w, r, o: [sys.executable, str(script)])
    _err(TestClient(app).post("/api/verify", data={"sample": "original"}), 504, "limit")
    pid = int(marker.read_text())
    time.sleep(0.3)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)  # the child was killed, not left running


def test_concurrent_requests_use_separate_temp_dirs():
    seen, lock = [], threading.Lock()

    def argv(workbook, ruleset, out_dir):
        with lock:
            seen.append((workbook.parent.parent, out_dir))
        return web_app.default_argv(workbook, ruleset, out_dir)

    c = TestClient(create_app(build_argv=argv))
    results = {}

    def go(name):
        results[name] = c.post("/api/verify", data={"sample": name})

    threads = [threading.Thread(target=go, args=(n,)) for n in ("original", "cap-only", "repaired")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(r.status_code == 200 for r in results.values())
    assert len({s[0] for s in seen}) == 3 and len({s[1] for s in seen}) == 3
    assert _verdicts(results["original"].json())["margin_floor"] == "Violation found"
    assert _verdicts(results["repaired"].json())["margin_floor"] == VERIFIED
    assert all(not s[0].exists() for s in seen)  # cleaned up


def test_works_without_soffice(monkeypatch):
    monkeypatch.setenv("PROOFSHEET_SOFFICE", "/nonexistent/soffice")
    body = _post_sample(TestClient(create_app()), "repaired")
    assert body["report"]["replay"]["requested"] is False


def test_serves_frontend_when_present(tmp_path):
    (tmp_path / "index.html").write_text("<h1>ui</h1>")
    c = TestClient(create_app(frontend_dist=tmp_path))
    assert "<h1>ui</h1>" in c.get("/").text
    assert c.get("/api/health").json() == {"status": "ok"}


def test_no_frontend_dist_is_fine(tmp_path):
    c = TestClient(create_app(frontend_dist=tmp_path / "missing"))
    assert c.get("/api/health").status_code == 200


def _multipart_chunks(data: bytes, chunk: int = 8192):
    boundary = "psboundary"
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"a.xlsx\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
    tail = f"\r\n--{boundary}--\r\n".encode()

    def gen():
        yield head
        for i in range(0, len(data), chunk):
            yield data[i:i + chunk]
        yield tail
    return boundary, gen


def _verifier_must_not_run(workbook, ruleset, out_dir):
    raise AssertionError("verifier was started")


def test_streamed_oversize_without_content_length_is_413_before_verifier():
    app = create_app(max_upload_bytes=1000, build_argv=_verifier_must_not_run)
    boundary, gen = _multipart_chunks(b"x" * (200 * 1024))
    r = TestClient(app).post(
        "/api/verify", content=gen(),
        headers={"content-type": f"multipart/form-data; boundary={boundary}"})
    assert "content-length" not in r.request.headers
    _err(r, 413, "limit")


def test_streamed_valid_upload_without_content_length(client):
    data = (FIX / "pricing_rev2_cap_only.xlsx").read_bytes()
    boundary, gen = _multipart_chunks(data, chunk=1024)
    r = client.post("/api/verify", content=gen(), headers={
        "content-type": f"multipart/form-data; boundary={boundary}"})
    assert "content-length" not in r.request.headers
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"report", "downloads"}
    assert _verdicts(body) == _verdicts(_post_sample(client, "cap-only"))
    assert body["report"]["workbook"]["name"] == "a.xlsx"
