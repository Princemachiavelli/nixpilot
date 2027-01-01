#!/usr/bin/env python3
"""Generate verified KiCad 10 symbol library and schematics for:
  1. Actual 24-pin Subaru Gen2 EyeSight connector (Rf21: TE 1318917-1 / 1376103-1)
  2. Steering-Wheel Cruise Switch Resistor Ladder & EyeSight Pull-Up Circuit
  3. Harness Variant A: Comma Subaru D (New Gen2 / v3 — 18-pin Molex 501646-1800)
  4. Harness Variant B: Konik Subaru D (Gen1 / v1 — 26-pin Molex 501646-2600 w/ 4-pair CAN swap)
  5. Complete Dual-Bus System Schematic linking EyeSight <-> Harnesses <-> Interposer PCB <-> Vehicle

Every pin number, wire color, connector MPN, and resistor value is traced to primary sources:
  - commaai/hardware harness/v3/Subaru_D_Harness.pdf (2025-03-07)
  - commaai/hardware harness/v3/open_pinout.pdf (2025-03-07) & v3/Harness_Box.pdf (2024-08-20)
  - commaai/hardware harness/v1/Subaru_D_Harness.sch.pdf (2023-04-03) & v1/open_pinout.sch.pdf (2019-11-13)
  - commaai/hardware GitHub Issue #18 (2022 Subaru BT/BW FSM Rf21 pinout comparison)
  - mpurnell1/sunnypilot docs/SUBARU_GEN2_INSTALL.md (Konik 26-pin v1 4-pair CAN swap)
  - Subaru Factory Service Manual (jdmfsm.info / lemon-manuals.la: s936497a10, s036524a08, DTC B28B8)
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from generate_board import BOARD_REV, COMPONENTS, WIRE_NAMES


def uid(seed: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"nixpilot.subaru_harness.{seed}"))


# ---------------------------------------------------------------------------
# Verified 24-Pin Subaru EyeSight Rf21 Pinout
# Sources: commaai/hardware v1 & v3 Subaru_D_Harness.pdf + commaai/hardware#18 + Subaru FSM
# ---------------------------------------------------------------------------
RF21_PINS: list[tuple[int, str, str, str]] = [
    # (pin_num, subaru_fsm_label, comma_d_wire_color, role)
    (
        1,
        "A_S_CAN_L [GRN]",
        "GREEN",
        "(H)_A/S (Advanced Safety) CAN_L (CAN2_L cam / CAN0_L car)",
    ),
    (2, "PU1_CAN_L [BLU]", "BLUE", "P/U1 Powertrain/ACC CAN_L (CAN1_L)"),
    (3, "NC_3", "EMPTY", "Unused cavity"),
    (
        4,
        "PT11 [BLU/WHT]",
        "BLUE/WHITE",
        "LOCAL CAN2-L (2023 Ascent FSM) / Pass-through PT11",
    ),
    (5, "HRLY_PT4 [PUR]", "PURPLE", "Heater relay control / Pass-through PT4"),
    (
        6,
        "LIN_OPT [NC_USDM]",
        "EMPTY_USDM",
        "Empty USDM; JDM/AU 2021-24 LIN (commaai/hardware#18)",
    ),
    (
        7,
        "CRG_PT2 [WHT]",
        "WHITE",
        "Cruise Switch Ground CRG (Roll Conn Pin 4, <1R to GND)",
    ),
    (8, "GND_PT1 [GRY]", "GREY", "EyeSight GND (PT1)"),
    (9, "IG_IGN [BRN]", "BROWN", "Switched +12V Ignition (IGN)"),
    (10, "BATT_12VIN [RED]", "RED", "Constant +12V Battery (+B / 12VIN)"),
    (11, "GND_MAIN [BLK]", "BLACK", "Main Chassis Ground (GND)"),
    (12, "HTHR_PT3 [YEL]", "YELLOW", "Heater thermistor / Pass-through PT3"),
    (
        13,
        "A_S_CAN_H [ORN]",
        "ORANGE",
        "(H)_A/S (Advanced Safety) CAN_H (CAN2_H cam / CAN0_H car)",
    ),
    (
        14,
        "PU1_CAN_H [PNK/BLK]",
        "PINK",
        "P/U1 Powertrain/ACC CAN_H (CAN1_H; Black on Konik)",
    ),
    (15, "NC_15", "EMPTY", "Unused cavity"),
    (
        16,
        "PT12 [GRY/WHT]",
        "GREY/WHITE",
        "LOCAL CAN2-H (2023 Ascent FSM) / Pass-through PT12",
    ),
    (17, "NC_17", "EMPTY", "Unused cavity"),
    (18, "NC_18", "EMPTY", "Unused cavity"),
    (
        19,
        "CR+_PT10 [GRN/WHT]",
        "GREEN/WHITE",
        "Cruise Ladder 1 CR+ (Roll Pin 11: RES/SET/DIST+/DIST-)",
    ),
    (
        20,
        "CRM_PT9 [PUR/WHT]",
        "PURPLE/WHITE",
        "Cruise Ladder 2 CRM (Roll Pin 12: MAIN/LKAS)",
    ),
    (21, "IG2_PT8 [BRN/BLK]", "BROWN/BLACK", "Secondary IG / Pass-through PT8"),
    (22, "GND2_PT7 [RED/BLK]", "RED/BLACK", "Secondary GND / Pass-through PT7"),
    (23, "BATT2_PT6 [PUR/BRN]", "PURPLE/BROWN", "Secondary +B / Pass-through PT6"),
    (24, "THRG_PT5 [WHT/BLK]", "WHITE/BLACK", "Thermistor GND THRG / Pass-through PT5"),
]

# Comma v3 (New Gen2) 18-Pin Molex 501646-1800 Pinout (v3/open_pinout.pdf + v3/Subaru_D_Harness.pdf)
MOLEX_18P_PINS: list[tuple[int, str]] = [
    (1, "CAR_GND"),
    (2, "CAR_IGN"),
    (3, "LOOP_BUS0_A"),
    (4, "CAN0_H_CAR"),
    (5, "LOOP_BUS0_B"),
    (6, "CAN0_L_CAR"),
    (7, "CAN1_L_CAR"),
    (8, "CAN1_H_CAR"),
    (9, "CAN1_H_CAM"),
    (10, "CAR_12VIN"),
    (11, "CAN1_L_CAM"),
    (12, "CAM_12VIN"),
    (13, "LOOP_BUS2_A"),
    (14, "CAM_IGN"),
    (15, "LOOP_BUS2_B"),
    (16, "CAN2_H_CAM"),
    (17, "CAM_GND"),
    (18, "CAN2_L_CAM"),
]

# Konik / Comma v1 (Gen1) 26-Pin Molex 501646-2600 Pinout (v1/open_pinout.sch.pdf + v1/Subaru_D_Harness.sch.pdf)
MOLEX_26P_PINS: list[tuple[int, str]] = [
    (1, "CAR_GND"),
    (2, "CAR_IGN"),
    (3, "LOOP_BUS0_A"),
    (4, "CAN0_H_CAR"),
    (5, "LOOP_BUS0_B"),
    (6, "CAN0_L_CAR"),
    (7, "PT4_CAR"),
    (8, "CAN1_H_CAR"),
    (9, "PT3_CAR"),
    (10, "CAN1_L_CAR"),
    (11, "PT2_CRG_CAR"),
    (12, "CAR_12VIN"),
    (13, "PT1_CAR"),
    (14, "CAM_12VIN"),
    (15, "PT1_CAM"),
    (16, "CAM_IGN"),
    (17, "PT2_CRG_CAM"),
    (18, "CAN1_H_CAM"),
    (19, "PT3_CAM"),
    (20, "CAN1_L_CAM"),
    (21, "PT4_CAM"),
    (22, "CAN2_H_CAM"),
    (23, "LOOP_BUS2_A"),
    (24, "CAN2_L_CAM"),
    (25, "LOOP_BUS2_B"),
    (26, "CAM_GND"),
]


def interposer_pins() -> list[tuple[int, str, str]]:
    """(symbol pin number, text, function) for J1 and J2. The pin map and the wire names (the text on
    the board) are from generate_board.py."""
    pins = {c.ref: c.pins for c in COMPONENTS if c.ref in ("J1", "J2")}
    # J2 has two CRG pins: the first one is for the wheel side, the second one for the EyeSight side
    crg = iter(("CRG_WHL", "CRG_ES"))
    out = []
    for ref in ("J1", "J2"):
        for pad, net in sorted(pins[ref].items(), key=lambda p: int(p[0])):
            name = next(crg) if net == "CRG" else net
            out.append((len(out) + 1, f"{ref}.{pad} {WIRE_NAMES[net]} ({name})", name))
    return out


# Interposer function -> side of the interposer (car = vehicle and wheel, cam = EyeSight) and Rf21 pin.
# Source: HARNESS_SOURCES.md.
RF21_OF_FUNCTION = {
    "+12V_IGN": ("car", "9"),
    "GND": ("car", "11"),
    "CAN_H": ("car", "14"),
    "CAN_L": ("car", "2"),
    "WHL_CR_P": ("car", "19"),
    "WHL_CRM": ("car", "20"),
    "CRG_WHL": ("car", "7"),
    "ES_CR_P": ("cam", "19"),
    "ES_CRM": ("cam", "20"),
    "CRG_ES": ("cam", "7"),
}
# The same wires at the roll connector of the steering wheel
ROLL_OF_FUNCTION = {"WHL_CR_P": "11", "WHL_CRM": "12", "CRG_WHL": "4"}


def interposer_nets(
    cam: dict[str, str], car: dict[str, str], roll: dict[str, str]
) -> dict[str, str]:
    """Symbol pin number -> harness net, from the nets of the two Rf21 connectors."""
    nets = {
        function: {"cam": cam, "car": car}[side][pin]
        for function, (side, pin) in RF21_OF_FUNCTION.items()
    }
    for wheel, eyesight in (
        ("WHL_CR_P", "ES_CR_P"),
        ("WHL_CRM", "ES_CRM"),
        ("CRG_WHL", "CRG_ES"),
    ):
        if RF21_OF_FUNCTION[wheel][1] != RF21_OF_FUNCTION[eyesight][1]:
            raise ValueError(f"{wheel} and {eyesight} are not on the same Rf21 pin")
    for function, pin in ROLL_OF_FUNCTION.items():
        if nets[function] != roll[pin]:
            raise ValueError(
                f"{function}: {nets[function]} at Rf21, but {roll[pin]} at the roll connector"
            )
    return {str(num): nets[function] for num, _, function in interposer_pins()}


def make_rect_symbol(
    sym_name: str,
    ref_prefix: str,
    value: str,
    descr: str,
    datasheet: str,
    left_pins: list[tuple[int | str, str]],
    right_pins: list[tuple[int | str, str]],
    width: float = 35.56,
    pitch: float = 5.08,
) -> str:
    """Build a crisp KiCad 10 symbol block (all passive pins so schematic interconnects pass ERC cleanly)."""
    n_rows = max(len(left_pins), len(right_pins), 2)
    half_h = (n_rows + 1) * pitch / 2.0
    half_w = width / 2.0
    top_y = (n_rows - 1) * pitch / 2.0

    lines = [
        f'\t(symbol "{sym_name}" (in_bom yes) (on_board yes)',
        f'\t\t(property "Reference" "{ref_prefix}" (at {-half_w:.2f} {half_h + 1.90:.2f} 0) (effects (font (size 1.27 1.27)) (justify left)))',
        f'\t\t(property "Value" "{value}" (at {-half_w:.2f} {-half_h - 1.90:.2f} 0) (effects (font (size 1.27 1.27)) (justify left)))',
        '\t\t(property "Footprint" "" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))',
        f'\t\t(property "Datasheet" "{datasheet}" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))',
        f'\t\t(property "Description" "{descr}" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))',
        f'\t\t(symbol "{sym_name}_0_1"',
        f"\t\t\t(rectangle (start {-half_w:.2f} {half_h:.2f}) (end {half_w:.2f} {-half_h:.2f}) (stroke (width 0.254) (type default)) (fill (type background)))",
        "\t\t)",
        f'\t\t(symbol "{sym_name}_1_1"',
    ]
    for i, (pnum, pname) in enumerate(left_pins):
        py = top_y - i * pitch
        px = -half_w - 5.08
        lines.append(
            f"\t\t\t(pin passive line (at {px:.2f} {py:.2f} 0) (length 5.08) "
            f'(name "{pname}" (effects (font (size 1.02 1.02)))) '
            f'(number "{pnum}" (effects (font (size 1.02 1.02)))))'
        )
    for i, (pnum, pname) in enumerate(right_pins):
        py = top_y - i * pitch
        px = half_w + 5.08
        lines.append(
            f"\t\t\t(pin passive line (at {px:.2f} {py:.2f} 180) (length 5.08) "
            f'(name "{pname}" (effects (font (size 1.02 1.02)))) '
            f'(number "{pnum}" (effects (font (size 1.02 1.02)))))'
        )
    lines.append("\t\t)")
    lines.append("\t)")
    return "\n".join(lines)


def build_symbol_library() -> tuple[
    str,
    dict[str, tuple[list[tuple[int | str, str]], list[tuple[int | str, str]], float]],
]:
    """Generate subaru_eyesight_harness.kicad_sym and return (text, pin_layouts)."""
    rf21_left = [(p, f"{lbl}") for (p, lbl, _, _) in RF21_PINS[:12]]
    rf21_right = [(p, f"{lbl}") for (p, lbl, _, _) in RF21_PINS[12:]]

    m18_odd = [(p, n) for (p, n) in MOLEX_18P_PINS if p % 2 == 1]
    m18_even = [(p, n) for (p, n) in MOLEX_18P_PINS if p % 2 == 0]

    m26_odd = [(p, n) for (p, n) in MOLEX_26P_PINS if p % 2 == 1]
    m26_even = [(p, n) for (p, n) in MOLEX_26P_PINS if p % 2 == 0]

    sw_left = [(11, "CR+_ROLL11"), (12, "CRM_ROLL12"), (4, "CRG_ROLL4")]
    sw_right = []

    ip_left = [(num, text) for num, text, _ in interposer_pins() if text[:2] == "J1"]
    ip_right = [(num, text) for num, text, _ in interposer_pins() if text[:2] == "J2"]

    obdc_left = [
        ("A4", "VBUS_+12V"),
        ("A1", "GND"),
        ("A2", "CAN0_H"),
        ("A3", "CAN0_L"),
        ("A11", "CAN1_H"),
        ("A10", "CAN1_L"),
        ("B2", "CAN2_H"),
        ("B3", "CAN2_L"),
        ("A8", "SBU1_RELAY"),
        ("B8", "SBU2_IGN_N"),
    ]

    specs = {
        "Subaru_EyeSight_Rf21_24P_Plug": (
            "J_CAM",
            "TE_1318917-1",
            "Subaru Gen2 EyeSight 24-pin Camera Plug (TE 1318917-1, contacts 1123343-1)",
            "https://github.com/commaai/hardware/blob/master/harness/v3/Subaru_D_Harness.pdf",
            rf21_left,
            rf21_right,
            55.88,
        ),
        "Subaru_EyeSight_Rf21_24P_Cap": (
            "J_CAR",
            "TE_1376103-1",
            "Subaru Gen2 EyeSight 24-pin Vehicle Roof Cap (TE 1376103-1, contacts 1376109-1)",
            "https://github.com/commaai/hardware/blob/master/harness/v3/Subaru_D_Harness.pdf",
            rf21_left,
            rf21_right,
            55.88,
        ),
        "Comma_HarnessBox_v3_18P": (
            "J_HB",
            "Molex_501646-1800",
            "Comma v3 (Gen2) 18-pin iGrid Harness-Box Connector (Molex 501646-1800 / 501876-1840)",
            "https://github.com/commaai/hardware/blob/master/harness/v3/open_pinout.pdf",
            m18_odd,
            m18_even,
            43.18,
        ),
        "Konik_HarnessBox_v1_26P": (
            "J_HB",
            "Molex_501646-2600",
            "Konik / Comma v1 (Gen1) 26-pin iGrid Harness-Box Connector (Molex 501646-2600)",
            "https://github.com/commaai/hardware/blob/master/harness/v1/open_pinout.sch.pdf",
            m26_odd,
            m26_even,
            43.18,
        ),
        "Subaru_Steering_Cruise_Ladder": (
            "SW_WHL",
            "Cruise_Switch_Ladder",
            "Subaru Gen2 Steering Cruise Switch Cluster via Roll Conn i95/i72 (FSM s936497a10/B28B8)",
            "https://jdmfsm.info/Auto/Japan/Subaru/Legacy_Outback/2022/",
            sw_left,
            sw_right,
            40.64,
        ),
        "Interposer_PCB": (
            "MOD",
            f"Cruise_CAN_Interposer_v{BOARD_REV}",
            f"STM32G0B1RBT6 + TJA1042T/3 + HFD4/5-SR Fail-Safe MITM Interposer PCB v{BOARD_REV}",
            "README.md",
            ip_left,
            ip_right,
            48.26,
        ),
        "Comma_OBDC_HarnessBox_Port": (
            "J_OBDC",
            "OBD-C_USB-C",
            "Comma Harness Box OBD-C Port (DX07S024XJ1R1100; 12V VBUS, CAN0/1/2, SBU1/2)",
            "https://github.com/commaai/hardware/blob/master/harness/v3/Harness_Box.pdf",
            obdc_left,
            [],
            38.10,
        ),
    }

    blocks = []
    layouts = {}
    for sname, (rp, val, desc, ds, lp, rp_pins, w) in specs.items():
        blocks.append(make_rect_symbol(sname, rp, val, desc, ds, lp, rp_pins, width=w))
        layouts[sname] = (lp, rp_pins, w)

    lib_txt = (
        "(kicad_symbol_lib\n"
        "\t(version 20231120)\n"
        '\t(generator "nixpilot_generate_harnesses")\n'
        '\t(generator_version "2.1")\n' + "\n".join(blocks) + "\n)\n"
    )
    return lib_txt, layouts


def pin_world_coords(
    sx: float,
    sy: float,
    left_pins: list[tuple[int | str, str]],
    right_pins: list[tuple[int | str, str]],
    width: float,
    pitch: float = 5.08,
) -> dict[str, tuple[float, float, str]]:
    """Return {str(pin_num): (wx, wy, side)} in KiCad sheet coords (Y down)."""
    n_rows = max(len(left_pins), len(right_pins), 2)
    half_w = width / 2.0
    top_y = (n_rows - 1) * pitch / 2.0
    out: dict[str, tuple[float, float, str]] = {}
    for i, (pnum, _) in enumerate(left_pins):
        py_sym = top_y - i * pitch
        out[str(pnum)] = (sx - half_w - 5.08, sy - py_sym, "L")
    for i, (pnum, _) in enumerate(right_pins):
        py_sym = top_y - i * pitch
        out[str(pnum)] = (sx + half_w + 5.08, sy - py_sym, "R")
    return out


def emit_schematic(
    out_path: Path,
    title: str,
    rev: str,
    comments: list[str],
    lib_blocks: dict[str, str],
    layouts: dict[
        str, tuple[list[tuple[int | str, str]], list[tuple[int | str, str]], float]
    ],
    instances: list[tuple[str, str, str, float, float, dict[str, str]]],
    notes: list[tuple[str, float, float, float]],
    paper: str = "A2",
) -> None:
    """Emit a self-contained, ERC-clean KiCad 10 schematic with embedded library symbols."""
    # Sanity check: verify every net name appears on >= 2 pins (catches typos / orphan labels!)
    net_counts: dict[str, list[str]] = {}
    for ref, _, _, _, _, pin_nets in instances:
        for pnum, net in pin_nets.items():
            if net:
                net_counts.setdefault(net, []).append(f"{ref}.{pnum}")
    orphans = {n: ps for n, ps in net_counts.items() if len(ps) < 2}
    if orphans:
        raise RuntimeError(f"Orphan single-pin nets in {out_path.name}: {orphans}")

    used_syms = sorted({sym for (_, sym, _, _, _, _) in instances})
    lines = [
        "(kicad_sch",
        "\t(version 20231120)",
        '\t(generator "nixpilot_generate_harnesses")',
        '\t(generator_version "2.1")',
        f'\t(uuid "{uid(out_path.name)}")',
        f'\t(paper "{paper}")',
        "\t(title_block",
        f'\t\t(title "{title}")',
        '\t\t(date "2026-12-30")',
        f'\t\t(rev "{rev}")',
        '\t\t(company "openpilot-nix / nixpilot — Verified Harness Ref")',
    ]
    for ci, ctxt in enumerate(comments, 1):
        lines.append(f'\t\t(comment {ci} "{ctxt}")')
    lines.append("\t)")
    lines.append("\t(lib_symbols")
    for sname in used_syms:
        blk = lib_blocks[sname].replace(
            f'(symbol "{sname}"', f'(symbol "subaru_harness:{sname}"', 1
        )
        lines.append("\t" + blk.replace("\n", "\n\t"))
    lines.append("\t)")

    for ref, sname, val, sx, sy, pin_nets in instances:
        lp, rp, w = layouts[sname]
        n_rows = max(len(lp), len(rp), 2)
        half_h = (n_rows + 1) * 5.08 / 2.0
        pcoords = pin_world_coords(sx, sy, lp, rp, w)

        lines.append(
            f'\t(symbol (lib_id "subaru_harness:{sname}") (at {sx:.2f} {sy:.2f} 0) (unit 1) '
            f"(in_bom yes) (on_board no) (dnp no)"
        )
        lines.append(f'\t\t(uuid "{uid(out_path.name + "_sym_" + ref)}")')
        lines.append(
            f'\t\t(property "Reference" "{ref}" (at {sx - w / 2:.2f} {sy - half_h - 1.90:.2f} 0) (effects (font (size 1.5 1.5)) (justify left)))'
        )
        lines.append(
            f'\t\t(property "Value" "{val}" (at {sx - w / 2:.2f} {sy + half_h + 2.54:.2f} 0) (effects (font (size 1.3 1.3)) (justify left)))'
        )
        lines.append(
            f'\t\t(property "Footprint" "" (at {sx:.2f} {sy:.2f} 0) (effects (font (size 1.0 1.0)) hide))'
        )
        lines.append(
            f'\t\t(property "Datasheet" "" (at {sx:.2f} {sy:.2f} 0) (effects (font (size 1.0 1.0)) hide))'
        )
        for pnum in pcoords:
            lines.append(
                f'\t\t(pin "{pnum}" (uuid "{uid(f"{out_path.name}_pin_{ref}_{pnum}")}"))'
            )
        lines.append("\t)")

        for pnum, (wx, wy, side) in pcoords.items():
            net = pin_nets.get(pnum, "")
            if net:
                # Outward wire stub + outward global_label:
                # KiCad global_label: ang=180 extends LEFT (anchor on right); ang=0 extends RIGHT (anchor on left).
                # Wait: verified visually from KiCad 10 render:
                #   side=="L" -> wire goes left (-5.08), label needs box going LEFT -> ang=0, justify right!
                #   side=="R" -> wire goes right (+5.08), label needs box going RIGHT -> ang=180, justify left!
                if side == "L":
                    dx = -5.08
                    ang = 0
                    just = "right"
                else:
                    dx = 5.08
                    ang = 180
                    just = "left"
                lines.append(
                    f"\t(wire (pts (xy {wx:.2f} {wy:.2f}) (xy {wx + dx:.2f} {wy:.2f})) "
                    f'(stroke (width 0) (type default)) (uuid "{uid(f"{out_path.name}_w_{ref}_{pnum}")}"))'
                )
                lines.append(
                    f'\t(global_label "{net}" (shape passive) (at {wx + dx:.2f} {wy:.2f} {ang}) '
                    f'(effects (font (size 1.05 1.05)) (justify {just})) (uuid "{uid(f"{out_path.name}_gl_{ref}_{pnum}")}"))'
                )
            else:
                lines.append(
                    f'\t(no_connect (at {wx:.2f} {wy:.2f}) (uuid "{uid(f"{out_path.name}_nc_{ref}_{pnum}")}"))'
                )

    for ni, (txt, nx, ny, sz) in enumerate(notes):
        esc = txt.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        lines.append(
            f'\t(text "{esc}" (exclude_from_sim no) (at {nx:.2f} {ny:.2f} 0) '
            f"(effects (font (size {sz:.2f} {sz:.2f})) (justify left top)) "
            f'(uuid "{uid(f"{out_path.name}_note_{ni}")}"))'
        )

    lines.append('\t(sheet_instances (path "/" (page "1")))')
    lines.append(")")
    out_path.write_text("\n".join(lines) + "\n")
    print(f"Wrote {out_path} ({len(net_counts)} verified multi-pin nets, 0 orphans)")


def main() -> int:
    lib_txt, layouts = build_symbol_library()
    sym_path = HERE / "subaru_eyesight_harness.kicad_sym"
    sym_path.write_text(lib_txt)
    print(f"Wrote {sym_path} ({len(layouts)} documented symbols)")

    # Write project-local sym-lib-table so KiCad GUI resolves subaru_harness:* cleanly
    sym_table_path = HERE / "sym-lib-table"
    sym_table_path.write_text(
        "(sym_lib_table\n"
        "  (version 7)\n"
        '  (lib (name "subaru_harness")(type "KiCad")(uri "${KIPRJMOD}/subaru_eyesight_harness.kicad_sym")(options "")(descr "Verified Subaru Gen2 EyeSight Rf21, Comma v3, Konik v1 & Interposer symbols"))\n'
        ")\n"
    )
    print(f"Wrote {sym_table_path}")

    # Extract individual symbol blocks for embedding in standalone schematics
    lib_blocks: dict[str, str] = {}
    for sname in layouts:
        marker = f'\t(symbol "{sname}"'
        idx = lib_txt.find(marker)
        d = 0
        j = idx
        while j < len(lib_txt):
            if lib_txt[j] == "(":
                d += 1
            elif lib_txt[j] == ")":
                d -= 1
                if d == 0:
                    lib_blocks[sname] = lib_txt[idx : j + 1]
                    break
            j += 1

    # ------------------------------------------------------------------
    # Schematic 1: Variant A — Comma Subaru D (New Gen2 / v3, 18-pin Molex 501646-1800)
    # ------------------------------------------------------------------
    v3_cam_nets = {
        "1": "CAM_AS_CAN2_L",
        "2": "CAM_PU1_CAN1_L",
        "4": "PT11_BLUWHT",
        "5": "PT4_HRLY_PURP",
        "7": "CRG_PT2_WHT",
        "8": "PT1_GND_GRY",
        "9": "CAM_IGN_BRN",
        "10": "CAM_12VIN_RED",
        "11": "CAM_GND_BLK",
        "12": "PT3_HTHR_YEL",
        "13": "CAM_AS_CAN2_H",
        "14": "CAM_PU1_CAN1_H",
        "16": "PT12_GRYWHT",
        "19": "ES_CR_PLUS_PT10",
        "20": "ES_CRM_PT9",
        "21": "PT8_IG2_BRNBLK",
        "22": "PT7_GND2_REDBLK",
        "23": "PT6_BATT2_PURBRN",
        "24": "PT5_THRG_WHTBLK",
    }
    v3_car_nets = {
        "1": "CAR_AS_CAN0_L",
        "2": "CAR_PU1_CAN1_L",
        "4": "PT11_BLUWHT",
        "5": "PT4_HRLY_PURP",
        "7": "CRG_PT2_WHT",
        "8": "PT1_GND_GRY",
        "9": "CAR_IGN_BRN",
        "10": "CAR_12VIN_RED",
        "11": "CAR_GND_BLK",
        "12": "PT3_HTHR_YEL",
        "13": "CAR_AS_CAN0_H",
        "14": "CAR_PU1_CAN1_H",
        "16": "PT12_GRYWHT",
        "19": "WHL_CR_PLUS_PT10",
        "20": "WHL_CRM_PT9",
        "21": "PT8_IG2_BRNBLK",
        "22": "PT7_GND2_REDBLK",
        "23": "PT6_BATT2_PURBRN",
        "24": "PT5_THRG_WHTBLK",
    }
    v3_hb_nets = {
        "1": "CAR_GND_BLK",
        "2": "CAR_IGN_BRN",
        "3": "V3_BUS0_120R_LOOP",
        "4": "CAR_AS_CAN0_H",
        "5": "V3_BUS0_120R_LOOP",
        "6": "CAR_AS_CAN0_L",
        "7": "CAR_PU1_CAN1_L",
        "8": "CAR_PU1_CAN1_H",
        "9": "CAM_PU1_CAN1_H",
        "10": "CAR_12VIN_RED",
        "11": "CAM_PU1_CAN1_L",
        "12": "CAM_12VIN_RED",
        "14": "CAM_IGN_BRN",
        "16": "CAM_AS_CAN2_H",
        "17": "CAM_GND_BLK",
        "18": "CAM_AS_CAN2_L",
    }
    v3_sw_nets = {
        "11": "WHL_CR_PLUS_PT10",
        "12": "WHL_CRM_PT9",
        "4": "CRG_PT2_WHT",
    }
    v3_interposer_nets = interposer_nets(v3_cam_nets, v3_car_nets, v3_sw_nets)

    v3_notes = [
        (
            (
                "VARIANT A: COMMA SUBARU D HARNESS (NEW GEN2 / v3 — 18-PIN MOLEX 501646-1800)\n"
                "Verified Primary Sources:\n"
                "  1. commaai/hardware/harness/v3/Subaru_D_Harness.pdf (dated 2025-03-07)\n"
                "  2. commaai/hardware/harness/v3/open_pinout.pdf & v3/Harness_Box.pdf (Molex 501876-1840, 2x DG419LEDY-T1-GE4)\n"
                "  3. commaai/hardware Issue #18 (Subaru 2022 BT/BW FSM Rf21 pinout comparison; Pin 6 LIN empty on USDM)\n\n"
                "Connectors:\n"
                "  • Camera side (Rf21 Plug): TE Connectivity 1318917-1 (contacts 1123343-1, 24-pos 0.64mm/.025)\n"
                "  • Car side (Rf21 Cap):     TE Connectivity 1376103-1 (contacts 1376109-1, 24-pos 0.64mm/.025)\n"
                "  • Harness Box plug:        Molex 501646-1800 (iGrid 2.0mm 18-pos, contacts 501648-1000)\n"
                "  • Bus 0 termination:       40mm GREY loopback installed P3 <-> P5 (120 Ohm Bus 0 term per v3 PDF)\n"
                "  • Pass-throughs PT1-PT12:  Routed directly 1318917-1 <-> 1376103-1 (not via 18-pin box).\n\n"
                "Role in Car: Breaks (H)_A/S (Advanced Safety) CAN (Rf21 Pins 13/1) across Harness Box #1 NC relay;\n"
                "taps P/U1 CAN (Rf21 Pins 14/2) pass-through on CAN1. Inline MITM breaks PT10 (Pin 19 CR+) & PT9 (Pin 20 CRM)."
            ),
            25.4,
            22.86,
            1.8,
        ),
        (
            (
                "VERIFIED SUBARU GEN2 EYESIGHT CRUISE SWITCH LADDER & PULL-UP SPECIFICATION (Rf21 Pin 19 CR+ & Pin 20 CRM <-> Pin 7 CRG)\n"
                "Sources: Subaru FSM (jdmfsm.info / lemon-manuals.la: s936497a10, s036524a08, DTC B28B8/B28B9 Port 19 & Port 20)\n"
                "Harness continuity (DTC B28B8): Rf21 Pin 7 (CRG) <-> Roll Conn i95/i72 Pin 4 (<1R); Pin 19 (CR+) <-> Roll Pin 11; Pin 20 (CRM) <-> Roll Pin 12.\n\n"
                "Rf21 Pin 19 (CR+, PT10 Green/White) <-> Pin 7 (CRG, PT2 White) [FSM Switch Terminals 3-9]:\n"
                "  • ALL OFF (Idle): ~4,020 Ohm  | EyeSight IG-ON: 2.2 - 2.4 V  | MITM Idle: R13(3.9k)+R14(120R)=4,020R (1%)\n"
                "  • RES / +:        ~1,470 Ohm  | EyeSight IG-ON: 1.6 - 1.8 V  | Parallel R7(2.2k)+R8(120R)=2,320R -> 1,471R (Q3)\n"
                "  • DIST +:           ~680 Ohm  | EyeSight IG-ON: 1.1 - 1.2 V  | Parallel R17(820R)                ->   681R (Q5)\n"
                "  • SET / -:          ~250 Ohm  | EyeSight IG-ON: 0.5 - 0.6 V  | Parallel R9(220R)+R10(47R)=267R   ->   250R (Q4)\n"
                "  • DIST -:             <1 Ohm  | EyeSight IG-ON: 0.0 - 0.1 V  | Direct MOSFET Ron ~0.03R          ->  <0.1R (Q6)\n\n"
                "Rf21 Pin 20 (CRM, PT9 Purple/White) <-> Pin 7 (CRG, PT2 White) [FSM Switch Terminals 4-9]:\n"
                "  • MAIN: <1 Ohm (Q7 direct); LKAS: ~680 Ohm (Q8 + R18 820R). Idle: ~4,020 Ohm (2023 Ascent FSM). Measure the vehicle before MITM on CRM.\n"
                "  • PULL-UP ARCHITECTURE: In Stock/Bypass (K1 off), EyeSight supplies its own internal pull-up (approx. 2.9V Thevenin / 1.1kR; NO external pull-up!).\n"
                "    In Active MITM (K1 on), wheel is isolated from EyeSight; Interposer R11/R12 (1kR to +3V3) bias the wheel ladder for the ratiometric ADC."
            ),
            25.4,
            295.0,
            1.65,
        ),
    ]

    emit_schematic(
        HERE / "harness_comma_subaru_d_v3.kicad_sch",
        "Variant A: Comma Subaru D (Gen2 / v3 — 18P)",
        BOARD_REV,
        [
            "Source: commaai/hardware v3/Subaru_D_Harness.pdf (2025-03-07)",
            "Rf21: TE 1318917-1 & 1376103-1 | Box: Molex 501646-1800",
        ],
        lib_blocks,
        layouts,
        [
            (
                "J_CAM_V3",
                "Subaru_EyeSight_Rf21_24P_Plug",
                "TE_1318917-1 (Camera)",
                91.44,
                177.80,
                v3_cam_nets,
            ),
            (
                "J_HB_V3",
                "Comma_HarnessBox_v3_18P",
                "Molex_501646-1800 (v3)",
                246.38,
                132.08,
                v3_hb_nets,
            ),
            (
                "MOD_IP",
                "Interposer_PCB",
                f"Interposer_PCB_v{BOARD_REV}",
                246.38,
                241.30,
                v3_interposer_nets,
            ),
            (
                "J_CAR_V3",
                "Subaru_EyeSight_Rf21_24P_Cap",
                "TE_1376103-1 (Vehicle)",
                401.32,
                177.80,
                v3_car_nets,
            ),
            (
                "SW_WHL",
                "Subaru_Steering_Cruise_Ladder",
                "Steering_Cruise_Ladder",
                533.40,
                228.60,
                v3_sw_nets,
            ),
        ],
        v3_notes,
        paper="A2",
    )

    # ------------------------------------------------------------------
    # Schematic 2: Variant B — Konik Subaru D (Gen1 / v1, 26-pin Molex 501646-2600 w/ 4-Pair CAN Swap!)
    # ------------------------------------------------------------------
    v1_cam_nets = {
        "1": "CAM_AS_CAN1_L",
        "2": "CAM_PU1_CAN2_L",
        "4": "PT11_BLUWHT",
        "5": "PT4_HRLY_CAM",
        "7": "CRG_PT2_CAM",
        "8": "PT1_GND_CAM",
        "9": "CAM_IGN_BRN",
        "10": "CAM_12VIN_RED",
        "11": "CAM_GND_BLK",
        "12": "PT3_HTHR_CAM",
        "13": "CAM_AS_CAN1_H",
        "14": "CAM_PU1_CAN2_H",
        "16": "PT12_GRYWHT",
        "19": "ES_CR_PLUS_PT10",
        "20": "ES_CRM_PT9",
        "21": "PT8_IG2_BRNBLK",
        "22": "PT7_GND2_REDBLK",
        "23": "PT6_BATT2_PURBRN",
        "24": "PT5_THRG_WHTBLK",
    }
    v1_car_nets = {
        "1": "CAR_AS_CAN1_L",
        "2": "CAR_PU1_CAN0_L",
        "4": "PT11_BLUWHT",
        "5": "PT4_HRLY_CAR",
        "7": "CRG_PT2_CAR",
        "8": "PT1_GND_CAR",
        "9": "CAR_IGN_BRN",
        "10": "CAR_12VIN_RED",
        "11": "CAR_GND_BLK",
        "12": "PT3_HTHR_CAR",
        "13": "CAR_AS_CAN1_H",
        "14": "CAR_PU1_CAN0_H",
        "16": "PT12_GRYWHT",
        "19": "WHL_CR_PLUS_PT10",
        "20": "WHL_CRM_PT9",
        "21": "PT8_IG2_BRNBLK",
        "22": "PT7_GND2_REDBLK",
        "23": "PT6_BATT2_PURBRN",
        "24": "PT5_THRG_WHTBLK",
    }
    # POST-SWAP 26-pin Molex 501646-2600 (mpurnell1 Step 3: 24<->20, 22<->18, 8<->4, 6<->10!)
    # Result: CAN0(4/6) & CAN2(22/24) now intercept P/U1 CAN (Rf21 14/2) across Harness Box #2 relay!
    #         CAN1(8/10 <-> 18/20) now passes (H)_A/S (Advanced Safety) CAN (Rf21 13/1) straight through!
    v1_hb_nets = {
        "1": "CAR_GND_BLK",
        "2": "CAR_IGN_BRN",
        "3": "V1_BUS0_120R_LOOP",
        "4": "CAR_PU1_CAN0_H",  # SWAPPED from Pin 8 (pos 10 <-> pos 12)
        "5": "V1_BUS0_120R_LOOP",
        "6": "CAR_PU1_CAN0_L",  # SWAPPED from Pin 10 (pos 9 <-> pos 11)
        "7": "PT4_HRLY_CAR",
        "8": "CAR_AS_CAN1_H",  # SWAPPED from Pin 4 (pos 12 <-> pos 10)
        "9": "PT3_HTHR_CAR",
        "10": "CAR_AS_CAN1_L",  # SWAPPED from Pin 6 (pos 11 <-> pos 9)
        "11": "CRG_PT2_CAR",
        "12": "CAR_12VIN_RED",
        "13": "PT1_GND_CAR",
        "14": "CAM_12VIN_RED",
        "15": "PT1_GND_CAM",
        "16": "CAM_IGN_BRN",
        "17": "CRG_PT2_CAM",
        "18": "CAM_AS_CAN1_H",  # SWAPPED from Pin 22 (pos 3 <-> pos 5)
        "19": "PT3_HTHR_CAM",
        "20": "CAM_AS_CAN1_L",  # SWAPPED from Pin 24 (pos 2 <-> pos 4)
        "21": "PT4_HRLY_CAM",
        "22": "CAM_PU1_CAN2_H",  # SWAPPED from Pin 18 (pos 5 <-> pos 3)
        "24": "CAM_PU1_CAN2_L",
        "26": "CAM_GND_BLK",
    }
    v1_sw_nets = {
        "11": "WHL_CR_PLUS_PT10",
        "12": "WHL_CRM_PT9",
        "4": "CRG_PT2_CAR",
    }
    v1_interposer_nets = interposer_nets(v1_cam_nets, v1_car_nets, v1_sw_nets)

    v1_notes = [
        (
            (
                "VARIANT B: KONIK SUBARU D HARNESS (GEN1 / v1 — 26-PIN MOLEX 501646-2600 WITH 4-PAIR CAN SWAP)\n"
                "Verified Primary Sources:\n"
                "  1. commaai/hardware/harness/v1/Subaru_D_Harness.sch.pdf (2023-04-03) & v1/open_pinout.sch.pdf (2019-11-13)\n"
                "  2. mpurnell1/sunnypilot docs/SUBARU_GEN2_INSTALL.md (Step 3 26-pin swap & Step 4 inline series order)\n"
                "  3. commaai/hardware Issue #18 (Subaru 2022 BT/BW FSM Rf21 pinout)\n\n"
                "Exact 4-Pair Swap on Molex 501646-2600 (wire side facing you, even/CAN row on top, pos 1..13 left->right = pins 26..2):\n"
                "  • Swap 1: Pin 24 (pos 2, GREEN Cam A/S CAN_L)       <-> Pin 20 (pos 4, BLUE  Cam P/U1 CAN_L)\n"
                "  • Swap 2: Pin 22 (pos 3, ORANGE Cam A/S CAN_H)      <-> Pin 18 (pos 5, BLACK/PINK Cam P/U1 CAN_H)\n"
                "  • Swap 3: Pin 8  (pos 10, BLACK/PINK Car P/U1 CAN_H)<-> Pin 4  (pos 12, ORANGE Car A/S CAN_H)\n"
                "  • Swap 4: Pin 6  (pos 11, GREEN Car A/S CAN_L)      <-> Pin 10 (pos 9, BLUE  Car P/U1 CAN_L)\n"
                "  (Note: Konik uses BLACK for CAN1_H where Comma v1 PDF shows PINK; verify continuity to Rf21 Pin 14 before swapping!)"
            ),
            25.4,
            22.86,
            1.8,
        ),
        (
            (
                "KEY DIFFERENCES: KONIK v1 (26-PIN SWAPPED) vs COMMA v3 (18-PIN STOCK)\n"
                "  1. Harness-Box Plug: Konik v1 uses 26-pin Molex 501646-2600 (4 pass-throughs PT1-PT4 go THROUGH the 26-pin box!)\n"
                "     -> Specifically, Rf21 Pin 7 (CRG, PT2 White) routes through Molex Pins 11 <-> 17 inside the v1 Harness Box!\n"
                "     -> PT5-PT12 (including Pin 19 CR+ PT10 & Pin 20 CRM PT9) loop directly between TE 1318917-1 <-> 1376103-1.\n"
                "  2. Intercepted Bus: After the 4-pair swap, Harness Box #2's NC relay breaks P/U1 CAN (Rf21 Pins 14/2) while passing\n"
                "     (H)_A/S (Advanced Safety) CAN (Rf21 Pins 13/1) straight through on CAN1 (Pins 8/10 <-> 18/20).\n"
                "  3. Verified mpurnell1 Step 4 Dual-Harness Series Order (SUBARU_GEN2_INSTALL.md):\n"
                "     Camera -> [Stock Comma v3 + Red Panda (breaks A/S)] -> [Swapped Konik v1 + comma 4 (breaks P/U1)] -> Car.\n"
                "     Interposer J1 CAN taps Car-side P/U1 CAN (comma 4 Bus 0 in mpurnell1 stack / Bus 1 in standalone v3 stack)."
            ),
            25.4,
            315.0,
            1.65,
        ),
    ]

    emit_schematic(
        HERE / "harness_konik_subaru_d_v1_swapped.kicad_sch",
        "Variant B: Konik Subaru D (Gen1 / v1 — 26P Swapped)",
        BOARD_REV,
        [
            "Source: commaai/hardware v1/Subaru_D & mpurnell1 Step 3",
            "Rf21: TE 1318917-1 & 1376103-1 | Box: Molex 501646-2600",
        ],
        lib_blocks,
        layouts,
        [
            (
                "J_CAM_V1",
                "Subaru_EyeSight_Rf21_24P_Plug",
                "TE_1318917-1 (Camera)",
                91.44,
                185.42,
                v1_cam_nets,
            ),
            (
                "J_HB_V1",
                "Konik_HarnessBox_v1_26P",
                "Molex_501646-2600 (SWAP)",
                246.38,
                139.70,
                v1_hb_nets,
            ),
            (
                "MOD_IP",
                "Interposer_PCB",
                f"Interposer_PCB_v{BOARD_REV}",
                246.38,
                266.70,
                v1_interposer_nets,
            ),
            (
                "J_CAR_V1",
                "Subaru_EyeSight_Rf21_24P_Cap",
                "TE_1376103-1 (Vehicle)",
                401.32,
                185.42,
                v1_car_nets,
            ),
            (
                "SW_WHL",
                "Subaru_Steering_Cruise_Ladder",
                "Steering_Cruise_Ladder",
                533.40,
                236.22,
                v1_sw_nets,
            ),
        ],
        v1_notes,
        paper="A2",
    )

    # ------------------------------------------------------------------
    # Schematic 3: Complete End-to-End Dual-Bus System Architecture (mpurnell1 Verified Series Order!)
    # Order: [EyeSight Camera TE 1318917-1]
    #     -> [Stock Comma v3 18P + Red Panda (breaks A/S (Advanced Safety) CAN 13/1; passes P/U1 14/2)]
    #     -> [Swapped Konik v1 26P + comma 4 (breaks P/U1 CAN 14/2; passes Car A/S 13/1 on Bus 1)]
    #     -> [Interposer PCB inline on CR+/CRM/CRG; CAN tapped to Car P/U1 CAN]
    #     -> [Vehicle Roof Cap TE 1376103-1 + Steering Wheel Cruise Switch Ladder]
    # ------------------------------------------------------------------
    sys_cam_nets = {
        "1": "CAM_AS_CAN_L",
        "2": "CAM_PU1_CAN_L",
        "4": "PT11_DIRECT",
        "5": "PT4_HRLY_CAM",
        "7": "CRG_ES",
        "8": "PT1_GND_CAM",
        "9": "IGN_12V",
        "10": "BATT_12V",
        "11": "GND",
        "12": "PT3_HTHR_CAM",
        "13": "CAM_AS_CAN_H",
        "14": "CAM_PU1_CAN_H",
        "16": "PT12_DIRECT",
        "19": "ES_CR_PLUS",
        "20": "ES_CRM",
        "21": "PT8_IG2_DIRECT",
        "22": "PT7_GND2_DIRECT",
        "23": "PT6_BATT2_DIRECT",
        "24": "PT5_THRG_DIRECT",
    }
    # Nearest Camera: Stock Comma v3 (18-pin) -> Red Panda (OBD-C)
    # Relay breaks A/S (Advanced Safety) CAN (CAM_AS <-> MID_AS); CAN1 passes P/U1 straight through (CAM_PU1 <-> MID_PU1)
    sys_hb_v3_nets = {
        "1": "GND",
        "2": "IGN_12V",
        "3": "V3_BUS0_120R",
        "4": "MID_AS_CAN_H",
        "5": "V3_BUS0_120R",
        "6": "MID_AS_CAN_L",
        "7": "MID_PU1_CAN_L",
        "8": "MID_PU1_CAN_H",
        "9": "CAM_PU1_CAN_H",
        "10": "BATT_12V",
        "11": "CAM_PU1_CAN_L",
        "12": "BATT_12V",
        "14": "IGN_12V",
        "16": "CAM_AS_CAN_H",
        "17": "GND",
        "18": "CAM_AS_CAN_L",
    }
    # Nearest Car: Swapped Konik v1 (26-pin) -> comma 4 (Port 1 OBD-C)
    # Relay breaks P/U1 CAN (MID_PU1 <-> CAR_PU1); CAN1 passes Car A/S (MID_AS <-> CAR_AS, linking comma Bus 1 <-> Red Panda Bus 0!)
    # Also routes PT1-PT4 (including CRG!) through the 26-pin Molex box!
    sys_hb_v1_nets = {
        "1": "GND",
        "2": "IGN_12V",
        "3": "V1_BUS0_120R",
        "4": "CAR_PU1_CAN_H",
        "5": "V1_BUS0_120R",
        "6": "CAR_PU1_CAN_L",
        "7": "PT4_HRLY_CAR",
        "8": "CAR_AS_CAN_H",
        "9": "PT3_HTHR_CAR",
        "10": "CAR_AS_CAN_L",
        "11": "CRG_WHL",
        "12": "BATT_12V",
        "13": "PT1_GND_CAR",
        "14": "BATT_12V",
        "15": "PT1_GND_CAM",
        "16": "IGN_12V",
        "17": "CRG_ES",
        "18": "MID_AS_CAN_H",
        "19": "PT3_HTHR_CAM",
        "20": "MID_AS_CAN_L",
        "21": "PT4_HRLY_CAM",
        "22": "MID_PU1_CAN_H",
        "24": "MID_PU1_CAN_L",
        "26": "GND",
    }
    sys_car_nets = {
        "1": "CAR_AS_CAN_L",
        "2": "CAR_PU1_CAN_L",
        "4": "PT11_DIRECT",
        "5": "PT4_HRLY_CAR",
        "7": "CRG_WHL",
        "8": "PT1_GND_CAR",
        "9": "IGN_12V",
        "10": "BATT_12V",
        "11": "GND",
        "12": "PT3_HTHR_CAR",
        "13": "CAR_AS_CAN_H",
        "14": "CAR_PU1_CAN_H",
        "16": "PT12_DIRECT",
        "19": "WHL_CR_PLUS",
        "20": "WHL_CRM",
        "21": "PT8_IG2_DIRECT",
        "22": "PT7_GND2_DIRECT",
        "23": "PT6_BATT2_DIRECT",
        "24": "PT5_THRG_DIRECT",
    }
    sys_sw_nets = {
        "11": "WHL_CR_PLUS",
        "12": "WHL_CRM",
        "4": "CRG_WHL",
    }
    sys_ip_nets = interposer_nets(sys_cam_nets, sys_car_nets, sys_sw_nets)

    sys_notes = [
        (
            (
                "END-TO-END DUAL-BUS SYSTEM ARCHITECTURE: SUBARU ASCENT 2023 (EYESIGHT GEN2 Rf21 — VERIFIED mpurnell1 ORDER)\n"
                "Verified Series Stack (mpurnell1/sunnypilot docs/SUBARU_GEN2_INSTALL.md Step 4):\n"
                "  [EyeSight Camera TE 1318917-1] -> [Stock Comma v3 18P + Red Panda (OBD-C)] -> [Swapped Konik v1 26P + comma 4 (Port 1 OBD-C)]\n"
                f"                                 -> [Cruise Switch Interposer PCB v{BOARD_REV} (Inline MITM on CR+/CRM/CRG)] -> [Vehicle Cap TE 1376103-1]\n\n"
                "Why This Exact Series Order Is Mandatory for mpurnell1 Red Panda Bridge Firmware:\n"
                "  • (H)_A/S (Advanced Safety) CAN (Rf21 13/1): Broken by Comma v3 + Red Panda (CAM_AS <-> MID_AS); passed via Konik v1 CAN1 (MID_AS <-> CAR_AS)\n"
                "    so comma 4 Bus 1 talks directly to Red Panda Bus 0 on the shared A/S Car-side segment (keeps steering bridged!).\n"
                "  • P/U1 ACC/Long CAN   (Rf21 14/2): Passed via Comma v3 CAN1 (CAM_PU1 <-> MID_PU1); broken by Swapped Konik v1 + comma 4 (Bus 2 <-> Bus 0).\n"
                f"    Interposer PCB v{BOARD_REV} taps CAR_PU1_CAN (comma 4 Bus 0) and sits inline on Rf21 Pins 19 (CR+), 20 (CRM), and 7 (CRG) via the NC contacts of relay K1."
            ),
            25.4,
            22.86,
            1.65,
        ),
        (
            (
                "STEERING WHEEL CRUISE SWITCH PINOUT & PULL-UP SUMMARY (Subaru FSM s936497a10 / s036524a08 / DTC B28B8-B28B9)\n"
                "  • Rf21 Pin 19 (CR+, PT10 Grn/Wht) <-> Roll Conn Pin 11 <-> Switch Term 3 | Rf21 Pin 7 (CRG, PT2 Wht) <-> Roll Pin 4 <-> Switch Term 9\n"
                "  • Rf21 Pin 20 (CRM, PT9 Pur/Wht)  <-> Roll Conn Pin 12 <-> Switch Term 4 | PT1-PT4 (incl. CRG) pass through Konik 26-pin Pins 17<->11!\n"
                "  • Ladder Spec (CR+ <-> CRG): Idle 4,020R (2.2-2.4V) | RES/+ 1,470R (1.6-1.8V) | DIST+ 680R (1.1-1.2V) | SET/- 250R (0.5-0.6V) | DIST- <1R (0V)\n"
                "  • Pull-Up: EyeSight provides internal pull-up (approx. 2.9V / 1.1kR) in Bypass mode (do NOT add external pull-up to ES side!).\n"
                "    In Active MITM mode (K1 energized), Interposer R11/R12 = 1 kOhm to +3V3 bias the isolated wheel for the STM32 ADC."
            ),
            25.4,
            330.0,
            1.65,
        ),
    ]

    emit_schematic(
        HERE / "system_architecture.kicad_sch",
        "Ascent 2023 Dual-Bus & Cruise Switch Architecture",
        BOARD_REV,
        [
            "Rf21 (TE 1318917-1/1376103-1) + Comma v3 + Konik v1 Swap",
            "Verified: commaai v1/v3 PDFs, #18, mpurnell1 & Subaru FSM",
        ],
        lib_blocks,
        layouts,
        [
            (
                "EYESIGHT_CAM",
                "Subaru_EyeSight_Rf21_24P_Plug",
                "TE_1318917-1 (Camera)",
                91.44,
                165.10,
                sys_cam_nets,
            ),
            (
                "HARNESS_V3",
                "Comma_HarnessBox_v3_18P",
                "Comma_v3_18P (RedPanda)",
                228.60,
                139.70,
                sys_hb_v3_nets,
            ),
            (
                "HARNESS_V1",
                "Konik_HarnessBox_v1_26P",
                "Konik_v1_26P (comma 4)",
                365.76,
                154.94,
                sys_hb_v1_nets,
            ),
            (
                "VEHICLE_ROOF",
                "Subaru_EyeSight_Rf21_24P_Cap",
                "TE_1376103-1 (Vehicle)",
                502.92,
                165.10,
                sys_car_nets,
            ),
            (
                "INTERPOSER",
                "Interposer_PCB",
                f"Interposer_PCB_v{BOARD_REV}",
                228.60,
                279.40,
                sys_ip_nets,
            ),
            (
                "STEERING_SW",
                "Subaru_Steering_Cruise_Ladder",
                "Wheel_Cruise_Ladder",
                381.00,
                279.40,
                sys_sw_nets,
            ),
        ],
        sys_notes,
        paper="A2",
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
