#!/usr/bin/env python3
"""Connect the standard KiCad libraries, so that DRC and ERC compare the parts with them.

  kicad_libs.py setup DIR   Write the global library tables to DIR. Set KICAD_CONFIG_HOME=DIR for
                            kicad-cli. The KiCad configuration of the user is not changed.
  kicad_libs.py check       Examine manufacturing/drc_all.txt and manufacturing/erc_report.txt.
                            Stop on each warning that is not in KNOWN.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_board as gb
from verify_erc import find_sym_root

# Warning type -> parts that can have it. Examine a new warning before you add it here.
KNOWN: dict[str, set[str]] = {
    # The generator writes derived symbols as full copies. The pins are the same as in the library.
    "lib_symbol_mismatch": {"U7", "U9", "U10"} | {f"Q{n}" for n in range(1, 10)},
    # K1: longer pads for the Hongfa and the Omron relay. TP1-TP5: on the bottom side.
    "lib_footprint_mismatch": {"K1"} | {f"TP{n}" for n in range(1, 6)},
    # The front of the USB connector is outside the board edge.
    "silk_edge_clearance": {"J3"},
    # The lines of the D5 outline touch each other.
    "silk_overlap": {"D5"},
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
    print(f"  {len(footprints)} footprint and {len(symbols)} symbol libraries connected")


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


def check() -> int:
    failed = False
    for name in ("drc_all.txt", "erc_report.txt"):
        known, bad = unexpected(HERE / "manufacturing" / name)
        for b in bad:
            print(f"  [FAIL] {name}: {b}")
        if not bad:
            print(f"  [PASS] {name}: {known} known warnings, no others")
        failed |= bool(bad)
    return 1 if failed else 0


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "setup":
        setup(Path(sys.argv[2]))
        return 0
    if sys.argv[1:] == ["check"]:
        return check()
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
