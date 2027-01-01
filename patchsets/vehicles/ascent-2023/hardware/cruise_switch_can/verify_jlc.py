#!/usr/bin/env python3
"""Compare the design with the JLCPCB part catalog.

The file jlc_parts.json is the lock file. It contains, for each LCSC part number: the
manufacturer part number, the package name in the JLCPCB catalog, and the pads and pin names of the
EasyEDA part (JLCPCB uses this footprint for placement).

  verify_jlc.py                Offline check. build.sh and the flake check use it.
  verify_jlc.py --live         Offline check, then compare the part and package names in the lock
                               file with the catalog of today.
  verify_jlc.py --update       Write the lock file again from the catalog. Review the diff. This
                               gets the EasyEDA data only for new parts. To get the data of a part
                               again, delete its line first.
  verify_jlc.py --export FILE  Offline check, then check the BOM file that the JLCPCB order page
                               exports after the match. This is the last check before the order.

The offline check does not trust the package names. "SOT-6" and "TSOT-23-6" can be the same land
pattern, and one name can have different land patterns. The check puts the EasyEDA pads on the
board at the position and rotation in the CPL file and compares them with the KiCad pads.

Pad numbers do not show the polarity: EasyEDA can give number 1 to the anode and KiCad to the
cathode. PAD_ALIAS has these parts, and verify_datasheets.py compares the EasyEDA pin names with the
data sheet, so that a missing or wrong entry is an error.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_board as gb

EASYEDA_UNIT = 0.254  # mm
# Smallest permitted agreement of two pads: common area / total area of the two. On this board the
# correct pads have 0.55 or more. A chip part on the next larger or smaller size has 0.45 or less.
MIN_OVERLAP = 0.5

# EasyEDA pad number -> KiCad pad numbers, for parts with different pad numbers.
# Examine the data sheet before you add a part: a wrong entry hides a wrong polarity.
_ANODE_FIRST = {"2": {"1"}, "1": {"2"}}  # EasyEDA: 2 = K. KiCad: 1 = K.
PAD_ALIAS: dict[str, dict[str, set[str]]] = {
    "C2290": _ANODE_FIRST,
    "C2286": _ANODE_FIRST,
    "C511868": _ANODE_FIRST,
    # DPDT relay: KiCad uses the contact numbers
    "C64399": {
        "1": {"A1"},
        "2": {"12"},
        "3": {"11"},
        "4": {"14"},
        "5": {"24"},
        "6": {"21"},
        "7": {"22"},
        "8": {"A2"},
    },
    # USB-C: EasyEDA joins the double pads and gives numbers to the shield pads
    "C165948": {
        "A1B12": {"A1", "B12"},
        "B1A12": {"B1", "A12"},
        "A4B9": {"A4", "B9"},
        "B4A9": {"B4", "A9"},
        "1": {"SH"},
        "2": {"SH"},
        "3": {"SH"},
        "4": {"SH"},
    },
}


def get_json(url: str) -> dict:
    out = subprocess.run(
        ["curl", "-sS", "--fail", "--max-time", "30", "--retry", "2", url],
        check=True,
        stdout=subprocess.PIPE,
    ).stdout
    return json.loads(out)


def fetch_catalog(lcsc: str) -> dict[str, str]:
    found = get_json(
        f"https://jlcsearch.tscircuit.com/api/search?q={lcsc}&full=true&limit=10"
    )["components"]
    part = next((p for p in found if f"C{p['lcsc']}" == lcsc), None)
    if part is None:
        raise RuntimeError(f"{lcsc} is not in the JLCPCB catalog")
    return {"mfr": part["mfr"], "package": part["package"]}


def fetch_easyeda(lcsc: str, easyeda_dir: Path | None) -> dict:
    """Pads of the footprint, and the pin name in the symbol for each pad number."""
    url = f"https://easyeda.com/api/products/{lcsc}/components?version=6.4.19.5"
    if easyeda_dir:
        reply = json.loads((easyeda_dir / f"{lcsc}.json").read_text(encoding="utf-8"))
    else:
        time.sleep(3)  # EasyEDA blocks fast requests
        reply = get_json(url)
    res = reply["result"]
    if res["dataStr"]["head"]["c_para"].get("Supplier Part", lcsc) != lcsc:
        raise RuntimeError(f"{lcsc}: the EasyEDA data is for a different part")
    data = res["packageDetail"]["dataStr"]
    if isinstance(data, str):
        data = json.loads(data)
    ox, oy = float(data["head"]["x"]), float(data["head"]["y"])
    pads = []
    for shape in data["shape"]:
        if not shape.startswith("PAD~"):
            continue
        f = shape.split("~")
        x, y = float(f[2]) - ox, float(f[3]) - oy
        w, h = float(f[4]), float(f[5])
        # Pads in these footprints have rotations of 0, 90, 180 or 270 degrees
        if 45 < float(f[11] or 0) % 180 < 135:
            w, h = h, w
        pads.append([f[8], *(round(v * EASYEDA_UNIT, 3) for v in (x, y, w, h))])
    if not pads:
        raise RuntimeError(f"{lcsc}: the EasyEDA footprint has no pads")
    names = {}
    for shape in res["dataStr"]["shape"]:
        if shape.startswith("P~"):
            _, _, _, name, number, *_ = shape.split("^^")
            names[number.split("~")[4]] = name.split("~")[4]
    if set(names) != {p[0] for p in pads}:
        raise RuntimeError(
            f"{lcsc}: the EasyEDA symbol and footprint have different pins"
        )
    return {"pads": pads, "pins": names}


def updated_lock(easyeda_dir: Path | None) -> dict[str, dict]:
    """New catalog data for all parts. EasyEDA data only for new parts: it blocks many requests."""
    old = gb.load_jlc_parts()
    codes = {c.lcsc for c in gb.COMPONENTS if c.lcsc and not c.dnp}
    return {
        k: fetch_catalog(k)
        | (
            {name: old[k][name] for name in ("pads", "pins")}
            if k in old
            else fetch_easyeda(k, easyeda_dir)
        )
        for k in sorted(codes, key=lambda s: int(s[1:]))
    }


def dump_lock(parts: dict[str, dict]) -> str:
    """One line for each part, so that the diff is easy to review."""
    rows = [
        f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}"
        for k, v in parts.items()
    ]
    return "{\n" + ",\n".join(rows) + "\n}\n"


def overlap(a: tuple, b: tuple) -> float:
    (ax, ay, aw, ah), (bx, by, bw, bh) = a, b
    ox = min(ax + aw / 2, bx + bw / 2) - max(ax - aw / 2, bx - bw / 2)
    oy = min(ay + ah / 2, by + bh / 2) - max(ay - ah / 2, by - bh / 2)
    common = max(ox, 0.0) * max(oy, 0.0)
    return common / (aw * ah + bw * bh - common)


def check_pads(comp: gb.Comp, part: dict, cpl: dict[str, str]) -> list[str]:
    """Compare the KiCad pads with the EasyEDA pads at the position in the CPL file."""
    cx = float(cpl["Mid X"].removesuffix("mm"))
    cy = -float(cpl["Mid Y"].removesuffix("mm"))
    rot = float(cpl["Rotation"])
    alias = PAD_ALIAS.get(comp.lcsc, {})
    kicad = [
        (p.pad_num, (p.wx, p.wy, p.sx, p.sy))
        for p in gb.parse_footprint_pads(comp)[1]
        if not p.is_npth
    ]
    errors: list[str] = []
    used: set[int] = set()
    for num, x, y, w, h in part["pads"]:
        dx, dy = gb.kicad_rot_point(x, y, rot)
        if 45 < rot % 180 < 135:
            w, h = h, w
        want = alias.get(num, {num})
        hits = {
            i
            for i, (_, box) in enumerate(kicad)
            if overlap((cx + dx, cy + dy, w, h), box) >= MIN_OVERLAP
        }
        used |= hits
        got = {kicad[i][0] for i in hits}
        if got != want:
            errors.append(
                f"{comp.ref} ({comp.lcsc}): EasyEDA pad {num} must be on KiCad pad "
                f"{sorted(want)}, but it is on {sorted(got) or 'no pad'}"
            )
    for i, (num, _) in enumerate(kicad):
        if i not in used:
            errors.append(
                f"{comp.ref} ({comp.lcsc}): KiCad pad {num} has no EasyEDA pad"
            )
    return errors


def check_offline() -> list[str]:
    lock = gb.load_jlc_parts()
    errors: list[str] = []
    placed = [c for c in gb.COMPONENTS if c.lcsc and not c.dnp]

    codes = {c.lcsc for c in placed}
    errors += [f"{k} is not in {gb.JLC_LOCK.name}" for k in sorted(codes - set(lock))]
    errors += [
        f"{k} is in {gb.JLC_LOCK.name}, but the board does not use it"
        for k in sorted(set(lock) - codes)
    ]
    if errors:
        return errors + ["Run verify_jlc.py --update and review the diff"]

    # The files for the order must agree with the generator and the lock file
    for name, want in (
        ("bom_jlcpcb.csv", gb.jlc_bom_rows()),
        ("cpl_jlcpcb.csv", gb.jlc_cpl_rows()),
    ):
        with (gb.MFG_DIR / name).open(newline="", encoding="utf-8") as f:
            if list(csv.reader(f)) != want:
                errors.append(f"{name} is not current. Run build.sh")

    head, *rows = gb.jlc_cpl_rows()
    cpl = {r[0]: dict(zip(head, r, strict=True)) for r in rows}
    for c in placed:
        errors += check_pads(c, lock[c.lcsc], cpl[c.ref])
    if not errors:
        print(f"  [PASS] {len(placed)} parts: package names, pads and rotations agree")
    return errors


def check_live() -> list[str]:
    lock = gb.load_jlc_parts()
    errors = []
    for k, part in lock.items():
        now = fetch_catalog(k)
        was = {name: part[name] for name in now}
        if now != was:
            errors.append(f"{k}: the catalog changed from {was} to {now}")
    if not errors:
        print(f"  [PASS] {len(lock)} parts: the lock file agrees with the catalog")
    return errors


def read_xlsx(path: Path) -> list[dict[str, str]]:
    """First sheet of an XLSX file (the JLCPCB export has the suffix .xls, but it is XLSX)."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            shared = [
                "".join(t.text or "" for t in si.iterfind(".//m:t", ns))
                for si in root.iterfind("m:si", ns)
            ]
        sheet = min(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))
        root = ET.fromstring(z.read(sheet))
    rows = []
    for row in root.iterfind(".//m:row", ns):
        cells = {}
        for c in row.iterfind("m:c", ns):
            col = re.sub(r"\d", "", c.get("r", ""))
            v = c.find("m:v", ns)
            if c.get("t") == "inlineStr":
                cells[col] = "".join(t.text or "" for t in c.iterfind(".//m:t", ns))
            elif v is not None and v.text:
                cells[col] = shared[int(v.text)] if c.get("t") == "s" else v.text
        rows.append(cells)
    return rows


def check_export(path: Path) -> list[str]:
    rows = read_xlsx(path)
    top = next((i for i, r in enumerate(rows) if r.get("A") == "Designator"), None)
    if top is None:
        return [f"{path}: no 'Designator' header, this is not a JLCPCB BOM export"]
    # "Footprint" and "JLCPCB Part #" occur two times. The last one is the matched part.
    col = {name.strip(): letter for letter, name in rows[top].items()}
    missing = {"Designator", "JLCPCB Part #", "Warning", "Qty"} - set(col)
    if missing:
        return [f"{path}: missing columns {sorted(missing)}"]

    want = {c.ref: c.lcsc for c in gb.COMPONENTS if c.lcsc and not c.dnp}
    errors: list[str] = []
    seen: set[str] = set()
    for r in rows[top + 1 :]:
        refs = [s.strip() for s in r.get("A", "").split(",") if s.strip()]
        if not refs:
            continue
        code = r.get(col["JLCPCB Part #"], "")
        for ref in refs:
            seen.add(ref)
            if want.get(ref) != code:
                errors.append(f"{ref}: JLCPCB selected {code}, not {want.get(ref)}")
        if r.get(col["Warning"]):
            errors.append(f"{','.join(refs)}: {r[col['Warning']]}")
        if float(r.get(col["Qty"]) or 0) <= 0:
            errors.append(f"{','.join(refs)}: the order quantity is 0")
    errors += [f"{ref} is not in the export" for ref in sorted(set(want) - seen)]
    if not errors:
        print(f"  [PASS] JLCPCB export: {len(seen)} parts, no warnings")
    return errors


def main() -> int:
    ap = argparse.ArgumentParser(description="Compare the design with JLCPCB")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--update", action="store_true")
    mode.add_argument("--export", type=Path, metavar="FILE")
    ap.add_argument(
        "--easyeda-dir",
        type=Path,
        metavar="DIR",
        help="with --update: read the EasyEDA replies from DIR/<LCSC number>.json",
    )
    args = ap.parse_args()

    if args.update:
        gb.JLC_LOCK.write_text(
            dump_lock(updated_lock(args.easyeda_dir)), encoding="utf-8"
        )
        print(f"Wrote {gb.JLC_LOCK}. Review the diff, then run build.sh")
        return 0

    errors = check_offline()
    if args.live:
        errors += check_live()
    if args.export:
        errors += check_export(args.export)
    for e in errors:
        print(f"  [FAIL] {e}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
