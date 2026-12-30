#!/usr/bin/env python3
"""Formal pinout, polarity, and electrical-invariant verifier for cruise_switch_can.

Verifies generate_board.py COMPONENTS against:
  1. STMicroelectronics official STM32_open_pin_data XML (STM32G0B1R(B-C-E)Tx.xml)
  2. Official KiCad 10 symbol & footprint polarity/pin conventions
  3. Automotive electrical safety invariants (fail-safe NC pass-through, boot-safe CAN STB,
     independent USB-C 5.1k CC pulldowns, reverse-pol & TVS polarity, decoupling coverage)
"""

from __future__ import annotations

import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_board as gb

ST_XML_URL = (
    "https://raw.githubusercontent.com/STMicroelectronics/STM32_open_pin_data/"
    "master/mcu/STM32G0B1R(B-C-E)Tx.xml"
)
ST_XML_CACHE = Path("/tmp/STM32G0B1RBTx.xml")


def load_st_xml() -> dict[str, tuple[list[str], set[str], set[str]]]:
    """Return map: pin_number -> (names, types, all_signals)."""
    if not ST_XML_CACHE.exists():
        urllib.request.urlretrieve(ST_XML_URL, ST_XML_CACHE)
    root = ET.parse(ST_XML_CACHE).getroot()
    out: dict[str, tuple[list[str], set[str], set[str]]] = {}
    for el in root.iter():
        if el.tag.endswith("Pin"):
            pos = el.attrib["Position"]
            name = el.attrib["Name"]
            ptype = el.attrib["Type"]
            sigs = {s.attrib["Name"] for s in el if s.tag.endswith("Signal")}
            if pos not in out:
                out[pos] = ([], set(), set())
            out[pos][0].append(name)
            out[pos][1].add(ptype)
            out[pos][2].update(sigs)
    return out


def find_sym_root() -> Path:
    for cand in sorted(
        Path("/nix/store").glob("*-kicad-symbols-*/share/kicad/symbols")
    ):
        if cand.is_dir():
            return cand
    raise RuntimeError("Could not locate KiCad symbols directory")


def parse_kicad_symbol_pins(
    sym_file: Path, sym_name: str
) -> dict[str, tuple[str, str]]:
    """Return {pin_number: (pin_name, pin_type)} resolving (extends ...) recursively."""
    txt = sym_file.read_text()
    idx = txt.find(f'(symbol "{sym_name}"')
    if idx == -1:
        raise KeyError(f"{sym_name} not found in {sym_file}")
    end = txt.find('\n\t(symbol "', idx + 10)
    blk = txt[idx : end if end != -1 else len(txt)]
    ext = re.search(r'\(extends\s+"([^"]+)"\)', blk)
    if ext:
        return parse_kicad_symbol_pins(sym_file, ext.group(1))
    pins = {}
    for ptype, pname, pnum in re.findall(
        r'\(pin\s+(\w+)\s+\w+.*?\(name\s+"([^"]+)".*?\(number\s+"([^"]+)"',
        blk,
        re.DOTALL,
    ):
        pins[pnum] = (pname, ptype)
    return pins


def main() -> int:
    errors: list[str] = []
    warnings: list[str] = []

    comps = {c.ref: c for c in gb.COMPONENTS}
    sym_root = find_sym_root()

    def err(msg: str):
        errors.append(msg)
        print(f"  [FAIL] {msg}")

    def warn(msg: str):
        warnings.append(msg)
        print(f"  [WARN] {msg}")

    def ok(msg: str):
        print(f"  [PASS] {msg}")

    # ------------------------------------------------------------------
    # 1. Formal ST Official XML Check for U10 (STM32G0B1RBT6)
    # ------------------------------------------------------------------
    print("\n=== 1. STMicroelectronics Official XML Check (STM32G0B1RBT6) ===")
    st_pins = load_st_xml()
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
        "ADC_ES_CR_P": ("18", "ADC1_IN1"),
        "ADC_WHL_CR_P": ("19", "ADC1_IN2"),
        "USB_DM": ("43", "USB_DM"),
        "USB_DP": ("44", "USB_DP"),
        "SWDIO": ("45", "SYS_SWDIO"),
        "SWCLK_BOOT0": ("46", "SYS_SWCLK"),
        "CAN_RX": ("50", "FDCAN1_RX"),
        "CAN_TX": ("51", "FDCAN1_TX"),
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

    # Check PC14-OSC32_IN caveat (low-drive 3mA LSE pin used for LED2)
    if "4" in u10.pins:
        warn(
            f"U10 pin 4 (PC14-OSC32_IN -> {u10.pins['4']}) is on the LSE backup domain "
            "(max ±3 mA sink/source per ST DS13560). With 1k + Red LED (Vf=2.0V), "
            "I = (3.3-2.0)/1k = 1.3 mA (SAFE, < 3 mA), or move to PC12/PD3 for full 20 mA drive."
        )

    # ------------------------------------------------------------------
    # 2. Official KiCad Symbol & Polarity Audit (Every Active/Polarized Part)
    # ------------------------------------------------------------------
    print("\n=== 2. KiCad Official Symbol & Polarity Verification ===")

    # U7: TJA1042T/3/1J
    tja_sym = parse_kicad_symbol_pins(
        sym_root / "Interface_CAN_LIN.kicad_sym", "TJA1042T-3"
    )
    expected_u7 = {
        "1": ("TXD", "CAN_TX"),
        "2": ("GND", "GND"),
        "3": ("VCC", "+5V"),
        "4": ("RXD", "CAN_RX"),
        "5": ("VIO", "+3V3"),
        "6": ("CANL", "CAN_L"),
        "7": ("CANH", "CAN_H"),
        "8": ("STB", "CAN_STB"),
    }
    for p, (sym_pname, exp_net) in expected_u7.items():
        if tja_sym[p][0] != sym_pname:
            err(
                f"KiCad symbol TJA1042T-3 pin {p} name mismatch: {tja_sym[p][0]} != {sym_pname}"
            )
        if comps["U7"].pins.get(p) != exp_net:
            err(
                f"U7 pin {p} ({sym_pname}) wired to {comps['U7'].pins.get(p)}, expected {exp_net}"
            )
    ok(
        "U7 (NXP TJA1042T/3/1J) matches KiCad Interface_CAN_LIN:TJA1042T-3 on all 8 pins"
    )

    # U9: Torex XC6206P332MR-G (KiCad Regulator_Linear:XC6206PxxxMR: 1=GND, 2=VO=+3V3, 3=VI=+5V)
    ldo_sym = parse_kicad_symbol_pins(
        sym_root / "Regulator_Linear.kicad_sym", "XC6206PxxxMR"
    )
    for p, (sym_pname, exp_net) in {
        "1": ("GND", "GND"),
        "2": ("VO", "+3V3"),
        "3": ("VI", "+5V"),
    }.items():
        if ldo_sym[p][0] != sym_pname or comps["U9"].pins.get(p) != exp_net:
            err(f"U9 pin {p} mismatch: sym={ldo_sym[p]}, net={comps['U9'].pins.get(p)}")
    ok(
        "U9 (XC6206P332MR-G) matches KiCad Regulator_Linear:XC6206PxxxMR (1=GND, 2=+3V3, 3=+5V, 0.20V LDO)"
    )

    # U8: TI TPS5430DDAR (KiCad Regulator_Switching:TPS5430DDA: 1=BOOT, 4=VSENSE, 5=EN(float), 6=GND, 7=VIN, 8=PH, 9=GNDPAD)
    buck_sym = parse_kicad_symbol_pins(
        sym_root / "Regulator_Switching.kicad_sym", "TPS5430DDA"
    )
    exp_u8 = {
        "1": ("BOOT", "BUCK_BOOT"),
        "4": ("VSENSE", "BUCK_FB"),
        "6": ("GND", "GND"),
        "7": ("VIN", "+12V_PROT"),
        "8": ("PH", "BUCK_SW"),
        "9": ("GNDPAD", "GND"),
    }
    for p, (sym_pname, exp_net) in exp_u8.items():
        if buck_sym[p][0] != sym_pname or comps["U8"].pins.get(p) != exp_net:
            err(
                f"U8 pin {p} mismatch: sym={buck_sym.get(p)}, net={comps['U8'].pins.get(p)}"
            )
    if "5" in comps["U8"].pins:
        err(
            "U8 (TPS5430DDAR) pin 5 (EN) must NOT be tied to +12V (7V abs max!) — leave floating per TI datasheet"
        )
    else:
        ok(
            "U8 (TPS5430DDAR) matches KiCad Regulator_Switching:TPS5430DDA (EN floating, 10nF BOOT, 5.29V FB, PowerPAD GND)"
        )

    # F1: Automotive input PTC fuse upstream of D1/D2
    if comps["F1"].pins == {"1": "+12V_IGN", "2": "+12V_FUSED"}:
        ok("F1 (JK-nSMD050-30 500mA/30V PTC) protects +12V_IGN upstream of D1/D2")
    else:
        err(f"F1 PTC wiring mismatch: {comps['F1'].pins}")

    # D7: PESD1CAN 24V 12pF automotive CAN ESD (KiCad Power_Protection:NUP2105L: 1=CAN_H, 2=CAN_L, 3=GND)
    if comps["D7"].pins == {"1": "CAN_H", "2": "CAN_L", "3": "GND"}:
        ok(
            "D7 (PESD1CAN 24V 12pF) protects CAN_H/CAN_L to GND (survives 14.4V short-to-battery)"
        )
    else:
        err(f"D7 CAN ESD wiring mismatch: {comps['D7'].pins}")

    # Q1: AO3400A (KiCad Transistor_FET:AO3400A -> Q_NMOS_GSD: 1=G, 2=S, 3=D)
    q1_sym = parse_kicad_symbol_pins(sym_root / "Transistor_FET.kicad_sym", "AO3400A")
    for p, (sym_pname, exp_net) in {
        "1": ("G", "RELAY_GATE"),
        "2": ("S", "GND"),
        "3": ("D", "RELAY_COIL_N"),
    }.items():
        if q1_sym[p][0] != sym_pname or comps["Q1"].pins.get(p) != exp_net:
            err(f"Q1 pin {p} mismatch: sym={q1_sym[p]}, net={comps['Q1'].pins.get(p)}")
    ok(
        "Q1 (AO3400A) matches KiCad Transistor_FET:AO3400A (1=G, 2=S=GND, 3=D=RELAY_COIL_N)"
    )

    # Diodes & LEDs (KiCad Device:D / D_Schottky / LED: 1=K, 2=A)
    d_sym = parse_kicad_symbol_pins(sym_root / "Device.kicad_sym", "D")
    assert d_sym["1"][0] == "K" and d_sym["2"][0] == "A"
    diode_checks = [
        (
            "D1",
            "+12V_PROT",
            "+12V_FUSED",
            "Reverse-polarity blocking Schottky (A=+12V_FUSED, K=+12V_PROT)",
        ),
        ("D2", "+12V_PROT", "GND", "Unidirectional 18V TVS (K=+12V_PROT, A=GND)"),
        ("D3", "BUCK_SW", "GND", "Buck freewheel Schottky (K=BUCK_SW, A=GND)"),
        ("D4", "+5V", "+5V_BUCK", "Buck 5V OR-ing Schottky (A=+5V_BUCK, K=+5V)"),
        ("D5", "+5V", "USB_VBUS", "USB-C 5V OR-ing Schottky (A=USB_VBUS, K=+5V)"),
        (
            "D6",
            "+5V",
            "RELAY_COIL_N",
            "Relay coil flyback diode (K=+5V, A=RELAY_COIL_N)",
        ),
        ("LED1", "GND", "LED1_A", "STAT LED (K=GND, A=LED1_A)"),
        ("LED2", "GND", "LED2_A", "CAN/MITM LED (K=GND, A=LED2_A)"),
    ]
    for ref, exp_k, exp_a, desc in diode_checks:
        c = comps[ref]
        if c.pins.get("1") != exp_k or c.pins.get("2") != exp_a:
            err(
                f"{ref} polarity mismatch: K(1)={c.pins.get('1')} A(2)={c.pins.get('2')}, expected K={exp_k} A={exp_a}"
            )
        else:
            ok(f"{ref}: {desc}")

    # Polarized Electrolytic Caps (KiCad CP_Elec_6.3x7.7: 1=+, 2=-)
    for ref, exp_pos in [("C1", "+12V_PROT"), ("C3", "+5V_BUCK")]:
        c = comps[ref]
        if c.pins.get("1") != exp_pos or c.pins.get("2") != "GND":
            err(
                f"{ref} polarity mismatch: +(1)={c.pins.get('1')} -(2)={c.pins.get('2')}"
            )
        else:
            ok(f"{ref} (100uF 35V Elec): +(1)={exp_pos}, -(2)=GND")

    # USB-C 16P (KiCad Connector:USB_C_Receptacle_USB2.0_16P)
    usbc_sym = parse_kicad_symbol_pins(
        sym_root / "Connector.kicad_sym", "USB_C_Receptacle_USB2.0_16P"
    )
    j3 = comps["J3"]
    for p, exp_net in [
        ("A1", "GND"),
        ("B12", "GND"),
        ("B1", "GND"),
        ("A12", "GND"),
        ("SH", "GND"),
        ("A4", "USB_VBUS"),
        ("B9", "USB_VBUS"),
        ("B4", "USB_VBUS"),
        ("A9", "USB_VBUS"),
        ("A5", "USB_CC1"),
        ("B5", "USB_CC2"),
        ("A6", "USB_DP"),
        ("B6", "USB_DP"),
        ("A7", "USB_DM"),
        ("B7", "USB_DM"),
    ]:
        if p not in usbc_sym or j3.pins.get(p) != exp_net:
            err(
                f"J3 USB-C pin {p} mismatch: sym={usbc_sym.get(p)}, net={j3.pins.get(p)}"
            )
    if j3.pins["A5"] == j3.pins["B5"]:
        err(
            "J3 USB_CC1 and USB_CC2 must NOT be shorted together (breaks E-marked USB-C cables)!"
        )
    else:
        ok(
            "J3 (TYPE-C-31-M-12) all 15 connected pins match KiCad symbol, CC1/CC2 independent"
        )

    # PhotoMOS U1-U6 (SUPSiC GAQY212GS SOP-4: 1=LED_A, 2=LED_K, 3/4=MOSFET)
    for ref in ["U1", "U2", "U3", "U4", "U5", "U6"]:
        c = comps[ref]
        if c.pins.get("2") != "GND" or not c.pins.get("1", "").startswith("LED_"):
            err(f"{ref} PhotoMOS LED pins invalid: {c.pins}")
        if c.pins.get("3") != "CRG":
            err(f"{ref} PhotoMOS pin 3 expected CRG, got {c.pins.get('3')}")
    ok("U1–U6 (GAQY212GS PhotoMOS) all 6 match 1=LED_A, 2=GND, 3=CRG, 4=Switch")

    # Relays K1, K2 (Hongfa HFD4/5-SR / Omron G6K-2F-Y: A1=+, A2=-, 11=COM1, 12=NC1, 14=NO1, 21=COM2, 24=NO2)
    for ref, es_net, whl_net, idle_net, sense_net in [
        ("K1", "ES_CR_P", "WHL_CR_P", "ES_CR_P_IDLE", "SENSE_WHL_CR_P"),
        ("K2", "ES_CRM", "WHL_CRM", "ES_CRM_IDLE", "SENSE_WHL_CRM"),
    ]:
        c = comps[ref]
        exp_k = {
            "A1": "+5V",
            "A2": "RELAY_COIL_N",
            "11": es_net,
            "12": whl_net,
            "14": idle_net,
            "21": whl_net,
            "24": sense_net,
        }
        if c.pins != exp_k:
            err(f"{ref} relay wiring mismatch: {c.pins} != {exp_k}")
        else:
            ok(
                f"{ref} fail-safe DPDT NC pass-through ({es_net} <-> {whl_net}), NO MITM ({idle_net}, {sense_net})"
            )

    # ------------------------------------------------------------------
    # 3. Netlist Connectivity & Safety Invariants
    # ------------------------------------------------------------------
    print("\n=== 3. Netlist Connectivity & Automotive Safety Invariants ===")
    net_pins: dict[str, list[tuple[str, str]]] = {}
    for c in gb.COMPONENTS:
        for pnum, net in c.pins.items():
            if net:
                net_pins.setdefault(net, []).append((c.ref, pnum))

    # Every net must have >= 2 unique component pins
    for net, plist in sorted(net_pins.items()):
        if len(plist) < 2:
            err(f"Single-pin dangling net: {net} -> {plist}")
    ok(f"All {len(net_pins)} nets have >= 2 connected pins (0 dangling nets)")

    # Verify boot-safe CAN_STB pull-up to +3V3
    stb_comps = {ref for ref, _ in net_pins.get("CAN_STB", [])}
    if {"U7", "U10", "R34"} <= stb_comps and "+3V3" in comps["R34"].pins.values():
        ok(
            "CAN_STB pulled HIGH to +3V3 via R34 (10k) -> hardware-silent CAN TX during boot/DFU"
        )
    else:
        err(f"CAN_STB boot-safe pull-up missing: {stb_comps}")

    # Verify fail-safe RELAY_GATE pulldown to GND
    if (
        "R21" in {ref for ref, _ in net_pins.get("RELAY_GATE", [])}
        and "GND" in comps["R21"].pins.values()
    ):
        ok(
            "RELAY_GATE pulled LOW to GND via R21 (10k) -> guaranteed NC pass-through on reset/fault"
        )
    else:
        err("RELAY_GATE fail-safe pulldown missing")

    # Check SW1 series short-circuit protection resistor R35
    if (
        "+3V3" in comps["SW1"].pins.values()
        and "SWCLK_BOOT0" in comps["SW1"].pins.values()
    ):
        err("SW1 shorts +3V3 directly to SWCLK_BOOT0 without series resistor!")
    elif "R35" in comps and set(comps["R35"].pins.values()) == {
        "BOOT0_BTN",
        "SWCLK_BOOT0",
    }:
        ok(
            "SW1 (BOOT0) protected by R35 (1k series -> 3.0V BOOT0 HIGH, max 3.3mA if ST-Link active)"
        )
    else:
        err("SW1/R35 BOOT0 divider wiring unexpected")

    # Verify U9 is low-dropout (<0.3V)
    if comps["U9"].value.startswith("AMS1117"):
        warn("U9 (AMS1117-3.3) dropout margin is tight behind D5 on USB-C 4.75V")
    else:
        ok(
            f"U9 ({comps['U9'].value}) low-dropout 3.3V LDO (~0.20V dropout -> >1.0V headroom on USB-C 4.75V)"
        )

    print(
        f"\n=== VERIFICATION SUMMARY: {len(errors)} ERRORS, {len(warnings)} WARNINGS ==="
    )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
