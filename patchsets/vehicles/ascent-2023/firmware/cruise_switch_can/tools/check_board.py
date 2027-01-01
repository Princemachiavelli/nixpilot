#!/usr/bin/env python3
"""Compare the constants in the firmware with the board and the vehicle.

usage: check_board.py analog_table.json FIRMWARE_DIR

analog_table.json is from sim/analog_model.py. It has the MCU pin map of the board (netlist and KiCad
symbol), the values of the board networks, and the vehicle values of circuit.py. C code cannot read
these files, so this check finds a constant that is not the same:
  - src/pins.h: port pins and ADC channels
  - src/logic.h: decision thresholds (the middle between two adjacent states) and the monitor divider
  - src/logic.c: voltage windows of the read-back
  - tests/test_logic.c: the board and EyeSight model of the host tests
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

LEVELS = ("DIST_DN", "SET", "DIST_UP", "RES", "IDLE")  # from 0 V to the idle voltage
NAMES = ("SHORT", "250", "680", "1470", "IDLE")  # names of these levels in logic.h


def check_pins(table: dict, header: str) -> list[str]:
    board = table["pins"]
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
    return errors


def check_values(table: dict, logic_h: str, logic_c: str, test_c: str) -> list[str]:
    errors: list[str] = []

    def same(name: str, got: float | None, want: float, tolerance: float) -> None:
        if got is None or abs(got - want) > tolerance:
            errors.append(f"{name} is {got}, the board and the vehicle give {want:.4g}")

    def define(name: str) -> float | None:
        m = re.search(rf"#define {name} (\d+)u", logic_h)
        return float(m[1]) if m else None

    # The two lines must have the same parts
    (pull,), (ratio,), (idle,) = (
        set(table["pull_up"].values()),
        set(table["monitor_ratio"].values()),
        {r for name, r in table["channel_ohms"].items() if name.endswith(":IDLE")},
    )
    channels = {name.split(":")[1]: r for name, r in table["channel_ohms"].items()}
    delay = define("IDLE_DELAY_MS")
    if delay is None or delay <= table["relay_ms"]:
        errors.append(
            f"logic.h IDLE_DELAY_MS is {delay}: the relay needs up to {table['relay_ms']} ms"
        )
    windows = [table["windows"][s] for s in LEVELS] + [[table["ecu"]["volts"]] * 2]
    wheel = dict(zip(table["wheel_names"], table["wheel_ohms"], strict=True))
    codes = [
        4095 * r / (r + pull) for r in (0.0, wheel["250"], wheel["680"], wheel["1470"])
    ]
    codes += [4095 * wheel["idle"] / (wheel["idle"] + pull), 4095.0]
    for i, name in enumerate(NAMES):
        middle_mv = (windows[i][1] + windows[i + 1][0]) / 2 * 1000
        same(f"logic.h ES_MV_{name}_MAX", define(f"ES_MV_{name}_MAX"), middle_mv, 10)
        same(
            f"logic.h WHEEL_CODE_{name}_MAX",
            define(f"WHEEL_CODE_{name}_MAX"),
            (codes[i] + codes[i + 1]) / 2,
            2,
        )
    # Full scale of the EyeSight monitor in mV: 3300 mV / divider ratio
    for name, text, pattern in (
        ("logic.h ES_CODE", logic_h, r"\* 4095u\) / (\d+)u\)"),
        ("logic.c read-back", logic_c, r"es_code \* (\d+)u\) / 4095u"),
    ):
        m = re.search(pattern, text)
        same(f"{name}: full scale in mV", float(m[1]) if m else None, 3300 / ratio, 0.5)
    m = re.search(r"window_mv\[5\]\[2\] = \{(.*?)\};", logic_c)
    got = [int(v) for v in re.findall(r"(\d+)u", m[1])] if m else []
    want = [round(v * 1000) for s in LEVELS for v in table["windows"][s]]
    if got != want:
        errors.append(f"logic.c window_mv is {got}, the service manual gives {want}")

    for name, pattern, value in (
        ("EyeSight voltage", r"v_es\[line\] = ([\d.]+) \* r", table["ecu"]["volts"]),
        ("EyeSight resistance", r"/ \(r \+ ([\d.]+)\);", table["ecu"]["ohms"]),
        ("wheel pull-up", r"rw / \(rw \+ ([\d.]+)\)", pull),
        ("wheel idle resistance", r"wheel_ohm\[0\] = ([\d.]+);", wheel["idle"]),
        ("monitor resistance", r"double g = 1\.0 / ([\d.]+);", table["monitor_ohms"]),
        ("idle resistance of the board", r"g \+= 1\.0 / (\d[\d.]*);", idle),
    ):
        m = re.search(pattern, test_c)
        same(f"test_logic.c {name}", float(m[1]) if m else None, value, value * 1e-4)
    m = re.search(r"CHANNEL_OHM\[BTN_COUNT\] = \{0, (.*?)\};", test_c)
    got_ohms = [float(v) for v in m[1].split(",")] if m else []
    for name, ohms in zip(
        ("RES", "SET", "DIST_UP", "DIST_DN", "MAIN", "LKAS"),
        got_ohms or [None] * 6,
        strict=True,
    ):
        same(f"test_logic.c CHANNEL_OHM {name}", ohms, channels[name], 1.0)
    return errors


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    table = json.loads(Path(sys.argv[1]).read_text())
    firmware = Path(sys.argv[2])
    errors = check_pins(table, (firmware / "src/pins.h").read_text()) + check_values(
        table,
        (firmware / "src/logic.h").read_text(),
        (firmware / "src/logic.c").read_text(),
        (firmware / "tests/test_logic.c").read_text(),
    )
    for e in errors:
        print("BOARD MISMATCH:", e)
    if not errors:
        print(
            f"The firmware constants agree with the board ({len(table['pins'])} pins) and the vehicle"
        )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
