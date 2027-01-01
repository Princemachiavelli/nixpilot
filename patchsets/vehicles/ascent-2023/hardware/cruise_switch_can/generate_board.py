#!/usr/bin/env python3
"""Generate the KiCad project, the schematic, the 4-layer PCB and the JLCPCB BOM/CPL for the
Subaru Ascent 2023 EyeSight CAN + in-line cruise switch interposer.

Hardware summary. See README.md for the limits and the firmware requirements.
  - MCU: STM32G0B1RBT6 (LQFP-64, C5143679), FDCAN1 on PB8/PB9, USB DFU on PA11/PA12.
    No button, relay or CAN function is on a pin that the ROM bootloader drives or pulls.
  - Clock: 16 MHz YXC X322516MLB4SI (C13738, CL = 9 pF) + 2x 12 pF C0G (C1547)
  - CAN: NXP TJA1042T/3/1J (C132227) + PESD1CAN-type ESD diode (C2687121) + optional 120R (JP1)
  - Power: +12V IGN -> 0.5 A PTC (C720075) -> SMBJ33A TVS (C19077586) -> DSS34
    -> LMR16006XDDCR buck (C87080, 60 V, internal compensation) set to 5.36 V, ceramic input
       and output capacitors -> DSS34 OR-ing with USB-C -> XC6206P332MR-G LDO (C5446)
  - Bypass relay: 1x Hongfa HFD4/5-SR DPDT (C64399) on the Omron G6K-2F-Y land pattern
  - Button simulation: 6x AO3400A MOSFET (C20917) to CRG + 1 % resistors
  - Connectors: vertical Molex Micro-Fit 3.0 43045-0412 (C277721), 43045-0612 (C234188), USB-C (C165948)
"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

BOARD_REV = "2.4"
OUT_DIR = Path(__file__).resolve().parent
MFG_DIR = OUT_DIR / "manufacturing"
GERBER_DIR = MFG_DIR / "gerbers"
JLC_LOCK = OUT_DIR / "jlc_parts.json"
# Board size, placement, tracks and vias. route_board.py writes the tracks and vias.
LAYOUT = json.loads((OUT_DIR / "layout.json").read_text())
BOARD_W, BOARD_H = LAYOUT["board"]
# M3 screw holes [x, y]: not plated, no copper on any layer below the screw head or the post
HOLES = LAYOUT["holes"]
HOLE_DRILL, HOLE_KEEPOUT = 3.2, 6.4  # diameters in mm
# Polygons of the logo on the top silkscreen. make_logo.py writes this file.
LOGO = json.loads((OUT_DIR / "logo.json").read_text())
# The JLCPCB order page shows a Chinese package name for these parts, and the catalog shows an
# English one. Use the part number instead: JLCPCB accepted this for the Rev 2.2 terminal blocks.
JLC_BOM_FOOTPRINT = {
    "C277721": "43045-0412",
    "C234188": "43045-0612",
    "C703015": "1.27-1*2P",
}


# The KiCad library has no 3D model for these parts: 3d/make_models.py makes a simple one
MODELS_3D = {"J1", "J2", "J3", "L1"}


def critical_tracks() -> list[list]:
    """Manual tracks from layout.json as segments [x1, y1, x2, y2, width, layer, net]."""
    return [
        [*a, *b, line["width"], line["layer"], line["net"]]
        for line in LAYOUT["critical_tracks"]
        for a, b in zip(line["points"], line["points"][1:])
    ]


def all_tracks() -> list[list]:
    """The manual tracks (the router cannot move them), then the tracks of the router."""
    return critical_tracks() + LAYOUT["tracks"]


def all_vias() -> list[list]:
    return LAYOUT["critical_vias"] + LAYOUT["vias"]


def find_kicad_dir(kind: str) -> Path:
    """Directory of the KiCad libraries; kind: "footprint" or "symbol".

    All scripts use this function, so that they read the libraries of the kicad-cli that runs DRC
    and ERC. A different version in the Nix store must not be used by accident.
    """
    env = os.environ.get(f"KICAD_{kind.upper()}_DIR")
    if env:
        return Path(env)
    # The Nix wrapper of kicad-cli sets the library directories
    cli = shutil.which("kicad-cli")
    if cli:
        m = re.search(
            rf"KICAD\d+_{kind.upper()}_DIR-'([^']+)'",
            Path(cli).read_text(encoding="utf-8", errors="ignore"),
        )
        if m:
            return Path(m.group(1))
    found = sorted(
        Path("/nix/store").glob(f"*-kicad-{kind}s-*/share/kicad/{kind}s")
    ) or [p for p in (Path(f"/usr/share/kicad/{kind}s"),) if p.is_dir()]
    if len(found) != 1:
        raise RuntimeError(
            f"{len(found)} KiCad {kind} libraries found: put kicad-cli in PATH or set "
            f"KICAD_{kind.upper()}_DIR"
        )
    return found[0]


FP_ROOT = find_kicad_dir("footprint")


def uid(seed: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"nixpilot.cruise_switch_can.{seed}"))


@dataclass
class Comp:
    ref: str
    value: str
    fp_rel: str
    pins: dict[str, str]  # pad_num -> net_name
    lcsc: str = ""
    jlc_rot_offset: float = 0.0  # added to KiCad rot for JLCPCB CPL
    dnp: bool = False
    comment: str = ""
    # JLCPCB (EasyEDA) footprint origin in the KiCad footprint frame
    jlc_origin: tuple[float, float] = (0.0, 0.0)
    drill: float = 0.0  # hole diameter, if the library footprint has a different one
    layer: str = "F.Cu"
    # Position from layout.json. rot: KiCad footprint rotation in degrees (CCW)
    x: float = 0.0
    y: float = 0.0
    rot: float = 0.0


# ---------------------------------------------------------------------------
# Parts and nets. The placement is in layout.json.
# ---------------------------------------------------------------------------
COMPONENTS: list[Comp] = [
    # --- External Connectors ---
    # J1: 4-pin vertical Micro-Fit 3.0 header
    Comp(
        "J1",
        "43045-0412",
        "Connector_Molex.pretty/Molex_Micro-Fit_3.0_43045-0412_2x02_P3.00mm_Vertical.kicad_mod",
        {"1": "+12V_IGN", "2": "GND", "3": "CAN_H", "4": "CAN_L"},
        lcsc="C277721",
        jlc_rot_offset=180,
        jlc_origin=(1.5, 1.5),
        comment="43045-0412 (Power/CAN)",
    ),
    # J3: USB-C receptacle on the left edge, opening to the left (rotation 270)
    Comp(
        "J3",
        "TYPE-C-31-M-12",
        "Connector_USB.pretty/USB_C_Receptacle_HRO_TYPE-C-31-M-12.kicad_mod",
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
        jlc_origin=(0.0, -1.5),
        jlc_rot_offset=0,
        comment="TYPE-C-31-M-12",
    ),
    # J2: 6-pin vertical Micro-Fit 3.0 header
    Comp(
        "J2",
        "43045-0612",
        "Connector_Molex.pretty/Molex_Micro-Fit_3.0_43045-0612_2x03_P3.00mm_Vertical.kicad_mod",
        {
            "1": "WHL_CR_P",
            "2": "WHL_CRM",
            "3": "CRG",
            "4": "ES_CR_P",
            "5": "ES_CRM",
            "6": "CRG",
        },
        lcsc="C234188",
        jlc_rot_offset=180,
        jlc_origin=(3.0, 1.5),
        comment="43045-0612 (Wheel/ES)",
    ),
    # --- Power input protection (PTC + SMBJ33A TVS + reverse-polarity diode) + TI LMR16006X 5.36 V buck + USB OR-ing + XC6206 3.3 V LDO ---
    Comp(
        "F1",
        "500mA/30V",
        "Fuse.pretty/Fuse_1206_3216Metric.kicad_mod",
        {"1": "+12V_IGN", "2": "+12V_FUSED"},
        lcsc="C720075",
        comment="JK-nSMD050-30 500mA 30V PTC",
    ),
    Comp(
        "D1",
        "DSS34",
        "Diode_SMD.pretty/D_SMF.kicad_mod",
        {"2": "+12V_FUSED", "1": "+12V_PROT"},
        lcsc="C511866",
        jlc_rot_offset=0,
        comment="DSS34 40V 3A Schottky",
    ),
    Comp(
        "D2",
        "SMBJ33A",
        "Diode_SMD.pretty/D_SMB.kicad_mod",
        {"1": "+12V_FUSED", "2": "GND"},
        lcsc="C19077586",
        jlc_rot_offset=0,
        comment="SMBJ33A 33V TVS",
    ),
    Comp(
        "C1",
        "100uF/50V",
        "Capacitor_SMD.pretty/CP_Elec_6.3x7.7.kicad_mod",
        {"1": "+12V_PROT", "2": "GND"},
        lcsc="C165974",
        jlc_rot_offset=0,
        comment="100uF 50V Elec 0.34R EEEFTH101XAP",
    ),
    Comp(
        "C2",
        "100nF",
        "Capacitor_SMD.pretty/C_0402_1005Metric.kicad_mod",
        {"1": "+12V_PROT", "2": "GND"},
        lcsc="C307331",
        comment="100nF 50V X7R",
    ),
    # C13: ceramic VIN bypass at U8 pin 5 (TI: X5R/X7R ceramic is required, close to the pin)
    Comp(
        "C13",
        "10uF/50V",
        "Capacitor_SMD.pretty/C_1206_3216Metric.kicad_mod",
        {"1": "+12V_PROT", "2": "GND"},
        lcsc="C13585",
        comment="10uF 50V X5R",
    ),
    # U8: TI LMR16006XDDCR (C87080, 4..60 V, 65 V absolute maximum, 700 kHz, internal compensation).
    # Vout = 0.765 V * (1 + 12k / 2k) = 5.36 V. SHDN (pin 4) stays open: the data sheet permits this
    # (internal pull-up, section 8.3.4).
    Comp(
        "U8",
        "LMR16006XDDCR",
        "Package_TO_SOT_SMD.pretty/TSOT-23-6.kicad_mod",
        {
            "1": "BUCK_BOOT",
            "2": "GND",
            "3": "BUCK_FB",
            "5": "+12V_PROT",
            "6": "BUCK_SW",
        },
        lcsc="C87080",
        jlc_rot_offset=180,
        comment="TI LMR16006XDDCR 60V 0.6A 700kHz Buck",
    ),
    Comp(
        "C20",
        "100nF",
        "Capacitor_SMD.pretty/C_0402_1005Metric.kicad_mod",
        {"1": "BUCK_BOOT", "2": "BUCK_SW"},
        lcsc="C307331",
        comment="100nF 50V X7R (Buck Bootstrap)",
    ),
    Comp(
        "R36",
        "12k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "+5V_BUCK", "2": "BUCK_FB"},
        lcsc="C25752",
        comment="12k 1% (Buck FB Top -> 5.36V)",
    ),
    Comp(
        "R37",
        "2k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "BUCK_FB", "2": "GND"},
        lcsc="C4109",
        comment="2k 1% (Buck FB Bot -> 5.36V)",
    ),
    # D3: 100 V Schottky. The data sheet asks for a reverse rating above the maximum input voltage;
    # the input clamp D2 can reach 53.3 V.
    Comp(
        "D3",
        "DSS210",
        "Diode_SMD.pretty/D_SMF.kicad_mod",
        {"1": "BUCK_SW", "2": "GND"},
        lcsc="C511868",
        jlc_rot_offset=180,  # EasyEDA pad 1 is the anode of this part
        comment="DSS210 100V 2A Schottky",
    ),
    Comp(
        "L1",
        "47uH",
        "Inductor_SMD.pretty/L_7.3x7.3_H4.5.kicad_mod",
        {"1": "BUCK_SW", "2": "+5V_BUCK"},
        lcsc="C216198",
        jlc_rot_offset=0,
        comment="47uH 1.0A SLH0704S470MTT",
    ),
    # Output capacitors: 2x 10 uF 50 V 1206 (approx. 14 uF at 5.4 V bias). Data sheet: 4.7..100 uF,
    # 10 uF ceramic in the 5 V example.
    Comp(
        "C3",
        "10uF/50V",
        "Capacitor_SMD.pretty/C_1206_3216Metric.kicad_mod",
        {"1": "+5V_BUCK", "2": "GND"},
        lcsc="C13585",
        comment="10uF 50V X5R",
    ),
    Comp(
        "C4",
        "10uF/50V",
        "Capacitor_SMD.pretty/C_1206_3216Metric.kicad_mod",
        {"1": "+5V_BUCK", "2": "GND"},
        lcsc="C13585",
        comment="10uF 50V X5R",
    ),
    # Buck (5.36 V) / USB-C 5 V OR-ing diodes
    Comp(
        "D4",
        "DSS34",
        "Diode_SMD.pretty/D_SMF.kicad_mod",
        {"1": "+5V", "2": "+5V_BUCK"},
        lcsc="C511866",
        jlc_rot_offset=0,
        comment="DSS34 40V 3A Schottky",
    ),
    Comp(
        "D5",
        "DSS34",
        "Diode_SMD.pretty/D_SMF.kicad_mod",
        {"2": "USB_VBUS", "1": "+5V"},
        lcsc="C511866",
        jlc_rot_offset=0,
        comment="DSS34 40V 3A Schottky",
    ),
    # U9: Torex XC6206P332MR-G (Basic C5446, SOT-23-3, 0.25V dropout at 100mA, 200mA, -40..+85C: 1=GND, 2=+3V3, 3=+5V)
    Comp(
        "U9",
        "XC6206P332MR-G",
        "Package_TO_SOT_SMD.pretty/SOT-23-3.kicad_mod",
        {"1": "GND", "2": "+3V3", "3": "+5V"},
        lcsc="C5446",
        jlc_rot_offset=180,
        comment="XC6206P332MR-G 3.3V 200mA LDO",
    ),
    Comp(
        "C5",
        "10uF",
        "Capacitor_SMD.pretty/C_0805_2012Metric.kicad_mod",
        {"1": "+5V", "2": "GND"},
        lcsc="C15850",
        comment="10uF 25V X5R",
    ),
    Comp(
        "C6",
        "10uF",
        "Capacitor_SMD.pretty/C_0805_2012Metric.kicad_mod",
        {"1": "+3V3", "2": "GND"},
        lcsc="C15850",
        comment="10uF 25V X5R",
    ),
    # --- USB-C CC Resistors ---
    Comp(
        "R22",
        "5.1k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "USB_CC1", "2": "GND"},
        lcsc="C25905",
        comment="5.1k 1%",
    ),
    Comp(
        "R23",
        "5.1k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "USB_CC2", "2": "GND"},
        lcsc="C25905",
        comment="5.1k 1%",
    ),
    # --- STM32G0B1RBT6 MCU (LQFP-64) ---
    Comp(
        "U10",
        "STM32G0B1RBT6",
        "Package_QFP.pretty/LQFP-64_10x10mm_P0.5mm.kicad_mod",
        {
            # Rule: no output and no button/relay drive on a pin that the ROM bootloader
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
            "16": "CH_LKAS",  # PC3 -> Q8
            "17": "ADC_WHL_CRM",  # PA0 (ADC1_IN0)
            "18": "ADC_ES_CRM",  # PA1 (ADC1_IN1)
            "21": "ADC_ES_CR_P",  # PA4 (ADC1_IN4; bootloader: input, pull-down only)
            "22": "ADC_WHL_CR_P",  # PA5 (ADC1_IN5; bootloader: input, pull-down only)
            "25": "CH_DIST_UP",  # PC4 -> Q5
            "26": "CH_MAIN",  # PC5 -> Q7
            "27": "CH_SET",  # PB0 -> Q4
            "28": "CH_DIST_DN",  # PB1 -> Q6
            "29": "CH_RES",  # PB2 -> Q3
            "38": "RELAY_EN",  # PC6 -> Q1 -> K1
            "39": "CH_IDLE",  # PC7 -> Q2, Q9 (idle resistors)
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
    ),
    # 16MHz HSE Crystal (JLCPCB Basic C13738, 9pF) + 12 pF C0G load capacitors
    Comp(
        "X1",
        "16MHz",
        "Crystal.pretty/Crystal_SMD_3225-4Pin_3.2x2.5mm.kicad_mod",
        {"1": "OSC_IN", "2": "GND", "3": "OSC_OUT", "4": "GND"},
        lcsc="C13738",
        jlc_rot_offset=0,
        comment="16MHz 9pF X322516MLB4SI",
    ),
    Comp(
        "C8",
        "12pF",
        "Capacitor_SMD.pretty/C_0402_1005Metric.kicad_mod",
        {"1": "OSC_IN", "2": "GND"},
        lcsc="C1547",
        comment="12pF 50V C0G",
    ),
    Comp(
        "C9",
        "12pF",
        "Capacitor_SMD.pretty/C_0402_1005Metric.kicad_mod",
        {"1": "OSC_OUT", "2": "GND"},
        lcsc="C1547",
        comment="12pF 50V C0G",
    ),
    # MCU +3V3 Decoupling Caps (adjacent to U10 single VDD/VREF+/VBAT cluster + board rail)
    Comp(
        "C7",
        "100nF",
        "Capacitor_SMD.pretty/C_0402_1005Metric.kicad_mod",
        {"1": "+3V3", "2": "GND"},
        lcsc="C307331",
        comment="100nF 50V X7R (U10 VDD, at the pin)",
    ),
    Comp(
        "C10",
        "10uF",
        "Capacitor_SMD.pretty/C_0805_2012Metric.kicad_mod",
        {"1": "+3V3", "2": "GND"},
        lcsc="C15850",
        comment="10uF 25V X5R",
    ),
    # BOOT0 & NRST tactile buttons (R35=1k series limits current if BOOT0 pressed while ST-Link drives SWCLK LOW!)
    Comp(
        "SW1",
        "BOOT0",
        "Button_Switch_SMD.pretty/SW_SPST_TS-1088-xR020.kicad_mod",
        {"1": "+3V3", "2": "BOOT0_BTN"},
        lcsc="C720477",
        jlc_rot_offset=0,
        comment="TS-1088 Tactile Switch",
    ),
    Comp(
        "R35",
        "1k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "BOOT0_BTN", "2": "SWCLK_BOOT0"},
        lcsc="C11702",
        comment="1k 1% (SWCLK/BOOT0 Short Protect)",
    ),
    Comp(
        "SW2",
        "NRST",
        "Button_Switch_SMD.pretty/SW_SPST_TS-1088-xR020.kicad_mod",
        {"1": "NRST", "2": "GND"},
        lcsc="C720477",
        jlc_rot_offset=0,
        comment="TS-1088 Tactile Switch",
    ),
    Comp(
        "R25",
        "10k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "SWCLK_BOOT0", "2": "GND"},
        lcsc="C25744",
        comment="10k 1%",
    ),
    Comp(
        "C15",
        "100nF",
        "Capacitor_SMD.pretty/C_0402_1005Metric.kicad_mod",
        {"1": "NRST", "2": "GND"},
        lcsc="C307331",
        comment="100nF 50V X7R",
    ),
    # Status LEDs (white STAT on PD6 with 220R, red CAN/MITM on PC12 with 1k)
    Comp(
        "LED1",
        "WHITE",
        "LED_SMD.pretty/LED_0603_1608Metric.kicad_mod",
        {"1": "GND", "2": "LED1_A"},
        lcsc="C2290",
        jlc_rot_offset=0,
        comment="0603 White LED (STAT)",
    ),
    Comp(
        "R26",
        "220R",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "LED1_A", "2": "LED_STAT"},
        lcsc="C25091",
        comment="220R 1%",
    ),
    Comp(
        "LED2",
        "RED",
        "LED_SMD.pretty/LED_0603_1608Metric.kicad_mod",
        {"1": "GND", "2": "LED2_A"},
        lcsc="C2286",
        jlc_rot_offset=0,
        comment="0603 Red LED (CAN/MITM)",
    ),
    Comp(
        "R27",
        "1k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "LED2_A", "2": "LED_CAN"},
        lcsc="C11702",
        comment="1k 1%",
    ),
    # --- Automotive CAN FD Transceiver (NXP TJA1042T/3/1J) + PESD1CAN 24V 12pF ESD + Optional 120R ---
    Comp(
        "D7",
        "PESD1CAN",
        "Package_TO_SOT_SMD.pretty/SOT-23.kicad_mod",
        {"1": "CAN_H", "2": "CAN_L", "3": "GND"},
        lcsc="C2687121",
        jlc_rot_offset=270,
        comment="PESD1CAN-type 24V CAN ESD (UMW)",
    ),
    Comp(
        "U7",
        "TJA1042T/3/1J",
        "Package_SO.pretty/SOIC-8_3.9x4.9mm_P1.27mm.kicad_mod",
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
    ),
    Comp(
        "C14",
        "100nF",
        "Capacitor_SMD.pretty/C_0402_1005Metric.kicad_mod",
        {"1": "+5V", "2": "GND"},
        lcsc="C307331",
        comment="100nF 50V X7R",
    ),
    Comp(
        "C19",
        "100nF",
        "Capacitor_SMD.pretty/C_0402_1005Metric.kicad_mod",
        {"1": "+3V3", "2": "GND"},
        lcsc="C307331",
        comment="100nF 50V X7R",
    ),
    Comp(
        "R34",
        "10k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "CAN_STB", "2": "+3V3"},
        lcsc="C25744",
        comment="10k 1% (CAN STB Boot-Safe Pullup)",
    ),
    Comp(
        "R24",
        "120R",
        "Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod",
        {"1": "CAN_H", "2": "CAN_TERM"},
        lcsc="C22787",
        comment="120R 1% (CAN Term Opt)",
    ),
    Comp(
        "JP1",
        "1.27-1*2P",
        "Connector_PinHeader_1.27mm.pretty/PinHeader_1x02_P1.27mm_Vertical.kicad_mod",
        {"1": "CAN_TERM", "2": "CAN_L"},
        lcsc="C703015",
        jlc_rot_offset=270,
        jlc_origin=(0, 0.635),
        # The pins are 0.40 mm square (0.57 mm diagonal). The part drawing asks for 0.70 mm, and a
        # JLCPCB hole can be 0.08 mm smaller than the drill: 0.65 mm of the library is too close.
        drill=0.7,
        comment="1.27-1*2P (CAN 120R jumper pins)",
    ),
    # --- Fail-Safe Inline DPDT Relays (Hongfa HFD4/5-SR -40..+85°C; pin-compatible w/ Omron G6K-2F-Y) ---
    Comp(
        "K1",
        "HFD4/5-SR",
        "Relay_SMD.pretty/Relay_DPDT_Omron_G6K-2F-Y.kicad_mod",
        {
            "A1": "+5V",
            "A2": "RELAY_COIL_N",
            "11": "WHL_CR_P",
            "12": "ES_CR_P",
            "14": "SENSE_WHL_CR_P",
            "21": "WHL_CRM",
            "22": "ES_CRM",
            "24": "SENSE_WHL_CRM",
        },
        lcsc="C64399",
        jlc_rot_offset=270,
        comment="Hongfa HFD4/5-SR DC5 DPDT (-40..85C)",
    ),
    Comp(
        "Q1",
        "AO3400A",
        "Package_TO_SOT_SMD.pretty/SOT-23.kicad_mod",
        {"1": "RELAY_GATE", "2": "GND", "3": "RELAY_COIL_N"},
        lcsc="C20917",
        jlc_rot_offset=180,
        comment="AO3400A 30V NMOS",
    ),
    Comp(
        "D6",
        "1N4148WS",
        "Diode_SMD.pretty/D_SOD-323_HandSoldering.kicad_mod",
        {"1": "+5V", "2": "RELAY_COIL_N"},
        lcsc="C2128",
        jlc_rot_offset=0,
        comment="1N4148WS Flyback Diode",
    ),
    Comp(
        "R20",
        "1k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "RELAY_EN", "2": "RELAY_GATE"},
        lcsc="C11702",
        comment="1k 1%",
    ),
    Comp(
        "R21",
        "10k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "RELAY_GATE", "2": "GND"},
        lcsc="C25744",
        comment="10k 1% (Fail-Safe Pulldown)",
    ),
    # Idle resistors of the board: one MCU pin, but one MOSFET for each line. A shared MOSFET would
    # connect the two lines through 8 kOhm when it is off.
    Comp(
        "Q2",
        "AO3400A",
        "Package_TO_SOT_SMD.pretty/SOT-23.kicad_mod",
        {"1": "CH_IDLE", "2": "CRG", "3": "SW_IDLE_CRP"},
        lcsc="C20917",
        jlc_rot_offset=180,
        comment="AO3400A 30V NMOS (CR+ idle resistor)",
    ),
    Comp(
        "Q9",
        "AO3400A",
        "Package_TO_SOT_SMD.pretty/SOT-23.kicad_mod",
        {"1": "CH_IDLE", "2": "CRG", "3": "SW_IDLE_CRM"},
        lcsc="C20917",
        jlc_rot_offset=180,
        comment="AO3400A 30V NMOS (CRM idle resistor)",
    ),
    Comp(
        "R39",
        "10k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "CH_IDLE", "2": "GND"},
        lcsc="C25744",
        comment="10k 1% (Fail-Safe Pulldown)",
    ),
    # Star-ground NetTie connecting CRG <-> GND
    Comp(
        "NT1",
        "CRG_GND",
        "NetTie.pretty/NetTie-2_SMD_Pad0.5mm.kicad_mod",
        {"1": "CRG", "2": "GND"},
        dnp=True,
        comment="CRG-GND Star NetTie (Copper)",
    ),
    # --- Precision MITM Onboard Idle Bias Resistors (4.02 kOhm = 3.9k + 120R each) ---
    Comp(
        "R13",
        "3.9k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "ES_CR_P", "2": "IDLE_CRP_MID"},
        lcsc="C51721",
        comment="3.9k 1% (4.02k Idle)",
    ),
    Comp(
        "R14",
        "120R",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "IDLE_CRP_MID", "2": "SW_IDLE_CRP"},
        lcsc="C25079",
        comment="120R 1% (4.02k Idle)",
    ),
    Comp(
        "R15",
        "3.9k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "ES_CRM", "2": "IDLE_CRM_MID"},
        lcsc="C51721",
        comment="3.9k 1% (4.02k Idle)",
    ),
    Comp(
        "R16",
        "120R",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "IDLE_CRM_MID", "2": "SW_IDLE_CRM"},
        lcsc="C25079",
        comment="120R 1% (4.02k Idle)",
    ),
    # --- Wheel Button ADC Sense Networks ---
    Comp(
        "R11",
        "1k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "+3V3", "2": "SENSE_WHL_CR_P"},
        lcsc="C11702",
        comment="1k 1% (WHL CR+ Pullup to 3V3)",
    ),
    Comp(
        "R28",
        "10k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "SENSE_WHL_CR_P", "2": "ADC_WHL_CR_P"},
        lcsc="C25744",
        comment="10k 1%",
    ),
    Comp(
        "C16",
        "100nF",
        "Capacitor_SMD.pretty/C_0402_1005Metric.kicad_mod",
        {"1": "ADC_WHL_CR_P", "2": "GND"},
        lcsc="C307331",
        comment="100nF 50V X7R",
    ),
    Comp(
        "R12",
        "1k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "+3V3", "2": "SENSE_WHL_CRM"},
        lcsc="C11702",
        comment="1k 1% (WHL CRM Pullup to 3V3)",
    ),
    Comp(
        "R30",
        "10k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "SENSE_WHL_CRM", "2": "ADC_WHL_CRM"},
        lcsc="C25744",
        comment="10k 1%",
    ),
    Comp(
        "C17",
        "100nF",
        "Capacitor_SMD.pretty/C_0402_1005Metric.kicad_mod",
        {"1": "ADC_WHL_CRM", "2": "GND"},
        lcsc="C307331",
        comment="100nF 50V X7R",
    ),
    # ES_CR+ high-Z monitor (100k/100k) -> PA4
    Comp(
        "R32",
        "100k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "ES_CR_P", "2": "ADC_ES_CR_P"},
        lcsc="C25741",
        comment="100k 1% (ES CR+ Monitor)",
    ),
    Comp(
        "R33",
        "100k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "ADC_ES_CR_P", "2": "GND"},
        lcsc="C25741",
        comment="100k 1%",
    ),
    Comp(
        "C18",
        "100nF",
        "Capacitor_SMD.pretty/C_0402_1005Metric.kicad_mod",
        {"1": "ADC_ES_CR_P", "2": "GND"},
        lcsc="C307331",
        comment="100nF 50V X7R",
    ),
    # ES_CRM high-Z monitor (100k/100k) -> PA1 (read-back of the synthesized CRM value)
    Comp(
        "R40",
        "100k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "ES_CRM", "2": "ADC_ES_CRM"},
        lcsc="C25741",
        comment="100k 1% (ES CRM Monitor)",
    ),
    Comp(
        "R41",
        "100k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "ADC_ES_CRM", "2": "GND"},
        lcsc="C25741",
        comment="100k 1%",
    ),
    Comp(
        "C21",
        "100nF",
        "Capacitor_SMD.pretty/C_0402_1005Metric.kicad_mod",
        {"1": "ADC_ES_CRM", "2": "GND"},
        lcsc="C307331",
        comment="100nF 50V X7R",
    ),
    Comp(
        "R7",
        "2.2k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "SW_RES", "2": "RES_MID"},
        lcsc="C25879",
        comment="2.2k 1% (RES/+)",
    ),
    Comp(
        "R8",
        "120R",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "RES_MID", "2": "ES_CR_P"},
        lcsc="C25079",
        comment="120R 1% (RES/+)",
    ),
    Comp(
        "R9",
        "220R",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "SW_SET", "2": "SET_MID"},
        lcsc="C25091",
        comment="220R 1% (SET/-)",
    ),
    Comp(
        "R10",
        "47R",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "SET_MID", "2": "ES_CR_P"},
        lcsc="C25118",
        comment="47R 1% (SET/-)",
    ),
    Comp(
        "R17",
        "820R",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "SW_DIST_UP", "2": "ES_CR_P"},
        lcsc="C25135",
        comment="820R 1% (DIST+)",
    ),
    Comp(
        "R18",
        "820R",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "SW_LKAS", "2": "ES_CRM"},
        lcsc="C25135",
        comment="820R 1% (LKAS)",
    ),
    # --- Button switches: low-side N-MOSFETs to CRG (NT1 ties CRG to GND). 10k gate pull-downs keep
    # all channels off while the MCU pins are high-impedance (reset, bootloader, no supply).
    Comp(
        "Q3",
        "AO3400A",
        "Package_TO_SOT_SMD.pretty/SOT-23.kicad_mod",
        {"1": "CH_RES", "2": "CRG", "3": "SW_RES"},
        lcsc="C20917",
        jlc_rot_offset=180,
        comment="AO3400A 30V NMOS (RES/+)",
    ),
    Comp(
        "R1",
        "10k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "CH_RES", "2": "GND"},
        lcsc="C25744",
        comment="10k 1%",
    ),
    Comp(
        "Q4",
        "AO3400A",
        "Package_TO_SOT_SMD.pretty/SOT-23.kicad_mod",
        {"1": "CH_SET", "2": "CRG", "3": "SW_SET"},
        lcsc="C20917",
        jlc_rot_offset=180,
        comment="AO3400A 30V NMOS (SET/-)",
    ),
    Comp(
        "R2",
        "10k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "CH_SET", "2": "GND"},
        lcsc="C25744",
        comment="10k 1%",
    ),
    Comp(
        "Q5",
        "AO3400A",
        "Package_TO_SOT_SMD.pretty/SOT-23.kicad_mod",
        {"1": "CH_DIST_UP", "2": "CRG", "3": "SW_DIST_UP"},
        lcsc="C20917",
        jlc_rot_offset=180,
        comment="AO3400A 30V NMOS (DIST+)",
    ),
    Comp(
        "R3",
        "10k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "CH_DIST_UP", "2": "GND"},
        lcsc="C25744",
        comment="10k 1%",
    ),
    Comp(
        "Q6",
        "AO3400A",
        "Package_TO_SOT_SMD.pretty/SOT-23.kicad_mod",
        {"1": "CH_DIST_DN", "2": "CRG", "3": "ES_CR_P"},
        lcsc="C20917",
        jlc_rot_offset=180,
        comment="AO3400A 30V NMOS (DIST-)",
    ),
    Comp(
        "R4",
        "10k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "CH_DIST_DN", "2": "GND"},
        lcsc="C25744",
        comment="10k 1%",
    ),
    Comp(
        "Q7",
        "AO3400A",
        "Package_TO_SOT_SMD.pretty/SOT-23.kicad_mod",
        {"1": "CH_MAIN", "2": "CRG", "3": "ES_CRM"},
        lcsc="C20917",
        jlc_rot_offset=180,
        comment="AO3400A 30V NMOS (MAIN)",
    ),
    Comp(
        "R5",
        "10k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "CH_MAIN", "2": "GND"},
        lcsc="C25744",
        comment="10k 1%",
    ),
    Comp(
        "Q8",
        "AO3400A",
        "Package_TO_SOT_SMD.pretty/SOT-23.kicad_mod",
        {"1": "CH_LKAS", "2": "CRG", "3": "SW_LKAS"},
        lcsc="C20917",
        jlc_rot_offset=180,
        comment="AO3400A 30V NMOS (LKAS)",
    ),
    Comp(
        "R6",
        "10k",
        "Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod",
        {"1": "CH_LKAS", "2": "GND"},
        lcsc="C25744",
        comment="10k 1%",
    ),
    # --- SWD test pads on the bottom side (no part) ---
    Comp(
        "TP1",
        "+3V3",
        "TestPoint.pretty/TestPoint_Pad_D1.5mm.kicad_mod",
        {"1": "+3V3"},
        dnp=True,
        layer="B.Cu",
    ),
    Comp(
        "TP2",
        "SWDIO",
        "TestPoint.pretty/TestPoint_Pad_D1.5mm.kicad_mod",
        {"1": "SWDIO"},
        dnp=True,
        layer="B.Cu",
    ),
    Comp(
        "TP3",
        "SWCLK_BOOT0",
        "TestPoint.pretty/TestPoint_Pad_D1.5mm.kicad_mod",
        {"1": "SWCLK_BOOT0"},
        dnp=True,
        layer="B.Cu",
    ),
    Comp(
        "TP4",
        "NRST",
        "TestPoint.pretty/TestPoint_Pad_D1.5mm.kicad_mod",
        {"1": "NRST"},
        dnp=True,
        layer="B.Cu",
    ),
    Comp(
        "TP5",
        "GND",
        "TestPoint.pretty/TestPoint_Pad_D1.5mm.kicad_mod",
        {"1": "GND"},
        dnp=True,
        layer="B.Cu",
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


def apply_layout() -> None:
    placement = LAYOUT["placement"]
    refs = {c.ref for c in COMPONENTS}
    if refs != set(placement):
        raise RuntimeError(f"layout.json: different parts {refs ^ set(placement)}")
    for c in COMPONENTS:
        c.x, c.y, c.rot = placement[c.ref]


apply_layout()


def kicad_rot_point(lx: float, ly: float, deg: float) -> tuple[float, float]:
    """KiCad footprint local (lx, ly) -> world offset (dx, dy) for CCW rotation deg in Y-down space."""
    rad = math.radians(deg)
    c = math.cos(rad)
    s = math.sin(rad)
    return (lx * c + ly * s, -lx * s + ly * c)


def parse_footprint_pads(comp: Comp) -> tuple[str, list[PadInfo]]:
    fp_path = FP_ROOT / comp.fp_rel
    raw = fp_path.read_text()
    if comp.ref == "K1":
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


def symbol_pin_names(comp: Comp) -> dict[str, str]:
    """Pin number -> pin name from the KiCad symbol, so that PCB viewers can show the pin names."""
    import generate_schematic as sch

    lib, sym = sch.map_comp_to_official_sym(comp)
    blk, _ = sch.resolve_symbol_flat(sch.find_sym_root(), lib, sym)
    pins = re.findall(
        r'\(pin\s(?:(?!\(pin\s).)*?\(name\s+"([^"]*)"(?:(?!\(pin\s).)*?\(number\s+"([^"]*)"',
        blk,
        re.DOTALL,
    )
    return {
        num: name
        for name, num in pins
        if name not in ("", "~", num) and not name.startswith("Pin_")
    }


def open_pin_nets(comp: Comp) -> dict[str, str]:
    """Pad -> net name for each symbol pin without a connection. KiCad gives such a pin this net name,
    and "kicad-cli pcb drc --schematic-parity" compares it."""
    return {
        pad: f"unconnected-({comp.ref}-{name.replace('/', '{slash}')}-Pad{pad})"
        for pad, name in symbol_pin_names(comp).items()
        if not comp.pins.get(pad)
    }


def embed_footprint(comp: Comp, raw: str, net_ids: dict[str, int]) -> str:
    """Adapt an official KiCad .kicad_mod file for embedding into a .kicad_pcb,
    including proper absolute board rotation for every pad (required by KiCad PCB format)."""
    lines = raw.splitlines()
    pin_names = symbol_pin_names(comp)
    open_nets = open_pin_nets(comp)
    lib_name = comp.fp_rel.split(".pretty/")[0]
    m = re.match(r'\(footprint\s+"([^"]+)"', lines[0])
    fp_name = m.group(1) if m else Path(comp.fp_rel).stem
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
    # Two copies of one library footprint have the same UUIDs, and KiCad then replaces them with
    # random ones. Make them different but constant, so that the same input gives the same file.
    body = re.sub(
        r'\(uuid "([^"]+)"\)', lambda m: f'(uuid "{uid(comp.ref + m.group(1))}")', body
    )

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
        # The parts are too close for reference text on the silkscreen. See front_text in layout.json.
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

        if comp.drill:
            blk = re.sub(r"\(drill [0-9.]+\)", f"(drill {comp.drill:g})", blk)

        # 2) Assign net
        mh = re.match(r'\(pad\s+"([^"]*)"\s+(\S+)', blk)
        if not mh:
            return blk
        pnum, ptype = mh.group(1), mh.group(2)
        if ptype == "np_thru_hole":
            return blk
        net = comp.pins.get(pnum) or open_nets.get(pnum, "")
        extra = ""
        if net and net in net_ids:
            extra += f'\n\t\t(net {net_ids[net]} "{net}")'
        if pnum in pin_names:
            extra += f'\n\t\t(pinfunction "{pin_names[pnum]}")'
        return blk[:-1] + extra + "\n\t)" if extra else blk

    body = replace_balanced(body, '(property "Reference"', repl_ref)
    body = replace_balanced(body, '(property "Value"', repl_val)
    body = replace_balanced(body, "(pad ", repl_pad)
    if comp.ref in MODELS_3D:
        model = (
            f'(model "${{KIPRJMOD}}/3d/models/{comp.ref}.step" (offset (xyz 0 0 0)) '
            "(scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))"
        )
        body = replace_balanced(body, "(model ", lambda _: model)
    if comp.layer == "B.Cu":
        # Only for footprints that are symmetrical (test pads): the pads are not mirrored
        body = body.replace('"F.', '"B.')
        body = re.sub(r"(\(effects)", r"\1 (justify mirror)", body)

    indented = "\n".join("\t" + ln if ln.strip() else "" for ln in body.splitlines())
    out_lines.append(indented)
    out_lines.append("\t)")
    return "\n".join(out_lines)


# ---------------------------------------------------------------------------
# Generate .kicad_pcb
# ---------------------------------------------------------------------------
# Silkscreen text: height, width, line width (mm). JLCPCB minimum: 1.0 mm high, 0.15 mm line.
SMALL_TEXT = (1.0, 0.8, 0.15)


# Net of J1 and J2 -> wire name on the bottom silkscreen and in the harness schematics.
WIRE_NAMES = {
    "+12V_IGN": "12V",
    "GND": "GND",
    "CAN_H": "CANH",
    "CAN_L": "CANL",
    "WHL_CR_P": "W+",
    "WHL_CRM": "WM",
    "ES_CR_P": "E+",
    "ES_CRM": "EM",
    "CRG": "G",
}


def back_labels() -> list[tuple[str, float, float, float, float, float]]:
    """Pin names of J1 and J2, SWD pads and a summary, for the bottom silkscreen:
    text, x, y, height, width, line width."""
    labels = []
    comps = {c.ref: c for c in COMPONENTS}
    names = WIRE_NAMES
    for ref in ("J1", "J2"):
        pads = [
            p
            for p in parse_footprint_pads(comps[ref])[1]
            if p.pad_num in comps[ref].pins
        ]
        cx = sum(p.wx for p in pads) / len(pads)
        cy = sum(p.wy for p in pads) / len(pads)
        # The two pin rows are 3 mm apart: put each name outside of its row
        first = next(p for p in pads if p.pad_num == "1")
        second = next(p for p in pads if p.pad_num == "2")
        row_is_x = abs(first.wx - second.wx) > abs(first.wy - second.wy)
        for p in pads:
            # 0.2 mm or more between the text and the opening in the solder mask
            edge = max(p.sx, p.sy) / 2 + 0.25
            if row_is_x:
                x, y = p.wx, p.wy + math.copysign(edge + 0.55, p.wy - cy)
            else:
                half = 0.5 * SMALL_TEXT[1] * len(names[p.net])
                x, y = p.wx + math.copysign(edge + half, p.wx - cx), p.wy
            labels.append((names[p.net], x, y, *SMALL_TEXT))
    for c in COMPONENTS:
        if c.ref.startswith("TP"):
            name = {"SWCLK_BOOT0": "CLK", "SWDIO": "DIO", "NRST": "RST", "+3V3": "3V3"}
            labels.append((name.get(c.value, c.value), c.x, c.y - 1.7, *SMALL_TEXT))
    return labels + [(t.format(rev=BOARD_REV), *at) for t, *at in LAYOUT["back_text"]]


def build_pcb(
    all_pads: list[PadInfo], raw_fps: dict[str, str], outer_gnd: bool = True
) -> str:
    open_nets = {n for c in COMPONENTS for n in open_pin_nets(c).values()}
    net_names = sorted({p.net for p in all_pads if p.net} | open_nets)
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
    # A small page: viewers zoom to the page, and the board is only 45 x 40 mm
    out.append('\t(paper "User" 130 88)')
    out.append(
        '\t(title_block (title "Ascent 2023 cruise switch interposer") (rev "'
        + BOARD_REV
        + '"))'
    )
    out.append("\t(layers")
    out.append('\t\t(0 "F.Cu" signal)')
    out.append('\t\t(1 "In1.Cu" power)')
    out.append('\t\t(2 "In2.Cu" power)')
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

    for i, (txt, tx, ty, height, width, th) in enumerate(back_labels()):
        out.append(
            f'\t(gr_text "{txt}" (at {tx:.2f} {ty:.2f} 0) (layer "B.SilkS") (uuid "{uid(f"txt_{i}")}") '
            f"(effects (font (size {height} {width}) (thickness {th})) (justify mirror)))"
        )

    for i, (txt, tx, ty, height, width, th, rot) in enumerate(LAYOUT["front_text"]):
        out.append(
            f'\t(gr_text "{txt}" (at {tx:.2f} {ty:.2f} {rot:g}) (layer "F.SilkS") (uuid "{uid(f"ftxt_{i}")}") '
            f"(effects (font (size {height} {width}) (thickness {th}))))"
        )

    for i, pts in enumerate(LOGO):
        xy = " ".join(f"(xy {x:.3f} {y:.3f})" for x, y in pts)
        out.append(
            f'\t(gr_poly (pts {xy}) (stroke (width 0) (type solid)) (fill yes) (layer "F.SilkS") '
            f'(uuid "{uid(f"logo_{i}")}"))'
        )

    for comp in COMPONENTS:
        out.append(embed_footprint(comp, raw_fps[comp.ref], net_ids))

    for i, (x, y) in enumerate(HOLES, 1):
        out.append(
            f'\t(footprint "MountingHole_3.2mm_M3" (layer "F.Cu") (uuid "{uid(f"hole_{i}")}") (at {x:g} {y:g})\n'
            f'\t\t(property "Reference" "H{i}" (at 0 0 0) (layer "F.Fab") (hide yes) (uuid "{uid(f"hole_ref_{i}")}") '
            "(effects (font (size 1 1) (thickness 0.15))))\n"
            "\t\t(attr board_only exclude_from_pos_files exclude_from_bom)\n"
            f"\t\t(fp_circle (center 0 0) (end {HOLE_KEEPOUT / 2:g} 0) (stroke (width 0.05) (type solid)) "
            f'(fill no) (layer "F.CrtYd") (uuid "{uid(f"hole_crtyd_{i}")}"))\n'
            f'\t\t(pad "" np_thru_hole circle (at 0 0) (size {HOLE_DRILL} {HOLE_DRILL}) (drill {HOLE_DRILL}) '
            f'(layers "*.Cu" "*.Mask") (uuid "{uid(f"hole_pad_{i}")}"))\n'
            "\t)"
        )
        r = (
            HOLE_KEEPOUT / 2 / math.cos(math.pi / 32)
        )  # the polygon is outside the circle
        xy = " ".join(
            f"(xy {x + r * math.cos(k * math.pi / 16):.3f} {y + r * math.sin(k * math.pi / 16):.3f})"
            for k in range(32)
        )
        out.append(
            f'\t(zone (net 0) (net_name "") (layers "F.Cu" "In1.Cu" "In2.Cu" "B.Cu") (uuid "{uid(f"hole_zone_{i}")}") '
            f'(name "H{i}") (hatch edge 0.5) (connect_pads (clearance 0)) (min_thickness 0.18)\n'
            "\t\t(keepout (tracks not_allowed) (vias not_allowed) (pads allowed) (copperpour not_allowed) (footprints allowed))\n"
            f"\t\t(polygon (pts {xy}))\n\t)"
        )

    # Space for a finger in front of the J2 latch. cruise_switch_can.kicad_dru keeps C1, the only
    # part that is higher than the latch, out of this area.
    j2 = next(c for c in COMPONENTS if c.ref == "J2")
    x1, x2, y1, y2 = j2.x - 17, j2.x - 6.8, j2.y - 4.2, j2.y + 4.8
    out.append(
        f'\t(zone (net 0) (net_name "") (layer "F.Cu") (uuid "{uid("latch_zone")}") '
        '(name "J2_LATCH") (hatch edge 0.5) (connect_pads (clearance 0)) (min_thickness 0.18)\n'
        "\t\t(keepout (tracks allowed) (vias allowed) (pads allowed) (copperpour allowed) (footprints allowed))\n"
        f"\t\t(polygon (pts (xy {x1:.2f} {y1:.2f}) (xy {x2:.2f} {y1:.2f}) (xy {x2:.2f} {y2:.2f}) (xy {x1:.2f} {y2:.2f})))\n\t)"
    )

    n_locked = len(critical_tracks())
    for i, (x1, y1, x2, y2, width, layer, net) in enumerate(all_tracks()):
        locked = "(locked yes) " if i < n_locked else ""
        out.append(
            f"\t(segment (start {x1:.4f} {y1:.4f}) (end {x2:.4f} {y2:.4f}) "
            f'(width {width:.3f}) {locked}(layer "{layer}") (net {net_ids[net]}) (uuid "{uid(f"seg_{i}")}"))'
        )

    n_locked = len(LAYOUT["critical_vias"])
    for i, (x, y, size, drill, net) in enumerate(all_vias()):
        locked = "(locked yes) " if i < n_locked else ""
        out.append(
            f"\t(via (at {x:.4f} {y:.4f}) (size {size:.3f}) (drill {drill:.3f}) "
            f'(layers "F.Cu" "B.Cu") {locked}(net {net_ids[net]}) (uuid "{uid(f"via_{i}")}"))'
        )

    # In1 is a full GND plane and In2 is a full +3V3 plane. GND also fills the free area of the
    # two outer layers.
    e = 0.4
    for layer, net in (
        ("F.Cu", "GND"),
        ("In1.Cu", "GND"),
        ("In2.Cu", "+3V3"),
        ("B.Cu", "GND"),
    ):
        if layer in ("F.Cu", "B.Cu") and not outer_gnd:
            continue
        out.append(
            f'\t(zone (net {net_ids[net]}) (net_name "{net}") (layer "{layer}") (uuid "{uid("zone_" + layer)}")'
        )
        out.append("\t\t(hatch edge 0.5)")
        out.append("\t\t(connect_pads (clearance 0.18))")
        out.append("\t\t(min_thickness 0.18)")
        out.append("\t\t(filled_areas_thickness no)")
        out.append(
            "\t\t(fill yes (thermal_gap 0.20) (thermal_bridge_width 0.30) (island_removal_mode 0))"
        )
        out.append(
            f"\t\t(polygon (pts (xy {e} {e}) (xy {BOARD_W - e:g} {e}) (xy {BOARD_W - e:g} {BOARD_H - e:g}) (xy {e} {BOARD_H - e:g})))"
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
        "silk_text_size_h": 1.0,
        "silk_text_size_v": 1.0
      },
      "rules": {
        "min_clearance": 0.127,
        "min_copper_edge_clearance": 0.3,
        "min_hole_clearance": 0.2,
        "min_hole_to_hole": 0.25,
        "min_resolved_spokes": 1,
        "min_silk_clearance": 0.0,
        "min_through_hole_diameter": 0.3,
        "min_track_width": 0.15,
        "min_via_annular_width": 0.125,
        "min_text_height": 1.0,
        "min_text_thickness": 0.15,
        "min_via_diameter": 0.5,
        "solder_mask_min_width": 0.0
      },
      "rule_severities": {
        "duplicate_footprints": "error",
        "extra_footprint": "error",
        "footprint_symbol_field_mismatch": "error",
        "footprint_symbol_mismatch": "error",
        "missing_footprint": "error",
        "net_conflict": "error"
      }
    }
  },
  "erc": {
    "rule_severities": {
      "single_global_label": "error"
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
        "track_width": 0.16,
        "via_diameter": 0.55,
        "via_drill": 0.3
      },
      {
        "clearance": 0.15,
        "name": "Power",
        "track_width": 0.4,
        "via_diameter": 0.6,
        "via_drill": 0.3
      },
      {
        "clearance": 0.15,
        "name": "Supply",
        "track_width": 0.25,
        "via_diameter": 0.55,
        "via_drill": 0.3
      }
    ],
    "netclass_patterns": [
      {"netclass": "Power", "pattern": "+12V*"},
      {"netclass": "Power", "pattern": "+5V*"},
      {"netclass": "Power", "pattern": "BUCK_SW"},
      {"netclass": "Supply", "pattern": "USB_VBUS"},
      {"netclass": "Supply", "pattern": "CRG"},
      {"netclass": "Supply", "pattern": "RELAY_COIL*"},
      {"netclass": "Supply", "pattern": "+3V3"},
      {"netclass": "Supply", "pattern": "GND"}
    ]
  }
}
"""


def load_jlc_parts() -> dict[str, dict]:
    """The JLCPCB catalog data for each LCSC part (written by verify_jlc.py --update)."""
    return json.loads(JLC_LOCK.read_text(encoding="utf-8")) if JLC_LOCK.exists() else {}


def jlc_bom_rows() -> list[list[str]]:
    # One BOM line for each LCSC part. The footprint is the package name from the JLCPCB catalog:
    # JLCPCB compares this text with its catalog and stops the order if they are different.
    # verify_jlc.py compares the pads.
    parts = load_jlc_parts()
    groups: dict[str, tuple[str, list[str]]] = {}
    for c in COMPONENTS:
        if c.dnp or not c.lcsc:
            continue
        if c.lcsc not in parts:
            raise RuntimeError(
                f"{c.ref}: {c.lcsc} is not in {JLC_LOCK.name}. Run verify_jlc.py --update"
            )
        if c.lcsc not in groups:
            # Strip per-channel parenthetical labels for shared parts
            clean_comment = re.sub(
                r"\s*\([^)]*\)\s*$", "", c.comment or c.value
            ).strip()
            groups[c.lcsc] = (clean_comment or c.value, [])
        groups[c.lcsc][1].append(c.ref)

    rows = [["Comment", "Designator", "Footprint", "JLCPCB Part #"]]
    for lcsc, (comment, refs) in sorted(groups.items(), key=lambda kv: kv[1][1][0]):
        package = JLC_BOM_FOOTPRINT.get(lcsc, parts[lcsc]["package"])
        rows.append([comment, ",".join(sorted(refs)), package, lcsc])
    return rows


def jlc_cpl_rows() -> list[list[str]]:
    rows = [["Designator", "Mid X", "Mid Y", "Layer", "Rotation"]]
    for c in COMPONENTS:
        if c.dnp or not c.lcsc:
            continue
        dx, dy = kicad_rot_point(*c.jlc_origin, c.rot)
        cx, cy = c.x + dx, c.y + dy
        jlc_rot = (c.rot + c.jlc_rot_offset) % 360.0
        rows.append([c.ref, f"{cx:.4f}mm", f"{-cy:.4f}mm", "Top", f"{jlc_rot:g}"])
    return rows


def write_jlcpcb_bom_cpl():
    MFG_DIR.mkdir(parents=True, exist_ok=True)
    for name, rows in (
        ("bom_jlcpcb.csv", jlc_bom_rows()),
        ("cpl_jlcpcb.csv", jlc_cpl_rows()),
    ):
        path = MFG_DIR / name
        with path.open("w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows(rows)
        print(f"Wrote {path} ({len(rows) - 1} rows)")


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

    (OUT_DIR / "cruise_switch_can.kicad_pro").write_text(build_pro())
    (OUT_DIR / "cruise_switch_can.kicad_pcb").write_text(build_pcb(all_pads, raw_fps))
    import generate_schematic

    generate_schematic.build_schematic(OUT_DIR / "cruise_switch_can.kicad_sch")
    write_jlcpcb_bom_cpl()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
