#!/usr/bin/env python3
"""DC model of the switch network of the cruise switch interposer, solved with ngspice.

The netlist is made from the component list of the board generator
(hardware/cruise_switch_can/generate_board.py): all resistors, the button and idle MOSFETs, the relay
contacts and the net tie. Thus the simulation uses the same values as the PCB and the BOM.

External parts, from hardware/cruise_switch_can/circuit.py:
  - EyeSight switch input: a voltage source with a resistor, fitted to the voltage table of the
    Subaru service manual.
  - Steering wheel switch: one resistance from each wheel line to CRG.

Output: a JSON file with
  "pins":  net name -> MCU port pin (from the board netlist and the KiCad symbol of the MCU)
  "lines": for each line, relay state, closed channels (the last bit is the idle resistor) and
           wheel resistance:
           [EyeSight line voltage, ES monitor ADC pin voltage, wheel sense ADC pin voltage]
  "windows", "tau_ms", "monitor_ratio", "pull_up": values for cosim.py, report.py and check_board.py
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_HW = HERE.parent.parent.parent / "hardware" / "cruise_switch_can"

SWITCH_ROFF = 6e6  # AO3400A leakage: 5 uA maximum at 30 V and 55 C
OPEN_R = 1e12
RELAY_OFF, RELAY_TRANSIT, RELAY_ON = 0, 1, 2

sys.path.insert(0, os.environ.get("CRUISE_SWITCH_HARDWARE_DIR", str(DEFAULT_HW)))
import generate_board as gb
from circuit import (
    CONTACT_R,
    ECU_R,
    ECU_V,
    LINES,
    RELAY_MS,
    V33,
    VEHICLE,
    between,
    channel,
    value,
)
from circuit import RON_TYP as SWITCH_RON

# Wheel switch resistances, index = "wheel" key in the table
WHEEL_OHM = [OPEN_R, *(VEHICLE[s][0] for s in ("IDLE", "RES", "DIST_UP", "SET")), 0.5]
WHEEL_NAMES = ["open", "idle", "1470", "680", "250", "short"]


def node(net: str, prefix: str) -> str:
    if net == "GND":
        return "0"
    return prefix + re.sub(r"[^A-Za-z0-9]", "_", net.replace("+", "p"))


def line_switches() -> dict[str, dict[str, str]]:
    """Line -> MCU net (CH_x) -> reference of the MOSFET that connects this line to CRG."""
    return {
        name: {gate: channel(name, gate)[0] for gate in line["channels"]}
        for name, line in LINES.items()
    }


def netlist(prefix: str, relay: int, closed: set[str], wheel: dict[str, float]) -> str:
    """One copy of the board. relay: state of K1; closed: MOSFET refs; wheel: net -> Ohm."""
    lines = []
    n = 0

    def res(a: str, b: str, r: float) -> None:
        nonlocal n
        n += 1
        lines.append(f"R{prefix}{n} {node(a, prefix)} {node(b, prefix)} {r:.6g}")

    for c in gb.COMPONENTS:
        if re.fullmatch(r"R\d+", c.ref):
            res(c.pins["1"], c.pins["2"], value(c.value))
        elif c.value == "AO3400A" and c.pins["2"] == "CRG":
            res(
                c.pins["3"],
                c.pins["2"],
                SWITCH_RON if c.ref in closed else SWITCH_ROFF,
            )
        elif c.ref == "K1":
            # Pole 1: 11 common, 12 normally closed, 14 normally open. Pole 2: 21, 22, 24.
            for com, nc, no in (("11", "12", "14"), ("21", "22", "24")):
                res(
                    c.pins[com], c.pins[nc], CONTACT_R if relay == RELAY_OFF else OPEN_R
                )
                res(c.pins[com], c.pins[no], CONTACT_R if relay == RELAY_ON else OPEN_R)
        elif c.ref == "NT1":
            res(c.pins["1"], c.pins["2"], 1e-3)
    lines.append(f"V{prefix}33 {node('+3V3', prefix)} 0 DC {V33}")
    for line in LINES.values():
        lines.append(
            f"V{prefix}{line['es']} {prefix}ecu_{line['es']} {node('CRG', prefix)} DC {ECU_V}"
        )
        res_name = f"R{prefix}ecu_{line['es']}"
        lines.append(
            f"{res_name} {prefix}ecu_{line['es']} {node(line['es'], prefix)} {ECU_R}"
        )
        lines.append(
            f"R{prefix}whl_{line['wheel']} {node(line['wheel'], prefix)} {node('CRG', prefix)} "
            f"{wheel[line['wheel']]:.6g}"
        )
    return "\n".join(lines)


def solve(cases: list[tuple[int, set, dict]]) -> list[dict[str, float]]:
    """Solve all cases in one ngspice run. Returns, for each case, net name -> voltage."""
    want = sorted(
        {ln[k] for ln in LINES.values() for k in ("es", "adc_es", "adc_wheel")}
    )
    parts = ["* cruise_switch_can switch network", ".option rshunt=1e12"]
    prints = []
    for i, (relay, closed, wheel) in enumerate(cases):
        prefix = f"c{i}_"
        parts.append(netlist(prefix, relay, closed, wheel))
        prints += [f"v({node(net, prefix)})" for net in want]
    parts += [".op", ".control", "run"]
    for chunk in range(0, len(prints), 6):
        parts.append("print " + " ".join(prints[chunk : chunk + 6]))
    parts += ["quit", ".endc", ".end", ""]
    with tempfile.NamedTemporaryFile("w", suffix=".cir", delete=False) as f:
        f.write("\n".join(parts))
        cir = Path(f.name)
    try:
        r = subprocess.run(
            ["ngspice", "-b", str(cir)], capture_output=True, text=True, check=True
        )
    finally:
        cir.unlink(missing_ok=True)
    vals = {
        m.group(1): float(m.group(2))
        for m in re.finditer(
            r"^\s*v\(([a-z0-9_]+)\)\s*=\s*([-+0-9.eE]+)", r.stdout, re.MULTILINE
        )
    }
    out = []
    for i in range(len(cases)):
        prefix = f"c{i}_"
        out.append({net: vals[node(net, prefix).lower()] for net in want})
    return out


def mcu_pins(sym_dir: Path) -> dict[str, str]:
    """Net name -> port pin name (PB2 ...) from the U10 netlist and the KiCad MCU symbol."""
    text = (sym_dir / "MCU_ST_STM32G0.kicad_sym").read_text()

    def symbol_block(name: str) -> str:
        start = text.index(f'\t(symbol "{name}"')
        end = text.find('\n\t(symbol "', start + 10)
        return text[start : end if end > 0 else len(text)]

    block = symbol_block("STM32G0B1RBTx")
    parent = re.search(r'\(extends "([^"]+)"\)', block)
    if parent:
        block = symbol_block(parent.group(1))
    names = {
        m.group(2): m.group(1)
        for m in re.finditer(r'\(name "([^"]+)"[\s\S]*?\(number "([^"]+)"', block)
    }
    u10 = next(c for c in gb.COMPONENTS if c.ref == "U10")
    pins = {net: names[num].split("/")[0] for num, net in u10.pins.items()}
    if not pins:
        raise SystemExit("MCU pin names not found in the KiCad symbol")
    return pins


def monitor_ratio(line: dict) -> float:
    """ADC pin voltage / EyeSight line voltage"""
    top, bottom = (
        between("R", line["es"], line["adc_es"]),
        between("R", line["adc_es"], "GND"),
    )
    return bottom / (top + bottom)


def tau_ms() -> dict[str, float]:
    """Time constants of the two ADC filters in ms: EyeSight monitor and wheel sense"""
    es, wheel = set(), set()
    for ln in LINES.values():
        top, bottom = (
            between("R", ln["es"], ln["adc_es"]),
            between("R", ln["adc_es"], "GND"),
        )
        es.add(
            round(
                top * bottom / (top + bottom) * between("C", ln["adc_es"], "GND") * 1e3,
                3,
            )
        )
        r = between("R", ln["sense"], "+3V3") + between(
            "R", ln["sense"], ln["adc_wheel"]
        )
        wheel.add(round(r * between("C", ln["adc_wheel"], "GND") * 1e3, 3))
    (es_ms,), (wheel_ms,) = es, wheel  # the two lines have the same parts
    return {"es": es_ms, "wheel": wheel_ms}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    switches = line_switches()

    keys = []
    cases = []
    for name, line in LINES.items():
        other = next(v for k, v in LINES.items() if k != name)
        chans = line["channels"]
        for relay_state, mask, wheel_idx in itertools.product(
            (RELAY_OFF, RELAY_TRANSIT, RELAY_ON),
            range(1 << len(chans)),
            range(len(WHEEL_OHM)),
        ):
            closed = {
                switches[name][ch] for i, ch in enumerate(chans) if mask & (1 << i)
            }
            wheel = {
                line["wheel"]: WHEEL_OHM[wheel_idx],
                other["wheel"]: VEHICLE["IDLE"][0],
            }
            keys.append((name, f"{relay_state}|{mask}|{wheel_idx}"))
            cases.append((relay_state, closed, wheel))
    solved = solve(cases)
    table: dict[str, dict[str, list[float]]] = {name: {} for name in LINES}
    for (name, key), volts in zip(keys, solved):
        line = LINES[name]
        table[name][key] = [
            round(volts[line["es"]], 5),
            round(volts[line["adc_es"]], 5),
            round(volts[line["adc_wheel"]], 5),
        ]
    pins = mcu_pins(gb.find_kicad_dir("symbol"))
    used = {
        net: pins_net
        for net, pins_net in pins.items()
        if net.startswith(("CH_", "RELAY_EN", "ADC_", "LED_", "CAN_"))
    }
    doc = {
        "source": "ngspice DC solution of the board netlist (generate_board.py)",
        "ecu": {"volts": ECU_V, "ohms": ECU_R},
        "windows": {state: window for state, (_, window) in VEHICLE.items()},
        "tau_ms": tau_ms(),
        "monitor_ohms": sum(
            between("R", LINES["crp"]["adc_es"], net)
            for net in (LINES["crp"]["es"], "GND")
        ),
        "channel_ohms": {
            f"{name}:{gate.removeprefix('CH_')}": channel(name, gate)[1]
            for name, line in LINES.items()
            for gate in line["channels"]
        },
        "monitor_ratio": {name: monitor_ratio(line) for name, line in LINES.items()},
        "pull_up": {
            name: between("R", ln["sense"], "+3V3") for name, ln in LINES.items()
        },
        "wheel_names": WHEEL_NAMES,
        "wheel_ohms": WHEEL_OHM,
        "channels": {name: line["channels"] for name, line in LINES.items()},
        "relay_net": "RELAY_EN",
        "relay_ms": RELAY_MS,
        "adc_nets": {
            name: [line["adc_es"], line["adc_wheel"]] for name, line in LINES.items()
        },
        "pins": used,
        "lines": table,
    }
    args.out.write_text(json.dumps(doc, indent=1, sort_keys=True))
    print(f"{len(cases)} operating points solved with ngspice -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
