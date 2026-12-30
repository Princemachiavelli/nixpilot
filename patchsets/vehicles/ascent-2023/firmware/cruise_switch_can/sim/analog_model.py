#!/usr/bin/env python3
"""DC model of the switch network of the cruise switch interposer, solved with ngspice.

The netlist is made from the component list of the board generator
(hardware/cruise_switch_can/generate_board.py): all resistors, the PhotoMOS outputs, the relay
contacts and the net tie. Thus the simulation uses the same values as the PCB and the BOM.

External parts:
  - EyeSight switch input: 2.915 V source with 1075 Ohm (fitted to the voltage table of the
    Subaru service manual, see hardware/cruise_switch_can/verify_spice.py).
  - Steering wheel switch: one resistance from each wheel line to CRG.

Output: a JSON file with
  "pins":  net name -> MCU port pin (from the board netlist and the KiCad symbol of the MCU)
  "lines": for each line, relay state, closed channels and wheel resistance:
           [EyeSight line voltage, ES monitor ADC pin voltage, wheel sense ADC pin voltage]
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

ECU_V = 2.915
ECU_R = 1075.0
V_3V3 = 3.3
PHOTOMOS_RON = 0.24  # GAQY212GS typical
PHOTOMOS_ROFF = 1e9
CONTACT_R = 0.1  # HFD4: 100 mOhm maximum
OPEN_R = 1e12

# Wheel switch resistances (Subaru service manual), index = "wheel" key in the table
WHEEL_OHM = [OPEN_R, 4020.0, 1470.0, 680.0, 250.0, 0.5]
WHEEL_NAMES = ["open", "idle", "1470", "680", "250", "short"]

# line -> (relay, EyeSight net, wheel net, ES ADC net, wheel ADC net, PhotoMOS channel nets)
LINES = {
    "crp": {
        "relay": "K1",
        "es": "ES_CR_P",
        "wheel": "WHL_CR_P",
        "adc_es": "ADC_ES_CR_P",
        "adc_wheel": "ADC_WHL_CR_P",
        "channels": ["CH_RES", "CH_SET", "CH_DIST_UP", "CH_DIST_DN"],
    },
    "crm": {
        "relay": "K2",
        "es": "ES_CRM",
        "wheel": "WHL_CRM",
        "adc_es": "ADC_ES_CRM",
        "adc_wheel": "ADC_WHL_CRM",
        "channels": ["CH_MAIN", "CH_LKAS"],
    },
}
RELAY_OFF, RELAY_TRANSIT, RELAY_ON = 0, 1, 2


def load_board(hw_dir: Path):
    sys.path.insert(0, str(hw_dir))
    import generate_board

    return generate_board


def ohms(value: str) -> float:
    m = re.fullmatch(r"([0-9.]+)(R|k|M)", value)
    if not m:
        raise ValueError(f"resistor value {value!r}")
    return float(m.group(1)) * {"R": 1.0, "k": 1e3, "M": 1e6}[m.group(2)]


def node(net: str, prefix: str) -> str:
    if net == "GND":
        return "0"
    return prefix + re.sub(r"[^A-Za-z0-9]", "_", net.replace("+", "p"))


def photomos_channels(gb) -> dict[str, str]:
    """MCU net (CH_x) -> PhotoMOS reference, through the LED series resistor."""
    comps = {c.ref: c for c in gb.COMPONENTS}
    out = {}
    for ref, c in comps.items():
        if c.value != "GAQY212GS":
            continue
        led_net = c.pins["1"]
        drivers = [
            r
            for r in comps.values()
            if re.fullmatch(r"R\d+", r.ref) and led_net in r.pins.values()
        ]
        if len(drivers) != 1:
            raise ValueError(f"{ref}: LED resistor not found")
        mcu_net = next(n for n in drivers[0].pins.values() if n != led_net)
        out[mcu_net] = ref
    return out


def netlist(
    gb, prefix: str, relay: dict[str, int], closed: set[str], wheel: dict[str, float]
) -> str:
    """One copy of the board. relay: K ref -> state; closed: PhotoMOS refs; wheel: net -> Ohm."""
    lines = []
    n = 0

    def res(a: str, b: str, r: float) -> None:
        nonlocal n
        n += 1
        lines.append(f"R{prefix}{n} {node(a, prefix)} {node(b, prefix)} {r:.6g}")

    for c in gb.COMPONENTS:
        if re.fullmatch(r"R\d+", c.ref):
            res(c.pins["1"], c.pins["2"], ohms(c.value))
        elif c.value == "GAQY212GS":
            res(
                c.pins["3"],
                c.pins["4"],
                PHOTOMOS_RON if c.ref in closed else PHOTOMOS_ROFF,
            )
        elif c.ref in ("K1", "K2"):
            state = relay[c.ref]
            # Pole 1: 11 common, 12 normally closed, 14 normally open. Pole 2: 21, (22), 24.
            res(c.pins["11"], c.pins["12"], CONTACT_R if state == RELAY_OFF else OPEN_R)
            res(c.pins["11"], c.pins["14"], CONTACT_R if state == RELAY_ON else OPEN_R)
            res(c.pins["21"], c.pins["24"], CONTACT_R if state == RELAY_ON else OPEN_R)
        elif c.ref == "NT1":
            res(c.pins["1"], c.pins["2"], 1e-3)
    lines.append(f"V{prefix}33 {node('+3V3', prefix)} 0 DC {V_3V3}")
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


def solve(gb, cases: list[tuple[dict, set, dict]]) -> list[dict[str, float]]:
    """Solve all cases in one ngspice run. Returns, for each case, net name -> voltage."""
    want = sorted(
        {ln[k] for ln in LINES.values() for k in ("es", "adc_es", "adc_wheel")}
    )
    parts = ["* cruise_switch_can switch network", ".option rshunt=1e12"]
    prints = []
    for i, (relay, closed, wheel) in enumerate(cases):
        prefix = f"c{i}_"
        parts.append(netlist(gb, prefix, relay, closed, wheel))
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


def mcu_pins(gb, sym_dir: Path) -> dict[str, str]:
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


def find_sym_dir() -> Path:
    env = os.environ.get("KICAD_SYMBOL_DIR")
    if env:
        return Path(env)
    found = sorted(Path("/nix/store").glob("*-kicad-symbols-*/share/kicad/symbols"))
    if not found:
        raise SystemExit("KiCad symbols not found: set KICAD_SYMBOL_DIR")
    return found[-1]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--hardware-dir", type=Path, default=DEFAULT_HW)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    gb = load_board(args.hardware_dir)
    channel_ref = photomos_channels(gb)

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
            closed = {channel_ref[ch] for i, ch in enumerate(chans) if mask & (1 << i)}
            relay = {line["relay"]: relay_state, other["relay"]: RELAY_OFF}
            wheel = {line["wheel"]: WHEEL_OHM[wheel_idx], other["wheel"]: 4020.0}
            keys.append((name, f"{relay_state}|{mask}|{wheel_idx}"))
            cases.append((relay, closed, wheel))
    solved = solve(gb, cases)
    table: dict[str, dict[str, list[float]]] = {name: {} for name in LINES}
    for (name, key), volts in zip(keys, solved):
        line = LINES[name]
        table[name][key] = [
            round(volts[line["es"]], 5),
            round(volts[line["adc_es"]], 5),
            round(volts[line["adc_wheel"]], 5),
        ]
    pins = mcu_pins(gb, find_sym_dir())
    used = {
        net: pins_net
        for net, pins_net in pins.items()
        if net.startswith(("CH_", "RELAY_EN_", "ADC_", "LED_", "CAN_"))
    }
    doc = {
        "source": "ngspice DC solution of the board netlist (generate_board.py)",
        "ecu": {"volts": ECU_V, "ohms": ECU_R},
        "wheel_names": WHEEL_NAMES,
        "wheel_ohms": WHEEL_OHM,
        "channels": {name: line["channels"] for name, line in LINES.items()},
        "relay_nets": {"crp": "RELAY_EN_CRP", "crm": "RELAY_EN_CRM"},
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
