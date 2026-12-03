"""CLI guard tests for fixtures/build_fixtures.py --no-cache (task 1.2). No LibreOffice needed.

Each rejection test runs a COPY of the generator inside a copied fixtures tree, so the
copy's default directory is the tmp tree and a buggy guard cannot touch the real fixtures.
The real fixtures/ is also hashed before and after as a second check.
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REAL = ROOT / "fixtures"
SEVEN = {
    "pricing_circular.xlsx",
    "pricing_rev1_original.xlsx",
    "pricing_rev1b_threshold150.xlsx",
    "pricing_rev2_cap_only.xlsx",
    "pricing_rev3_guarded.xlsx",
    "pricing_rev3_repaired.xlsx",
    "pricing_unsupported.xlsx",
}
BAD_ARGS = 2


def snapshot(d: Path) -> dict[str, str]:
    return {
        str(p.relative_to(d)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(d.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


@pytest.fixture(autouse=True)
def real_fixtures_unchanged():
    before = snapshot(REAL)
    yield
    assert snapshot(REAL) == before


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    t = tmp_path / "fixtures"
    shutil.copytree(REAL, t, ignore=shutil.ignore_patterns("__pycache__"))
    return t


def run(tree: Path, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(tree / "build_fixtures.py"), *args],
        capture_output=True, text=True, cwd=cwd or tree.parent, timeout=120,
    )


def assert_rejected(proc: subprocess.CompletedProcess[str], tree: Path, before: dict[str, str]) -> None:
    assert proc.returncode == BAD_ARGS, proc.stderr
    assert "--no-cache refused" in proc.stderr
    assert snapshot(tree) == before


def test_no_cache_without_out_dir_rejected(tree: Path) -> None:
    before = snapshot(tree)
    assert_rejected(run(tree, "--no-cache"), tree, before)


@pytest.mark.parametrize("spelling", ["abs", "relative", "dotdot", "symlink"])
def test_no_cache_into_default_dir_rejected(tree: Path, spelling: str) -> None:
    before = snapshot(tree)
    cwd = tree.parent
    if spelling == "abs":
        out = str(tree)
    elif spelling == "relative":
        out = "./fixtures"
    elif spelling == "dotdot":
        out = "fixtures/../fixtures"
    else:
        link = tree.parent / "link_to_fixtures"
        link.symlink_to(tree, target_is_directory=True)
        out = str(link)
    assert_rejected(run(tree, "--no-cache", "--out-dir", out, cwd=cwd), tree, before)


def test_no_cache_into_nonempty_dir_rejected(tree: Path, tmp_path: Path) -> None:
    stale = tmp_path / "stale"
    stale.mkdir()
    (stale / "fixture_cache_info.json").write_text("{}")
    before_stale, before_tree = snapshot(stale), snapshot(tree)
    proc = run(tree, "--no-cache", "--out-dir", str(stale))
    assert_rejected(proc, stale, before_stale)
    assert snapshot(tree) == before_tree


def test_no_cache_into_file_rejected(tree: Path, tmp_path: Path) -> None:
    f = tmp_path / "afile"
    f.write_text("x")
    proc = run(tree, "--no-cache", "--out-dir", str(f))
    assert proc.returncode == BAD_ARGS and f.read_text() == "x"


@pytest.mark.parametrize("exists", [True, False])
def test_no_cache_into_empty_or_new_dir_writes_seven_uncached(tree: Path, tmp_path: Path, exists: bool) -> None:
    out = tmp_path / "uncached"
    if exists:
        out.mkdir()
    proc = run(tree, "--no-cache", "--out-dir", str(out))
    assert proc.returncode == 0, proc.stderr
    assert {p.name for p in out.iterdir()} == SEVEN  # no fixture_cache_info.json, no leftovers
    import openpyxl
    for name in SEVEN:
        wb = openpyxl.load_workbook(out / name)
        ws = wb["Pricing"]
        assert ws["B5"].value is False and ws["B6"].value is False
        for ref in ("B18", "B19", "B20", "B21", "B22", "B24"):
            assert str(ws[ref].value).startswith("=")
        with zipfile.ZipFile(out / name) as z:
            xml = z.read("xl/worksheets/sheet1.xml").decode()
        import re
        for m in re.finditer(r'<c r="([A-Z]+\d+)"[^>]*>(.*?)</c>', xml, re.S):
            if "<f" in m.group(2):
                assert not re.search(r"<v>[^<]+</v>", m.group(2)), m.group(1)
