#!/usr/bin/env python3
"""Compare src/pins.h with the MCU pin map of the board (analog_table.json from
sim/analog_model.py, which reads the board netlist and the KiCad symbol of the MCU)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: check_pins.py analog_table.json src/pins.h", file=sys.stderr)
        return 2
    board = json.loads(Path(sys.argv[1]).read_text())["pins"]
    header = Path(sys.argv[2]).read_text()
    firmware = {
        m.group(3): f"P{m.group(1)}{m.group(2)}"
        for m in re.finditer(r"PIN\(([A-D]), (\d+), (\w+)\)", header)
    }
    errors = []
    for net, pin in sorted(firmware.items()):
        if board.get(net) != pin:
            errors.append(f"{net}: pins.h has {pin}, the board has {board.get(net)}")
    for net in sorted(set(board) - set(firmware)):
        errors.append(f"{net} ({board[net]}) is on the board but not in pins.h")
    for m in re.finditer(r"#define ADC_CH_(\w+) (\d+)u", header):
        net = "ADC_" + m.group(1)
        if board.get(net) != f"PA{m.group(2)}":
            errors.append(
                f"ADC_CH_{m.group(1)} = {m.group(2)}, but {net} is on {board.get(net)}"
            )
    for e in errors:
        print("PIN MISMATCH:", e)
    if not errors:
        print(f"pins.h agrees with the board netlist ({len(firmware)} pins)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
