#!/usr/bin/env python3
"""Checks of generate_board.py that the KiCad DRC, ERC and the atopile comparison cannot do:

  1. MCU pins against the pin data of STMicroelectronics (STM32_open_pin_data) and the pins that the
     ROM bootloader drives. The pins are in st_pins.json. To write this file again:
     verify_design.py --update-st-pins
  2. Input protection, buck converter values, capacitor distances and ground vias
  3. Wire names on the board and in the harness drawings, and the revision and size in the documents

The connections and the polarity are in verify_datasheets.py and atopile/compare.py, the resistance of
the tracks is in verify_copper.py.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_board as gb
from checks import Report
from circuit import (
    BUCK_ILIM_MAX,
    BUCK_ILIM_TYP,
    BUCK_VFB_MAX,
    BUCK_VFB_MIN,
    BUCK_VFB_TYP,
    value,
)

ST_XML_COMMIT = "3e9ade95efd8e2331b8a53a500d73966f8f840ad"
ST_XML_URL = (
    "https://raw.githubusercontent.com/STMicroelectronics/STM32_open_pin_data/"
    f"{ST_XML_COMMIT}/mcu/STM32G0B1R(B-C-E)Tx.xml"
)
ST_PINS = HERE / "st_pins.json"


# Text on the bottom side at each pin of the two wire connectors. Written by hand from the wire list in
# README.md, so that an error in gb.WIRE_NAMES or in the label positions is found.
WIRES = {
    "J1": {"1": "12V", "2": "GND", "3": "CANH", "4": "CANL"},
    "J2": {"1": "W+", "2": "WM", "3": "G", "4": "E+", "5": "EM", "6": "G"},
}
# The pin of the 24-pin connector at the other end of each wire, in the harness drawings. CAMERA is the
# EyeSight side and CAR is the wheel side. Written by hand from "Terminals" in README.md.
WIRE_ENDS = {
    "J1": {1: ("CAR", 9), 2: ("CAR", 11), 3: ("CAR", 14), 4: ("CAR", 2)},
    "J2": {
        1: ("CAR", 19),
        2: ("CAR", 20),
        3: ("CAR", 7),
        4: ("CAMERA", 19),
        5: ("CAMERA", 20),
        6: ("CAMERA", 7),
    },
}
# Document -> text that must be in it: board revision and size
DOCUMENTS = {
    "README.md": [
        "(Rev {rev})",
        "{w:g} × {h:g} mm board",
        "{w:g} × {h:g} mm, 4 layers",
    ],
    "HARNESS_SOURCES.md": ["Interposer PCB Rev {rev}"],
    "../../CRUISE_SWITCH_TODO.md": [
        "(Rev {rev}, not built)",
        "{w:g} × {h:g} mm and 4 layers",
    ],
    "../../firmware/cruise_switch_can/README.md": ["board Rev {rev})"],
    "../../firmware/cruise_switch_can/src/hal.c": ["board Rev {rev}."],
}

COMPS = {c.ref: c for c in gb.COMPONENTS}
StPins = dict[str, tuple[list[str], set[str], set[str]]]  # names, types, signals

# --- MCU
# Net -> pin and the ST function that it must have
REQUIRED_SIGNALS: dict[str, tuple[str, str]] = {
    "OSC_IN": ("10", "RCC_OSC_IN"),
    "OSC_OUT": ("11", "RCC_OSC_OUT"),
    "NRST": ("12", "PF2-NRST"),
    "ADC_WHL_CRM": ("17", "ADC1_IN0"),
    "ADC_ES_CRM": ("18", "ADC1_IN1"),
    "ADC_ES_CR_P": ("21", "ADC1_IN4"),
    "ADC_WHL_CR_P": ("22", "ADC1_IN5"),
    "USB_DM": ("43", "USB_DM"),
    "USB_DP": ("44", "USB_DP"),
    "SWDIO": ("45", "SYS_SWDIO"),
    "SWCLK_BOOT0": ("46", "SYS_SWCLK"),
    "CAN_RX": ("62", "FDCAN1_RX"),
    "CAN_TX": ("63", "FDCAN1_TX"),
}
# ROM bootloader (AN2606 Rev 71, Table 112, STM32G0B1xx/0C1xx). It runs on a blank chip and at each
# DFU update. A pin that it drives or pulls must not control a button MOSFET, a relay, an LED or the
# CAN transceiver.
BOOT_DRIVEN = {"PA2", "PA6", "PA9", "PB14", "PC10", "PD1"}  # outputs (PA6, PB14: 3.3 V)
BOOT_PULLED = {
    *("PA3", "PA10", "PC11", "PD0"),  # inputs with pull-up
    *("PB6", "PB7", "PB10", "PB11"),  # open-drain with pull-up
    *("PA4", "PA5", "PA7", "PB12", "PB13", "PB15"),  # inputs with pull-down
}
# DS13560 Table 12 note 4: a pull-down can be present at reset (UCPD dead battery)
UCPD_STROBE = {"PA8", "PB15", "PD0", "PD2"}
# DS13560 Table 12 note 1: PC13..PC15 can sink but cannot source current
NO_SOURCE = {"PC13", "PC14", "PC15"}
PASSIVE = "ADC_"  # nets that are only high-impedance analog inputs

# --- Supply
# D2 (SMBJ33A): breakdown voltage at 25 C and approx. at -40 C (0.097 %/K), dynamic resistance,
# maximum clamp voltage at 11.3 A (10/1000 us)
D2_VBR, D2_VBR_COLD, D2_R_DYN, D2_VC_MAX = 36.7, 34.4, 1.12, 53.3
V_JUMP_START = 26.0  # ISO 16750-2, 2023 edition (24 V in the 2012 edition)
V_LOAD_DUMP = 35.0  # suppressed
# U8: LMR16006X data sheet SNVSA24
BUCK_FSW_MIN, BUCK_FSW_TYP, BUCK_FSW_MAX = 595e3, 700e3, 805e3
BUCK_TON_MIN = 80e-9
BUCK_I_RATED = 0.6
VIN_MAX = 36.0
I_LOAD_MAX = (
    0.4  # A: CAN transceiver dominant, one relay coil (28 mA) and the MCU, with margin
)
L1_DCR = 0.266

# Capacitor pad, IC pad, maximum distance (mm)
DECOUPLING = (
    ("C7", "1", "U10", "8", 3.0),
    ("C13", "1", "U8", "5", 3.5),
    ("C14", "1", "U7", "3", 3.0),
    ("C19", "1", "U7", "5", 3.0),
)
# Parts of the buck converter: each ground pad has its own vias (small switching loop)
GROUND_VIAS = ("C13", "D3", "U8", "C3", "C4")


def update_st_pins() -> None:
    """Write st_pins.json from the XML file of ST."""
    with urllib.request.urlopen(ST_XML_URL, timeout=30) as reply:
        xml = reply.read()
    pins: dict[str, list[dict]] = {}
    for el in ET.fromstring(xml).iter():
        if el.tag.endswith("Pin"):
            signals = sorted(s.attrib["Name"] for s in el if s.tag.endswith("Signal"))
            pins.setdefault(el.attrib["Position"], []).append(
                {
                    "name": el.attrib["Name"],
                    "type": el.attrib["Type"],
                    "signals": signals,
                }
            )
    rows = ",\n".join(
        f"    {json.dumps(pos)}: {json.dumps(functions)}"
        for pos, functions in sorted(pins.items(), key=lambda kv: int(kv[0]))
    )
    head = {"source": ST_XML_URL, "sha256": hashlib.sha256(xml).hexdigest()}
    fields = ",\n".join(f"  {json.dumps(k)}: {json.dumps(v)}" for k, v in head.items())
    ST_PINS.write_text(
        f'{{\n{fields},\n  "pins": {{\n{rows}\n  }}\n}}\n', encoding="utf-8"
    )


def load_st_pins() -> StPins:
    doc = json.loads(ST_PINS.read_text(encoding="utf-8"))
    if doc["source"] != ST_XML_URL:
        raise RuntimeError(
            "st_pins.json is not current: run verify_design.py --update-st-pins"
        )
    return {
        pos: (
            [f["name"] for f in functions],
            {f["type"] for f in functions},
            {s for f in functions for s in f["signals"]},
        )
        for pos, functions in doc["pins"].items()
    }


def number(pattern: str, text: str) -> float:
    """The number in a part value or comment."""
    m = re.search(pattern, text)
    if not m:
        raise SystemExit(f"  [FAIL] {text!r} does not have {pattern!r}")
    return float(m[1])


def mcu_pins() -> list[tuple[str, str]]:
    return sorted(COMPS["U10"].pins.items(), key=lambda kv: int(kv[0]))


def check_mcu_supply(rep: Report, st_pins: StPins) -> None:
    """Each power, ground and reference pin is connected."""
    pins = COMPS["U10"].pins
    for pos, (names, types, _) in sorted(st_pins.items(), key=lambda kv: int(kv[0])):
        name = names[0]
        if "Power" not in types and name != "VREF+":
            continue
        if pos not in pins:
            rep.error(f"U10 missing mandatory power pin {pos} ({name})")
            continue
        net, want = pins[pos], "GND" if "VSS" in name else "+3V3"
        rep.check(
            net == want,
            f"U10 pin {pos} ({name}) -> {net}",
            f"U10 pin {pos} ({name}) connected to {net}, expected {want}",
        )


def check_mcu_signals(rep: Report, st_pins: StPins) -> None:
    """Each signal is on its pin, and the pin has the necessary function."""
    for net, (want, signal) in REQUIRED_SIGNALS.items():
        pin = next((p for p, n in mcu_pins() if n == net), None)
        if pin != want:
            rep.error(f"U10 net {net}: on pin {pin}, expected pin {want}")
            continue
        names, _, signals = st_pins[pin]
        where = f"U10 pin {pin} ({'/'.join(names)})"
        rep.check(
            signal in signals or any(signal in n for n in names),
            f"{where} has ST function '{signal}' for net {net}",
            f"{where} lacks ST function '{signal}' (has {sorted(signals)})",
        )
    for pin, net in mcu_pins():
        if net in ("+3V3", "GND") or net in REQUIRED_SIGNALS:
            continue
        names, types, signals = st_pins[pin]
        rep.check(
            "GPIO" in signals and "I/O" in types,
            f"U10 pin {pin} ({names[0]}) valid GPIO for {net}",
            f"U10 pin {pin} ({names[0]}) is NOT a valid GPIO for {net}",
        )


def check_mcu_start(rep: Report, st_pins: StPins) -> None:
    """No output is on a pin that the ROM bootloader or the reset state drives or pulls."""
    for pin, net in mcu_pins():
        if net in ("+3V3", "GND", "USB_DM", "USB_DP"):
            continue
        name = st_pins[pin][0][0]
        m = re.match(r"P[A-F]\d+", name)
        port = m[0] if m else name
        passive = net.startswith(PASSIVE)
        problem = ""
        if port in BOOT_DRIVEN:
            problem = "the ROM bootloader drives this pin"
        elif port in BOOT_PULLED and not passive:
            problem = "the ROM bootloader pulls this pin"
        elif port in UCPD_STROBE:
            problem = "UCPD dead-battery pull-down possible at reset"
        elif port in NO_SOURCE and not passive:
            problem = "PC13..PC15 cannot source current"
        rep.check(
            not problem,
            f"U10 pin {pin} ({port}) -> {net}: "
            + (problem or "no ROM-bootloader, UCPD or PC13-15 conflict"),
        )


def buck_voltage() -> tuple[float, float, float]:
    """Minimum, typical and maximum output: Vout = VFB * (1 + R36/R37), section 8.3.3."""
    ratio = 1.0 + value(COMPS["R36"].value) / value(COMPS["R37"].value)
    # 1 % resistors change the ratio by a maximum of 2 % * (ratio - 1) / ratio
    tol = 0.02 * (ratio - 1.0) / ratio
    return (
        BUCK_VFB_MIN * ratio * (1.0 - tol),
        BUCK_VFB_TYP * ratio,
        BUCK_VFB_MAX * ratio * (1.0 + tol),
    )


def check_feedback(rep: Report) -> None:
    low, typ, high = buck_voltage()
    # Lower limit: the relay coils (verify_spice.py). Upper limit: +5V = buck - D4 must be
    # 5.5 V or less for the TJA1042 and the 5 V relay coils.
    rep.check(
        low >= 5.10 and high <= 5.60,
        f"U8 feedback divider R36/R37 -> {typ:.2f} V "
        f"({low:.2f}..{high:.2f} V with the VFB and resistor tolerances)",
        f"U8 feedback divider gives {typ:.2f} V ({low:.2f}..{high:.2f} V)",
    )
    r37 = COMPS["R37"].value
    good = 1000.0 <= value(r37) <= 100000.0
    rep.check(
        good,
        f"R37 = {r37} is {'' if good else 'not '}in the data sheet range (1k..100k)",
    )


def check_input_protection(rep: Report) -> None:
    """Rule (Littelfuse, TI LM7480-Q1, ST AN2689): the TVS breakdown voltage is above the jump start
    and above the suppressed load dump, and the electronics tolerate the load dump. The TVS clamps
    only the fast pulses."""
    if not COMPS["D2"].value.startswith("SMBJ33A"):
        rep.error(f"D2 is {COMPS['D2'].value}; the input analysis is for SMBJ33A")
    else:
        rep.check(
            D2_VBR_COLD > V_JUMP_START and D2_VBR > V_LOAD_DUMP,
            f"D2 does not conduct at the {V_JUMP_START:.0f} V jump start (VBR {D2_VBR_COLD} V at "
            f"-40 C) or at the {V_LOAD_DUMP:.0f} V suppressed load dump at 25 C (VBR {D2_VBR} V)",
            "D2 breakdown voltage is too low",
        )
    # Cold corner: VBR can be below 35 V. Worst case: source Ri 0.5 ohm, F1 0.15 ohm,
    # constant 35 V for 400 ms (the real pulse decays). Rating: 600 W at 1 ms, extrapolated
    # with t^-0.5 (the data sheet curve ends at 10 ms, so this is an estimate).
    i_dump = (V_LOAD_DUMP - D2_VBR_COLD) / (0.5 + 0.15 + D2_R_DYN)
    p_dump = i_dump * (D2_VBR_COLD + i_dump * D2_R_DYN)
    p_allow = 600.0 * (1e-3 / 0.4) ** 0.5
    rep.check(
        p_dump <= 0.5 * p_allow,
        f"D2 at -40 C in a 35 V load dump: {i_dump:.2f} A, {p_dump:.0f} W for 400 ms "
        f"(estimated limit {p_allow:.0f} W)",
    )
    c1 = COMPS["C1"].value
    rep.check(
        number(r"/(\d+)V", c1) >= 50,
        f"C1 ({c1}) is rated for the 35 V suppressed load dump",
        f"C1 ({c1}) must be rated 50 V or more",
    )
    # D1 (SS34) forward voltage at the board load (approx. 0.1 A): 0.25 V minimum
    v_u8 = V_LOAD_DUMP - 0.25
    rep.check(
        v_u8 <= 60.0,
        f"U8 input at a 35 V load dump is {v_u8:.1f} V or less (60 V recommended maximum)",
    )
    rep.check(
        D2_VC_MAX <= 65.0,
        f"D2 maximum clamp voltage {D2_VC_MAX} V is below the 65 V absolute maximum of U8",
        f"D2 maximum clamp voltage {D2_VC_MAX} V is above the U8 absolute maximum",
    )
    d3 = COMPS["D3"]
    v_d3 = number(r"(\d+)V", d3.comment)
    rep.check(
        v_d3 >= 1.25 * D2_VC_MAX,
        f"D3 ({d3.value}, {v_d3:.0f} V) has 25 % margin above the clamp voltage",
        f"D3 ({d3.value}) reverse voltage is too low for {D2_VC_MAX} V",
    )


def check_buck_output(rep: Report) -> None:
    """Output capacitors (section 9.2.2). The compensation is internal."""
    caps = sorted(
        r
        for r, c in COMPS.items()
        if r.startswith("C") and set(c.pins.values()) == {"+5V_BUCK", "GND"}
    )
    if any("Elec" in COMPS[r].comment for r in caps):
        rep.error("Buck output has an electrolytic capacitor (ESR not specified)")
    # 10 uF 50 V X5R 1206 at 5.4 V DC bias: 70 % of nominal (typical value)
    c_eff = 0.70 * sum(value(COMPS[r].value.split("/")[0]) for r in caps)
    rep.check(
        4.7e-6 <= c_eff <= 100e-6,
        f"Buck output {caps}: {c_eff * 1e6:.0f} uF effective (data sheet range 4.7..100 uF)",
        f"Buck output capacitance {c_eff * 1e6:.1f} uF is not in 4.7..100 uF",
    )
    # Data sheet Equation 5: Cout > 2 * dI / (fsw * dV) for a load step
    c_step = 2.0 * (I_LOAD_MAX - 0.03) / (BUCK_FSW_MIN * 0.03 * buck_voltage()[1])
    rep.check(
        c_eff >= c_step,
        f"Buck output capacitance is above {c_step * 1e6:.1f} uF "
        "(data sheet Equation 5: 0.03 A to 0.4 A step, 3 % deviation)",
        f"Buck output capacitance is below {c_step * 1e6:.1f} uF (Equation 5)",
    )


def check_buck_inductor(rep: Report) -> None:
    v_low, v_buck, _ = buck_voltage()
    l1 = COMPS["L1"]
    henry = value(l1.value)
    # Data sheet Equation 1 with KIND = 0.4 and the rated device current
    l_min = (
        (VIN_MAX - v_buck) / (BUCK_I_RATED * 0.4) * v_buck / (VIN_MAX * BUCK_FSW_TYP)
    )
    rep.check(
        henry * 0.8 >= l_min,
        f"L1 = {l1.value} (-20 %) is above the data sheet minimum of "
        f"{l_min * 1e6:.0f} uH (Equation 1)",
        f"L1 = {l1.value} is below the data sheet value of {l_min * 1e6:.0f} uH",
    )
    # Peak inductor current at the maximum load, with L -20 % and the minimum frequency
    ripple = (VIN_MAX - v_buck) * v_buck / (VIN_MAX * henry * 0.8 * BUCK_FSW_MIN)
    i_peak = I_LOAD_MAX + ripple / 2.0
    rated = number(r"([0-9.]+)A", l1.comment)
    rep.check(
        i_peak <= 0.7 * rated,
        f"L1 peak current {i_peak:.2f} A at {I_LOAD_MAX} A load is below 70 % of its {rated} A rating",
        f"L1 peak current {i_peak:.2f} A is too near its {rated} A rating",
    )
    if rated < BUCK_ILIM_MAX:
        rep.check(
            True,
            f"INFO: L1 rating {rated} A is below the U8 current limit "
            f"({BUCK_ILIM_TYP} A typical, {BUCK_ILIM_MAX} A maximum): a continuous short circuit "
            "on +5V can saturate L1 (the Rev 2.1 margin was worse: 0.85 A against 4 A)",
        )
    # Minimum on-time at the maximum input voltage and at the clamp voltage
    for v_in in (VIN_MAX, D2_VC_MAX):
        t_on = v_low / v_in / BUCK_FSW_MAX
        rep.check(
            t_on >= 1.25 * BUCK_TON_MIN,
            f"U8 on-time at {v_in:.1f} V input is {t_on * 1e9:.0f} ns "
            f"(minimum {BUCK_TON_MIN * 1e9:.0f} ns)",
        )
    # Low line: maximum duty cycle 96 %, switch 0.9 Ohm typical, L1 DCR, D1 drop
    v_out = 0.96 * (6.0 - 0.3 - I_LOAD_MAX * 0.9) - I_LOAD_MAX * L1_DCR
    rep.check(
        True,
        f"INFO: at 6 V battery and {I_LOAD_MAX} A the buck output is approx. {v_out:.1f} V "
        "(dropout); the relay then stays in bypass, which is the safe state",
    )


def check_decoupling(rep: Report) -> None:
    def at(ref: str, pad: str) -> tuple[float, float]:
        pads = gb.parse_footprint_pads(COMPS[ref])[1]
        return next((p.wx, p.wy) for p in pads if p.pad_num == pad)

    for cap, cap_pad, ic, ic_pad, limit in DECOUPLING:
        dist = math.dist(at(cap, cap_pad), at(ic, ic_pad))
        rep.check(
            dist <= limit,
            f"{cap}.{cap_pad} is {dist:.1f} mm from {ic}.{ic_pad} (limit {limit} mm)",
        )


def check_ground_vias(rep: Report) -> None:
    pads = {
        ref: next(p for p in gb.parse_footprint_pads(COMPS[ref])[1] if p.net == "GND")
        for ref in GROUND_VIAS
    }
    count = dict.fromkeys(pads, 0)
    for x, y, _, _, net in gb.all_vias():
        dist, ref = min(
            (
                math.hypot(
                    max(abs(x - p.wx) - p.sx / 2, 0), max(abs(y - p.wy) - p.sy / 2, 0)
                ),
                ref,
            )
            for ref, p in pads.items()
        )
        if net == "GND" and dist <= 1.5:
            count[ref] += 1
    for ref, n in count.items():
        rep.check(
            n >= 2,
            f"{ref} ground pad: {n} vias to the GND plane within 1.5 mm (minimum 2)",
        )


def check_wire_names(rep: Report) -> None:
    """Text on the bottom side of the finished PCB file."""
    pcb = (HERE / "cruise_switch_can.kicad_pcb").read_text(encoding="utf-8")
    found = re.findall(
        r'\(gr_text "([^"]*)"\s+\(at ([-\d.]+) ([-\d.]+)[^)]*\)\s+\(layer "B\.SilkS"',
        pcb,
    )
    texts = [(text, (float(x), float(y))) for text, x, y in found]
    wrong = []
    for ref, wires in WIRES.items():
        for p in gb.parse_footprint_pads(COMPS[ref])[1]:
            if p.pad_num in wires:
                near = min(texts, key=lambda t: math.dist(t[1], (p.wx, p.wy)))[0]
                if near != wires[p.pad_num]:
                    wrong.append(
                        f"{ref}.{p.pad_num} is {wires[p.pad_num]}, but the text is {near}"
                    )
    rep.check(
        not wrong,
        "The text at each pin of J1 and J2 is the name of its wire",
        "Wire names on the bottom side: " + "; ".join(wrong),
    )
    if not any(f"Rev {gb.BOARD_REV} " in text for text, _ in texts):
        rep.error(f"No text with Rev {gb.BOARD_REV} on the bottom side")


def pin_numbers(pins: list[int | str]) -> list[int]:
    """WireViz pins: [1, 4-6] is 1, 4, 5, 6."""
    ends = [[int(n) for n in str(p).split("-")] for p in pins]
    return [n for e in ends for n in range(e[0], e[-1] + 1)]


def check_harnesses(rep: Report) -> None:
    """J1 and J2 in the WireViz files: the names of the pins and the other ends of the wires."""
    common = (HERE / "harness/common.yml").read_text(encoding="utf-8")
    for path in sorted((HERE / "harness").glob("*.yml")):
        if path.name == "common.yml":
            continue
        doc = yaml.safe_load(common + path.read_text(encoding="utf-8"))
        wrong = [
            f"pin names of {ref}"
            for ref, names in WIRES.items()
            if doc["connectors"][ref]["pinlabels"] != list(names.values())
        ]
        ends: dict[str, dict[int, tuple[str, int]]] = {ref: {} for ref in WIRES}
        for first, _, last in doc["connections"]:
            ((a, a_pins),), ((b, b_pins),) = first.items(), last.items()
            for x, y in zip(pin_numbers(a_pins), pin_numbers(b_pins), strict=True):
                for ref, pin, end in ((a, x, (b, y)), (b, y, (a, x))):
                    if ref in ends:
                        ends[ref][pin] = end
        wrong += [f"wires of {ref}" for ref in WIRES if ends[ref] != WIRE_ENDS[ref]]
        rep.check(
            not wrong,
            f"harness/{path.name}: J1 and J2 agree with the board",
            f"harness/{path.name}: wrong {', '.join(wrong)}",
        )


def check_documents(rep: Report) -> None:
    for name, wanted in DOCUMENTS.items():
        doc = (HERE / name).read_text(encoding="utf-8")
        for text in wanted:
            text = text.format(rev=gb.BOARD_REV, w=gb.BOARD_W, h=gb.BOARD_H)
            if text not in doc:
                rep.error(f"{name} does not have the text {text!r}")


def check_ldo(rep: Report) -> None:
    """U9 dropout at 100 mA: 0.25 V typical, 0.68 V maximum. At VBUS 4.75 V, +5V is approx. 4.5 V."""
    u9 = COMPS["U9"].value
    rep.check(
        u9.startswith("XC6206P332"),
        f"U9 ({u9}) 3.3 V LDO: dropout 0.68 V maximum at 100 mA, headroom 1.2 V on USB with VBUS 4.75 V",
        f"U9 is {u9}; the dropout analysis is for XC6206P332",
    )


def main() -> int:
    rep = Report()
    print("\n=== 1. STMicroelectronics Official XML Check (STM32G0B1RBT6) ===")
    st_pins = load_st_pins()
    check_mcu_supply(rep, st_pins)
    check_mcu_signals(rep, st_pins)
    check_mcu_start(rep, st_pins)
    print("\n=== 2. Input protection, buck converter, placement and documents ===")
    check_feedback(rep)
    check_input_protection(rep)
    check_buck_output(rep)
    check_buck_inductor(rep)
    check_decoupling(rep)
    check_ground_vias(rep)
    check_wire_names(rep)
    check_harnesses(rep)
    check_documents(rep)
    check_ldo(rep)
    return rep.end("VERIFICATION SUMMARY")


if __name__ == "__main__":
    if sys.argv[1:] == ["--update-st-pins"]:
        update_st_pins()
    raise SystemExit(main())
