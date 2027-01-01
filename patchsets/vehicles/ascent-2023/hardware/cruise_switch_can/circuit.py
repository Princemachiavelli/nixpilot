#!/usr/bin/env python3
"""Values that more than one check or simulation uses.

Vehicle and EyeSight values are only here. Board values are not here: the functions read them from
the netlist in generate_board.py. Used by verify_spice.py, and by the firmware simulation
(firmware/cruise_switch_can/sim/analog_model.py, which also gives them to cosim.py, report.py and
tools/check_board.py).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_board as gb

# --- Vehicle: Subaru service manual (HARNESS_SOURCES.md sections 4 and 5)
# Switch state -> (resistance of the wheel switch in ohm, voltage window at the EyeSight pin in V).
# The manual gives no CRM table: the values for LKAS are an assumption. Measure them on the vehicle.
VEHICLE: dict[str, tuple[float, tuple[float, float]]] = {
    "IDLE": (4020.0, (2.2, 2.4)),
    "RES": (1470.0, (1.6, 1.8)),
    "DIST_UP": (680.0, (1.1, 1.2)),
    "LKAS": (680.0, (1.1, 1.2)),
    "SET": (250.0, (0.5, 0.6)),
    "DIST_DN": (0.0, (0.0, 0.1)),
    "MAIN": (0.0, (0.0, 0.1)),
}
# EyeSight switch input, fitted to this table: 2.3 V at 4020 ohm and 0.55 V at 250 ohm give this
# source. It also gives 1.68 V at 1470 ohm and 1.13 V at 680 ohm (the two other windows).
ECU_V = 2.915
ECU_R = 1075.0

# --- Parts (datasheets.json)
V33 = 3.3
# AO3400A: 48 mOhm maximum at VGS = 2.5 V and 25 C. 0.10 ohm includes a hot junction.
RON_TYP, RON_MIN, RON_MAX = 0.03, 0.02, 0.10
CONTACT_R = 0.1  # HFD4 relay, maximum
RELAY_MS = 3  # HFD4 operate and release time, maximum
# LMR16006X feedback voltage
BUCK_VFB_MIN, BUCK_VFB_TYP, BUCK_VFB_MAX = 0.747, 0.765, 0.782
BUCK_ILIM_TYP, BUCK_ILIM_MAX = 1.2, 1.7  # A

# --- Board: EyeSight net, wheel net, MCU nets and MOSFET gate nets of each line
LINES: dict[str, dict] = {
    "crp": {
        "es": "ES_CR_P",
        "wheel": "WHL_CR_P",
        "sense": "SENSE_WHL_CR_P",
        "adc_es": "ADC_ES_CR_P",
        "adc_wheel": "ADC_WHL_CR_P",
        "channels": ["CH_RES", "CH_SET", "CH_DIST_UP", "CH_DIST_DN", "CH_IDLE"],
    },
    "crm": {
        "es": "ES_CRM",
        "wheel": "WHL_CRM",
        "sense": "SENSE_WHL_CRM",
        "adc_es": "ADC_ES_CRM",
        "adc_wheel": "ADC_WHL_CRM",
        "channels": ["CH_MAIN", "CH_LKAS", "CH_IDLE"],
    },
}


def value(text: str) -> float:
    """ "4.7k" -> 4700.0, "100nF" -> 1e-07, "10uF/50V" -> 1e-05"""
    m = re.match(r"([0-9.]+)(R|k|M|pF|nF|uF|uH)", text)
    if not m:
        raise ValueError(f"part value {text!r}")
    scale = {
        "R": 1.0,
        "k": 1e3,
        "M": 1e6,
        "pF": 1e-12,
        "nF": 1e-9,
        "uF": 1e-6,
        "uH": 1e-6,
    }[m[2]]
    return float(m[1]) * scale


def between(kind: str, a: str, b: str) -> float:
    """Value of the one resistor ("R") or capacitor ("C") between two nets."""
    found = [
        value(c.value)
        for c in gb.COMPONENTS
        if re.fullmatch(rf"{kind}\d+", c.ref) and set(c.pins.values()) == {a, b}
    ]
    if len(found) != 1:
        raise ValueError(
            f"{len(found)} parts of type {kind} between {a} and {b}, expected 1"
        )
    return found[0]


def channel(line: str, gate: str) -> tuple[str, float]:
    """MOSFET that connects the EyeSight line to CRG, and the resistance in series with it."""
    es = LINES[line]["es"]
    for c in gb.COMPONENTS:
        if c.value != "AO3400A" or c.pins["1"] != gate or c.pins["2"] != "CRG":
            continue
        net, total, used = c.pins["3"], 0.0, set()
        while net != es:
            step = [
                r
                for r in gb.COMPONENTS
                if re.fullmatch(r"R\d+", r.ref)
                and net in r.pins.values()
                and r.ref not in used
            ]
            if len(step) != 1:
                break
            used.add(step[0].ref)
            total += value(step[0].value)
            net = next(n for n in step[0].pins.values() if n != net)
        if net == es:
            return c.ref, total
    raise ValueError(f"no MOSFET with gate {gate} between {es} and CRG")
