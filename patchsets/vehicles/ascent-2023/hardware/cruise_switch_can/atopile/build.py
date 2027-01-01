#!/usr/bin/env python3
"""Build the atopile project, examine its value ranges and write its netlist.

build.py --footprints DIR --out FILE

DIR is the KiCad footprint library. atopile wants each footprint next to the .ato file, so this
file makes a copy of the project with links to the library. No part is picked from a catalog and
the network is not used. Two things are added to "ato build":

- Ranges. "ato build" does not evaluate an assertion if it picks no parts, and the solver of atopile
  stops only if an assertion is impossible for all values in the tolerance. Here the rule is
  stricter: for each parameter X with a parameter X_limits, the full range of X must be in X_limits.
- Netlist. FILE gets the parts and nets as JSON for compare.py.
"""

from __future__ import annotations

import argparse
import json
import logging
import multiprocessing
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PARAMS: dict = {}  # name -> numeric parameter of atopile
# Ranges that are not in the limits of interposer.ato: accepted minimum, maximum and reason.
KNOWN = {
    "c1_peak": (0, 53.3, "C1 is rated 50 V. Pulses shorter than 50 us: README, limits"),
    "can_peak": (0, 75, "TJA1042 Table 5 permits 75 V for ISO 7637-2 pulse 2a"),
    "v5_usb": (3.8, 5.5, "USB supply is for DFU and bench work: README, limits"),
}


def prepare(work: Path, footprints: Path) -> None:
    """Copy the project to work and link the footprints of parts/parts.ato."""
    for name in ("ato.yaml", "interposer.ato", "parts/parts.ato"):
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HERE / name, work / name)
    library = {p.name: p for p in footprints.glob("*.pretty/*.kicad_mod")}
    text = (HERE / "parts/parts.ato").read_text(encoding="utf-8")
    for name in set(re.findall(r'footprint="([^"]+)"', text)):
        (work / "parts" / name).symlink_to(library[name])


def check_range(name: str) -> tuple[str, str]:
    from faebryk.core.solver.solver import Solver
    from faebryk.core.solver.utils import Contradiction

    allowed = PARAMS[name + "_limits"].try_extract_superset()
    try:
        real = Solver().simplify_and_extract_superset(
            PARAMS[name].is_parameter.get(), terminal=True
        )
    except Contradiction as e:
        return "FAIL", f"{name}: {e}"
    numbers = real.switch_cast()
    low, high = numbers.get_min_value(), numbers.get_max_value()
    text = f"{name}: {real.pretty_str()} (permitted {allowed.pretty_str()})"
    if allowed.get_min_value() <= low and high <= allowed.get_max_value():
        return (
            ("FAIL", text + ": remove it from KNOWN")
            if name in KNOWN
            else ("PASS", text)
        )
    if name in KNOWN and KNOWN[name][0] <= low and high <= KNOWN[name][1]:
        return "KNOWN", f"{text}. {KNOWN[name][2]}"
    return "FAIL", text


def check_ranges(app) -> int:
    import faebryk.library._F as F

    PARAMS.update(
        (p.get_full_name().removeprefix("App."), p)
        for p in app.get_children(
            direct_only=False, types=F.Parameters.NumericParameter
        )
    )
    names = [n.removesuffix("_limits") for n in PARAMS if n.endswith("_limits")]
    failed = 0
    # Each range needs some seconds. The child processes get the circuit by fork.
    with multiprocessing.get_context("fork").Pool() as pool:
        for result, text in pool.imap(check_range, names):
            failed += result == "FAIL"
            print(f"  [{result}] {text}")
    return failed


def netlist(layout: Path, app) -> dict[str, dict]:
    """Reference -> LCSC part, footprint, pad nets and value, from the board file of atopile."""
    import faebryk.library._F as F
    from faebryk.libs.kicad.fileformats import kicad

    values = {}
    for p in app.get_children(direct_only=False, types=F.Parameters.NumericParameter):
        part, _, name = p.get_full_name().removeprefix("App.").rpartition(".")
        if name in ("resistance", "capacitance", "inductance"):
            numbers = p.try_extract_superset()
            values[part] = [numbers.get_min_value(), numbers.get_max_value()]
    parts = {}
    for fp in kicad.loads(kicad.pcb.PcbFile, layout).kicad_pcb.footprints:
        prop = {p.name: p.value for p in fp.propertys}
        parts[prop["Reference"]] = {
            "lcsc": prop.get("LCSC", ""),
            "footprint": fp.name.split(":")[-1],
            "pins": {p.name: p.net.name for p in fp.pads if p.name and p.net},
            "value": values.get(prop["atopile_address"]),
        }
    return parts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--footprints", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "project"
        prepare(work, args.footprints)
        # atopile writes logs and settings to the home directory
        os.environ |= {
            f"XDG_{k}_HOME": f"{tmp}/{k}" for k in ("STATE", "CACHE", "CONFIG", "DATA")
        }
        os.environ |= {"CI": "1", "FBRK_FULL_SOLVER": "1"}  # CI: no telemetry

        from atopile.build_steps import muster
        from atopile.buildutil import BuildStepContext
        from atopile.config import config

        logging.disable(logging.INFO)
        config.apply_options(None, working_dir=work)
        (build,) = config.builds
        with build:
            ctx = BuildStepContext(build=None)
            for target in muster.select({"update-pcb"}):
                target(ctx)
            parts = netlist(config.build.paths.layout, ctx.require_app())
            failed = check_ranges(ctx.require_app())
    args.out.write_text(json.dumps(parts, indent=1, sort_keys=True) + "\n")
    print(f"  {len(parts)} parts, {failed} value ranges are not correct")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
