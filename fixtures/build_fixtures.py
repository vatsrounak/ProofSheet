"""Generate the synthetic Pricing workbooks used by the compiler tests.

Usage (from the repository root):

    .venv/bin/python fixtures/build_fixtures.py             # full build, needs LibreOffice
    .venv/bin/python fixtures/build_fixtures.py --no-cache --out-dir /tmp/uncached

The fixture is the original openpyxl workbook. A copy is converted by LibreOffice
headless and used ONLY as the source of calculated formula caches: for every formula
cell, the converted cell's <v> and result type are inserted into the original sheet
XML. Non-formula cells (including Boolean inputs B5 and B6) are never touched, because
Calc rewrites Booleans as =FALSE() formulas. This script never computes or hand-writes
cached values. A sidecar, fixture_cache_info.json, records the LibreOffice version
string and the values transferred.

soffice is located through the PROOFSHEET_SOFFICE environment variable, then PATH
(`soffice`, then `libreoffice`).

--no-cache writes formula-only workbooks (no cached values, no fixture_cache_info.json)
and never needs LibreOffice. It is refused unless --out-dir is given, does not resolve
(real path, so symlinks and relative spellings are followed) to the default fixtures
directory, and either does not exist (it is created) or is an empty directory.

Exit codes:
    0  every workbook was built and cached, or --no-cache output was written
    2  invalid --no-cache arguments: no --out-dir, --out-dir is the default fixtures
       directory, or --out-dir exists and is not an empty directory. Nothing is written.
    3  LibreOffice is missing, a conversion failed, or verification failed. Nothing in
       the output directory is changed.

All workbooks are built in a temporary directory and copied over the output directory
only if every one succeeds. Output is deterministic for a given LibreOffice version:
workbook properties, zip entry order, timestamps and compression are fixed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from pathlib import Path

from openpyxl import Workbook

SHEET = "Pricing"
SHEET_PART = "xl/worksheets/sheet1.xml"
SHARED_PART = "xl/sharedStrings.xml"
SIDECAR = "fixture_cache_info.json"
EXIT_BAD_ARGS = 2
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
CELL_RE = re.compile(r"<c r=\"([A-Z]+[0-9]+)\"([^>]*?)(?:/>|>(.*?)</c>)", re.S)
FIXED_TIME = dt.datetime(2024, 1, 1, 0, 0, 0)
ZIP_TIME = (2024, 1, 1, 0, 0, 0)

B18_ORIGINAL = "=IF(B5,1500,0)+IF(B4>100,2000,0)+IF(B6,1000,0)"
B18_THRESHOLD150 = "=IF(B5,1500,0)+IF(B4>150,2000,0)+IF(B6,1000,0)"
B18_CIRCULAR = B18_ORIGINAL + "+B19*0"

B19_REV1 = "=B8*(10000-B18)/10000"
B19_REV2 = "=B8*(10000-MIN(B18,B10))/10000"
B19_REV3 = "=MAX(B8*(10000-MIN(B18,B10))/10000,B9*10000/(10000-B11))"
B19_UNSUPPORTED = "=ROUND(" + B19_REV3[1:] + ",0)"

B24_UNGUARDED = "=100/(B4-250)"
B24_GUARDED = "=IF(B4=250,0,100/(B4-250))"

LABELS = {
    "A4": "Seats",
    "A5": "Annual billing",
    "A6": "Referral",
    "A8": "List price (cents)",
    "A9": "Cost per seat (cents)",
    "A10": "Discount cap (bp)",
    "A11": "Margin floor (bp)",
    "A18": "Total discount (bp)",
    "A19": "Quoted price per seat (cents)",
    "A20": "Effective discount (bp)",
    "A21": "Gross margin (bp)",
    "A22": "Total price (cents)",
    "A24": "Division check",
}

# name -> (B18, B19, B24)
FIXTURES: dict[str, tuple[str, str, str]] = {
    "pricing_rev1_original.xlsx": (B18_ORIGINAL, B19_REV1, B24_UNGUARDED),
    "pricing_rev2_cap_only.xlsx": (B18_ORIGINAL, B19_REV2, B24_UNGUARDED),
    "pricing_rev3_repaired.xlsx": (B18_ORIGINAL, B19_REV3, B24_UNGUARDED),
    "pricing_rev3_guarded.xlsx": (B18_ORIGINAL, B19_REV3, B24_GUARDED),
    "pricing_unsupported.xlsx": (B18_ORIGINAL, B19_UNSUPPORTED, B24_UNGUARDED),
    "pricing_circular.xlsx": (B18_CIRCULAR, B19_REV3, B24_UNGUARDED),
    "pricing_rev1b_threshold150.xlsx": (B18_THRESHOLD150, B19_REV1, B24_UNGUARDED),
}


def build_workbook(path: Path, b18: str, b19: str, b24: str) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    for ref, text in LABELS.items():
        ws[ref] = text
    # Baseline scenario and policy constants.
    ws["B4"] = 50
    ws["B5"] = False
    ws["B6"] = False
    ws["B8"] = 10000
    ws["B9"] = 4884
    ws["B10"] = 4000
    ws["B11"] = 2000
    ws["B18"] = b18
    ws["B19"] = b19
    ws["B20"] = "=(B8-B19)*10000/B8"
    ws["B21"] = "=(B19-B9)*10000/B19"
    ws["B22"] = "=B19*B4"
    ws["B24"] = b24
    wb.properties.creator = "ProofSheet fixtures"
    wb.properties.lastModifiedBy = "ProofSheet fixtures"
    wb.properties.created = FIXED_TIME
    wb.properties.modified = FIXED_TIME
    wb.save(path)
    normalize_zip(path)


def normalize_zip(path: Path) -> None:
    """Rewrite the archive with fixed entry timestamps and a stable entry order."""
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in sorted(src.namelist()):
            info = zipfile.ZipInfo(name, date_time=ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            data = src.read(name)
            if name == "docProps/core.xml":
                # openpyxl stamps `modified` with the current time on save.
                data = re.sub(
                    rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)",
                    rb"\g<1>2024-01-01T00:00:00Z\g<2>",
                    data,
                )
            dst.writestr(info, data)
    tmp.replace(path)


class CacheError(RuntimeError):
    pass


def find_soffice() -> str | None:
    env = os.environ.get("PROOFSHEET_SOFFICE")
    if env:
        return env if (Path(env).is_file() or shutil.which(env)) else None
    return shutil.which("soffice") or shutil.which("libreoffice")


def soffice_version(soffice: str) -> str:
    try:
        proc = subprocess.run([soffice, "--version"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise CacheError(f"cannot run soffice --version: {exc}") from exc
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if proc.returncode != 0 or not lines:
        raise CacheError(f"soffice --version failed (exit {proc.returncode})")
    return lines[0]


def convert_with_libreoffice(soffice: str, src: Path, out_dir: Path) -> Path:
    """Convert a copy of src through LibreOffice. Returns the converted file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as profile:
        cmd = [
            soffice,
            f"-env:UserInstallation=file://{profile}",
            "--headless",
            "--calc",
            "--convert-to",
            "xlsx:Calc MS Excel 2007 XML",
            "--outdir",
            str(out_dir),
            str(src),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.SubprocessError) as exc:
            raise CacheError(f"LibreOffice conversion failed for {src.name}: {exc}") from exc
    result = out_dir / src.name
    if proc.returncode != 0 or not result.is_file():
        raise CacheError(
            f"LibreOffice conversion failed for {src.name} "
            f"(exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
        )
    return result


def read_calc_values(converted: Path) -> dict[str, tuple[str, str]]:
    """Return {ref: (type, text)} for every cell in the converted sheet.

    type is one of number, boolean, string, error. Shared strings are resolved.
    """
    with zipfile.ZipFile(converted) as z:
        shared: list[str] = []
        if SHARED_PART in z.namelist():
            root = ET.fromstring(z.read(SHARED_PART))
            for si in root.iter(f"{NS}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{NS}t")))
        sheet = ET.fromstring(z.read(SHEET_PART))
    values: dict[str, tuple[str, str]] = {}
    for c in sheet.iter(f"{NS}c"):
        ref, t = c.get("r"), c.get("t", "n")
        v = c.find(f"{NS}v")
        if ref is None or v is None or v.text is None:
            continue
        if t == "s":
            values[ref] = ("string", shared[int(v.text)])
        elif t in ("str", "inlineStr"):
            values[ref] = ("string", v.text)
        elif t == "b":
            values[ref] = ("boolean", v.text)
        elif t == "e":
            values[ref] = ("error", v.text)
        else:
            values[ref] = ("number", v.text)
    return values


def split_cells(xml: str) -> list[tuple[str, str, str, str | None]]:
    return [(m.group(0), m.group(1), m.group(2), m.group(3)) for m in CELL_RE.finditer(xml)]


def transfer_caches(original: Path, converted: Path, dest: Path) -> dict[str, dict[str, str]]:
    """Insert Calc's cached values into the original's formula cells; write dest.

    Returns {ref: {"type": ..., "value": ...}} for the transferred cells.
    """
    calc = read_calc_values(converted)
    with zipfile.ZipFile(original) as z:
        entries = [(i, z.read(i.filename)) for i in z.infolist()]
    sheet_xml = dict((i.filename, d) for i, d in entries)[SHEET_PART].decode("utf-8")

    transferred: dict[str, dict[str, str]] = {}

    def patch(m: re.Match[str]) -> str:
        raw, ref, attrs, body = m.group(0), m.group(1), m.group(2), m.group(3)
        if body is None or "<f" not in body:
            return raw  # non-formula cell: untouched
        if ref not in calc:
            raise CacheError(f"{original.name}: LibreOffice produced no cached value for {ref}")
        typ, text = calc[ref]
        if "t=" in attrs:
            raise CacheError(f"{original.name}: formula cell {ref} unexpectedly has a t attribute")
        tattr = {"number": "", "boolean": ' t="b"', "string": ' t="str"', "error": ' t="e"'}[typ]
        if "<v />" not in body:
            raise CacheError(f"{original.name}: formula cell {ref} has no empty <v /> placeholder")
        body = body.replace("<v />", f"<v>{escape(text)}</v>", 1)
        transferred[ref] = {"type": typ, "value": text}
        return f'<c r="{ref}"{tattr}{attrs}>{body}</c>'

    new_xml = CELL_RE.sub(patch, sheet_xml)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as out:
        for info, data in entries:
            ni = zipfile.ZipInfo(info.filename, date_time=ZIP_TIME)
            ni.compress_type = zipfile.ZIP_DEFLATED
            ni.external_attr = info.external_attr
            out.writestr(ni, new_xml.encode("utf-8") if info.filename == SHEET_PART else data)
    verify_transfer(original, dest, transferred)
    return transferred


def verify_transfer(original: Path, final: Path, transferred: dict[str, dict[str, str]]) -> None:
    with zipfile.ZipFile(original) as zo, zipfile.ZipFile(final) as zf:
        if zo.namelist() != zf.namelist():
            raise CacheError(f"{final.name}: zip entry list changed")
        for name in zo.namelist():
            if name != SHEET_PART and zo.read(name) != zf.read(name):
                raise CacheError(f"{final.name}: entry {name} changed")
        old = split_cells(zo.read(SHEET_PART).decode("utf-8"))
        new = split_cells(zf.read(SHEET_PART).decode("utf-8"))
    if [c[1] for c in old] != [c[1] for c in new]:
        raise CacheError(f"{final.name}: cell list changed")
    for (oraw, ref, _, obody), (nraw, _, _, nbody) in zip(old, new):
        if obody is not None and "<f" in obody:
            of = re.search(r"<f[^>]*>.*?</f>", obody, re.S)
            nf = re.search(r"<f[^>]*>.*?</f>", nbody or "", re.S)
            if not of or not nf or of.group(0) != nf.group(0):
                raise CacheError(f"{final.name}: formula changed in {ref}")
            v = re.search(r"<v>(.*?)</v>", nbody or "", re.S)
            if not v or v.group(1) == "":
                raise CacheError(f"{final.name}: formula cell {ref} has no cached value")
            if ref not in transferred:
                raise CacheError(f"{final.name}: formula cell {ref} not recorded")
        elif oraw != nraw:
            raise CacheError(f"{final.name}: non-formula cell {ref} changed")


def publish(stage_files: dict[str, Path], out_dir: Path) -> None:
    """Copy staged files next to their targets, then rename each into place."""
    out_dir.mkdir(parents=True, exist_ok=True)
    temps: dict[str, Path] = {}
    try:
        for name, src in stage_files.items():
            tmp = out_dir / (name + ".new")
            shutil.copyfile(src, tmp)
            temps[name] = tmp
        for name, tmp in temps.items():
            os.replace(tmp, out_dir / name)
    finally:
        for tmp in temps.values():
            tmp.unlink(missing_ok=True)


def check_no_cache_target(out_dir: Path | None, default_dir: Path) -> str | None:
    """Return a reason to refuse --no-cache output to out_dir, or None if it is acceptable."""
    if out_dir is None:
        return "an explicit --out-dir is required"
    resolved = out_dir.resolve()
    if resolved == default_dir.resolve():
        return f"--out-dir {out_dir} is the default fixtures directory"
    if out_dir.exists() or out_dir.is_symlink():
        if not resolved.is_dir():
            return f"--out-dir {out_dir} exists and is not a directory"
        if any(resolved.iterdir()):
            return f"--out-dir {out_dir} is not empty"
    return None


def main(argv: list[str] | None = None) -> int:
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out-dir", type=Path, default=None, help="output directory (default: fixtures/)")
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="write formula workbooks WITHOUT cached values and exit 0; cached values stay missing",
    )
    args = parser.parse_args(argv)
    if args.no_cache:
        problem = check_no_cache_target(args.out_dir, here)
        if problem:
            print(f"ERROR: --no-cache refused: {problem}", file=sys.stderr)
            return EXIT_BAD_ARGS
    out_dir: Path = args.out_dir if args.out_dir is not None else here

    with tempfile.TemporaryDirectory() as stage_name:
        stage = Path(stage_name)
        raw = stage / "raw"
        raw.mkdir()
        for name, (b18, b19, b24) in FIXTURES.items():
            build_workbook(raw / name, b18, b19, b24)

        if args.no_cache:
            publish({n: raw / n for n in FIXTURES}, out_dir)
            print(f"Wrote {len(FIXTURES)} formula workbooks to {out_dir} WITHOUT cached values.")
            print("--no-cache: cached values are missing. Workbooks are not complete fixtures.")
            return 0

        try:
            soffice = find_soffice()
            if soffice is None:
                raise CacheError(
                    "LibreOffice (soffice) was not found. Set PROOFSHEET_SOFFICE or put "
                    "soffice on PATH, then rerun."
                )
            version = soffice_version(soffice)
            final = stage / "final"
            final.mkdir()
            info: dict[str, dict[str, dict[str, str]]] = {}
            for name in FIXTURES:
                converted = convert_with_libreoffice(soffice, raw / name, stage / "converted")
                info[name] = transfer_caches(raw / name, converted, final / name)
            sidecar = final / SIDECAR
            sidecar.write_text(
                json.dumps({"libreoffice_version": version, "workbooks": info}, indent=2, sort_keys=True)
                + "\n",
                encoding="utf-8",
            )
            publish({n: final / n for n in [*FIXTURES, SIDECAR]}, out_dir)
        except CacheError as exc:
            print(f"ERROR: caching step failed, {out_dir} left unchanged: {exc}", file=sys.stderr)
            return 3
    print(f"Wrote {len(FIXTURES)} workbooks with LibreOffice cached values to {out_dir} ({version}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
