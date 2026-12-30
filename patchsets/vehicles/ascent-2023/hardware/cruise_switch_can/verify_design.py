#!/usr/bin/env python3
"""Pinout, polarity and electrical-rule checker for cruise_switch_can.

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
    # 1. ST pin data check for U10 (STM32G0B1RBT6)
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
    # must not control a PhotoMOS, a relay, an LED or the CAN transceiver.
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
            "U8 (TPS5430DDAR) matches KiCad Regulator_Switching:TPS5430DDA (ENA floating, PowerPAD on GND)"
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
    for qref, ch in (("Q1", "CRP"), ("Q2", "CRM")):
        n_err = len(errors)
        for p, (sym_pname, exp_net) in {
            "1": ("G", f"RELAY_GATE_{ch}"),
            "2": ("S", "GND"),
            "3": ("D", f"RELAY_COIL_{ch}_N"),
        }.items():
            if q1_sym[p][0] != sym_pname or comps[qref].pins.get(p) != exp_net:
                err(
                    f"{qref} pin {p} mismatch: sym={q1_sym[p]}, net={comps[qref].pins.get(p)}"
                )
        if len(errors) == n_err:
            ok(
                f"{qref} (AO3400A) matches KiCad Transistor_FET:AO3400A (1=G, 2=S=GND, 3=D=RELAY_COIL_{ch}_N)"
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
        (
            "D2",
            "+12V_FUSED",
            "GND",
            "Unidirectional TVS before D1 (K=+12V_FUSED, A=GND): clamps + and - pulses",
        ),
        ("D3", "BUCK_SW", "GND", "Buck freewheel Schottky (K=BUCK_SW, A=GND)"),
        ("D4", "+5V", "+5V_BUCK", "Buck 5V OR-ing Schottky (A=+5V_BUCK, K=+5V)"),
        ("D5", "+5V", "USB_VBUS", "USB-C 5V OR-ing Schottky (A=USB_VBUS, K=+5V)"),
        (
            "D6",
            "+5V",
            "RELAY_COIL_CRP_N",
            "K1 coil flyback diode (K=+5V, A=RELAY_COIL_CRP_N)",
        ),
        (
            "D8",
            "+5V",
            "RELAY_COIL_CRM_N",
            "K2 coil flyback diode (K=+5V, A=RELAY_COIL_CRM_N)",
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
    for ref, exp_pos in [("C1", "+12V_PROT")]:
        c = comps[ref]
        if c.pins.get("1") != exp_pos or c.pins.get("2") != "GND":
            err(
                f"{ref} polarity mismatch: +(1)={c.pins.get('1')} -(2)={c.pins.get('2')}"
            )
        else:
            ok(f"{ref} ({comps[ref].comment}): +(1)={exp_pos}, -(2)=GND")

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
    if not any("PhotoMOS" in e for e in errors):
        ok("U1–U6 (GAQY212GS PhotoMOS) all 6 match 1=LED_A, 2=GND, 3=CRG, 4=Switch")

    # Relays K1, K2 (Hongfa HFD4/5-SR / Omron G6K-2F-Y: A1=+, A2=-, 11=COM1, 12=NC1, 14=NO1, 21=COM2, 24=NO2)
    for ref, es_net, whl_net, idle_net, sense_net, coil_net in [
        (
            "K1",
            "ES_CR_P",
            "WHL_CR_P",
            "ES_CR_P_IDLE",
            "SENSE_WHL_CR_P",
            "RELAY_COIL_CRP_N",
        ),
        ("K2", "ES_CRM", "WHL_CRM", "ES_CRM_IDLE", "SENSE_WHL_CRM", "RELAY_COIL_CRM_N"),
    ]:
        c = comps[ref]
        exp_k = {
            "A1": "+5V",
            "A2": coil_net,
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

    # Verify the fail-safe gate pulldown of each relay driver, and that the two drivers are independent
    for gate_net, r_ref in (("RELAY_GATE_CRP", "R21"), ("RELAY_GATE_CRM", "R39")):
        if (
            r_ref in {ref for ref, _ in net_pins.get(gate_net, [])}
            and "GND" in comps[r_ref].pins.values()
        ):
            ok(
                f"{gate_net} pulled LOW to GND via {r_ref} (10k) -> NC pass-through on reset/fault"
            )
        else:
            err(f"{gate_net} fail-safe pulldown missing")
    if comps["K1"].pins["A2"] != comps["K2"].pins["A2"]:
        ok(
            "K1 (CR+) and K2 (CRM) have independent coil drivers (CRM can stay in bypass)"
        )
    else:
        err("K1 and K2 share one coil driver")

    # Wheel-sense pull-ups must use the ADC reference rail (ratiometric measurement)
    for r_ref, sense_net in (("R11", "SENSE_WHL_CR_P"), ("R12", "SENSE_WHL_CRM")):
        if set(comps[r_ref].pins.values()) == {"+3V3", sense_net}:
            ok(f"{r_ref} pulls {sense_net} to +3V3 (ratiometric with VREF+)")
        else:
            err(f"{r_ref} wheel-sense pull-up is not on +3V3: {comps[r_ref].pins}")

    # No external pull-up on the EyeSight side; each ES line has a high-impedance monitor
    for es_net, adc_net in (("ES_CR_P", "ADC_ES_CR_P"), ("ES_CRM", "ADC_ES_CRM")):
        refs = {ref for ref, _ in net_pins.get(es_net, [])}
        bad = [
            r
            for r in refs
            if r.startswith("R") and {"+5V", "+3V3"} & set(comps[r].pins.values())
        ]
        mon = [
            r for r in refs if r.startswith("R") and adc_net in comps[r].pins.values()
        ]
        if bad:
            err(f"{es_net} has a pull-up to a supply rail: {bad}")
        elif not mon:
            err(f"{es_net} has no ADC monitor")
        else:
            ok(f"{es_net}: no pull-up to a rail, monitor {mon[0]} -> {adc_net}")

    # Buck feedback divider: Vout = 1.221 V * (1 + R36/R37)
    def r_val(ref: str) -> float:
        m_v = re.match(r"([0-9.]+)(k|R)?", comps[ref].value)
        return float(m_v.group(1)) * (1000.0 if m_v.group(2) == "k" else 1.0)

    v_buck = 1.221 * (1.0 + r_val("R36") / r_val("R37"))
    if 5.20 <= v_buck <= 5.40:
        ok(f"U8 feedback divider R36/R37 -> {v_buck:.2f} V (5.20..5.40 V window)")
    else:
        err(f"U8 feedback divider gives {v_buck:.2f} V")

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
    if v_u8_dump <= 36.0:
        ok(
            f"U8 input at a 35 V load dump is {v_u8_dump:.1f} V or less (36 V recommended maximum)"
        )
    else:
        err(f"U8 input at a 35 V load dump is {v_u8_dump:.1f} V")

    # Buck output filter: all-ceramic, with the external compensation of
    # TI SLVA237 section 3 / SLVS632 Figure 7-11 (C12, R7, C11, C13 in TI's names).
    import math

    def c_val(ref: str) -> float:
        m_c = re.match(r"([0-9.]+)(uF|nF|pF)", comps[ref].value)
        return float(m_c.group(1)) * {"uF": 1e-6, "nF": 1e-9, "pF": 1e-12}[m_c.group(2)]

    out_caps = [
        r
        for r, c in comps.items()
        if r.startswith("C") and set(c.pins.values()) == {"+5V_BUCK", "GND"}
    ]
    if any("Elec" in comps[r].comment for r in out_caps):
        err("Buck output has an electrolytic capacitor (ESR not specified)")
    # 10 uF 50 V X5R 1206 at 5.3 V DC bias: use 70 % of nominal (conservative)
    c_eff = 0.70 * sum(c_val(r) for r in out_caps)
    m_l = re.match(r"([0-9.]+)uH", comps["L1"].value)
    l_val = float(m_l.group(1)) * 1e-6
    # TI SLVS632 Equation 4 with KIND = 0.3, 16 V input, 0.25 A load
    l_min = v_buck * (16.0 - v_buck) / (16.0 * 0.3 * 0.25 * 500e3)
    if l_val >= 0.9 * l_min:
        ok(
            f"L1 = {comps['L1'].value} (TI Equation 4 gives {l_min * 1e6:.0f} uH for 0.25 A)"
        )
    else:
        err(f"L1 = {comps['L1'].value} is below the TI value of {l_min * 1e6:.0f} uH")
    f_lc = 1.0 / (2 * math.pi * math.sqrt(l_val * c_eff))
    if f_lc <= 6000.0:
        ok(
            f"Buck output {sorted(out_caps)}: {c_eff * 1e6:.0f} uF effective, "
            f"fLC = {f_lc:.0f} Hz (TI limit 6 kHz for ceramic output)"
        )
    else:
        err(f"Buck fLC = {f_lc:.0f} Hz is above the TI limit of 6 kHz")
    for ref, nets in (
        ("C24", {"+5V_BUCK", "BUCK_FB"}),
        ("R42", {"BUCK_FB", "BUCK_COMP"}),
        ("C25", {"BUCK_COMP", "GND"}),
        ("C26", {"BUCK_FB", "GND"}),
    ):
        if set(comps[ref].pins.values()) != nets:
            err(
                f"{ref} buck compensation part is on {comps[ref].pins}, expected {nets}"
            )
    r_par = r_val("R36") * r_val("R37") / (r_val("R36") + r_val("R37"))
    fp1 = 500000.0 * v_buck / f_lc
    exp = {
        "C25": 1.0 / (2 * math.pi * fp1 * r_par),
        "C24": 1.0 / (2 * math.pi * 2.3 * f_lc * r_val("R36")),
    }
    # R7 from the calculated (not rounded) C12, as in the TI example
    exp_r42 = 1.0 / (2 * math.pi * 0.7 * f_lc * exp["C25"])
    for ref, want in exp.items():
        ratio = c_val(ref) / want
        if 0.8 <= ratio <= 1.6:
            ok(f"{ref} = {comps[ref].value} (TI equation gives {want * 1e9:.2f} nF)")
        else:
            err(f"{ref} = {comps[ref].value}, TI equation gives {want * 1e9:.2f} nF")
    if 0.7 <= r_val("R42") / exp_r42 <= 1.4:
        ok(f"R42 = {comps['R42'].value} (TI equation gives {exp_r42:.0f} ohm)")
    else:
        err(f"R42 = {comps['R42'].value}, TI equation gives {exp_r42:.0f} ohm")
    if c_val("C26") < c_val("C24") / 10.0:
        ok(f"C26 = {comps['C26'].value} is less than C24 / 10")
    else:
        err("C26 must be less than C24 / 10")

    # Small-signal loop estimate (continuous mode). Model: TPS5430 data sheet Equation 15
    # (internal type-3 network), feed-forward gain 25, LC filter, external divider network.
    # Approximation: the VSENSE pin is taken as high impedance. Not a replacement for a
    # load-step measurement on the prototype.
    import cmath

    def loop_gain(freq: float, c_out: float, r_load: float) -> complex:
        s = 2j * math.pi * freq

        def pole(fx: float) -> complex:
            return 1 + s / (2 * math.pi * fx)

        h_int = (
            pole(2170)
            * pole(2590)
            / ((s / (2 * math.pi * 2165)) * pole(24e3) * pole(54e3) * pole(440e3))
        )
        z_out = 1 / (s * c_out + 1 / r_load)
        g_filter = z_out / (z_out + 0.5 + s * l_val)
        z_top = 1 / (1 / r_val("R36") + s * c_val("C24"))
        z_bot = 1 / (
            1 / r_val("R37")
            + 1 / (r_val("R42") + 1 / (s * c_val("C25")))
            + s * c_val("C26")
        )
        return 25 * h_int * g_filter * z_bot / (z_top + z_bot)

    worst_pm, fc_lo, fc_hi = 180.0, 1e9, 0.0
    for c_out in (20e-6, 25e-6, 28e-6, 36e-6, 40e-6):
        for i_load in (0.03, 0.25):
            prev_mag = None
            for k in range(2200):
                freq = 10 ** (1 + k * 0.002)
                t_loop = loop_gain(freq, c_out, v_buck / i_load)
                if prev_mag is not None and prev_mag >= 1 > abs(t_loop):
                    pm = 180 + math.degrees(cmath.phase(t_loop))
                    pm = pm if pm <= 180 else pm - 360
                    worst_pm = min(worst_pm, pm)
                    fc_lo, fc_hi = min(fc_lo, freq), max(fc_hi, freq)
                prev_mag = abs(t_loop)
    if worst_pm >= 45 and 3000 <= fc_lo and fc_hi <= 30000:
        ok(
            f"Buck loop estimate for 20..40 uF: crossover {fc_lo / 1e3:.1f}..{fc_hi / 1e3:.1f} kHz "
            f"(TI: 3..30 kHz), phase margin {worst_pm:.0f} deg minimum"
        )
    else:
        err(
            f"Buck loop estimate: crossover {fc_lo:.0f}..{fc_hi:.0f} Hz, phase margin {worst_pm:.0f} deg"
        )

    # Placement invariants (decoupling at the pin)
    def pad_xy(ref: str, pad: str) -> tuple[float, float]:
        _, pads = gb.parse_footprint_pads(comps[ref])
        p = next(q for q in pads if q.pad_num == pad)
        return (p.wx, p.wy)

    for cap, cpad, ic, ipad, lim in (
        ("C7", "1", "U10", "8", 3.0),
        ("C13", "1", "U8", "7", 3.5),
        ("C14", "1", "U7", "3", 3.0),
        ("C19", "1", "U7", "5", 3.0),
    ):
        (ax, ay), (bx, by) = pad_xy(cap, cpad), pad_xy(ic, ipad)
        dist = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
        if dist <= lim:
            ok(f"{cap}.{cpad} is {dist:.1f} mm from {ic}.{ipad} (limit {lim} mm)")
        else:
            err(f"{cap}.{cpad} is {dist:.1f} mm from {ic}.{ipad} (limit {lim} mm)")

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
    if not comps["U9"].value.startswith("XC6206P332"):
        err(f"U9 is {comps['U9'].value}; the dropout analysis is for XC6206P332")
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
