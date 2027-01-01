#!/usr/bin/env python3
"""Compare the second description of the circuit (interposer.ato) with the KiCad schematic and the BOM.

compare.py NETLIST    NETLIST is the file that build.py writes.

The net names can be different: two nets are equal if they connect the same pins. The comparison
of the schematic with the board is in the KiCad DRC, and verify_gerber.py compares the Gerber files.
"""

from __future__ import annotations

import csv
import json
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

BOARD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BOARD))
from circuit import value

# Parts with two equal terminals. C1 is polarized.
NO_POLARITY = re.compile(r"(R|L|F|SW|JP|NT)\d+|C(?!1$)\d+")
Nets = dict[str, frozenset[str]]


def terminal(ref: str, pad: str) -> str:
    if NO_POLARITY.fullmatch(ref):
        return ref
    if ref == "X1":  # 1 and 3: crystal, 2 and 4: case
        return f"X1.{'crystal' if pad in '13' else 'case'}"
    return f"{ref}.{pad}"


def connected(nets: dict[str, list[tuple[str, str]]]) -> Nets:
    """Nets with two or more pins. Two resistors in series are one part: their order has no effect."""
    found = {
        name: frozenset(terminal(*pin) for pin in pins)
        for name, pins in nets.items()
        if len(pins) > 1
    }
    for name, pins in list(found.items()):
        if len(pins) == 2 and all(re.fullmatch(r"R\d+", p) for p in pins):
            del found[name]
            chain = "+".join(sorted(pins))
            found = {
                n: frozenset(chain if p in pins else p for p in ps)
                for n, ps in found.items()
            }
    return found


def kicad() -> tuple[dict[str, dict], Nets]:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "netlist.xml"
        subprocess.run(
            ["kicad-cli", "sch", "export", "netlist", "--format", "kicadxml", "-o", out]
            + [BOARD / "cruise_switch_can.kicad_sch"],
            check=True,
            capture_output=True,
        )
        root = ET.parse(out).getroot()
    with (BOARD / "manufacturing/bom_jlcpcb.csv").open(encoding="utf-8") as f:
        lcsc = {
            ref: row["JLCPCB Part #"]
            for row in csv.DictReader(f)
            for ref in row["Designator"].split(",")
        }
    parts = {
        c.attrib["ref"]: {
            "lcsc": lcsc.get(c.attrib["ref"], ""),
            "footprint": c.findtext("footprint", "").split(":")[-1],
            "value": c.findtext("value", ""),
        }
        for c in root.iter("comp")
    }
    nets = {
        n.attrib["name"]: [(p.attrib["ref"], p.attrib["pin"]) for p in n.iter("node")]
        for n in root.iter("net")
    }
    return parts, connected(nets)


def main() -> int:
    ato = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    ato_pins: dict[str, list[tuple[str, str]]] = {}
    for ref, part in ato.items():
        for pad, net in part["pins"].items():
            ato_pins.setdefault(net, []).append((ref, pad))
    ato_nets = connected(ato_pins)
    parts, nets = kicad()
    errors = []

    for ref in sorted(parts.keys() | ato.keys()):
        if ref not in ato or ref not in parts:
            errors.append(f"{ref} is only in {'KiCad' if ref in parts else 'atopile'}")
            continue
        for key in ("lcsc", "footprint"):
            if parts[ref][key] != ato[ref][key]:
                errors.append(
                    f"{ref} {key}: KiCad {parts[ref][key]!r}, atopile {ato[ref][key]!r}"
                )
        if re.fullmatch(r"[RCL]\d+", ref):
            low, high = ato[ref]["value"] or (0, 0)
            if not low <= value(parts[ref]["value"]) <= high < 2 * low:
                errors.append(
                    f"{ref} value: KiCad {parts[ref]['value']}, atopile {low:g} to {high:g}"
                )

    same = set(ato_nets.values())
    for name, pins in sorted(nets.items()):
        if pins in same:
            continue
        near = max(ato_nets, key=lambda n: len(ato_nets[n] & pins))
        errors.append(
            f"net {name}: only in KiCad {sorted(pins - ato_nets[near])}, "
            f"only in atopile ({near}) {sorted(ato_nets[near] - pins)}"
        )
    known = set(nets.values())
    errors += [
        f"net {name} is only in atopile: {sorted(pins)}"
        for name, pins in sorted(ato_nets.items())
        if pins not in known and not any(pins & k for k in known)
    ]

    for e in errors:
        print(f"  [FAIL] {e}")
    if not errors:
        print(
            f"  [PASS] atopile and KiCad: {len(parts)} parts and {len(nets)} nets are equal "
            "(two resistors in series count as one)"
        )
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
