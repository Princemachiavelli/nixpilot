#!/usr/bin/env python3
"""Generate the KiCad project, the schematic, the 2-layer PCB and the JLCPCB BOM/CPL for the
Subaru Ascent 2023 EyeSight CAN + in-line cruise switch interposer (Rev 2.2).

Hardware summary (Rev 2.2). See README.md for the limits and the firmware requirements.
  - MCU: STM32G0B1RBT6 (LQFP-64, C5143679), FDCAN1 on PB8/PB9, USB DFU on PA11/PA12.
    No PhotoMOS, relay or CAN function is on a pin that the ROM bootloader drives or pulls.
  - Clock: 16 MHz YXC X322516MLB4SI (C13738, CL = 9 pF) + 2x 12 pF C0G (C38523)
  - CAN: NXP TJA1042T/3/1J (C132227) + PESD1CAN-type ESD diode (C2687121) + optional 120R (JP1)
  - Power: +12V IGN -> 0.5 A PTC (C720075) -> SMBJ33A TVS (C19077586) -> SS34
    -> TPS5430DDAR buck (C9864) set to 5.29 V, ceramic input and output capacitors with the
       TI SLVA237 compensation network -> SS34 OR-ing with USB-C -> XC6206P332MR-G LDO (C5446)
  - Bypass relays: 2x Hongfa HFD4/5-SR DPDT (C64399) on the Omron G6K-2F-Y land pattern,
    one driver for each relay
  - Button simulation: 6x GAQY212GS PhotoMOS (C7435107) + 1 % resistors
  - Connectors: KF2EDGR-3.81-4P (C441184), KF2EDGR-3.81-6P (C441186), USB-C (C165948)
"""

from __future__ import annotations

import csv
import heapq
import itertools
import math
import os
import re
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

BOARD_W = 98.0
BOARD_H = 66.0
GRID = 0.25  # mm
NX = round(BOARD_W / GRID) + 1
NY = round(BOARD_H / GRID) + 1

OUT_DIR = Path(__file__).resolve().parent
MFG_DIR = OUT_DIR / "manufacturing"
GERBER_DIR = MFG_DIR / "gerbers"


def find_fp_root() -> Path:
    env = os.environ.get("KICAD_FOOTPRINT_DIR")
    if env and Path(env).is_dir():
        return Path(env)
    for cand in sorted(
        Path("/nix/store").glob("*-kicad-footprints-*/share/kicad/footprints")
    ):
        if cand.is_dir():
            return cand
    for cand in [
        Path("/usr/share/kicad/footprints"),
        Path("/usr/local/share/kicad/footprints"),
    ]:
        if cand.is_dir():
            return cand
    raise RuntimeError("Could not locate KiCad footprints directory")


FP_ROOT = find_fp_root()

# GND pads that get a via before signal routing (see route_board)
PRE_GND_VIA: set[tuple[str, str]] = {("R33", "2"), ("C21", "2")}


def uid(seed: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"nixpilot.cruise_switch_can.{seed}"))


@dataclass
class Comp:
    ref: str
    value: str
    fp_rel: str
    x: float
    y: float
    rot: float  # KiCad footprint rotation in degrees (CCW)
    pins: dict[str, str]  # pad_num -> net_name
    lcsc: str = ""
    jlc_rot_offset: float = 0.0  # added to KiCad rot for JLCPCB CPL
    dnp: bool = False
    comment: str = ""
    fp_short: str = ""
    layer: str = "F.Cu"


# ---------------------------------------------------------------------------
# Complete Verified Schematic & Placement (94 mm x 62 mm — zero courtyard overlap)
# ---------------------------------------------------------------------------
COMPONENTS: list[Comp] = [
    # --- Mounting Holes (4x M3 at corners) ---
    Comp(
        "H1",
        "M3",
        "MountingHole.pretty/MountingHole_3.2mm_M3_Pad_Via.kicad_mod",
        4.0,
        4.0,
        0,
        {"1": "GND"},
        dnp=True,
    ),
    Comp(
        "H2",
        "M3",
        "MountingHole.pretty/MountingHole_3.2mm_M3_Pad_Via.kicad_mod",
        94.0,
        4.0,
        0,
        {"1": "GND"},
        dnp=True,
    ),
    Comp(
        "H3",
        "M3",
        "MountingHole.pretty/MountingHole_3.2mm_M3_Pad_Via.kicad_mod",
        4.0,
        62.0,
        0,
        {"1": "GND"},
        dnp=True,
    ),
    Comp(
        "H4",
        "M3",
        "MountingHole.pretty/MountingHole_3.2mm_M3_Pad_Via.kicad_mod",
        94.0,
        62.0,
        0,
        {"1": "GND"},
        dnp=True,
    ),
    # --- External Connectors ---
    # J1: 4-pin 3.81mm pluggable right-angle header on LEFT edge (opening -X -> rot=270)
    Comp(
        "J1",
        "KF2EDGR-3.81-4P",
        "Connector_Phoenix_MC.pretty/PhoenixContact_MC_1,5_4-G-3.81_1x04_P3.81mm_Horizontal.kicad_mod",
        8.5,
        11.5,
        270,
        {"1": "+12V_IGN", "2": "GND", "3": "CAN_H", "4": "CAN_L"},
        lcsc="C441184",
        jlc_rot_offset=0,
        comment="KF2EDGR-3.81-4P (Power/CAN)",
        fp_short="KF2EDGR-3.81-4P",
    ),
    # J3: USB-C receptacle on LEFT edge (opening -X -> rot=270; C165948 requires +180 deg CPL rot offset)
    Comp(
        "J3",
        "TYPE-C-31-M-12",
        "Connector_USB.pretty/USB_C_Receptacle_HRO_TYPE-C-31-M-12.kicad_mod",
        4.2,
        35.0,
        270,
        {
            "A1": "GND",
            "B12": "GND",
            "B1": "GND",
            "A12": "GND",
            "SH": "GND",
            "A4": "USB_VBUS",
            "B9": "USB_VBUS",
            "B4": "USB_VBUS",
            "A9": "USB_VBUS",
            "A5": "USB_CC1",
            "B5": "USB_CC2",
            "A6": "USB_DP",
            "B6": "USB_DP",
            "A7": "USB_DM",
            "B7": "USB_DM",
        },
        lcsc="C165948",
        jlc_rot_offset=0,
        comment="TYPE-C-31-M-12",
        fp_short="USB-C-16P",
    ),
    # J2: 6-pin 3.81mm pluggable right-angle header on RIGHT edge (opening +X -> rot=90)
    Comp(
        "J2",
        "KF2EDGR-3.81-6P",
        "Connector_Phoenix_MC.pretty/PhoenixContact_MC_1,5_6-G-3.81_1x06_P3.81mm_Horizontal.kicad_mod",
        89.5,
        42.5,
        90,
        {
            "1": "WHL_CR_P",
            "2": "WHL_CRM",
            "3": "CRG",
            "4": "ES_CR_P",
            "5": "ES_CRM",
            "6": "CRG",
        },
        lcsc="C441186",
        jlc_rot_offset=0,
        comment="KF2EDGR-3.81-6P (Wheel/ES)",
        fp_short="KF2EDGR-3.81-6P",
    ),
    # J4: 4-pin SWD debug header (unpopulated / optional)
    Comp(
        "J4",
        "SWD",
        "Connector_PinHeader_2.54mm.pretty/PinHeader_1x04_P2.54mm_Vertical.kicad_mod",
        20.5,
        50.0,
        0,
        {"1": "+3V3", "2": "SWDIO", "3": "SWCLK_BOOT0", "4": "GND"},
        dnp=True,
        comment="SWD 1x04 Header (DNP)",
        fp_short="PinHeader_1x04",
    ),
    # --- Power Input Protection (PTC + Reverse-Pol + 18V TVS) + TI TPS5430DDAR 5.29V Buck + USB OR-ing + XC6206 3.3V LDO ---
    Comp(
        "F1",
        "500mA/30V",
        "Fuse.pretty/Fuse_1206_3216Metric.kicad_mod",
        17.0,
        5.8,
        0,
        {"1": "+12V_IGN", "2": "+12V_FUSED"},
        lcsc="C720075",
        comment="JK-nSMD050-30 500mA 30V PTC",
        fp_short="1206",
    ),
    Comp(
        "D1",
        "SS34",
        "Diode_SMD.pretty/D_SMA.kicad_mod",
        17.0,
        10.2,
        180,
        {"2": "+12V_FUSED", "1": "+12V_PROT"},
        lcsc="C8678",
        jlc_rot_offset=0,
        comment="SS34 40V 3A Schottky",
        fp_short="SMA",
    ),
    Comp(
        "D2",
        "SMBJ33A",
        "Diode_SMD.pretty/D_SMB.kicad_mod",
        17.0,
        15.6,
        0,
        {"1": "+12V_FUSED", "2": "GND"},
        lcsc="C19077586",
        jlc_rot_offset=0,
        comment="SMBJ33A 33V TVS",
        fp_short="SMB",
    ),
    Comp(
        "C1",
        "100uF/50V",
        "Capacitor_SMD.pretty/CP_Elec_6.3x7.7.kicad_mod",
        26.0,
        9.5,
        0,
        {"1": "+12V_PROT", "2": "GND"},
        lcsc="C165974",
        jlc_rot_offset=0,
        comment="100uF 50V Elec 0.34R EEEFTH101XAP",
        fp_short="SMD_6.3x7.7",
    ),
    Comp(
        "C2",
        "100nF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        26.0,
        15.5,
        0,
        {"1": "+12V_PROT", "2": "GND"},
        lcsc="C14663",
        comment="100nF 50V X7R",
        fp_short="0603",
    ),
    # C13: ceramic VIN bypass at U8 pin 7 / pin 6 (TI: X5R/X7R ceramic is required, close to the pins)
    Comp(
        "C13",
        "10uF/50V",
        "Capacitor_SMD.pretty/C_1206_3216Metric.kicad_mod",
        40.9,
        11.5,
        270,
        {"1": "+12V_PROT", "2": "GND"},
        lcsc="C13585",
        comment="10uF 50V X5R",
        fp_short="1206",
    ),
    # U8: TI TPS5430DDAR (Basic C9864, 500kHz, -40..+125C, 5.5-36V): Vout = 1.221*(1 + 10k/3.0k) = 5.29V
    # Use non-ThermalVias footprint + explicit 0.60/0.30mm JLCPCB-compliant GND thermal vias inside EP!
    Comp(
        "U8",
        "TPS5430DDAR",
        "Package_SO.pretty/SOIC-8-1EP_3.9x4.9mm_P1.27mm_EP2.41x3.3mm.kicad_mod",
        35.5,
        11.0,
        0,
        {
            "1": "BUCK_BOOT",
            "4": "BUCK_FB",
            "6": "GND",
            "7": "+12V_PROT",
            "8": "BUCK_SW",
            "9": "GND",
        },
        lcsc="C9864",
        jlc_rot_offset=0,
        comment="TI TPS5430DDAR 36V 3A 500kHz Buck",
        fp_short="SOIC-8-EP",
    ),
    Comp(
        "C20",
        "10nF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        35.5,
        5.8,
        0,
        {"1": "BUCK_BOOT", "2": "BUCK_SW"},
        lcsc="C57112",
        comment="10nF 50V X7R (Buck Bootstrap)",
        fp_short="0603",
    ),
    Comp(
        "R36",
        "10k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        32.2,
        16.5,
        0,
        {"1": "+5V_BUCK", "2": "BUCK_FB"},
        lcsc="C25804",
        comment="10k 1% (Buck FB Top -> 5.29V)",
        fp_short="0603",
    ),
    Comp(
        "R37",
        "3.0k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        32.2,
        19.5,
        0,
        {"1": "BUCK_FB", "2": "GND"},
        lcsc="C4211",
        comment="3.0k 1% (Buck FB Bot -> 5.29V)",
        fp_short="0603",
    ),
    Comp(
        "D3",
        "SS34",
        "Diode_SMD.pretty/D_SMA.kicad_mod",
        39.5,
        17.2,
        0,
        {"1": "BUCK_SW", "2": "GND"},
        lcsc="C8678",
        jlc_rot_offset=0,
        comment="SS34 40V 3A Schottky",
        fp_short="SMA",
    ),
    Comp(
        "L1",
        "100uH",
        "Inductor_SMD.pretty/L_7.3x7.3_H4.5.kicad_mod",
        46.5,
        10.0,
        0,
        {"1": "BUCK_SW", "2": "+5V_BUCK"},
        lcsc="C182195",
        jlc_rot_offset=0,
        comment="100uH 0.85A SLH0704S101MTT",
        fp_short="SMD_7.3x7.3",
    ),
    # Output filter per TI SLVA237 section 3 / SLVS632 Fig. 7-11 (all-ceramic output, "30 uF" case):
    # 4x 10 uF 50 V 1206 (C3, C4, C22, C23) + C25/R42 (VSENSE-GND), C24 (across R36), C26 (VSENSE-GND).
    Comp(
        "C3",
        "10uF/50V",
        "Capacitor_SMD.pretty/C_1206_3216Metric.kicad_mod",
        52.6,
        10,
        270,
        {"1": "+5V_BUCK", "2": "GND"},
        lcsc="C13585",
        comment="10uF 50V X5R",
        fp_short="1206",
    ),
    Comp(
        "C4",
        "10uF/50V",
        "Capacitor_SMD.pretty/C_1206_3216Metric.kicad_mod",
        55.1,
        10,
        270,
        {"1": "+5V_BUCK", "2": "GND"},
        lcsc="C13585",
        comment="10uF 50V X5R",
        fp_short="1206",
    ),
    Comp(
        "C22",
        "10uF/50V",
        "Capacitor_SMD.pretty/C_1206_3216Metric.kicad_mod",
        57.6,
        10,
        270,
        {"1": "+5V_BUCK", "2": "GND"},
        lcsc="C13585",
        comment="10uF 50V X5R",
        fp_short="1206",
    ),
    Comp(
        "C23",
        "10uF/50V",
        "Capacitor_SMD.pretty/C_1206_3216Metric.kicad_mod",
        60.1,
        10,
        270,
        {"1": "+5V_BUCK", "2": "GND"},
        lcsc="C13585",
        comment="10uF 50V X5R",
        fp_short="1206",
    ),
    Comp(
        "C24",
        "2.2nF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        29.1,
        16.5,
        0,
        {"1": "+5V_BUCK", "2": "BUCK_FB"},
        lcsc="C1604",
        comment="2.2nF 50V X7R (Buck Feed-Forward, TI C11)",
        fp_short="0603",
    ),
    Comp(
        "R42",
        "1k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        29.1,
        19.5,
        0,
        {"1": "BUCK_FB", "2": "BUCK_COMP"},
        lcsc="C21190",
        comment="1k 1% (Buck Comp, TI R7)",
        fp_short="0603",
    ),
    Comp(
        "C25",
        "100nF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        26,
        19.5,
        0,
        {"1": "BUCK_COMP", "2": "GND"},
        lcsc="C14663",
        comment="100nF 50V X7R (Buck Comp, TI C12)",
        fp_short="0603",
    ),
    Comp(
        "C26",
        "150pF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        34.5,
        18,
        90,
        {"1": "BUCK_FB", "2": "GND"},
        lcsc="C1594",
        comment="150pF X7R (Buck Comp, TI C13)",
        fp_short="0603",
    ),
    # Buck (5.29 V) / USB-C 5 V OR-ing diodes
    Comp(
        "D4",
        "SS34",
        "Diode_SMD.pretty/D_SMA.kicad_mod",
        47.5,
        17.5,
        0,
        {"1": "+5V", "2": "+5V_BUCK"},
        lcsc="C8678",
        jlc_rot_offset=0,
        comment="SS34 40V 3A Schottky",
        fp_short="SMA",
    ),
    Comp(
        "D5",
        "SS34",
        "Diode_SMD.pretty/D_SMA.kicad_mod",
        14.5,
        29.5,
        180,
        {"2": "USB_VBUS", "1": "+5V"},
        lcsc="C8678",
        jlc_rot_offset=0,
        comment="SS34 40V 3A Schottky",
        fp_short="SMA",
    ),
    # U9: Torex XC6206P332MR-G (Basic C5446, SOT-23-3, 0.20V dropout, 200mA, -40..+85C: 1=GND, 2=+3V3, 3=+5V)
    Comp(
        "U9",
        "XC6206P332MR-G",
        "Package_TO_SOT_SMD.pretty/SOT-23-3.kicad_mod",
        31.5,
        23.8,
        0,
        {"1": "GND", "2": "+3V3", "3": "+5V"},
        lcsc="C5446",
        jlc_rot_offset=180,
        comment="XC6206P332MR-G 3.3V 200mA LDO",
        fp_short="SOT-23-3",
    ),
    Comp(
        "C5",
        "10uF",
        "Capacitor_SMD.pretty/C_0805_2012Metric.kicad_mod",
        26.0,
        22.5,
        90,
        {"1": "+5V", "2": "GND"},
        lcsc="C15850",
        comment="10uF 25V X5R",
        fp_short="0805",
    ),
    Comp(
        "C6",
        "10uF",
        "Capacitor_SMD.pretty/C_0805_2012Metric.kicad_mod",
        36.5,
        23.0,
        90,
        {"1": "+3V3", "2": "GND"},
        lcsc="C15850",
        comment="10uF 25V X5R",
        fp_short="0805",
    ),
    # --- USB-C CC Resistors ---
    Comp(
        "R22",
        "5.1k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        13.0,
        33.0,
        0,
        {"1": "USB_CC1", "2": "GND"},
        lcsc="C23186",
        comment="5.1k 1%",
        fp_short="0603",
    ),
    Comp(
        "R23",
        "5.1k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        13.0,
        38.5,
        0,
        {"1": "USB_CC2", "2": "GND"},
        lcsc="C23186",
        comment="5.1k 1%",
        fp_short="0603",
    ),
    # --- STM32G0B1RBT6 MCU (LQFP-64, rot=90: FDCAN1 left, ADC+PhotoMOS+RELAY right, Power+OSC+LED bottom, USB+SWD top!) ---
    Comp(
        "U10",
        "STM32G0B1RBT6",
        "Package_QFP.pretty/LQFP-64_10x10mm_P0.5mm.kicad_mod",
        37.5,
        37.5,
        90,
        {
            # Rev 2.2 rule: no output and no PhotoMOS/relay drive on a pin that the ROM bootloader
            # (AN2606, STM32G0B1) drives or pulls: PA2/PA3 (USART2), PA4-PA7 (SPI1), PA9/PA10,
            # PB6/PB7, PB10-PB15, PC10/PC11, PD0/PD1 (FDCAN1). PA6 (SPI1 MISO) is driven to 3.3 V!
            "2": "LED_CAN",  # PC12 -> LED2 Red (active-HIGH)
            "6": "+3V3",  # VBAT
            "7": "+3V3",  # VREF+
            "8": "+3V3",  # VDD/VDDA
            "9": "GND",  # VSS/VSSA
            "10": "OSC_IN",  # PF0 (16 MHz HSE)
            "11": "OSC_OUT",  # PF1 (16 MHz HSE)
            "12": "NRST",  # PF2-NRST
            "16": "CH_LKAS",  # PC3 -> U6
            "17": "ADC_WHL_CRM",  # PA0 (ADC1_IN0)
            "18": "ADC_ES_CRM",  # PA1 (ADC1_IN1)
            "21": "ADC_ES_CR_P",  # PA4 (ADC1_IN4; bootloader: input, pull-down only)
            "22": "ADC_WHL_CR_P",  # PA5 (ADC1_IN5; bootloader: input, pull-down only)
            "25": "CH_DIST_UP",  # PC4 -> U3
            "26": "CH_MAIN",  # PC5 -> U5
            "27": "CH_SET",  # PB0 -> U2
            "28": "CH_DIST_DN",  # PB1 -> U4
            "29": "CH_RES",  # PB2 -> U1
            "38": "RELAY_EN_CRP",  # PC6 -> Q1 -> K1 (CR+)
            "39": "RELAY_EN_CRM",  # PC7 -> Q2 -> K2 (CRM)
            "43": "USB_DM",  # PA11 (USB FS DM)
            "44": "USB_DP",  # PA12 (USB FS DP)
            "45": "SWDIO",  # PA13
            "46": "SWCLK_BOOT0",  # PA14-BOOT0 (10k pulldown + 1k series SW1 to +3V3)
            "56": "LED_STAT",  # PD6 -> LED1 (active-HIGH; PC13 cannot source current)
            "59": "CAN_STB",  # PB5 (TJA1042T/3 Standby, pulled HIGH at boot)
            "62": "CAN_RX",  # PB8 (AF3 FDCAN1_RX; not a ROM-bootloader FDCAN pin)
            "63": "CAN_TX",  # PB9 (AF3 FDCAN1_TX)
        },
        lcsc="C5143679",
        jlc_rot_offset=270,
        comment="STM32G0B1RBT6 Cortex-M0+ FDCAN+USB",
        fp_short="LQFP-64",
    ),
    # 16MHz HSE Crystal (JLCPCB Basic C13738, 9pF) + 15pF C0G load caps (Basic C1644)
    Comp(
        "X1",
        "16MHz",
        "Crystal.pretty/Crystal_SMD_3225-4Pin_3.2x2.5mm.kicad_mod",
        37.5,
        53.5,
        0,
        {"1": "OSC_IN", "2": "GND", "3": "OSC_OUT", "4": "GND"},
        lcsc="C13738",
        jlc_rot_offset=0,
        comment="16MHz 9pF X322516MLB4SI",
        fp_short="SMD3225-4P",
    ),
    Comp(
        "C8",
        "12pF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        33.0,
        54.0,
        0,
        {"1": "OSC_IN", "2": "GND"},
        lcsc="C38523",
        comment="12pF 50V C0G",
        fp_short="0603",
    ),
    Comp(
        "C9",
        "12pF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        42.0,
        54.0,
        0,
        {"1": "OSC_OUT", "2": "GND"},
        lcsc="C38523",
        comment="12pF 50V C0G",
        fp_short="0603",
    ),
    # MCU +3V3 Decoupling Caps (adjacent to U10 single VDD/VREF+/VBAT cluster + board rail)
    Comp(
        "C7",
        "100nF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        35.5,
        45.75,
        270,
        {"1": "+3V3", "2": "GND"},
        lcsc="C14663",
        comment="100nF 50V X7R (U10 VDD, at the pin)",
        fp_short="0603",
    ),
    Comp(
        "C10",
        "10uF",
        "Capacitor_SMD.pretty/C_0805_2012Metric.kicad_mod",
        30.0,
        49.0,
        0,
        {"1": "+3V3", "2": "GND"},
        lcsc="C15850",
        comment="10uF 25V X5R",
        fp_short="0805",
    ),
    # BOOT0 & NRST tactile buttons (R35=1k series limits current if BOOT0 pressed while ST-Link drives SWCLK LOW!)
    Comp(
        "SW1",
        "BOOT0",
        "Button_Switch_SMD.pretty/SW_Push_1P1T_XKB_TS-1187A.kicad_mod",
        8.5,
        47.0,
        90,
        {"1": "+3V3", "2": "BOOT0_BTN"},
        lcsc="C318884",
        jlc_rot_offset=0,
        comment="TS-1187A Tactile Switch",
        fp_short="SMD_5.1x5.1",
    ),
    Comp(
        "R35",
        "1k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        14.5,
        43.5,
        0,
        {"1": "BOOT0_BTN", "2": "SWCLK_BOOT0"},
        lcsc="C21190",
        comment="1k 1% (SWCLK/BOOT0 Short Protect)",
        fp_short="0603",
    ),
    Comp(
        "SW2",
        "NRST",
        "Button_Switch_SMD.pretty/SW_Push_1P1T_XKB_TS-1187A.kicad_mod",
        14.5,
        56.5,
        0,
        {"1": "NRST", "2": "GND"},
        lcsc="C318884",
        jlc_rot_offset=0,
        comment="TS-1187A Tactile Switch",
        fp_short="SMD_5.1x5.1",
    ),
    Comp(
        "R25",
        "10k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        15.5,
        47.0,
        0,
        {"1": "SWCLK_BOOT0", "2": "GND"},
        lcsc="C25804",
        comment="10k 1%",
        fp_short="0603",
    ),
    Comp(
        "C15",
        "100nF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        25.0,
        56.5,
        0,
        {"1": "NRST", "2": "GND"},
        lcsc="C14663",
        comment="100nF 50V X7R",
        fp_short="0603",
    ),
    # Status LEDs (white STAT on PD6 with 220R, red CAN/MITM on PC12 with 1k)
    Comp(
        "LED1",
        "WHITE",
        "LED_SMD.pretty/LED_0603_1608Metric.kicad_mod",
        28.5,
        59.5,
        0,
        {"1": "GND", "2": "LED1_A"},
        lcsc="C2290",
        jlc_rot_offset=0,
        comment="0603 White LED (STAT)",
        fp_short="0603",
    ),
    Comp(
        "R26",
        "220R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        33.5,
        59.5,
        0,
        {"1": "LED1_A", "2": "LED_STAT"},
        lcsc="C22962",
        comment="220R 1%",
        fp_short="0603",
    ),
    Comp(
        "LED2",
        "RED",
        "LED_SMD.pretty/LED_0603_1608Metric.kicad_mod",
        41.0,
        59.5,
        0,
        {"1": "GND", "2": "LED2_A"},
        lcsc="C2286",
        jlc_rot_offset=0,
        comment="0603 Red LED (CAN/MITM)",
        fp_short="0603",
    ),
    Comp(
        "R27",
        "1k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        46.0,
        59.5,
        0,
        {"1": "LED2_A", "2": "LED_CAN"},
        lcsc="C21190",
        comment="1k 1%",
        fp_short="0603",
    ),
    # --- Automotive CAN FD Transceiver (NXP TJA1042T/3/1J) + PESD1CAN 24V 12pF ESD + Optional 120R ---
    Comp(
        "D7",
        "PESD1CAN",
        "Package_TO_SOT_SMD.pretty/SOT-23.kicad_mod",
        14.5,
        25.5,
        0,
        {"1": "CAN_H", "2": "CAN_L", "3": "GND"},
        lcsc="C2687121",
        jlc_rot_offset=270,
        comment="PESD1CAN-type 24V CAN ESD (UMW)",
        fp_short="SOT-23",
    ),
    Comp(
        "U7",
        "TJA1042T/3/1J",
        "Package_SO.pretty/SOIC-8_3.9x4.9mm_P1.27mm.kicad_mod",
        22.5,
        32.0,
        180,
        {
            "1": "CAN_TX",
            "2": "GND",
            "3": "+5V",
            "4": "CAN_RX",
            "5": "+3V3",
            "6": "CAN_L",
            "7": "CAN_H",
            "8": "CAN_STB",
        },
        lcsc="C132227",
        jlc_rot_offset=270,
        comment="NXP TJA1042T/3/1J CAN FD XCVR",
        fp_short="SOIC-8",
    ),
    Comp(
        "C14",
        "100nF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        27.8,
        31.4,
        0,
        {"1": "+5V", "2": "GND"},
        lcsc="C14663",
        comment="100nF 50V X7R",
        fp_short="0603",
    ),
    Comp(
        "C19",
        "100nF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        20.0,
        27.7,
        90,
        {"1": "+3V3", "2": "GND"},
        lcsc="C14663",
        comment="100nF 50V X7R",
        fp_short="0603",
    ),
    Comp(
        "R34",
        "10k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        22.5,
        39.5,
        0,
        {"1": "CAN_STB", "2": "+3V3"},
        lcsc="C25804",
        comment="10k 1% (CAN STB Boot-Safe Pullup)",
        fp_short="0603",
    ),
    Comp(
        "R24",
        "120R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        16.0,
        19.5,
        0,
        {"1": "CAN_H", "2": "CAN_TERM"},
        lcsc="C22787",
        comment="120R 1% (CAN Term Opt)",
        fp_short="0603",
    ),
    Comp(
        "JP1",
        "CAN_120R",
        "Jumper.pretty/SolderJumper-2_P1.3mm_Open_RoundedPad1.0x1.5mm.kicad_mod",
        16.0,
        22.0,
        0,
        {"1": "CAN_TERM", "2": "CAN_L"},
        dnp=True,
        comment="Optional CAN 120R Jumper (Open)",
        fp_short="SJ2_Open",
    ),
    # --- Fail-Safe Inline DPDT Relays (Hongfa HFD4/5-SR -40..+85°C; pin-compatible w/ Omron G6K-2F-Y) ---
    Comp(
        "K1",
        "HFD4/5-SR",
        "Relay_SMD.pretty/Relay_DPDT_Omron_G6K-2F-Y.kicad_mod",
        76.5,
        10.5,
        90,
        {
            "A1": "+5V",
            "A2": "RELAY_COIL_CRP_N",
            "11": "ES_CR_P",
            "12": "WHL_CR_P",
            "14": "ES_CR_P_IDLE",
            "21": "WHL_CR_P",
            "24": "SENSE_WHL_CR_P",
        },
        lcsc="C64399",
        jlc_rot_offset=270,
        comment="Hongfa HFD4/5-SR DC5 DPDT (-40..85C)",
        fp_short="G6K-2F-Y",
    ),
    Comp(
        "K2",
        "HFD4/5-SR",
        "Relay_SMD.pretty/Relay_DPDT_Omron_G6K-2F-Y.kicad_mod",
        76.5,
        55.5,
        90,
        {
            "A1": "+5V",
            "A2": "RELAY_COIL_CRM_N",
            "11": "ES_CRM",
            "12": "WHL_CRM",
            "14": "ES_CRM_IDLE",
            "21": "WHL_CRM",
            "24": "SENSE_WHL_CRM",
        },
        lcsc="C64399",
        jlc_rot_offset=270,
        comment="Hongfa HFD4/5-SR DC5 DPDT (-40..85C)",
        fp_short="G6K-2F-Y",
    ),
    Comp(
        "Q1",
        "AO3400A",
        "Package_TO_SOT_SMD.pretty/SOT-23.kicad_mod",
        66.5,
        11.5,
        0,
        {"1": "RELAY_GATE_CRP", "2": "GND", "3": "RELAY_COIL_CRP_N"},
        lcsc="C20917",
        jlc_rot_offset=180,
        comment="AO3400A 30V NMOS",
        fp_short="SOT-23",
    ),
    Comp(
        "D6",
        "1N4148WS",
        "Diode_SMD.pretty/D_SOD-323_HandSoldering.kicad_mod",
        66.5,
        16.0,
        0,
        {"1": "+5V", "2": "RELAY_COIL_CRP_N"},
        lcsc="C2128",
        jlc_rot_offset=0,
        comment="1N4148WS Flyback Diode",
        fp_short="SOD-323",
    ),
    Comp(
        "R20",
        "1k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        60.0,
        19.5,
        0,
        {"1": "RELAY_EN_CRP", "2": "RELAY_GATE_CRP"},
        lcsc="C21190",
        comment="1k 1%",
        fp_short="0603",
    ),
    Comp(
        "R21",
        "10k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        66.0,
        19.0,
        0,
        {"1": "RELAY_GATE_CRP", "2": "GND"},
        lcsc="C25804",
        comment="10k 1% (Fail-Safe Pulldown)",
        fp_short="0603",
    ),
    # K2 (CRM) has its own driver: CRM can stay in copper bypass while CR+ is in MITM mode
    Comp(
        "Q2",
        "AO3400A",
        "Package_TO_SOT_SMD.pretty/SOT-23.kicad_mod",
        66.5,
        54.5,
        0,
        {"1": "RELAY_GATE_CRM", "2": "GND", "3": "RELAY_COIL_CRM_N"},
        lcsc="C20917",
        jlc_rot_offset=180,
        comment="AO3400A 30V NMOS",
        fp_short="SOT-23",
    ),
    Comp(
        "D8",
        "1N4148WS",
        "Diode_SMD.pretty/D_SOD-323_HandSoldering.kicad_mod",
        66.5,
        59,
        0,
        {"1": "+5V", "2": "RELAY_COIL_CRM_N"},
        lcsc="C2128",
        jlc_rot_offset=0,
        comment="1N4148WS Flyback Diode",
        fp_short="SOD-323",
    ),
    Comp(
        "R38",
        "1k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        60,
        58.5,
        0,
        {"1": "RELAY_EN_CRM", "2": "RELAY_GATE_CRM"},
        lcsc="C21190",
        comment="1k 1%",
        fp_short="0603",
    ),
    Comp(
        "R39",
        "10k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        66,
        50.5,
        0,
        {"1": "RELAY_GATE_CRM", "2": "GND"},
        lcsc="C25804",
        comment="10k 1% (Fail-Safe Pulldown)",
        fp_short="0603",
    ),
    # Star-ground NetTie connecting CRG <-> GND
    Comp(
        "NT1",
        "CRG_GND",
        "NetTie.pretty/NetTie-2_SMD_Pad0.5mm.kicad_mod",
        85.5,
        49.0,
        0,
        {"1": "CRG", "2": "GND"},
        dnp=True,
        comment="CRG-GND Star NetTie (Copper)",
        fp_short="NetTie-2",
    ),
    # --- Precision MITM Onboard Idle Bias Resistors (4.02 kOhm = 3.9k + 120R each) ---
    Comp(
        "R13",
        "3.9k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        85.5,
        8.0,
        0,
        {"1": "ES_CR_P_IDLE", "2": "IDLE_CRP_MID"},
        lcsc="C23018",
        comment="3.9k 1% (4.02k Idle)",
        fp_short="0603",
    ),
    Comp(
        "R14",
        "120R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        85.5,
        11.5,
        0,
        {"1": "IDLE_CRP_MID", "2": "CRG"},
        lcsc="C22787",
        comment="120R 1% (4.02k Idle)",
        fp_short="0603",
    ),
    Comp(
        "R15",
        "3.9k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        85.5,
        55.0,
        0,
        {"1": "ES_CRM_IDLE", "2": "IDLE_CRM_MID"},
        lcsc="C23018",
        comment="3.9k 1% (4.02k Idle)",
        fp_short="0603",
    ),
    Comp(
        "R16",
        "120R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        85.5,
        58.5,
        0,
        {"1": "IDLE_CRM_MID", "2": "CRG"},
        lcsc="C22787",
        comment="120R 1% (4.02k Idle)",
        fp_short="0603",
    ),
    # --- Wheel Button ADC Sense Networks ---
    Comp(
        "R11",
        "1k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        54.5,
        23.5,
        0,
        {"1": "+3V3", "2": "SENSE_WHL_CR_P"},
        lcsc="C21190",
        comment="1k 1% (WHL CR+ Pullup to 3V3)",
        fp_short="0603",
    ),
    Comp(
        "R28",
        "10k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        54.5,
        26.5,
        0,
        {"1": "SENSE_WHL_CR_P", "2": "ADC_WHL_CR_P"},
        lcsc="C25804",
        comment="10k 1%",
        fp_short="0603",
    ),
    Comp(
        "C16",
        "100nF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        50.5,
        29.5,
        0,
        {"1": "ADC_WHL_CR_P", "2": "GND"},
        lcsc="C14663",
        comment="100nF 50V X7R",
        fp_short="0603",
    ),
    Comp(
        "R12",
        "1k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        54.5,
        55.0,
        0,
        {"1": "+3V3", "2": "SENSE_WHL_CRM"},
        lcsc="C21190",
        comment="1k 1% (WHL CRM Pullup to 3V3)",
        fp_short="0603",
    ),
    Comp(
        "R30",
        "10k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        54.5,
        52.0,
        0,
        {"1": "SENSE_WHL_CRM", "2": "ADC_WHL_CRM"},
        lcsc="C25804",
        comment="10k 1%",
        fp_short="0603",
    ),
    Comp(
        "C17",
        "100nF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        50.5,
        49.5,
        0,
        {"1": "ADC_WHL_CRM", "2": "GND"},
        lcsc="C14663",
        comment="100nF 50V X7R",
        fp_short="0603",
    ),
    # ES_CR+ high-Z monitor (100k/100k) -> PA1
    Comp(
        "R32",
        "100k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        54.5,
        35.5,
        0,
        {"1": "ES_CR_P", "2": "ADC_ES_CR_P"},
        lcsc="C25803",
        comment="100k 1% (ES CR+ Monitor)",
        fp_short="0603",
    ),
    Comp(
        "R33",
        "100k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        54.5,
        38.5,
        0,
        {"1": "ADC_ES_CR_P", "2": "GND"},
        lcsc="C25803",
        comment="100k 1%",
        fp_short="0603",
    ),
    Comp(
        "C18",
        "100nF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        54.5,
        41.5,
        0,
        {"1": "ADC_ES_CR_P", "2": "GND"},
        lcsc="C14663",
        comment="100nF 50V X7R",
        fp_short="0603",
    ),
    # ES_CRM high-Z monitor (100k/100k) -> PA1 (read-back of the synthesized CRM value)
    Comp(
        "R40",
        "100k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        54.5,
        44.5,
        0,
        {"1": "ES_CRM", "2": "ADC_ES_CRM"},
        lcsc="C25803",
        comment="100k 1% (ES CRM Monitor)",
        fp_short="0603",
    ),
    Comp(
        "R41",
        "100k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        54.5,
        47.5,
        0,
        {"1": "ADC_ES_CRM", "2": "GND"},
        lcsc="C25803",
        comment="100k 1%",
        fp_short="0603",
    ),
    Comp(
        "C21",
        "100nF",
        "Capacitor_SMD.pretty/C_0603_1608Metric.kicad_mod",
        50.5,
        46.5,
        0,
        {"1": "ADC_ES_CRM", "2": "GND"},
        lcsc="C14663",
        comment="100nF 50V X7R",
        fp_short="0603",
    ),
    # --- 6x SUPSiC GAQY212GS PhotoMOS Relays (SOP-4, Ron ~0.24 Ohm, -40..+85C) + Channel Resistors ---
    # U1: RES/+ (2.2k + 120R = 2,320 Ohm)
    Comp(
        "U1",
        "GAQY212GS",
        "Package_SO.pretty/SO-4_4.4x4.3mm_P2.54mm.kicad_mod",
        65.5,
        24.5,
        0,
        {"1": "LED_RES", "2": "GND", "3": "CRG", "4": "SW_RES"},
        lcsc="C7435107",
        jlc_rot_offset=90,
        comment="GAQY212GS PhotoMOS (RES/+)",
        fp_short="SOP-4",
    ),
    Comp(
        "R1",
        "330R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        59.5,
        23.5,
        0,
        {"1": "CH_RES", "2": "LED_RES"},
        lcsc="C23138",
        comment="330R 1%",
        fp_short="0603",
    ),
    Comp(
        "R7",
        "2.2k",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        71.0,
        22.0,
        0,
        {"1": "SW_RES", "2": "RES_MID"},
        lcsc="C4190",
        comment="2.2k 1% (RES/+)",
        fp_short="0603",
    ),
    Comp(
        "R8",
        "120R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        71.0,
        25.0,
        0,
        {"1": "RES_MID", "2": "ES_CR_P"},
        lcsc="C22787",
        comment="120R 1% (RES/+)",
        fp_short="0603",
    ),
    # U2: SET/- (220R + 47R = 267 Ohm)
    Comp(
        "U2",
        "GAQY212GS",
        "Package_SO.pretty/SO-4_4.4x4.3mm_P2.54mm.kicad_mod",
        65.5,
        32.5,
        0,
        {"1": "LED_SET", "2": "GND", "3": "CRG", "4": "SW_SET"},
        lcsc="C7435107",
        jlc_rot_offset=90,
        comment="GAQY212GS PhotoMOS (SET/-)",
        fp_short="SOP-4",
    ),
    Comp(
        "R2",
        "330R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        59.5,
        31.5,
        0,
        {"1": "CH_SET", "2": "LED_SET"},
        lcsc="C23138",
        comment="330R 1%",
        fp_short="0603",
    ),
    Comp(
        "R9",
        "220R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        71.0,
        30.0,
        0,
        {"1": "SW_SET", "2": "SET_MID"},
        lcsc="C22962",
        comment="220R 1% (SET/-)",
        fp_short="0603",
    ),
    Comp(
        "R10",
        "47R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        71.0,
        33.0,
        0,
        {"1": "SET_MID", "2": "ES_CR_P"},
        lcsc="C23182",
        comment="47R 1% (SET/-)",
        fp_short="0603",
    ),
    # U3: DIST+ (820R)
    Comp(
        "U3",
        "GAQY212GS",
        "Package_SO.pretty/SO-4_4.4x4.3mm_P2.54mm.kicad_mod",
        65.5,
        40.5,
        0,
        {"1": "LED_DIST_UP", "2": "GND", "3": "CRG", "4": "SW_DIST_UP"},
        lcsc="C7435107",
        jlc_rot_offset=90,
        comment="GAQY212GS PhotoMOS (DIST+)",
        fp_short="SOP-4",
    ),
    Comp(
        "R3",
        "330R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        59.5,
        39.5,
        0,
        {"1": "CH_DIST_UP", "2": "LED_DIST_UP"},
        lcsc="C23138",
        comment="330R 1%",
        fp_short="0603",
    ),
    Comp(
        "R17",
        "820R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        71.0,
        39.0,
        0,
        {"1": "SW_DIST_UP", "2": "ES_CR_P"},
        lcsc="C23253",
        comment="820R 1% (DIST+)",
        fp_short="0603",
    ),
    # U4: DIST- (0 Ohm direct -> ~0.24 Ohm)
    Comp(
        "U4",
        "GAQY212GS",
        "Package_SO.pretty/SO-4_4.4x4.3mm_P2.54mm.kicad_mod",
        79.5,
        23.0,
        0,
        {"1": "LED_DIST_DN", "2": "GND", "3": "CRG", "4": "ES_CR_P"},
        lcsc="C7435107",
        jlc_rot_offset=90,
        comment="GAQY212GS PhotoMOS (DIST-)",
        fp_short="SOP-4",
    ),
    Comp(
        "R4",
        "330R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        74.5,
        26.8,
        0,
        {"1": "CH_DIST_DN", "2": "LED_DIST_DN"},
        lcsc="C23138",
        comment="330R 1%",
        fp_short="0603",
    ),
    # U5: MAIN (0 Ohm direct on ES_CRM -> ~0.24 Ohm)
    Comp(
        "U5",
        "GAQY212GS",
        "Package_SO.pretty/SO-4_4.4x4.3mm_P2.54mm.kicad_mod",
        79.5,
        31.0,
        0,
        {"1": "LED_MAIN", "2": "GND", "3": "CRG", "4": "ES_CRM"},
        lcsc="C7435107",
        jlc_rot_offset=90,
        comment="GAQY212GS PhotoMOS (MAIN)",
        fp_short="SOP-4",
    ),
    Comp(
        "R5",
        "330R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        74.5,
        35.0,
        0,
        {"1": "CH_MAIN", "2": "LED_MAIN"},
        lcsc="C23138",
        comment="330R 1%",
        fp_short="0603",
    ),
    # U6: LKAS (820R on ES_CRM)
    Comp(
        "U6",
        "GAQY212GS",
        "Package_SO.pretty/SO-4_4.4x4.3mm_P2.54mm.kicad_mod",
        79.5,
        39.0,
        0,
        {"1": "LED_LKAS", "2": "GND", "3": "CRG", "4": "SW_LKAS"},
        lcsc="C7435107",
        jlc_rot_offset=90,
        comment="GAQY212GS PhotoMOS (LKAS)",
        fp_short="SOP-4",
    ),
    Comp(
        "R6",
        "330R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        74.5,
        43.5,
        0,
        {"1": "CH_LKAS", "2": "LED_LKAS"},
        lcsc="C23138",
        comment="330R 1%",
        fp_short="0603",
    ),
    Comp(
        "R18",
        "820R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        84.5,
        41.5,
        90,
        {"1": "SW_LKAS", "2": "ES_CRM"},
        lcsc="C23253",
        comment="820R 1% (LKAS)",
        fp_short="0603",
    ),
]


# ---------------------------------------------------------------------------
# S-expression helpers to parse KiCad footprints and extract exact pad geometry
# ---------------------------------------------------------------------------
@dataclass
class PadInfo:
    comp_ref: str
    pad_num: str
    net: str
    wx: float
    wy: float
    sx: float
    sy: float
    is_th: bool
    is_npth: bool


def kicad_rot_point(lx: float, ly: float, deg: float) -> tuple[float, float]:
    """KiCad footprint local (lx, ly) -> world offset (dx, dy) for CCW rotation deg in Y-down space."""
    rad = math.radians(deg)
    c = math.cos(rad)
    s = math.sin(rad)
    return (lx * c + ly * s, -lx * s + ly * c)


def parse_footprint_pads(comp: Comp) -> tuple[str, list[PadInfo]]:
    fp_path = FP_ROOT / comp.fp_rel
    raw = fp_path.read_text()
    if comp.ref in ("K1", "K2"):
        # Land pattern for the two sources: Omron G6K-2F-Y (pad 2.6..4.4 mm from the center line)
        # and Hongfa HFD4-S (recommended pad 2.1..4.25 mm). The pad is the union: 2.1..4.4 mm.
        assert raw.count("(size 1.8 0.8)") == 8, "unexpected G6K-2F-Y footprint"
        raw = raw.replace("(at -3.5 ", "(at -3.25 ").replace("(at 3.5 ", "(at 3.25 ")
        raw = raw.replace("(size 1.8 0.8)", "(size 2.3 0.8)")

    pads: list[PadInfo] = []
    i = 0
    while True:
        idx = raw.find("(pad ", i)
        if idx == -1:
            break
        depth = 0
        j = idx
        while j < len(raw):
            if raw[j] == "(":
                depth += 1
            elif raw[j] == ")":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        blk = raw[idx : j + 1]
        i = j + 1

        m_hdr = re.match(r'\(pad\s+"([^"]*)"\s+(\S+)\s+(\S+)', blk)
        if not m_hdr:
            continue
        pnum, ptype = m_hdr.group(1), m_hdr.group(2)
        m_at = re.search(r"\(at\s+([-0-9.]+)\s+([-0-9.]+)(?:\s+([-0-9.]+))?\)", blk)
        m_sz = re.search(r"\(size\s+([-0-9.]+)\s+([-0-9.]+)\)", blk)
        if not (m_at and m_sz):
            continue
        lx, ly = float(m_at.group(1)), float(m_at.group(2))
        pat_rot = float(m_at.group(3)) if m_at.group(3) else 0.0
        psx, psy = float(m_sz.group(1)), float(m_sz.group(2))
        dx, dy = kicad_rot_point(lx, ly, comp.rot)
        wx, wy = comp.x + dx, comp.y + dy
        tot_rot = (comp.rot + pat_rot) % 180.0
        if 45.0 < tot_rot < 135.0:
            wsx, wsy = psy, psx
        else:
            wsx, wsy = psx, psy
        net = comp.pins.get(pnum, "")
        pads.append(
            PadInfo(
                comp_ref=comp.ref,
                pad_num=pnum,
                net=net,
                wx=wx,
                wy=wy,
                sx=wsx,
                sy=wsy,
                is_th=(ptype == "thru_hole"),
                is_npth=(ptype == "np_thru_hole"),
            )
        )
    return raw, pads


def embed_footprint(comp: Comp, raw: str, net_ids: dict[str, int]) -> str:
    """Adapt an official KiCad .kicad_mod file for embedding into a .kicad_pcb,
    including proper absolute board rotation for every pad (required by KiCad PCB format)."""
    lines = raw.splitlines()
    lib_name = comp.fp_rel.split(".pretty/")[0]
    m = re.match(r'\(footprint\s+"([^"]+)"', lines[0])
    fp_name = m.group(1) if m else comp.fp_short
    out_lines = [
        f'\t(footprint "{lib_name}:{fp_name}"',
        f'\t\t(layer "{comp.layer}")',
        f'\t\t(uuid "{uid("fp_" + comp.ref)}")',
        f"\t\t(at {comp.x:.4f} {comp.y:.4f} {comp.rot:g})",
    ]

    body = "\n".join(lines[1:-1])
    body = re.sub(r"^\s*\(version\s+[^\)]+\)\n", "", body, flags=re.MULTILINE)
    body = re.sub(
        r"^\s*\(generator(?:_version)?\s+[^\)]+\)\n", "", body, flags=re.MULTILINE
    )
    body = re.sub(r'^\s*\(layer\s+"F\.Cu"\)\n', "", body, count=1, flags=re.MULTILINE)

    def replace_balanced(text: str, prefix: str, fn):
        res = []
        pos = 0
        while True:
            idx = text.find(prefix, pos)
            if idx == -1:
                res.append(text[pos:])
                break
            res.append(text[pos:idx])
            depth = 0
            j = idx
            while j < len(text):
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            res.append(fn(text[idx : j + 1]))
            pos = j + 1
        return "".join(res)

    def repl_ref(blk: str) -> str:
        blk = re.sub(
            r'\(property "Reference" "[^"]*"',
            f'(property "Reference" "{comp.ref}"',
            blk,
            count=1,
        )
        blk = re.sub(r"\(size [0-9.]+ [0-9.]+\)", "(size 0.8 0.8)", blk)
        blk = re.sub(r"\(thickness [0-9.]+\)", "(thickness 0.14)", blk)
        # Keep Reference silkscreen clean on F.Fab for dense passives, buttons, and mounting holes
        if comp.ref[0] in ("R", "C", "H", "D", "Q", "F") or comp.ref in (
            "NT1",
            "JP1",
            "SW1",
            "SW2",
        ):
            blk = blk.replace('(layer "F.SilkS")', '(layer "F.Fab")')
        return blk

    def repl_val(blk: str) -> str:
        blk = re.sub(
            r'\(property "Value" "[^"]*"',
            f'(property "Value" "{comp.value}"',
            blk,
            count=1,
        )
        if "(hide yes)" not in blk:
            blk = blk[:-1] + " (hide yes))"
        return blk

    def repl_pad(blk: str) -> str:
        # 1) Apply footprint rotation to pad's (at lx ly [local_rot]) -> (at lx ly abs_rot)
        if comp.rot != 0:

            def _rot_at(m_at):
                lx, ly = m_at.group(1), m_at.group(2)
                lrot = float(m_at.group(3)) if m_at.group(3) else 0.0
                arot = (lrot + comp.rot) % 360.0
                return f"(at {lx} {ly} {arot:g})"

            blk = re.sub(
                r"\(at\s+([-0-9.]+)\s+([-0-9.]+)(?:\s+([-0-9.]+))?\)",
                _rot_at,
                blk,
                count=1,
            )

        # 2) Assign net
        mh = re.match(r'\(pad\s+"([^"]*)"\s+(\S+)', blk)
        if not mh:
            return blk
        pnum, ptype = mh.group(1), mh.group(2)
        if ptype == "np_thru_hole":
            return blk
        net = comp.pins.get(pnum, "")
        if net and net in net_ids:
            nid = net_ids[net]
            return blk[:-1] + f'\n\t\t(net {nid} "{net}")\n\t)'
        return blk

    # KF2EDGR-3.81 datasheet: PCB hole 1.40 mm (+0.10/-0). The Phoenix MC footprint has 1.2 mm.
    if comp.ref in ("J1", "J2"):
        body = body.replace("(drill 1.2)", "(drill 1.4)")

    body = replace_balanced(body, '(property "Reference"', repl_ref)
    body = replace_balanced(body, '(property "Value"', repl_val)
    body = replace_balanced(body, "(pad ", repl_pad)
    body = replace_balanced(body, "(model ", lambda _: "")

    indented = "\n".join("\t" + ln if ln.strip() else "" for ln in body.splitlines())
    out_lines.append(indented)
    out_lines.append("\t)")
    return "\n".join(out_lines)


# ---------------------------------------------------------------------------
# 2-Layer Grid A* PCB Autorouter (exact single-counted clearances!)
# ---------------------------------------------------------------------------
@dataclass
class Segment:
    x1: float
    y1: float
    x2: float
    y2: float
    width: float
    layer: str
    net: str


@dataclass
class Via:
    x: float
    y: float
    size: float
    drill: float
    net: str


def gx(x: float) -> int:
    return max(0, min(NX - 1, round(x / GRID)))


def gy(y: float) -> int:
    return max(0, min(NY - 1, round(y / GRID)))


def route_board(
    all_pads: list[PadInfo], priority_boost: dict[str, int] | None = None
) -> tuple[list[Segment], list[Via], list[str]]:
    priority_boost = priority_boost or {}
    nets: dict[str, list[PadInfo]] = {}
    for p in all_pads:
        if p.net:
            nets.setdefault(p.net, []).append(p)

    # pad_owner[layer][k]: "" = free, "<net>" = exact copper of that net's pad, "__BLOCK__" = keepout/NPTH
    pad_owner = [[""] * (NX * NY) for _ in range(2)]
    via_block = [False] * (NX * NY)

    def idx(x: int, y: int) -> int:
        return y * NX + x

    edge_cells = math.ceil(0.8 / GRID)
    for y in range(NY):
        for x in range(NX):
            if (
                x < edge_cells
                or x >= NX - edge_cells
                or y < edge_cells
                or y >= NY - edge_cells
            ):
                pad_owner[0][idx(x, y)] = "__BLOCK__"
                pad_owner[1][idx(x, y)] = "__BLOCK__"
                via_block[idx(x, y)] = True

    # Mark exact pad copper footprints (no inflation; fine-pitch narrow axis snaps to centerline cell)
    for p in all_pads:
        is_fine = (p.comp_ref in ("U10", "J3")) and (not p.is_th) and (not p.is_npth)
        if is_fine:
            x0 = gx(p.wx - p.sx / 2) if p.sx > 0.4 else gx(p.wx)
            x1 = gx(p.wx + p.sx / 2) if p.sx > 0.4 else gx(p.wx)
            y0 = gy(p.wy - p.sy / 2) if p.sy > 0.4 else gy(p.wy)
            y1 = gy(p.wy + p.sy / 2) if p.sy > 0.4 else gy(p.wy)
        else:
            margin = 0.04
            x0 = max(0, math.floor((p.wx - p.sx / 2 - margin) / GRID))
            x1 = min(NX - 1, math.ceil((p.wx + p.sx / 2 + margin) / GRID))
            y0 = max(0, math.floor((p.wy - p.sy / 2 - margin) / GRID))
            y1 = min(NY - 1, math.ceil((p.wy + p.sy / 2 + margin) / GRID))
        via_margin = 0.50
        layers = (0, 1) if (p.is_th or p.is_npth) else (0,)
        owner = "__BLOCK__" if (p.is_npth or not p.net) else p.net
        for lay in layers:
            g = pad_owner[lay]
            for yy in range(y0, y1 + 1):
                for xx in range(x0, x1 + 1):
                    k = idx(xx, yy)
                    if g[k] == "" or g[k] == owner:
                        g[k] = owner
                    else:
                        g[k] = "__BLOCK__"

        vx0 = max(0, math.floor((p.wx - p.sx / 2 - via_margin) / GRID))
        vx1 = min(NX - 1, math.ceil((p.wx + p.sx / 2 + via_margin) / GRID))
        vy0 = max(0, math.floor((p.wy - p.sy / 2 - via_margin) / GRID))
        vy1 = min(NY - 1, math.ceil((p.wy + p.sy / 2 + via_margin) / GRID))
        for yy in range(vy0, vy1 + 1):
            for xx in range(vx0, vx1 + 1):
                via_block[idx(xx, yy)] = True

    # trace_owner stores ONLY exact centerline cells (no inflation) so clearance isn't double-counted!
    trace_owner = [[""] * (NX * NY) for _ in range(2)]
    # via_owner stores via copper (radius 1 = ±0.25mm, matching 0.6mm dia)
    via_owner = [[""] * (NX * NY) for _ in range(2)]
    segments: list[Segment] = []
    vias: list[Via] = []
    failed_nets: list[str] = []

    POWER_NETS = {
        "+12V_IGN",
        "+12V_FUSED",
        "+12V_PROT",
        "BUCK_SW",
        "+5V_BUCK",
        "+5V",
        "USB_VBUS",
        "+3V3",
    }

    u10_cx, u10_cy = 37.5, 37.5

    def pad_escape(p: PadInfo) -> tuple[float, float, int]:
        """Escape fine-pitch 0.5mm pads cleanly outward past pad outer edge (+0.75mm) to grid nodes."""
        if p.comp_ref == "U10":
            # LQFP-64 pad outer edge is +0.75mm from pad center; 1.75mm puts escape tip 1.0mm clear of pad!
            dist = 1.75
            dx, dy = p.wx - u10_cx, p.wy - u10_cy
            if abs(dx) > abs(dy):
                ex = p.wx + (dist if dx > 0 else -dist)
                ey = p.wy
            else:
                ex = p.wx
                ey = p.wy + (dist if dy > 0 else -dist)
            return (round(ex / GRID) * GRID, round(ey / GRID) * GRID, 0)
        if p.comp_ref == "J3" and not p.is_th:
            # USB-C SMD pads are at x=8.245, outer edge x=8.97 -> escape cleanly past x=9.50!
            stagger = {
                "A4": 1.25,
                "B9": 1.25,
                "B4": 1.25,
                "A9": 1.25,
                "A5": 1.25,
                "B5": 1.25,
                "A6": 1.75,
                "B6": 1.25,
                "A7": 3.25,
                "B7": 1.75,
            }
            ex = p.wx + stagger.get(p.pad_num, 1.50)
            ey = p.wy
            return (round(ex / GRID) * GRID, round(ey / GRID) * GRID, 0)
        return (round(p.wx / GRID) * GRID, round(p.wy / GRID) * GRID, 0)

    def mark_segment_cells(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        lay: int,
        net: str,
        wide: bool = False,
    ):
        g = trace_owner[lay]
        steps = max(1, math.ceil(math.hypot(x2 - x1, y2 - y1) / (GRID * 0.5)))
        # Wide power traces (0.35mm) stay centerline-marked; clearance check uses r=1 (>=0.50mm pitch)
        r = 0
        for s in range(steps + 1):
            t = s / steps
            cx = gx(x1 + (x2 - x1) * t)
            cy = gy(y1 + (y2 - y1) * t)
            for dy in range(-r, r + 1):
                ny = cy + dy
                if 0 <= ny < NY:
                    for dx in range(-r, r + 1):
                        nx = cx + dx
                        if 0 <= nx < NX:
                            k = idx(nx, ny)
                            if g[k] == "":
                                g[k] = net

    def mark_via_cells(vx: float, vy: float, net: str):
        cx, cy = gx(vx), gy(vy)
        for lay in (0, 1):
            g = via_owner[lay]
            for dy in range(-2, 3):
                ny = cy + dy
                if 0 <= ny < NY:
                    for dx in range(-2, 3):
                        nx = cx + dx
                        if 0 <= nx < NX:
                            k = idx(nx, ny)
                            if g[k] == "":
                                g[k] = net
        for dy in range(-3, 4):
            ny = cy + dy
            if 0 <= ny < NY:
                for dx in range(-3, 4):
                    nx = cx + dx
                    if 0 <= nx < NX:
                        via_block[idx(nx, ny)] = True

    def cell_free(
        x: int, y: int, lay: int, net: str, r: int = 1, relax_pad: bool = False
    ) -> bool:
        po = pad_owner[lay]
        to = trace_owner[lay]
        vo = via_owner[lay]
        for dy in range(-r, r + 1):
            ny = y + dy
            if ny < 0 or ny >= NY:
                return False
            row = ny * NX
            for dx in range(-r, r + 1):
                nx = x + dx
                if nx < 0 or nx >= NX:
                    return False
                k = row + nx
                if not relax_pad or (dx == 0 and dy == 0):
                    p_o = po[k]
                    if p_o != "" and p_o != net:
                        return False
                t_o = to[k]
                if t_o != "" and t_o != net:
                    return False
                v_o = vo[k]
                if v_o != "" and v_o != net:
                    return False
        return True

    def astar(
        sx: int, sy: int, sl: int, tx: int, ty: int, tl: int, net: str, r: int = 1
    ):
        start = (sl, sx, sy)
        pq = [(abs(tx - sx) + abs(ty - sy), 0.0, sl, sx, sy, -1)]
        came: dict[tuple[int, int, int], tuple[int, int, int] | None] = {start: None}
        gscore: dict[tuple[int, int, int], float] = {start: 0.0}

        def near_endpoint(cx: int, cy: int) -> bool:
            return (abs(cx - sx) <= 1 and abs(cy - sy) <= 1) or (
                abs(cx - tx) <= 1 and abs(cy - ty) <= 1
            )

        dirs = ((1, 0, 0), (-1, 0, 1), (0, 1, 2), (0, -1, 3))
        visited = set()
        expansions = 0
        MAX_EXP = 65000

        while pq and expansions < MAX_EXP:
            _, cost, lay, x, y, prev_d = heapq.heappop(pq)
            st = (lay, x, y)
            if st in visited:
                continue
            visited.add(st)
            expansions += 1

            if x == tx and y == ty and (lay == tl or tl == -1):
                path = []
                cur: tuple[int, int, int] | None = st
                while cur is not None:
                    path.append(cur)
                    cur = came[cur]
                path.reverse()
                return path

            for dx, dy, d in dirs:
                nx, ny = x + dx, y + dy
                if nx < 1 or nx >= NX - 1 or ny < 1 or ny >= NY - 1:
                    continue
                nst = (lay, nx, ny)
                if nst in visited:
                    continue
                if not cell_free(nx, ny, lay, net, r, relax_pad=near_endpoint(nx, ny)):
                    continue
                step = 1.0
                if lay == 0 and dy != 0:
                    step += 0.12
                if lay == 1 and dx != 0:
                    step += 0.12
                if prev_d != -1 and prev_d != d:
                    step += 0.30
                if lay == 1:
                    step += 0.25
                ng = cost + step
                if ng < gscore.get(nst, 1e18):
                    gscore[nst] = ng
                    came[nst] = st
                    h = (
                        abs(tx - nx)
                        + abs(ty - ny)
                        + (0 if (tl == -1 or lay == tl) else 4)
                    )
                    heapq.heappush(pq, (ng + h * 1.15, ng, lay, nx, ny, d))

            olay = 1 - lay
            nst = (olay, x, y)
            if (
                nst not in visited
                and not via_block[idx(x, y)]
                and cell_free(x, y, 0, net, 2)
                and cell_free(x, y, 1, net, 2)
            ):
                ng = cost + 10.0
                if ng < gscore.get(nst, 1e18):
                    gscore[nst] = ng
                    came[nst] = st
                    h = abs(tx - x) + abs(ty - y)
                    heapq.heappush(pq, (ng + h * 1.15, ng, olay, x, y, -1))
        return None

    def net_priority(item: tuple[str, list[PadInfo]]) -> tuple[int, int, float]:
        name, ps = item
        boost_val = -priority_boost.get(name, 0)
        if name in ("OSC_IN", "OSC_OUT", "USB_DP", "USB_DM", "USB_CC1", "USB_CC2"):
            grp = 0
        elif name in ("CAN_H", "CAN_L", "CAN_TX", "CAN_RX", "CRG"):
            grp = 1
        elif name in ("BUCK_SW", "+12V_IGN", "+12V_PROT", "+5V_BUCK", "USB_VBUS"):
            grp = 2
        elif name in ("+3V3", "+5V"):
            grp = 3
        elif len(ps) == 2:
            grp = 4
        else:
            grp = 5
        xs = [p.wx for p in ps]
        ys = [p.wy for p in ps]
        return (boost_val, grp, (max(xs) - min(xs)) + (max(ys) - min(ys)))

    # Tie U10's single STM32G0B1RBT6 +3V3 cluster (Pins 6=VBAT, 7=VREF+, 8=VDD) cleanly inside LQFP-64 belly to central via
    u10_vdd_pins = {"6", "7", "8"}
    u10_vdd_pads = sorted(
        [p for p in all_pads if p.comp_ref == "U10" and p.pad_num in u10_vdd_pins],
        key=lambda p: p.wx,
    )
    bus_y = round((u10_cy + 4.00) / GRID) * GRID
    for p in u10_vdd_pads:
        segments.append(Segment(p.wx, p.wy, p.wx, bus_y, 0.25, "F.Cu", "+3V3"))
        mark_segment_cells(p.wx, p.wy, p.wx, bus_y, 0, "+3V3")
    if len(u10_vdd_pads) >= 2:
        segments.append(
            Segment(
                u10_vdd_pads[0].wx,
                bus_y,
                u10_vdd_pads[-1].wx,
                bus_y,
                0.25,
                "F.Cu",
                "+3V3",
            )
        )
        mark_segment_cells(
            u10_vdd_pads[0].wx, bus_y, u10_vdd_pads[-1].wx, bus_y, 0, "+3V3"
        )
        mid_x = round((u10_vdd_pads[1].wx) / GRID) * GRID
        segments.append(Segment(mid_x, bus_y, mid_x, u10_cy, 0.25, "F.Cu", "+3V3"))
        mark_segment_cells(mid_x, bus_y, mid_x, u10_cy, 0, "+3V3")
        vias.append(Via(mid_x, u10_cy, 0.60, 0.30, "+3V3"))
        mark_via_cells(mid_x, u10_cy, "+3V3")
        u10_vdd_via_xy = (mid_x, u10_cy)
    else:
        u10_vdd_via_xy = (u10_cx, u10_cy)

    # Rev 2.2: short direct stub from the U10 supply cluster (pin 6) to the +3V3 pad of C7 (100 nF at the pin)
    c7_p1 = next((p for p in all_pads if p.comp_ref == "C7" and p.pad_num == "1"), None)
    u10_p6 = next(
        (p for p in all_pads if p.comp_ref == "U10" and p.pad_num == "6"), None
    )
    if c7_p1 and u10_p6 and c7_p1.net == "+3V3":
        stub_y = round((c7_p1.wy - 0.25) / GRID) * GRID
        for a, b in (
            ((u10_p6.wx, u10_p6.wy), (u10_p6.wx, stub_y)),
            ((u10_p6.wx, stub_y), (c7_p1.wx, stub_y)),
        ):
            segments.append(Segment(a[0], a[1], b[0], b[1], 0.25, "F.Cu", "+3V3"))
            mark_segment_cells(a[0], a[1], b[0], b[1], 0, "+3V3")

    # Direct copper ties for multi-pad same-pin components (SW1/SW2/U9) and J3/X1 GND pads so KiCad DRC has 0 unconnected pads!
    # 1) U9 SOT-223 Pin 2 <-> Tab Pin 2 straight across body
    u9_p2 = [p for p in all_pads if p.comp_ref == "U9" and p.pad_num == "2"]
    if len(u9_p2) == 2:
        segments.append(
            Segment(
                u9_p2[0].wx, u9_p2[0].wy, u9_p2[1].wx, u9_p2[1].wy, 0.50, "F.Cu", "+3V3"
            )
        )
        mark_segment_cells(
            u9_p2[0].wx, u9_p2[0].wy, u9_p2[1].wx, u9_p2[1].wy, 0, "+3V3"
        )
    # 2) SW1 & SW2 paired pads (same pad_num on opposite sides of switch body)
    for sw_ref in ("SW1", "SW2"):
        for pnum in ("1", "2"):
            sp = [p for p in all_pads if p.comp_ref == sw_ref and p.pad_num == pnum]
            if len(sp) == 2 and sp[0].net:
                segments.append(
                    Segment(
                        sp[0].wx, sp[0].wy, sp[1].wx, sp[1].wy, 0.25, "F.Cu", sp[0].net
                    )
                )
                mark_segment_cells(sp[0].wx, sp[0].wy, sp[1].wx, sp[1].wy, 0, sp[0].net)
    # 3) J3 USB-C GND pads (A1/B12 and B1/A12) tied directly to nearest TH shield tab (SH = GND)
    j3_sh = [p for p in all_pads if p.comp_ref == "J3" and p.pad_num == "SH"]
    for pnum in ("A1", "B1"):
        gp = next(
            (p for p in all_pads if p.comp_ref == "J3" and p.pad_num == pnum), None
        )
        if gp and j3_sh:
            near_sh = min(j3_sh, key=lambda s: math.hypot(s.wx - gp.wx, s.wy - gp.wy))
            segments.append(
                Segment(gp.wx, gp.wy, gp.wx, near_sh.wy, 0.30, "F.Cu", "GND")
            )
            segments.append(
                Segment(gp.wx, near_sh.wy, near_sh.wx, near_sh.wy, 0.30, "F.Cu", "GND")
            )
            mark_segment_cells(gp.wx, gp.wy, gp.wx, near_sh.wy, 0, "GND")
            mark_segment_cells(gp.wx, near_sh.wy, near_sh.wx, near_sh.wy, 0, "GND")
    # 4) X1 crystal Pin 4 & Pin 2 (GND) + U7.2 (CAN XCVR GND) direct low-inductance GND vias placed before signal routing!
    x1_p4 = next((p for p in all_pads if p.comp_ref == "X1" and p.pad_num == "4"), None)
    if x1_p4:
        vx, vy = (
            round((x1_p4.wx - 1.50) / GRID) * GRID,
            round((x1_p4.wy - 0.50) / GRID) * GRID,
        )
        segments.append(Segment(x1_p4.wx, x1_p4.wy, vx, x1_p4.wy, 0.25, "F.Cu", "GND"))
        segments.append(Segment(vx, x1_p4.wy, vx, vy, 0.25, "F.Cu", "GND"))
        mark_segment_cells(x1_p4.wx, x1_p4.wy, vx, x1_p4.wy, 0, "GND")
        mark_segment_cells(vx, x1_p4.wy, vx, vy, 0, "GND")
        vias.append(Via(vx, vy, 0.55, 0.30, "GND"))
        mark_via_cells(vx, vy, "GND")
    x1_p2 = next((p for p in all_pads if p.comp_ref == "X1" and p.pad_num == "2"), None)
    if x1_p2:
        vx, vy = (
            round((x1_p2.wx + 1.50) / GRID) * GRID,
            round((x1_p2.wy + 0.50) / GRID) * GRID,
        )
        segments.append(Segment(x1_p2.wx, x1_p2.wy, vx, x1_p2.wy, 0.25, "F.Cu", "GND"))
        segments.append(Segment(vx, x1_p2.wy, vx, vy, 0.25, "F.Cu", "GND"))
        mark_segment_cells(x1_p2.wx, x1_p2.wy, vx, x1_p2.wy, 0, "GND")
        mark_segment_cells(vx, x1_p2.wy, vx, vy, 0, "GND")
        vias.append(Via(vx, vy, 0.55, 0.30, "GND"))
        mark_via_cells(vx, vy, "GND")

    # Direct low-inductance GND vias for U8 EP+Pin6, Q1.2, U7.2, D7.3, C19.2 (placed before signal routing!)
    u8_ep = next((p for p in all_pads if p.comp_ref == "U8" and p.pad_num == "9"), None)
    if u8_ep:
        # Two JLCPCB-compliant 0.60/0.30mm thermal/GND vias inside TPS5430 PowerPAD (2.41x3.30mm)
        for dy_v in (-0.75, 0.75):
            vx, vy = (
                round(u8_ep.wx / GRID) * GRID,
                round((u8_ep.wy + dy_v) / GRID) * GRID,
            )
            vias.append(Via(vx, vy, 0.60, 0.30, "GND"))
            mark_via_cells(vx, vy, "GND")
    for p in all_pads:
        if p.net == "GND" and p.comp_ref == "U8" and p.pad_num == "6" and u8_ep:
            # Tie TPS5430 Pin 6 (GND) straight inward into PowerPAD (Pad 9 = GND)
            segments.append(Segment(p.wx, p.wy, u8_ep.wx, p.wy, 0.30, "F.Cu", "GND"))
            mark_segment_cells(p.wx, p.wy, u8_ep.wx, p.wy, 0, "GND")
        elif p.net == "GND" and p.comp_ref == "Q1" and p.pad_num == "2":
            vx, vy = round((p.wx - 1.25) / GRID) * GRID, round(p.wy / GRID) * GRID
            segments.append(Segment(p.wx, p.wy, vx, vy, 0.25, "F.Cu", "GND"))
            mark_segment_cells(p.wx, p.wy, vx, vy, 0, "GND")
            vias.append(Via(vx, vy, 0.55, 0.30, "GND"))
            mark_via_cells(vx, vy, "GND")
        elif p.net == "GND" and p.comp_ref == "U7" and p.pad_num == "2":
            # U7 is rotated 180 deg -> Pin 2 is on right side (+X), step cleanly right by 1.50mm to a GND via
            vx, vy = round((p.wx + 1.50) / GRID) * GRID, round(p.wy / GRID) * GRID
            segments.append(Segment(p.wx, p.wy, vx, vy, 0.25, "F.Cu", "GND"))
            mark_segment_cells(p.wx, p.wy, vx, vy, 0, "GND")
            vias.append(Via(vx, vy, 0.55, 0.30, "GND"))
            mark_via_cells(vx, vy, "GND")
        elif (
            p.net == "GND"
            and p.comp_ref == "D7"
            and p.pad_num == "3"
            or p.net == "GND"
            and p.comp_ref == "C19"
            and p.pad_num == "2"
        ):
            vx, vy = round((p.wx + 1.25) / GRID) * GRID, round(p.wy / GRID) * GRID
            segments.append(Segment(p.wx, p.wy, vx, vy, 0.25, "F.Cu", "GND"))
            mark_segment_cells(p.wx, p.wy, vx, vy, 0, "GND")
            vias.append(Via(vx, vy, 0.55, 0.30, "GND"))
            mark_via_cells(vx, vy, "GND")

    # Rev 2.2: GND pads that the post-route via search cannot reach get their via before signal routing.
    # The via goes 1.25 mm outward (away from the other pad of the same 2-pad part).
    for p in all_pads:
        if p.net != "GND" or (p.comp_ref, p.pad_num) not in PRE_GND_VIA:
            continue
        other = next(
            (q for q in all_pads if q.comp_ref == p.comp_ref and q is not p), None
        )
        if other is None:
            continue
        dn = math.hypot(p.wx - other.wx, p.wy - other.wy) or 1.0
        ux, uy = (p.wx - other.wx) / dn, (p.wy - other.wy) / dn
        vx = round((p.wx + ux * 1.25) / GRID) * GRID
        vy = round((p.wy + uy * 1.25) / GRID) * GRID
        segments.append(Segment(p.wx, p.wy, vx, vy, 0.25, "F.Cu", "GND"))
        mark_segment_cells(p.wx, p.wy, vx, vy, 0, "GND")
        vias.append(Via(vx, vy, 0.55, 0.30, "GND"))
        mark_via_cells(vx, vy, "GND")

    # Place clean deterministic non-crossing >=1.00mm-pitch staircase fanout on all 4 sides of U10!
    # Include the GND pin of U10 in the fanout so they get clean >=1.00mm-spaced GND vias at exit!
    pad_attach: dict[int, tuple[float, float, int]] = {}
    u10_sides: dict[str, list[PadInfo]] = {"L": [], "R": [], "T": [], "B": []}
    for p in all_pads:
        if not p.net:
            continue
        if p.comp_ref == "U10":
            if p.pad_num in u10_vdd_pins:
                pad_attach[id(p)] = (u10_vdd_via_xy[0], u10_vdd_via_xy[1], 1)
                continue
            dx, dy = p.wx - u10_cx, p.wy - u10_cy
            if abs(dx) > abs(dy):
                u10_sides["R" if dx > 0 else "L"].append(p)
            else:
                u10_sides["B" if dy > 0 else "T"].append(p)
            continue
        if p.net == "GND":
            continue
        ex, ey, el = pad_escape(p)
        pad_attach[id(p)] = (ex, ey, el)
        if abs(ex - p.wx) > 1e-3 or abs(ey - p.wy) > 1e-3:
            segments.append(Segment(p.wx, p.wy, ex, ey, 0.20, "F.Cu", p.net))
            mark_segment_cells(p.wx, p.wy, ex, ey, 0, p.net)

    for side, spads in u10_sides.items():
        if not spads:
            continue
        horiz = side in ("L", "R")
        spads.sort(key=(lambda p: p.wy) if horiz else (lambda p: p.wx))
        coords = [p.wy if horiz else p.wx for p in spads]
        n = len(spads)
        mid_i = n // 2
        targets = list(coords)
        for i in range(mid_i - 1, -1, -1):
            targets[i] = min(coords[i], targets[i + 1] - 1.00)
        for i in range(mid_i + 1, n):
            targets[i] = max(coords[i], targets[i - 1] + 1.00)
        targets = [round(t / GRID) * GRID for t in targets]

        sgn = 1.0 if side in ("R", "B") else -1.0
        max_steps = max(mid_i, n - 1 - mid_i)
        # LQFP-64 pad outer edge is at ±6.45mm -> start turns at 7.50mm (1.05mm clear!)
        exit_dist = 7.50 + max_steps * 0.50 + 0.50
        for idx_s, p in enumerate(spads):
            rank_from_edge = min(idx_s, n - 1 - idx_s)
            turn_dist = 7.50 + rank_from_edge * 0.50
            target_along = targets[idx_s]
            if horiz:
                x_turn = round((u10_cx + sgn * turn_dist) / GRID) * GRID
                x_exit = round((u10_cx + sgn * exit_dist) / GRID) * GRID
                pts = [(p.wx, p.wy), (x_turn, p.wy)]
                if abs(target_along - p.wy) > 1e-4:
                    pts.append((x_turn, target_along))
                pts.append((x_exit, target_along))
                for a, b in itertools.pairwise(pts):
                    segments.append(
                        Segment(a[0], a[1], b[0], b[1], 0.20, "F.Cu", p.net)
                    )
                    mark_segment_cells(a[0], a[1], b[0], b[1], 0, p.net)
                if p.net == "GND":
                    vias.append(Via(x_exit, target_along, 0.55, 0.30, "GND"))
                    mark_via_cells(x_exit, target_along, "GND")
                else:
                    pad_attach[id(p)] = (x_exit, target_along, 0)
            else:
                y_turn = round((u10_cy + sgn * turn_dist) / GRID) * GRID
                y_exit = round((u10_cy + sgn * exit_dist) / GRID) * GRID
                pts = [(p.wx, p.wy), (p.wx, y_turn)]
                if abs(target_along - p.wx) > 1e-4:
                    pts.append((target_along, y_turn))
                pts.append((target_along, y_exit))
                for a, b in itertools.pairwise(pts):
                    segments.append(
                        Segment(a[0], a[1], b[0], b[1], 0.20, "F.Cu", p.net)
                    )
                    mark_segment_cells(a[0], a[1], b[0], b[1], 0, p.net)
                if p.net == "GND":
                    vias.append(Via(target_along, y_exit, 0.55, 0.30, "GND"))
                    mark_via_cells(target_along, y_exit, "GND")
                else:
                    pad_attach[id(p)] = (target_along, y_exit, 0)

    # Clean high-clearance fanout for J3 USB-C interleaved DP/DM pads (lookup by pad object!)
    j3_by_num = {p.pad_num: p for p in all_pads if p.comp_ref == "J3" and not p.is_th}
    if "A5" in j3_by_num and id(j3_by_num["A5"]) in pad_attach:
        p_a5 = j3_by_num["A5"]
        ex, ey, _ = pad_attach[id(p_a5)]
        segments.append(Segment(ex, ey, ex, ey - 0.75, 0.20, "F.Cu", "USB_CC1"))
        mark_segment_cells(ex, ey, ex, ey - 0.75, 0, "USB_CC1")
        pad_attach[id(p_a5)] = (ex, ey - 0.75, 0)
    if "B7" in j3_by_num and id(j3_by_num["B7"]) in pad_attach:
        p_b7 = j3_by_num["B7"]
        ex, ey, _ = pad_attach[id(p_b7)]
        segments.append(Segment(ex, ey, ex, ey - 0.50, 0.20, "F.Cu", "USB_DM"))
        mark_segment_cells(ex, ey, ex, ey - 0.50, 0, "USB_DM")
        vx, vy = ex + 0.50, ey - 0.50
        segments.append(Segment(ex, ey - 0.50, vx, vy, 0.20, "F.Cu", "USB_DM"))
        mark_segment_cells(ex, ey - 0.50, vx, vy, 0, "USB_DM")
        vias.append(Via(vx, vy, 0.55, 0.3, "USB_DM"))
        mark_via_cells(vx, vy, "USB_DM")
        pad_attach[id(p_b7)] = (vx, vy, 1)
    if "A7" in j3_by_num and id(j3_by_num["A7"]) in pad_attach:
        p_a7 = j3_by_num["A7"]
        ex, ey, _ = pad_attach[id(p_a7)]
        segments.append(Segment(ex, ey, ex, ey + 0.25, 0.20, "F.Cu", "USB_DM"))
        mark_segment_cells(ex, ey, ex, ey + 0.25, 0, "USB_DM")
        vx, vy = ex + 0.75, ey + 0.25
        segments.append(Segment(ex, ey + 0.25, vx, vy, 0.20, "F.Cu", "USB_DM"))
        mark_segment_cells(ex, ey + 0.25, vx, vy, 0, "USB_DM")
        vias.append(Via(vx, vy, 0.55, 0.3, "USB_DM"))
        mark_via_cells(vx, vy, "USB_DM")
        pad_attach[id(p_a7)] = (vx, vy, 1)
    if "B6" in j3_by_num and id(j3_by_num["B6"]) in pad_attach:
        p_b6 = j3_by_num["B6"]
        ex, ey, _ = pad_attach[id(p_b6)]
        segments.append(Segment(ex, ey, ex, ey + 0.50, 0.20, "F.Cu", "USB_DP"))
        mark_segment_cells(ex, ey, ex, ey + 0.50, 0, "USB_DP")
        pad_attach[id(p_b6)] = (ex, ey + 0.50, 0)

    routable = [(n, ps) for n, ps in nets.items() if n != "GND" and len(ps) >= 2]
    routable.sort(key=net_priority)

    for net_name, ps in routable:
        wide = net_name in POWER_NETS
        track_w = 0.35 if wide else 0.20

        uniq_pts: list[tuple[PadInfo, float, float, int]] = []
        # For internally bridged duplicate pads (SW1/SW2/U9 same pad_num), keep only one pad per (comp, pad_num)
        # EXCEPT J3 A4/B9/B4/A9 (different pad_nums, bridged externally!)
        seen_same_pin: set[tuple[str, str]] = set()
        for p in ps:
            if (p.comp_ref, p.pad_num) in seen_same_pin:
                continue
            seen_same_pin.add((p.comp_ref, p.pad_num))
            ax, ay, al = pad_attach[id(p)]
            if any(
                math.hypot(ax - ux, ay - uy) < 0.2 and al == ul
                for _, ux, uy, ul in uniq_pts
            ):
                continue
            uniq_pts.append((p, ax, ay, al))

        if len(uniq_pts) < 2:
            continue

        connected = [uniq_pts[0]]
        remaining = uniq_pts[1:]
        net_ok = True

        while remaining:
            best_pair = None
            best_dist = 1e18
            for c in connected:
                for r_pt in remaining:
                    d = math.hypot(c[1] - r_pt[1], c[2] - r_pt[2])
                    if d < best_dist:
                        best_dist = d
                        best_pair = (c, r_pt)
            assert best_pair is not None
            (p1, x1, y1, l1), (p2, x2, y2, l2) = best_pair
            tl = -1 if p2.is_th else l2
            path = astar(
                gx(x1), gy(y1), l1, gx(x2), gy(y2), tl, net_name, r=2 if wide else 1
            )
            use_w = track_w
            if path is None and wide:
                path = astar(gx(x1), gy(y1), l1, gx(x2), gy(y2), tl, net_name, r=1)
                use_w = 0.25
            if path is None and p1.is_th:
                path = astar(gx(x1), gy(y1), 1, gx(x2), gy(y2), tl, net_name, r=1)
                use_w = 0.25

            if path is None:
                print(
                    f"  [WARN] Failed to route {net_name}: {p1.comp_ref}.{p1.pad_num} -> {p2.comp_ref}.{p2.pad_num}"
                )
                net_ok = False
                remaining.remove(best_pair[1])
                connected.append(best_pair[1])
                continue

            pts_world: list[tuple[int, float, float]] = [
                (lay, cx * GRID, cy * GRID) for lay, cx, cy in path
            ]
            # Keep grid path strictly orthogonal; add tiny short pad-center bridge only at endpoints!
            if (
                not (p1.comp_ref in ("U10", "J3") and not p1.is_th)
                and math.hypot(pts_world[0][1] - p1.wx, pts_world[0][2] - p1.wy) > 1e-4
            ):
                pts_world.insert(0, (pts_world[0][0], p1.wx, p1.wy))
            if not (p2.comp_ref in ("U10", "J3") and not p2.is_th) and (
                math.hypot(pts_world[-1][1] - p2.wx, pts_world[-1][2] - p2.wy) > 1e-4
            ):
                pts_world.append((pts_world[-1][0], p2.wx, p2.wy))

            i = 0
            while i < len(pts_world) - 1:
                lay_a, xa, ya = pts_world[i]
                lay_b, xb, yb = pts_world[i + 1]
                if lay_a != lay_b:
                    vias.append(Via(xa, ya, 0.6, 0.3, net_name))
                    mark_via_cells(xa, ya, net_name)
                    i += 1
                    continue
                dx0 = xb - xa
                dy0 = yb - ya
                j = i + 1
                while j + 1 < len(pts_world):
                    lay_c, xc, yc = pts_world[j + 1]
                    if lay_c != lay_a:
                        break
                    dx1 = xc - pts_world[j][1]
                    dy1 = yc - pts_world[j][2]
                    if (
                        abs(dx0 * dy1 - dy0 * dx1) < 1e-6
                        and (dx0 * dx1 + dy0 * dy1) >= 0
                    ):
                        j += 1
                    else:
                        break
                x_end, y_end = pts_world[j][1], pts_world[j][2]
                if math.hypot(x_end - xa, y_end - ya) > 1e-4:
                    lname = "F.Cu" if lay_a == 0 else "B.Cu"
                    segments.append(
                        Segment(xa, ya, x_end, y_end, use_w, lname, net_name)
                    )
                    mark_segment_cells(xa, ya, x_end, y_end, lay_a, net_name)
                i = j

            remaining.remove(best_pair[1])
            connected.append(best_pair[1])

        if not net_ok:
            failed_nets.append(net_name)

    # Direct GND via + F.Cu trace from EVERY SMD GND pad (excluding U10 & Q1.2 already wired above!)
    # so EVERY single SMD GND pad connects solidly to the continuous B.Cu GND plane with zero starved thermals!
    gnd_vias_added = 0
    seen_gnd_xy: list[tuple[float, float]] = []
    for p in nets.get("GND", []):
        if (
            p.is_th
            or p.comp_ref in ("U10", "J3")
            or (p.comp_ref == "U8" and p.pad_num in ("6", "9"))
            or (p.comp_ref == "Q1" and p.pad_num == "2")
            or (p.comp_ref == "U7" and p.pad_num == "2")
            or (p.comp_ref == "D7" and p.pad_num == "3")
            or (p.comp_ref == "C19" and p.pad_num == "2")
            or (p.comp_ref == "X1" and p.pad_num in ("2", "4"))
            or (p.comp_ref, p.pad_num) in PRE_GND_VIA
        ):
            continue
        if any(math.hypot(p.wx - sx, p.wy - sy) < 0.2 for sx, sy in seen_gnd_xy):
            continue
        seen_gnd_xy.append((p.wx, p.wy))
        # Find nearest free via spot within 4.0mm and A* connect on F.Cu!
        best_path = None
        best_via = None
        px, py = gx(p.wx), gy(p.wy)
        cands: list[tuple[float, int, int]] = []
        for dy in range(-24, 25):
            for dx in range(-24, 25):
                cx, cy = px + dx, py + dy
                if cx < 4 or cx >= NX - 4 or cy < 4 or cy >= NY - 4:
                    continue
                if via_block[idx(cx, cy)]:
                    continue
                if cell_free(cx, cy, 0, "GND", 2) and cell_free(cx, cy, 1, "GND", 2):
                    d = math.hypot(cx * GRID - p.wx, cy * GRID - p.wy)
                    if 0.7 <= d <= 6.0:
                        cands.append((d, cx, cy))
        cands.sort()
        # Rev 2.2: try many candidate spots (the nearest ones can be behind a wall of signal tracks)
        for d, cx, cy in cands[:120]:
            path = astar(px, py, 0, cx, cy, 0, "GND", r=1)
            if path is not None:
                best_path = path
                best_via = (cx * GRID, cy * GRID)
                break
        if best_path and best_via:
            vx, vy = best_via
            pts_w = [(lay, x * GRID, y * GRID) for lay, x, y in best_path]
            if math.hypot(pts_w[0][1] - p.wx, pts_w[0][2] - p.wy) > 1e-4:
                pts_w.insert(0, (0, p.wx, p.wy))
            for a, b in itertools.pairwise(pts_w):
                if a[0] == b[0] and math.hypot(b[1] - a[1], b[2] - a[2]) > 1e-4:
                    lname = "F.Cu" if a[0] == 0 else "B.Cu"
                    segments.append(Segment(a[1], a[2], b[1], b[2], 0.25, lname, "GND"))
                    mark_segment_cells(a[1], a[2], b[1], b[2], a[0], "GND")
                elif a[0] != b[0]:
                    # Rev 2.2 fix: a layer change in the path needs its own via
                    vias.append(Via(a[1], a[2], 0.55, 0.30, "GND"))
                    mark_via_cells(a[1], a[2], "GND")
            vias.append(Via(vx, vy, 0.55, 0.30, "GND"))
            mark_via_cells(vx, vy, "GND")
            gnd_vias_added += 1
        else:
            # Rev 2.2 fallback: F.Cu track to the nearest other GND pad (that pad has its own via)
            tied = False
            others = sorted(
                (
                    q
                    for q in nets.get("GND", [])
                    if q is not p and not q.is_npth and q.comp_ref != p.comp_ref
                ),
                key=lambda q: math.hypot(q.wx - p.wx, q.wy - p.wy),
            )
            for q in others[:6]:
                path = astar(px, py, 0, gx(q.wx), gy(q.wy), 0, "GND", r=1)
                if path is None or any(lay != 0 for lay, _, _ in path):
                    continue
                pts_w = [(lay, x * GRID, y * GRID) for lay, x, y in path]
                pts_w.insert(0, (0, p.wx, p.wy))
                pts_w.append((0, q.wx, q.wy))
                for a, b in itertools.pairwise(pts_w):
                    if math.hypot(b[1] - a[1], b[2] - a[2]) > 1e-4:
                        segments.append(
                            Segment(a[1], a[2], b[1], b[2], 0.25, "F.Cu", "GND")
                        )
                        mark_segment_cells(a[1], a[2], b[1], b[2], 0, "GND")
                tied = True
                print(
                    f"  [INFO] {p.comp_ref}.{p.pad_num} GND tied to {q.comp_ref}.{q.pad_num}"
                )
                break
            if not tied:
                print(f"  [WARN] No direct GND via for {p.comp_ref}.{p.pad_num}")

    for y_mm in range(10, int(BOARD_H) - 6, 12):
        for x_mm in range(14, int(BOARD_W) - 10, 12):
            cx, cy = gx(x_mm), gy(y_mm)
            if (
                not via_block[idx(cx, cy)]
                and cell_free(cx, cy, 0, "GND", 2)
                and cell_free(cx, cy, 1, "GND", 2)
            ):
                vias.append(Via(cx * GRID, cy * GRID, 0.6, 0.3, "GND"))
                mark_via_cells(cx * GRID, cy * GRID, "GND")
                gnd_vias_added += 1

    print(
        f"Routed {len(routable)} nets: {len(segments)} track segments, {len(vias)} vias ({gnd_vias_added} GND), {len(failed_nets)} failed"
    )
    return segments, vias, failed_nets


# ---------------------------------------------------------------------------
# Generate .kicad_pcb
# ---------------------------------------------------------------------------
def build_pcb(
    all_pads: list[PadInfo],
    raw_fps: dict[str, str],
    segments: list[Segment],
    vias: list[Via],
) -> str:
    net_names = sorted({p.net for p in all_pads if p.net})
    net_ids = {n: i + 1 for i, n in enumerate(net_names)}

    out: list[str] = []
    out.append("(kicad_pcb")
    out.append("\t(version 20241229)")
    out.append('\t(generator "nixpilot_cruise_switch_can")')
    out.append('\t(generator_version "1.0")')
    out.append("\t(general")
    out.append("\t\t(thickness 1.6)")
    out.append("\t\t(legacy_teardrops no)")
    out.append("\t)")
    out.append('\t(paper "A4")')
    out.append("\t(layers")
    out.append('\t\t(0 "F.Cu" signal)')
    out.append('\t\t(31 "B.Cu" signal)')
    out.append('\t\t(32 "B.Adhes" user "B.Adhesive")')
    out.append('\t\t(33 "F.Adhes" user "F.Adhesive")')
    out.append('\t\t(34 "B.Paste" user)')
    out.append('\t\t(35 "F.Paste" user)')
    out.append('\t\t(36 "B.SilkS" user "B.Silkscreen")')
    out.append('\t\t(37 "F.SilkS" user "F.Silkscreen")')
    out.append('\t\t(38 "B.Mask" user)')
    out.append('\t\t(39 "F.Mask" user)')
    out.append('\t\t(40 "Dwgs.User" user "User.Drawings")')
    out.append('\t\t(41 "Cmts.User" user "User.Comments")')
    out.append('\t\t(42 "Eco1.User" user "User.Eco1")')
    out.append('\t\t(43 "Eco2.User" user "User.Eco2")')
    out.append('\t\t(44 "Edge.Cuts" user)')
    out.append('\t\t(45 "Margin" user)')
    out.append('\t\t(46 "B.CrtYd" user "B.Courtyard")')
    out.append('\t\t(47 "F.CrtYd" user "F.Courtyard")')
    out.append('\t\t(48 "B.Fab" user)')
    out.append('\t\t(49 "F.Fab" user)')
    out.append("\t)")
    out.append("\t(setup")
    out.append("\t\t(pad_to_mask_clearance 0.05)")
    out.append("\t\t(allow_soldermask_bridges_in_footprints no)")
    out.append("\t\t(pcbplotparams")
    out.append("\t\t\t(layerselection 0x00010fc_ffffffff)")
    out.append("\t\t\t(plot_on_all_layers_selection 0x0000000_00000000)")
    out.append("\t\t\t(disableapertmacros no)")
    out.append("\t\t\t(usegerberextensions yes)")
    out.append("\t\t\t(usegerberattributes yes)")
    out.append("\t\t\t(usegerberadvancedattributes yes)")
    out.append("\t\t\t(creategerberjobfile yes)")
    out.append("\t\t\t(svgprecision 4)")
    out.append("\t\t\t(excludeedgelayer yes)")
    out.append("\t\t\t(plotframeref no)")
    out.append("\t\t\t(viasonmask no)")
    out.append("\t\t\t(mode 1)")
    out.append("\t\t\t(useauxorigin no)")
    out.append("\t\t\t(hpglpennumber 1)")
    out.append("\t\t\t(hpglpenspeed 20)")
    out.append("\t\t\t(hpglpendiameter 15.000000)")
    out.append("\t\t\t(pdf_front_fp_property_popups yes)")
    out.append("\t\t\t(pdf_back_fp_property_popups yes)")
    out.append("\t\t\t(dxfpolygonmode yes)")
    out.append("\t\t\t(dxfimperialunits yes)")
    out.append("\t\t\t(dxfusepcbnewfont yes)")
    out.append("\t\t\t(psnegative no)")
    out.append("\t\t\t(psa4output no)")
    out.append("\t\t\t(plotreference yes)")
    out.append("\t\t\t(plotvalue no)")
    out.append("\t\t\t(plotfptext yes)")
    out.append("\t\t\t(plotinvisibletext no)")
    out.append("\t\t\t(sketchpadsonfab no)")
    out.append("\t\t\t(subtractmaskfromsilk yes)")
    out.append("\t\t\t(outputformat 1)")
    out.append("\t\t\t(mirror no)")
    out.append("\t\t\t(drillshape 1)")
    out.append("\t\t\t(scaleselection 1)")
    out.append('\t\t\t(outputdirectory "manufacturing/gerbers/")')
    out.append("\t\t)")
    out.append("\t)")

    out.append('\t(net 0 "")')
    for n, nid in net_ids.items():
        out.append(f'\t(net {nid} "{n}")')

    out.append(
        f'\t(gr_rect (start 0 0) (end {BOARD_W:g} {BOARD_H:g}) (stroke (width 0.15) (type default)) (fill none) (layer "Edge.Cuts") (uuid "{uid("edge")}"))'
    )

    # Clean silkscreen labels positioned away from pads & board edges
    silk_labels = [
        ("EYESIGHT CAN INTERPOSER v2.2", 49.0, 2.5, 1.0, 0.16, "F.SilkS"),
        # Front pin names at the two terminal blocks (no need to turn the board over)
        ("12V", 12.3, 10.2, 0.8, 0.13, "F.SilkS"),
        ("GND", 12.0, 14.0, 0.8, 0.13, "F.SilkS"),
        ("H", 12.0, 20.1, 0.8, 0.13, "F.SilkS"),
        ("L", 12.0, 23.9, 0.8, 0.13, "F.SilkS"),
        ("W+", 85.8, 43.5, 0.8, 0.13, "F.SilkS"),
        ("WM", 85.8, 39.7, 0.8, 0.13, "F.SilkS"),
        ("G", 86.1, 35.9, 0.8, 0.13, "F.SilkS"),
        ("E+", 85.8, 31.2, 0.8, 0.13, "F.SilkS"),
        ("EM", 85.8, 28.3, 0.8, 0.13, "F.SilkS"),
        ("G", 86.1, 24.5, 0.8, 0.13, "F.SilkS"),
        (
            "SUBARU GEN2 (STM32G0B1 + TJA1042 + TPS5430 + MITM)",
            49.0,
            63.2,
            0.85,
            0.15,
            "F.SilkS",
        ),
        # Back silkscreen summary + pinout legend (plenty of clear solder-mask area!)
        (
            "nixpilot / openpilot-nix  -  Subaru Gen2 EyeSight CAN Interposer v2.2",
            49.0,
            12.0,
            1.05,
            0.17,
            "B.SilkS",
        ),
        (
            "J1 (Left):  1=+12V_IGN  2=GND  3=CAN_H  4=CAN_L  (Bus 1 P/U1 500k)",
            49.0,
            20.0,
            0.95,
            0.16,
            "B.SilkS",
        ),
        (
            "J2 (Right): 1=WHL_CR+  2=WHL_CRM  3=CRG  4=ES_CR+  5=ES_CRM  6=CRG",
            49.0,
            26.0,
            0.95,
            0.16,
            "B.SilkS",
        ),
        (
            "USB-C DFU: blank chip auto-DFU; BOOT btn needs nBOOT_SEL=0 (FW sets it)",
            49.0,
            34.0,
            0.95,
            0.16,
            "B.SilkS",
        ),
        (
            "JP1: Open=In-Car Tap, Closed=120R CAN Term  |  NT1: CRG-GND Tie",
            49.0,
            42.0,
            0.9,
            0.15,
            "B.SilkS",
        ),
        (
            "J4 SWD: 1=3V3  2=SWDIO  3=SWCLK/BOOT0  4=GND  |  -40..+85C Rated",
            49.0,
            50.0,
            0.9,
            0.15,
            "B.SilkS",
        ),
    ]
    for idx_t, (txt, tx, ty, sz, th, lay) in enumerate(silk_labels):
        just = "(justify mirror)" if lay == "B.SilkS" else ""
        out.append(
            f'\t(gr_text "{txt}" (at {tx:.2f} {ty:.2f} 0) (layer "{lay}") (uuid "{uid(f"txt_{idx_t}")}") '
            f"(effects (font (size {sz} {sz}) (thickness {th})) {just}))"
        )

    for comp in COMPONENTS:
        out.append(embed_footprint(comp, raw_fps[comp.ref], net_ids))

    for i, s in enumerate(segments):
        nid = net_ids[s.net]
        out.append(
            f"\t(segment (start {s.x1:.4f} {s.y1:.4f}) (end {s.x2:.4f} {s.y2:.4f}) "
            f'(width {s.width:.3f}) (layer "{s.layer}") (net {nid}) (uuid "{uid(f"seg_{i}")}"))'
        )

    for i, v in enumerate(vias):
        nid = net_ids[v.net]
        out.append(
            f"\t(via (at {v.x:.4f} {v.y:.4f}) (size {v.size:.3f}) (drill {v.drill:.3f}) "
            f'(layers "F.Cu" "B.Cu") (net {nid}) (uuid "{uid(f"via_{i}")}"))'
        )

    # Solid continuous B.Cu GND reference plane (zero floating F.Cu islands, zero starved thermals!)
    gnd_id = net_ids["GND"]
    out.append(
        f'\t(zone (net {gnd_id}) (net_name "GND") (layer "B.Cu") (uuid "{uid("zone_B.Cu")}")'
    )
    out.append("\t\t(hatch edge 0.5)")
    out.append("\t\t(connect_pads yes (clearance 0.20))")
    out.append("\t\t(min_thickness 0.20)")
    out.append("\t\t(filled_areas_thickness no)")
    out.append(
        "\t\t(fill yes (thermal_gap 0.25) (thermal_bridge_width 0.30) (island_removal_mode 1))"
    )
    out.append(
        f"\t\t(polygon (pts (xy 0.5 0.5) (xy {BOARD_W - 0.5:g} 0.5) (xy {BOARD_W - 0.5:g} {BOARD_H - 0.5:g}) (xy 0.5 {BOARD_H - 0.5:g})))"
    )
    out.append("\t)")

    out.append(")")
    return "\n".join(out) + "\n"


def build_pro() -> str:
    return """{
  "board": {
    "design_settings": {
      "defaults": {
        "board_outline_line_width": 0.15,
        "copper_line_width": 0.25,
        "copper_text_size_h": 1.0,
        "copper_text_size_v": 1.0,
        "silk_line_width": 0.15,
        "silk_text_size_h": 0.85,
        "silk_text_size_v": 0.85
      },
      "rules": {
        "min_clearance": 0.127,
        "min_copper_edge_clearance": 0.3,
        "min_hole_clearance": 0.2,
        "min_hole_to_hole": 0.25,
        "min_silk_clearance": 0.0,
        "min_through_hole_diameter": 0.3,
        "min_track_width": 0.15,
        "min_via_annular_width": 0.125,
        "min_via_diameter": 0.5,
        "solder_mask_min_width": 0.0
      }
    }
  },
  "meta": {
    "filename": "cruise_switch_can.kicad_pro",
    "version": 1
  },
  "net_settings": {
    "classes": [
      {
        "clearance": 0.15,
        "name": "Default",
        "track_width": 0.25,
        "via_diameter": 0.6,
        "via_drill": 0.3
      }
    ]
  }
}
"""


def build_sch() -> str:
    lines = [
        "(kicad_sch",
        "\t(version 20231120)",
        '\t(generator "nixpilot_cruise_switch_can")',
        '\t(generator_version "1.0")',
        f'\t(uuid "{uid("sch_root")}")',
        '\t(paper "A3")',
        "\t(title_block",
        '\t\t(title "Subaru Ascent 2023 EyeSight CAN + Full In-Line Cruise Switch Interposer")',
        '\t\t(date "2026-12-29")',
        '\t\t(rev "2.2")',
        '\t\t(company "openpilot-nix / nixpilot")',
        '\t\t(comment 1 "MCU: STM32G0B1RBT6 (FDCAN1 PB8/PB9 + USB-C DFU PA11/PA12) + TJA1042T/3/1J")',
        '\t\t(comment 2 "Fail-Safe: 2x Hongfa HFD4/5-SR DPDT NC Pass-Through + 6x GAQY212GS PhotoMOS (-40..+85C)")',
        "\t)",
        "\t(lib_symbols",
    ]

    sym_defs: dict[str, tuple[list[str], str]] = {}
    for c in COMPONENTS:
        pin_keys = sorted(
            c.pins.keys(), key=lambda s: (0, int(s)) if s.isdigit() else (1, s)
        )
        key = f"LIB_{c.ref}"
        sym_defs[c.ref] = (pin_keys, key)
        n = max(1, len(pin_keys))
        half_n = (n + 1) // 2
        h = max(5.08, half_n * 2.54 + 2.54)
        w = 12.7 if n > 4 else 7.62
        lines.append(f'\t\t(symbol "custom:{key}" (in_bom yes) (on_board yes)')
        lines.append(
            f'\t\t\t(property "Reference" "{c.ref[0]}" (at 0 {h / 2 + 1.27:.2f} 0) (effects (font (size 1.27 1.27))))'
        )
        lines.append(
            f'\t\t\t(property "Value" "{c.value}" (at 0 {-h / 2 - 1.27:.2f} 0) (effects (font (size 1.27 1.27))))'
        )
        lines.append(
            '\t\t\t(property "Footprint" "" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))'
        )
        lines.append(
            '\t\t\t(property "Datasheet" "" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))'
        )
        lines.append(f'\t\t\t(symbol "{key}_0_1"')
        lines.append(
            f"\t\t\t\t(rectangle (start {-w / 2:.2f} {h / 2:.2f}) (end {w / 2:.2f} {-h / 2:.2f}) (stroke (width 0.254) (type default)) (fill (type background)))"
        )
        lines.append("\t\t\t)")
        lines.append(f'\t\t\t(symbol "{key}_1_1"')
        for idx_p, pk in enumerate(pin_keys):
            if idx_p < half_n:
                px = -w / 2 - 2.54
                py = (half_n - 1) * 1.27 - idx_p * 2.54
                ang = 0
            else:
                px = w / 2 + 2.54
                py = (half_n - 1) * 1.27 - (idx_p - half_n) * 2.54
                ang = 180
            net_lbl = c.pins[pk]
            lines.append(
                f'\t\t\t\t(pin passive line (at {px:.2f} {py:.2f} {ang}) (length 2.54) (name "{net_lbl}" (effects (font (size 1.0 1.0)))) (number "{pk}" (effects (font (size 1.0 1.0)))))'
            )
        lines.append("\t\t\t)")
        lines.append("\t\t)")
    lines.append("\t)")

    col, row = 0, 0
    x_step, y_step = 55.88, 38.10
    x_base, y_base = 30.48, 30.48
    for c in COMPONENTS:
        pin_keys, key = sym_defs[c.ref]
        if c.ref == "U10":
            sx, sy = 210.82, 139.70
        else:
            sx = x_base + col * x_step
            sy = y_base + row * y_step
            if abs(sx - 210.82) < 50 and abs(sy - 139.70) < 60:
                col += 1
                sx = x_base + col * x_step
            col += 1
            if col >= 7:
                col = 0
                row += 1

        n = max(1, len(pin_keys))
        half_n = (n + 1) // 2
        h = max(5.08, half_n * 2.54 + 2.54)
        w = 12.7 if n > 4 else 7.62
        lib_name = c.fp_rel.split(".pretty/")[0]
        fp_name = Path(c.fp_rel).stem
        lines.append(
            f'\t(symbol (lib_id "custom:{key}") (at {sx:.2f} {sy:.2f} 0) (unit 1) (in_bom {"no" if c.dnp else "yes"}) (on_board yes) (dnp {"yes" if c.dnp else "no"})'
        )
        lines.append(f'\t\t(uuid "{uid("sch_sym_" + c.ref)}")')
        lines.append(
            f'\t\t(property "Reference" "{c.ref}" (at {sx:.2f} {sy - h / 2 - 1.5:.2f} 0) (effects (font (size 1.27 1.27))))'
        )
        lines.append(
            f'\t\t(property "Value" "{c.value}" (at {sx:.2f} {sy + h / 2 + 1.5:.2f} 0) (effects (font (size 1.27 1.27))))'
        )
        lines.append(
            f'\t\t(property "Footprint" "{lib_name}:{fp_name}" (at {sx:.2f} {sy:.2f} 0) (effects (font (size 1.0 1.0)) hide))'
        )
        lines.append(
            f'\t\t(property "LCSC" "{c.lcsc}" (at {sx:.2f} {sy:.2f} 0) (effects (font (size 1.0 1.0)) hide))'
        )
        for pk in pin_keys:
            lines.append(f'\t\t(pin "{pk}" (uuid "{uid(f"sch_pin_{c.ref}_{pk}")}"))')
        lines.append("\t)")

        for idx_p, pk in enumerate(pin_keys):
            if idx_p < half_n:
                px = sx - w / 2 - 2.54
                py = sy - ((half_n - 1) * 1.27 - idx_p * 2.54)
                ang = 180
            else:
                px = sx + w / 2 + 2.54
                py = sy - ((half_n - 1) * 1.27 - (idx_p - half_n) * 2.54)
                ang = 0
            net_lbl = c.pins[pk]
            lines.append(
                f'\t(label "{net_lbl}" (at {px:.2f} {py:.2f} {ang}) (effects (font (size 1.0 1.0))) (uuid "{uid(f"lbl_{c.ref}_{pk}")}"))'
            )

    lines.append('\t(sheet_instances (path "/" (page "1")))')
    lines.append(")")
    return "\n".join(lines) + "\n"


def write_jlcpcb_bom_cpl():
    MFG_DIR.mkdir(parents=True, exist_ok=True)
    # Consolidate strictly by (LCSC Part #, Footprint) so each unique LCSC part gets exactly ONE BOM line!
    groups: dict[tuple[str, str], tuple[str, list[str]]] = {}
    for c in COMPONENTS:
        if c.dnp or not c.lcsc:
            continue
        fp = c.fp_short or Path(c.fp_rel).stem
        key = (c.lcsc, fp)
        if key not in groups:
            # Strip per-channel parenthetical labels for shared parts
            clean_comment = re.sub(
                r"\s*\([^)]*\)\s*$", "", c.comment or c.value
            ).strip()
            groups[key] = (clean_comment or c.value, [])
        groups[key][1].append(c.ref)

    bom_path = MFG_DIR / "bom_jlcpcb.csv"
    with bom_path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Comment", "Designator", "Footprint", "LCSC Part #"])
        for (lcsc, fp), (comment, refs) in sorted(
            groups.items(), key=lambda kv: kv[1][1][0]
        ):
            w.writerow([comment, ",".join(sorted(refs)), fp, lcsc])

    cpl_path = MFG_DIR / "cpl_jlcpcb.csv"
    with cpl_path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
        for c in COMPONENTS:
            if c.dnp or not c.lcsc:
                continue
            cx, cy = c.x, c.y
            # The KiCad PhoenixContact_MC footprint origin is pin 1. The JLCPCB (EasyEDA) origin of
            # KF2EDGR-3.81 is the center of the pin row: local mid_x = (N-1)*3.81/2, mid_y = 0.
            if c.ref in ("J1", "J2"):
                _, pads = parse_footprint_pads(c)
                n_pins = len(pads)
                lx_mid = (n_pins - 1) * 3.81 / 2.0
                ly_mid = 0.0
                dx, dy = kicad_rot_point(lx_mid, ly_mid, c.rot)
                cx, cy = c.x + dx, c.y + dy
            if c.ref == "J3":
                # The EasyEDA origin of TYPE-C-31-M-12 is 1.5 mm from the KiCad origin, toward the pad row
                dx, dy = kicad_rot_point(0.0, J3_JLC_DY, c.rot)
                cx, cy = c.x + dx, c.y + dy
            jlc_rot = (c.rot + c.jlc_rot_offset) % 360.0
            w.writerow([c.ref, f"{cx:.4f}mm", f"{-cy:.4f}mm", "Top", f"{jlc_rot:g}"])

    print(f"Wrote {bom_path} ({len(groups)} unique LCSC parts) and {cpl_path}")


J3_JLC_DY = -1.5


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    MFG_DIR.mkdir(parents=True, exist_ok=True)
    GERBER_DIR.mkdir(parents=True, exist_ok=True)

    raw_fps: dict[str, str] = {}
    all_pads: list[PadInfo] = []
    for c in COMPONENTS:
        raw, pads = parse_footprint_pads(c)
        raw_fps[c.ref] = raw
        all_pads.extend(pads)

    print(f"Loaded {len(COMPONENTS)} components, {len(all_pads)} pads from {FP_ROOT}")

    # Multi-pass rip-up & cumulative priority boost until 0 failed nets!
    boost: dict[str, int] = {}
    segments, vias, failed = [], [], []
    for attempt in range(1, 9):
        segments, vias, failed = route_board(all_pads, priority_boost=boost)
        if not failed:
            print(f"Pass {attempt}: 100% routed (0 failed nets)!")
            break
        print(f"Pass {attempt}: bumping {failed} and retrying...")
        for fn in failed:
            boost[fn] = boost.get(fn, 0) + 1
    if failed:
        print(f"ERROR: Unrouted nets: {failed}", file=sys.stderr)

    (OUT_DIR / "cruise_switch_can.kicad_pro").write_text(build_pro())
    (OUT_DIR / "cruise_switch_can.kicad_pcb").write_text(
        build_pcb(all_pads, raw_fps, segments, vias)
    )
    # Emit real official KiCad 10 library-symbol schematic (ERC-clean!)
    import verify_erc

    verify_erc.build_real_erc_schematic(OUT_DIR / "cruise_switch_can.kicad_sch")
    write_jlcpcb_bom_cpl()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
