#!/usr/bin/env python3
"""Checks of generate_board.py that the KiCad DRC, ERC and the atopile comparison cannot do:

  1. MCU pins against the pin data of STMicroelectronics (STM32_open_pin_data) and the pins that the
     ROM bootloader drives. The pins are in st_pins.json. To write this file again:
     verify_design.py --update-st-pins
  2. Input protection, buck converter values, capacitor distances, ground vias, resistance of +5V
  3. Wire names on the board, and the revision and size in the documents

The connections and the polarity are in verify_datasheets.py and atopile/compare.py.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_board as gb
from circuit import BUCK_VFB_MAX, BUCK_VFB_MIN, BUCK_VFB_TYP, value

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

R_SHEET = 0.49e-3 * 1.3  # Ohm per square: 1 oz copper at 85 to 100 C
R_VIA = 1.5e-3  # 0.3 mm hole, 20 um plating
R_5V_MAX = 0.060


def net_resistance(
    net: str, source: str, tracks: list, vias: list, comps: dict
) -> dict[str, float]:
    """Resistance of the best single path from the source part to each other part of the net.

    Parallel paths are not included, so the real resistance is not higher. Tracks connect only at
    their end points. A part without a connection gets an infinite resistance.
    """
    edges: dict[tuple, list[tuple[tuple, float]]] = {}

    def connect(a: tuple, b: tuple, r: float) -> None:
        edges.setdefault(a, []).append((b, r))
        edges.setdefault(b, []).append((a, r))

    for x1, y1, x2, y2, w, layer, n in tracks:
        if n == net:
            r = R_SHEET * math.dist((x1, y1), (x2, y2)) / w
            connect((layer, x1, y1), (layer, x2, y2), r)
    for x, y, _, _, n in vias:
        if n == net:
            connect(("F.Cu", x, y), ("B.Cu", x, y), R_VIA)
    loads = [c for c in comps.values() if net in c.pins.values()]
    for c in loads:
        for p in gb.parse_footprint_pads(c)[1]:
            if c.pins.get(p.pad_num) != net:
                continue
            for node in list(edges):
                if (
                    node[0] == c.layer
                    and abs(node[1] - p.wx) <= p.sx / 2
                    and abs(node[2] - p.wy) <= p.sy / 2
                ):
                    connect(("part", c.ref), node, 0.0)
    best: dict[tuple, float] = {}
    queue = [(0.0, ("part", source))]
    while queue:
        r, node = heapq.heappop(queue)
        if node in best:
            continue
        best[node] = r
        for other, dr in edges.get(node, []):
            heapq.heappush(queue, (r + dr, other))
    return {
        c.ref: best.get(("part", c.ref), math.inf) for c in loads if c.ref != source
    }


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


def load_st_pins() -> dict[str, tuple[list[str], set[str], set[str]]]:
    """Return map: pin_number -> (names, types, all_signals)."""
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


def main() -> int:
    errors: list[str] = []

    comps = {c.ref: c for c in gb.COMPONENTS}

    def err(msg: str):
        errors.append(msg)
        print(f"  [FAIL] {msg}")

    def ok(msg: str):
        print(f"  [PASS] {msg}")

    # ------------------------------------------------------------------
    # 1. ST pin data check for U10 (STM32G0B1RBT6)
    # ------------------------------------------------------------------
    print("\n=== 1. STMicroelectronics Official XML Check (STM32G0B1RBT6) ===")
    st_pins = load_st_pins()
    u10 = comps["U10"]

    # Check every mandatory power/ground/reset pin is connected
    for pos, (names, types, sigs) in sorted(st_pins.items(), key=lambda kv: int(kv[0])):
        n0 = names[0]
        if "Power" in types or n0 == "VREF+":
            if pos not in u10.pins:
                err(f"U10 missing mandatory power pin {pos} ({n0})")
            else:
                net = u10.pins[pos]
                if "VSS" in n0 and net != "GND":
                    err(f"U10 pin {pos} ({n0}) connected to {net}, expected GND")
                elif "VSS" not in n0 and net != "+3V3":
                    err(f"U10 pin {pos} ({n0}) connected to {net}, expected +3V3")
                else:
                    ok(f"U10 pin {pos} ({n0}) -> {net}")

    # Check every signal assignment on U10 has the required ST hardware function
    required_signals: dict[str, tuple[str, str]] = {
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
    for net, (expected_pin, req_sig) in required_signals.items():
        actual_pin = next((p for p, n in u10.pins.items() if n == net), None)
        if actual_pin != expected_pin:
            err(f"U10 net {net}: on pin {actual_pin}, expected pin {expected_pin}")
            continue
        names, types, sigs = st_pins[actual_pin]
        if req_sig in sigs or any(req_sig in n for n in names):
            ok(
                f"U10 pin {actual_pin} ({'/'.join(names)}) has ST function '{req_sig}' for net {net}"
            )
        else:
            err(
                f"U10 pin {actual_pin} ({'/'.join(names)}) lacks ST function '{req_sig}' (has {sorted(sigs)})"
            )

    # Verify all GPIO outputs on U10 are actual I/O pins with GPIO capability
    for pin, net in sorted(u10.pins.items(), key=lambda kv: int(kv[0])):
        if net in ("+3V3", "GND") or net in required_signals:
            continue
        names, types, sigs = st_pins[pin]
        if "GPIO" in sigs and "I/O" in types:
            ok(f"U10 pin {pin} ({names[0]}) valid GPIO for {net}")
        else:
            err(f"U10 pin {pin} ({names[0]}) is NOT a valid GPIO for {net}")

    # ROM bootloader pin rule (AN2606 Rev 71, Table 112, STM32G0B1xx/0C1xx).
    # The bootloader runs on a blank chip and at each DFU update. A pin that it drives or pulls
    # must not control a button MOSFET, a relay, an LED or the CAN transceiver.
    boot_driven = {
        "PA2",
        "PA6",
        "PA9",
        "PB14",
        "PC10",
        "PD1",
    }  # push-pull outputs (PA6/PB14 -> 3.3 V)
    boot_pulled = {
        "PA3",
        "PA10",
        "PC11",
        "PD0",  # inputs with pull-up
        "PB6",
        "PB7",
        "PB10",
        "PB11",  # open-drain with pull-up
        "PA4",
        "PA5",
        "PA7",
        "PB12",
        "PB13",
        "PB15",  # inputs with pull-down
    }
    # DS13560 Table 12 note 4: a pull-down can be present at reset (UCPD dead battery)
    ucpd_strobe = {"PA8", "PB15", "PD0", "PD2"}
    # DS13560 Table 12 note 1: PC13..PC15 can sink but cannot source current
    no_source = {"PC13", "PC14", "PC15"}
    passive_ok = ("ADC_",)  # high-impedance analog inputs only
    for pin, net in sorted(u10.pins.items(), key=lambda kv: int(kv[0])):
        if net in ("+3V3", "GND", "USB_DM", "USB_DP"):
            continue
        m_port = re.match(r"P[A-F]\d+", st_pins[pin][0][0])
        port = m_port.group(0) if m_port else st_pins[pin][0][0]
        if port in boot_driven:
            err(f"U10 pin {pin} ({port}) -> {net}: the ROM bootloader drives this pin")
        elif port in boot_pulled and not net.startswith(passive_ok):
            err(f"U10 pin {pin} ({port}) -> {net}: the ROM bootloader pulls this pin")
        elif port in ucpd_strobe:
            err(
                f"U10 pin {pin} ({port}) -> {net}: UCPD dead-battery pull-down possible at reset"
            )
        elif port in no_source and not net.startswith(passive_ok):
            err(f"U10 pin {pin} ({port}) -> {net}: PC13..PC15 cannot source current")
        else:
            ok(
                f"U10 pin {pin} ({port}) -> {net}: no ROM-bootloader, UCPD or PC13-15 conflict"
            )

    # ------------------------------------------------------------------
    # 2. Input protection, buck converter, placement
    # ------------------------------------------------------------------
    print("\n=== 2. Input protection, buck converter, placement and documents ===")

    # Buck feedback divider: Vout = 0.765 V * (1 + R36/R37) (LMR16006 data sheet section 8.3.3)
    def r_val(ref: str) -> float:
        return value(comps[ref].value)

    fb_ratio = 1.0 + r_val("R36") / r_val("R37")
    v_buck = BUCK_VFB_TYP * fb_ratio
    # 1 % resistors change the ratio by a maximum of 2 % * (ratio - 1) / ratio
    r_tol = 0.02 * (fb_ratio - 1.0) / fb_ratio
    v_buck_lo = BUCK_VFB_MIN * fb_ratio * (1.0 - r_tol)
    v_buck_hi = BUCK_VFB_MAX * fb_ratio * (1.0 + r_tol)
    # Lower limit: the relay coils (verify_spice.py). Upper limit: +5V = buck - D4 must be
    # 5.5 V or less for the TJA1042 and the 5 V relay coils.
    if 5.10 <= v_buck_lo and v_buck_hi <= 5.60:
        ok(
            f"U8 feedback divider R36/R37 -> {v_buck:.2f} V "
            f"({v_buck_lo:.2f}..{v_buck_hi:.2f} V with the VFB and resistor tolerances)"
        )
    else:
        err(
            f"U8 feedback divider gives {v_buck:.2f} V ({v_buck_lo:.2f}..{v_buck_hi:.2f} V)"
        )
    if 1000.0 <= r_val("R37") <= 100000.0:
        ok(f"R37 = {comps['R37'].value} is in the data sheet range (1k..100k)")
    else:
        err(f"R37 = {comps['R37'].value} is not in the data sheet range (1k..100k)")

    # Input protection. Rule (Littelfuse, TI LM7480-Q1, ST AN2689): the TVS breakdown voltage is
    # above the jump start (24 V, ISO 16750-2:2012; 26 V, 2023 edition) and above the suppressed
    # load dump (35 V), and the electronics tolerate 35 V. The TVS clamps only the fast pulses.
    # SMBJ33A: VBR 36.7 V min at 25 C, approx. 34.4 V at -40 C (0.097 %/K).
    d2_vbr_25, d2_vbr_cold, d2_r_dyn = 36.7, 34.4, 1.12
    if not comps["D2"].value.startswith("SMBJ33A"):
        err(f"D2 is {comps['D2'].value}; the input analysis is for SMBJ33A")
    elif d2_vbr_cold > 26.0 and d2_vbr_25 > 35.0:
        ok(
            f"D2 does not conduct at the 26 V jump start (VBR {d2_vbr_cold} V at -40 C) "
            f"or at the 35 V suppressed load dump at 25 C (VBR {d2_vbr_25} V)"
        )
    else:
        err("D2 breakdown voltage is too low")
    # Cold corner: VBR can be below 35 V. Worst case: source Ri 0.5 ohm, F1 0.15 ohm,
    # constant 35 V for 400 ms (the real pulse decays). Rating: 600 W at 1 ms, extrapolated
    # with t^-0.5 (the data sheet curve ends at 10 ms, so this is an estimate).
    i_dump = (35.0 - d2_vbr_cold) / (0.5 + 0.15 + d2_r_dyn)
    p_dump = i_dump * (d2_vbr_cold + i_dump * d2_r_dyn)
    p_allow = 600.0 * (1e-3 / 0.4) ** 0.5
    if p_dump <= 0.5 * p_allow:
        ok(
            f"D2 at -40 C in a 35 V load dump: {i_dump:.2f} A, {p_dump:.0f} W for 400 ms "
            f"(estimated limit {p_allow:.0f} W)"
        )
    else:
        err(
            f"D2 at -40 C in a 35 V load dump: {p_dump:.0f} W, estimated limit {p_allow:.0f} W"
        )
    m_c1 = re.search(r"/(\d+)V", comps["C1"].value)
    if m_c1 and int(m_c1.group(1)) >= 50:
        ok(f"C1 ({comps['C1'].value}) is rated for the 35 V suppressed load dump")
    else:
        err(f"C1 ({comps['C1'].value}) must be rated 50 V or more")
    # D1 (SS34) forward voltage at the board load (approx. 0.1 A): 0.25 V minimum
    v_u8_dump = 35.0 - 0.25
    if v_u8_dump <= 60.0:
        ok(
            f"U8 input at a 35 V load dump is {v_u8_dump:.1f} V or less (60 V recommended maximum)"
        )
    else:
        err(f"U8 input at a 35 V load dump is {v_u8_dump:.1f} V")
    # SMBJ33A maximum clamp voltage (53.3 V at 11.3 A, 10/1000 us) against the parts on the
    # switch node and the input.
    d2_vc_max = 53.3
    if d2_vc_max <= 65.0:
        ok(
            f"D2 maximum clamp voltage {d2_vc_max} V is below the 65 V absolute maximum of U8"
        )
    else:
        err(f"D2 maximum clamp voltage {d2_vc_max} V is above the U8 absolute maximum")
    m_d3 = re.search(r"(\d+)V", comps["D3"].comment)
    if m_d3 and int(m_d3.group(1)) >= 1.25 * d2_vc_max:
        ok(
            f"D3 ({comps['D3'].value}, {m_d3.group(1)} V) has 25 % margin above the clamp voltage"
        )
    else:
        err(f"D3 ({comps['D3'].value}) reverse voltage is too low for {d2_vc_max} V")

    # Buck power stage (LMR16006X data sheet SNVSA24, section 9.2.2). The compensation is internal.
    def c_val(ref: str) -> float:
        m_c = re.match(r"([0-9.]+)(uF|nF|pF)", comps[ref].value)
        return float(m_c.group(1)) * {"uF": 1e-6, "nF": 1e-9, "pF": 1e-12}[m_c.group(2)]

    BUCK_FSW_MIN, BUCK_FSW_TYP, BUCK_FSW_MAX = 595e3, 700e3, 805e3
    BUCK_ILIM_TYP, BUCK_ILIM_MAX = 1.2, 1.7
    BUCK_TON_MIN = 80e-9
    BUCK_I_RATED = 0.6
    I_LOAD_MAX = (
        0.4  # CAN transceiver dominant + one relay coil (28 mA) + MCU, with margin
    )
    VIN_MAX = 36.0

    out_caps = [
        r
        for r, c in comps.items()
        if r.startswith("C") and set(c.pins.values()) == {"+5V_BUCK", "GND"}
    ]
    if any("Elec" in comps[r].comment for r in out_caps):
        err("Buck output has an electrolytic capacitor (ESR not specified)")
    # 10 uF 50 V X5R 1206 at 5.4 V DC bias: 70 % of nominal (typical value)
    c_eff = 0.70 * sum(c_val(r) for r in out_caps)
    if 4.7e-6 <= c_eff <= 100e-6:
        ok(
            f"Buck output {sorted(out_caps)}: {c_eff * 1e6:.0f} uF effective "
            "(data sheet range 4.7..100 uF)"
        )
    else:
        err(f"Buck output capacitance {c_eff * 1e6:.1f} uF is not in 4.7..100 uF")
    # Data sheet Equation 5: Cout > 2 * dI / (fsw * dV) for a load step
    c_step = 2.0 * (I_LOAD_MAX - 0.03) / (BUCK_FSW_MIN * 0.03 * v_buck)
    if c_eff >= c_step:
        ok(
            f"Buck output capacitance is above {c_step * 1e6:.1f} uF "
            "(data sheet Equation 5: 0.03 A to 0.4 A step, 3 % deviation)"
        )
    else:
        err(f"Buck output capacitance is below {c_step * 1e6:.1f} uF (Equation 5)")

    m_l = re.match(r"([0-9.]+)uH", comps["L1"].value)
    l_val = float(m_l.group(1)) * 1e-6
    # Data sheet Equation 1 with KIND = 0.4 and the rated device current
    l_min = (
        (VIN_MAX - v_buck) / (BUCK_I_RATED * 0.4) * v_buck / (VIN_MAX * BUCK_FSW_TYP)
    )
    if l_val * 0.8 >= l_min:
        ok(
            f"L1 = {comps['L1'].value} (-20 %) is above the data sheet minimum of "
            f"{l_min * 1e6:.0f} uH (Equation 1)"
        )
    else:
        err(
            f"L1 = {comps['L1'].value} is below the data sheet value of {l_min * 1e6:.0f} uH"
        )
    # Peak inductor current at the maximum load, with L -20 % and the minimum frequency
    ripple = (VIN_MAX - v_buck) * v_buck / (VIN_MAX * l_val * 0.8 * BUCK_FSW_MIN)
    i_peak = I_LOAD_MAX + ripple / 2.0
    m_il = re.search(r"([0-9.]+)A", comps["L1"].comment)
    i_l_rated = float(m_il.group(1))
    if i_peak <= 0.7 * i_l_rated:
        ok(
            f"L1 peak current {i_peak:.2f} A at {I_LOAD_MAX} A load is below 70 % of "
            f"its {i_l_rated} A rating"
        )
    else:
        err(f"L1 peak current {i_peak:.2f} A is too near its {i_l_rated} A rating")
    if i_l_rated < BUCK_ILIM_MAX:
        ok(
            f"INFO: L1 rating {i_l_rated} A is below the U8 current limit "
            f"({BUCK_ILIM_TYP} A typical, {BUCK_ILIM_MAX} A maximum): a continuous short circuit "
            "on +5V can saturate L1 (the Rev 2.1 margin was worse: 0.85 A against 4 A)"
        )
    # Minimum on-time at the maximum input voltage and at the clamp voltage
    for v_in in (VIN_MAX, d2_vc_max):
        t_on = v_buck_lo / v_in / BUCK_FSW_MAX
        if t_on >= 1.25 * BUCK_TON_MIN:
            ok(
                f"U8 on-time at {v_in:.1f} V input is {t_on * 1e9:.0f} ns "
                f"(minimum {BUCK_TON_MIN * 1e9:.0f} ns)"
            )
        else:
            err(f"U8 on-time at {v_in:.1f} V input is {t_on * 1e9:.0f} ns")
    # Low line: maximum duty cycle 96 %, switch 0.9 Ohm typical, L1 DCR, D1 drop
    m_dcr = 0.266
    v_low = 0.96 * (6.0 - 0.3 - I_LOAD_MAX * 0.9) - I_LOAD_MAX * m_dcr
    ok(
        f"INFO: at 6 V battery and {I_LOAD_MAX} A the buck output is approx. {v_low:.1f} V "
        "(dropout); the relay then stays in bypass, which is the safe state"
    )

    # Placement invariants (decoupling at the pin)
    def pad_xy(ref: str, pad: str) -> tuple[float, float]:
        _, pads = gb.parse_footprint_pads(comps[ref])
        p = next(q for q in pads if q.pad_num == pad)
        return (p.wx, p.wy)

    for cap, cpad, ic, ipad, lim in (
        ("C7", "1", "U10", "8", 3.0),
        ("C13", "1", "U8", "5", 3.5),
        ("C14", "1", "U7", "3", 3.0),
        ("C19", "1", "U7", "5", 3.0),
    ):
        (ax, ay), (bx, by) = pad_xy(cap, cpad), pad_xy(ic, ipad)
        dist = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
        if dist <= lim:
            ok(f"{cap}.{cpad} is {dist:.1f} mm from {ic}.{ipad} (limit {lim} mm)")
        else:
            err(f"{cap}.{cpad} is {dist:.1f} mm from {ic}.{ipad} (limit {lim} mm)")

    tracks, vias = gb.all_tracks(), gb.all_vias()
    # Buck converter: each ground pad has its own vias to the GND plane (small switching loop)
    gnd_pads = {
        ref: next(
            p
            for p in gb.parse_footprint_pads(comps[ref])[1]
            if comps[ref].pins.get(p.pad_num) == "GND"
        )
        for ref in ("C13", "D3", "U8", "C3", "C4")
    }
    n_gnd = dict.fromkeys(gnd_pads, 0)
    for x, y, _, _, net in vias:
        dist, ref = min(
            (
                math.hypot(
                    max(abs(x - p.wx) - p.sx / 2, 0), max(abs(y - p.wy) - p.sy / 2, 0)
                ),
                ref,
            )
            for ref, p in gnd_pads.items()
        )
        if net == "GND" and dist <= 1.5:
            n_gnd[ref] += 1
    for ref, n in n_gnd.items():
        msg = f"{ref} ground pad: {n} vias to the GND plane within 1.5 mm (minimum 2)"
        (ok if n >= 2 else err)(msg)
    # +5V: the resistance to each load is important, not the total length
    for ref, r in sorted(net_resistance("+5V", "D4", tracks, vias, comps).items()):
        msg = (
            f"+5V from D4 to {ref}: {r * 1000:.0f} mOhm (limit {R_5V_MAX * 1000:.0f} mOhm), "
            f"{r * I_LOAD_MAX * 1000:.0f} mV at {I_LOAD_MAX} A"
        )
        (ok if r <= R_5V_MAX else err)(msg)

    # Wire names on the bottom side of the finished PCB file
    pcb = (HERE / "cruise_switch_can.kicad_pcb").read_text(encoding="utf-8")
    texts = [
        (t, float(x), float(y))
        for t, x, y in re.findall(
            r'\(gr_text "([^"]*)"\s+\(at ([-\d.]+) ([-\d.]+)[^)]*\)\s+\(layer "B\.SilkS"',
            pcb,
        )
    ]
    wrong = []
    for ref, wires in WIRES.items():
        for p in gb.parse_footprint_pads(comps[ref])[1]:
            if p.pad_num in wires:
                near = min(texts, key=lambda t: math.dist(t[1:], (p.wx, p.wy)))[0]
                if near != wires[p.pad_num]:
                    wrong.append(
                        f"{ref}.{p.pad_num} is {wires[p.pad_num]}, but the text is {near}"
                    )
    if wrong:
        err("Wire names on the bottom side: " + "; ".join(wrong))
    else:
        ok("The text at each pin of J1 and J2 is the name of its wire")
    if not any(f"Rev {gb.BOARD_REV} " in t for t, _, _ in texts):
        err(f"No text with Rev {gb.BOARD_REV} on the bottom side")
    for name, wanted in DOCUMENTS.items():
        doc = (HERE / name).read_text(encoding="utf-8")
        for text in wanted:
            text = text.format(rev=gb.BOARD_REV, w=gb.BOARD_W, h=gb.BOARD_H)
            if text not in doc:
                err(f"{name} does not have the text {text!r}")

    # U9 dropout at 100 mA: 0.25 V typical, 0.68 V maximum. At VBUS 4.75 V, +5V is approx. 4.5 V
    if not comps["U9"].value.startswith("XC6206P332"):
        err(f"U9 is {comps['U9'].value}; the dropout analysis is for XC6206P332")
    else:
        ok(
            f"U9 ({comps['U9'].value}) 3.3 V LDO: dropout 0.68 V maximum at 100 mA, headroom 1.2 V on USB with VBUS 4.75 V"
        )

    print(f"\n=== VERIFICATION SUMMARY: {len(errors)} ERRORS ===")
    return 1 if errors else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--update-st-pins"]:
        update_st_pins()
    raise SystemExit(main())
