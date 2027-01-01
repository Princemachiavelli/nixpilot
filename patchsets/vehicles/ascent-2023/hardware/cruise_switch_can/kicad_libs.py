#!/usr/bin/env python3
"""Tools for build.sh: KiCad libraries, known warnings, stable output files.

kicad_libs.py setup DIR   Write the global library tables to DIR, so that DRC and ERC compare the
                          parts with the KiCad libraries. Set KICAD_CONFIG_HOME=DIR for
                          kicad-cli. The KiCad configuration of the user is not changed.
kicad_libs.py uuids FILE  Replace the random UUIDs that KiCad writes, so that the same input
                          gives the same file.
kicad_libs.py compare DIR Compare the design and order files with a different build of the board
                          in DIR. Dates are ignored. Stop if a file is not current.
kicad_libs.py check       Examine manufacturing/drc_all.txt and manufacturing/erc_report.txt.
                          Stop on each warning that is not in KNOWN. Stop if a rule in
                          cruise_switch_can.kicad_dru names a net or a part that does not exist.
"""

from __future__ import annotations

import re
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_board as gb
from generate_schematic import find_sym_root

# Warning type -> parts that can have it. Examine a new warning before you add it here.
KNOWN: dict[str, set[str]] = {
    # The generator writes derived symbols as full copies. The pins are the same as in the library.
    "lib_symbol_mismatch": {"U7", "U9", "U10"} | {f"Q{n}" for n in range(1, 10)},
    # K1: longer pads for the Hongfa and the Omron relay. JP1: larger holes. TP1-TP5: on the
    # bottom side.
    "lib_footprint_mismatch": {"K1", "JP1"} | {f"TP{n}" for n in range(1, 6)},
    # The front of the USB connector is outside the board edge.
    "silk_edge_clearance": {"J3"},
    # The outline of D4 touches the outline of D1. The cathode marks stay readable.
    "silk_overlap": {"D1", "D4"},
}


def write_table(path: Path, kind: str, libs: list[Path]) -> None:
    if not libs:
        raise RuntimeError(f"No KiCad libraries for {path.name}")
    rows = [
        f'  (lib (name "{p.stem}")(type "KiCad")(uri "{p}")(options "")(descr ""))'
        for p in libs
    ]
    path.write_text("\n".join([f"({kind}", "  (version 7)", *rows, ")", ""]))


def setup(config_home: Path) -> None:
    version = subprocess.run(
        ["kicad-cli", "version"], check=True, capture_output=True, text=True
    ).stdout.strip()
    config = config_home / ".".join(version.split(".")[:2])
    config.mkdir(parents=True, exist_ok=True)
    footprints = sorted(gb.FP_ROOT.glob("*.pretty"))
    symbols = sorted(find_sym_root().glob("*.kicad_sym*"))
    write_table(config / "fp-lib-table", "fp_lib_table", footprints)
    write_table(config / "sym-lib-table", "sym_lib_table", symbols)
    print(
        f"  {len(footprints)} footprint and {len(symbols)} symbol libraries connected"
    )


def unexpected(report: Path) -> tuple[int, list[str]]:
    """Return the number of known warnings and the text of all others."""
    blocks = re.split(r"\n(?=\[)", report.read_text())[1:]
    known, bad = 0, []
    for blk in blocks:
        kind = blk[1 : blk.index("]")]
        refs = set(re.findall(r"(?:Symbol|Footprint| of) ([A-Z#]+\d+)\b", blk))
        if refs and refs <= KNOWN.get(kind, set()):
            known += 1
        else:
            bad.append("\n".join(blk.splitlines()[:5]))
    return known, bad


def unknown_names() -> list[str]:
    """Nets and parts in the DRC rules that are not on the board. KiCad ignores such a rule."""
    rules = (HERE / "cruise_switch_can.kicad_dru").read_text(encoding="utf-8")
    nets = {n for c in gb.COMPONENTS for n in c.pins.values()}
    refs = {c.ref for c in gb.COMPONENTS}
    return sorted(
        set(re.findall(r"NetName == '([^']+)'", rules)) - nets
        | set(re.findall(r"Reference == '([^']+)'", rules)) - refs
    )


def check() -> int:
    failed = False
    if bad_names := unknown_names():
        print(f"  [FAIL] cruise_switch_can.kicad_dru: unknown names {bad_names}")
        failed = True
    for name in ("drc_all.txt", "erc_report.txt"):
        known, bad = unexpected(HERE / "manufacturing" / name)
        for b in bad:
            print(f"  [FAIL] {name}: {b}")
        if not bad:
            print(f"  [PASS] {name}: {known} known warnings, no others")
        failed |= bool(bad)
    return 1 if failed else 0


def stable_uuids(path: Path) -> None:
    ids: dict[str, str] = {}
    path.write_text(
        re.sub(
            r"\b[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}\b",  # version 4: random
            lambda m: ids.setdefault(m[0], gb.uid(f"kicad_{len(ids)}")),
            path.read_text(encoding="utf-8"),
        ),
        encoding="utf-8",
    )


def design_files(root: Path) -> dict[str, str]:
    """Content of the design and order files without the dates."""
    mfg = root / "manufacturing"
    paths = [
        *root.glob("*.kicad_*"),
        *mfg.glob("*.csv"),
        *mfg.glob("harness_*.svg"),
        *(mfg / "gerbers").iterdir(),
    ]
    files = {
        str(p.relative_to(root)): p.read_text(encoding="utf-8")
        for p in paths
        if p.suffix != ".kicad_prl"  # view settings of the KiCad user
    }
    for archive in ("gerbers.zip", "cruise_switch_can.epro2"):
        with zipfile.ZipFile(mfg / archive) as z:
            files |= {f"{archive}/{n}": z.read(n).decode() for n in z.namelist()}
    date = re.compile(r"CreationDate|Created by KiCad|^; DRILL file")
    return {
        name: "\n".join(ln for ln in text.splitlines() if not date.search(ln))
        for name, text in files.items()
    }


def compare(other: Path) -> int:
    a, b = design_files(HERE), design_files(other)
    old = sorted(n for n in a.keys() | b.keys() if a.get(n) != b.get(n))
    for n in old:
        print(f"  [FAIL] {n} is different in {HERE} and {other}")
    if not old:
        print(f"  [PASS] {len(a)} design and order files are current")
    return 1 if old else 0


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "setup":
        setup(Path(sys.argv[2]))
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "uuids":
        stable_uuids(Path(sys.argv[2]))
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "compare":
        return compare(Path(sys.argv[2]))
    if sys.argv[1:] == ["check"]:
        return check()
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
