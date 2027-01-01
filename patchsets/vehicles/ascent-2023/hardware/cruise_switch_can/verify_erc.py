#!/usr/bin/env python3
"""Generate a real-symbol KiCad 10 schematic from official /nix/store/*kicad-symbols*
and run KiCad's native C++ ERC (kicad-cli sch erc) + schematic-to-PCB parity check!"""

from __future__ import annotations

import math
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_board as gb


def uid(seed: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"nixpilot.erc.{seed}"))


def find_sym_root() -> Path:
    return gb.find_kicad_dir("symbol")


def extract_symbol_block(sym_file: Path, sym_name: str) -> str:
    """Extract balanced (symbol "sym_name" ...) block from a .kicad_sym library."""
    txt = sym_file.read_text()
    marker = f'\t(symbol "{sym_name}"'
    idx = txt.find(marker)
    if idx == -1:
        raise KeyError(f'Symbol "{sym_name}" not found in {sym_file}')
    depth = 0
    j = idx
    while j < len(txt):
        if txt[j] == "(":
            depth += 1
        elif txt[j] == ")":
            depth -= 1
            if depth == 0:
                return txt[idx : j + 1]
        j += 1
    raise ValueError(f"Unbalanced parens for {sym_name}")


def resolve_symbol_flat(
    sym_root: Path, lib: str, sym_name: str
) -> tuple[str, list[tuple[str, float, float, float]]]:
    """Resolve (extends ...) into a standalone lib_symbol block named 'lib:sym_name'
    and return (block_text, list of (pin_num, pin_x, pin_y, pin_angle))."""
    sym_file = sym_root / f"{lib}.kicad_sym"
    blk = extract_symbol_block(sym_file, sym_name)
    m_ext = re.search(r'\(extends\s+"([^"]+)"\)', blk)
    if m_ext:
        parent_name = m_ext.group(1)
        # Recursively resolve parent
        parent_blk, pins = resolve_symbol_flat(sym_root, lib, parent_name)
        # Rename outer symbol header & sub-symbol prefixes from parent_name -> sym_name
        # First replace outer (symbol "lib:parent_name" -> (symbol "lib:sym_name"
        out = parent_blk.replace(
            f'(symbol "{lib}:{parent_name}"', f'(symbol "{lib}:{sym_name}"', 1
        )
        out = re.sub(
            rf'\(symbol "{re.escape(parent_name)}(_[0-9]+_[0-9]+)"',
            rf'(symbol "{sym_name}\1"',
            out,
        )
        return out, pins

    # Top-level standalone symbol: prefix outer symbol name with "lib:"
    out = blk.replace(f'(symbol "{sym_name}"', f'(symbol "{lib}:{sym_name}"', 1)
    # Extract all pin (at x y ang) and (number "...") from unit 1 / common sub-symbols
    pins: list[tuple[str, float, float, float]] = []
    # Parse balanced (pin ...) blocks
    pos = 0
    while True:
        pi = out.find("(pin ", pos)
        if pi == -1:
            break
        d = 0
        pj = pi
        while pj < len(out):
            if out[pj] == "(":
                d += 1
            elif out[pj] == ")":
                d -= 1
                if d == 0:
                    break
            pj += 1
        pblk = out[pi : pj + 1]
        pos = pj + 1
        m_at = re.search(r"\(at\s+([-0-9.]+)\s+([-0-9.]+)(?:\s+([-0-9.]+))?\)", pblk)
        m_num = re.search(r'\(number\s+"([^"]+)"', pblk)
        if m_at and m_num:
            px, py = float(m_at.group(1)), float(m_at.group(2))
            ang = float(m_at.group(3)) if m_at.group(3) else 0.0
            pins.append((m_num.group(1), px, py, ang))
    return out, pins


def map_comp_to_official_sym(c: gb.Comp) -> tuple[str, str]:
    ref = c.ref
    if ref == "U10":
        return ("MCU_ST_STM32G0", "STM32G0B1RBTx")
    if ref == "U7":
        return ("Interface_CAN_LIN", "TJA1042T-3")
    if ref == "U8":
        return ("Regulator_Switching", "LMR16006YQ")
    if ref == "U9":
        return ("Regulator_Linear", "XC6206PxxxMR")
    if ref == "K1":
        return ("Relay", "FINDER-30.22")
    if ref.startswith("Q"):
        return ("Transistor_FET", "AO3400A")
    if ref == "F1":
        return ("Device", "Polyfuse")
    if ref == "D7":
        return ("Power_Protection", "NUP2105L")
    if ref in ("D1", "D3", "D4", "D5"):
        return ("Device", "D_Schottky")
    if ref == "D2":
        return ("Device", "D_Zener")  # the TVS conducts in one direction only
    if ref == "D6":
        return ("Device", "D")
    if ref in ("LED1", "LED2"):
        return ("Device", "LED")
    if ref == "C1":
        return ("Device", "C_Polarized")
    if ref.startswith("C"):
        return ("Device", "C")
    if ref.startswith("R"):
        return ("Device", "R")
    if ref == "L1":
        return ("Device", "L")
    if ref == "X1":
        return ("Device", "Crystal_GND24")
    if ref in ("SW1", "SW2"):
        return ("Switch", "SW_Push")
    if ref == "J3":
        return ("Connector", "USB_C_Receptacle_USB2.0_16P")
    if ref.startswith("TP"):
        return ("Connector", "TestPoint")
    if ref == "J1":
        return ("Connector_Generic", "Conn_01x04")
    if ref == "J2":
        return ("Connector_Generic", "Conn_01x06")
    if ref == "JP1":
        return ("Connector_Generic", "Conn_01x02")
    if ref == "NT1":
        return ("Device", "NetTie_2")
    if ref.startswith("H"):
        return ("Mechanical", "MountingHole_Pad")
    raise ValueError(f"No official KiCad symbol mapped for {ref} ({c.value})")


# Name, width and height (mm) of the schematic page, and the height of the title block
PAPER = ("User", 515.0, 297.0)
TITLE_H = 45.0

# Function blocks of the schematic: column, title, parts. Each part must be in one block.
COLUMN_WIDTH = [172.0, 104.0, 104.0, 92.0]  # mm
BLOCKS: list[tuple[int, str, list[str]]] = [
    (
        0,
        "MCU, CLOCK, RESET, BOOT, LEDS, SWD PADS",
        ["U10", "C7", "C10", "X1", "C8", "C9", "SW2", "C15", "SW1", "R35", "R25"]
        + ["R26", "LED1", "R27", "LED2", "TP1", "TP2", "TP3", "TP4", "TP5"],
    ),
    (
        0,
        "CR+ TO EYESIGHT: IDLE, RES/+, SET/-, DIST+, DIST-, MONITOR",
        ["Q2", "R39", "R13", "R14", "Q3", "R1", "R7", "R8", "Q4", "R2", "R9", "R10"]
        + ["Q5", "R3", "R17", "Q6", "R4", "R32", "R33", "C18"],
    ),
    (
        1,
        "12 V INPUT: FUSE, CLAMP, POLARITY",
        ["J1", "F1", "D2", "D1", "C1", "C2", "C13"],
    ),
    (1, "BUCK CONVERTER 5.36 V", ["U8", "C20", "D3", "L1", "R36", "R37", "C3", "C4"]),
    (1, "+5V FROM BUCK OR USB, +3V3", ["D4", "D5", "C5", "U9", "C6"]),
    (1, "USB-C (FIRMWARE UPDATE)", ["J3", "R22", "R23"]),
    (
        2,
        "RELAY: COIL OFF = WHEEL TO EYESIGHT",
        ["J2", "K1", "Q1", "D6", "R20", "R21", "NT1"],
    ),
    (
        2,
        "CRM TO EYESIGHT: IDLE, MAIN, LKAS",
        ["Q9", "R15", "R16", "Q7", "R5", "Q8", "R6", "R18", "R40", "R41", "C21"],
    ),
    (3, "WHEEL BUTTON SENSE (COIL ON)", ["R11", "R28", "C16", "R12", "R30", "C17"]),
    (3, "P/U1 CAN", ["U7", "C14", "C19", "R34", "D7", "R24", "JP1"]),
]

SymbolPins = list[tuple[str, float, float, float]]
Box = tuple[float, float, float, float]


def body_box(symbol: str) -> Box:
    """Left, right, bottom and top of the rectangles and circles of a symbol."""
    n = r"([-\d.]+)"
    xs, ys = [0.0], [0.0]
    for m in re.finditer(rf"\(rectangle\s+\(start {n} {n}\)\s+\(end {n} {n}\)", symbol):
        x1, y1, x2, y2 = map(float, m.groups())
        xs += [x1, x2]
        ys += [y1, y2]
    for m in re.finditer(rf"\(circle\s+\(center {n} {n}\)\s+\(radius {n}\)", symbol):
        cx, cy, r = map(float, m.groups())
        xs += [cx - r, cx + r]
        ys += [cy - r, cy + r]
    return min(xs), max(xs), min(ys), max(ys)


def pack_block(
    comps: list[tuple[gb.Comp, SymbolPins, Box]], max_width: float
) -> tuple[dict[str, tuple[float, float, float, float]], float, float]:
    """Put the symbols of one block in rows, in the given order, with space for the net labels.
    Return ref -> (x, y, y of the reference text, y of the value text), and the block size."""
    grid, text_h, gap = 1.27, 3.0, 2.54

    def snap(v: float) -> float:
        return math.ceil(v / grid) * grid

    result = {}
    x, y, row_h, width = gap, 7.62, 0.0, 0.0  # space for the title
    for c, pins, box in comps:
        half_text = max(len(c.value), len(c.ref)) * 0.7
        left, right = max(half_text, 1 - box[0]), max(half_text, 1 + box[1])
        top, bottom = max(3.0, box[3]), max(3.0, -box[2])
        for num, px, py, ang in pins:
            label = len(c.pins.get(num, "")) * 0.75 + 2.5
            away = (int(ang) + 180) % 360  # direction of the label
            left = max(left, -px + (label if away == 180 else 1.0))
            right = max(right, px + (label if away == 0 else 1.0))
            top = max(top, py + (label if away == 90 else 1.0))
            bottom = max(bottom, -py + (label if away == 270 else 1.0))
        top, bottom = top + text_h, bottom + text_h
        if x > gap and x + left + right > max_width:
            x, y, row_h = gap, snap(y + row_h + gap), 0.0
        sx, sy = snap(x + left), snap(y + top)
        result[c.ref] = (sx, sy, sy - top + 1.5, sy + bottom - 1.5)
        x = sx + right + gap
        width = max(width, x)
        row_h = max(row_h, sy + bottom - y)
    return result, snap(width), snap(y + row_h + gap)


def place_blocks(
    comps: dict[str, tuple[gb.Comp, SymbolPins, Box]],
) -> tuple[
    dict[str, tuple[float, float, float, float]],
    list[tuple[str, float, float, float, float]],
]:
    """Positions of all symbols on the page, and the frames: (title, x, y, width, height)."""
    listed = [ref for _, _, refs in BLOCKS for ref in refs]
    if sorted(listed) != sorted(comps):
        raise RuntimeError(
            f"BLOCKS: wrong or missing parts {set(listed) ^ set(comps) or 'two times'}"
        )
    positions, frames = {}, []
    margin, gap, top = 12.7, 2.54, 25.4
    bottom = [top] * len(COLUMN_WIDTH)
    for column, title, refs in BLOCKS:
        max_width = COLUMN_WIDTH[column]
        inside, _, height = pack_block([comps[r] for r in refs], max_width)
        x = margin + sum(COLUMN_WIDTH[:column]) + column * 5.08
        y = bottom[column]
        limit = PAPER[2] - margin - (TITLE_H if x + max_width > PAPER[1] - 110 else 0)
        if y + height > limit or x + max_width > PAPER[1] - margin:
            raise RuntimeError(
                f"No space for {title!r}: {y + height:.0f} > {limit:.0f} mm"
            )
        gx, gy = round(x / 1.27) * 1.27, round(y / 1.27) * 1.27
        for ref, (sx, sy, t1, t2) in inside.items():
            positions[ref] = (gx + sx, gy + sy, gy + t1, gy + t2)
        frames.append((title, gx, gy, max_width, height))
        bottom[column] = gy + height + gap
    return positions, frames


def build_real_erc_schematic(out_path: Path) -> None:
    sym_root = find_sym_root()

    needed_syms: dict[
        tuple[str, str], tuple[str, list[tuple[str, float, float, float]]]
    ] = {}
    for c in gb.COMPONENTS:
        key = map_comp_to_official_sym(c)
        if key not in needed_syms:
            needed_syms[key] = resolve_symbol_flat(sym_root, key[0], key[1])

    # Add power:PWR_FLAG for power rail ERC verification
    pwr_key = ("power", "PWR_FLAG")
    needed_syms[pwr_key] = resolve_symbol_flat(sym_root, "power", "PWR_FLAG")

    lines = [
        "(kicad_sch",
        "\t(version 20231120)",
        '\t(generator "nixpilot_cruise_switch_can")',
        '\t(generator_version "2.1")',
        f'\t(uuid "{uid("root")}")',
        f'\t(paper "{PAPER[0]}" {PAPER[1]:g} {PAPER[2]:g})',
        "\t(title_block",
        '\t\t(title "Ascent 2023 cruise switch interposer")',
        '\t\t(date "2026-12-30")',
        f'\t\t(rev "{gb.BOARD_REV}")',
        '\t\t(company "openpilot-nix / nixpilot")',
        '\t\t(comment 1 "STM32G0B1RBT6, TJA1042T/3 CAN, LMR16006X 5.36 V, XC6206 3.3 V")',
        '\t\t(comment 2 "Fail-Safe: Hongfa HFD4/5-SR DPDT NC Pass-Through + 6x AO3400A button MOSFETs")',
        "\t)",
        "\t(lib_symbols",
    ]
    for blk, _ in needed_syms.values():
        lines.append("\t" + blk.replace("\n", "\n\t"))
    lines.append("\t)")

    positions, frames = place_blocks(
        {
            c.ref: (c, pins, body_box(symbol))
            for c in gb.COMPONENTS
            for symbol, pins in [needed_syms[map_comp_to_official_sym(c)]]
        }
    )
    for title, fx, fy, fw, fh in frames:
        lines.append(
            f"\t(rectangle (start {fx:.2f} {fy:.2f}) (end {fx + fw:.2f} {fy + fh:.2f}) "
            f'(stroke (width 0.2) (type dash)) (fill (type none)) (uuid "{uid("frame_" + title)}"))'
        )
        lines.append(
            f'\t(text "{title}" (exclude_from_sim no) (at {fx + 2.54:.2f} {fy + 3.81:.2f} 0) '
            f'(effects (font (size 1.8 1.8) (bold yes)) (justify left)) (uuid "{uid("title_" + title)}"))'
        )
    for c in gb.COMPONENTS:
        lib, sname = map_comp_to_official_sym(c)
        _, pins = needed_syms[(lib, sname)]
        sx, sy, text_top, text_bottom = positions[c.ref]

        lib_fp = c.fp_rel.split(".pretty/")[0]
        fp_name = Path(c.fp_rel).stem
        lines.append(
            f'\t(symbol (lib_id "{lib}:{sname}") (at {sx:.2f} {sy:.2f} 0) (unit 1) '
            f"(in_bom {'no' if c.dnp else 'yes'}) (on_board yes) (dnp no)"
        )
        lines.append(f'\t\t(uuid "{uid("sym_" + c.ref)}")')
        lines.append(
            f'\t\t(property "Reference" "{c.ref}" (at {sx:.2f} {text_top:.2f} 0) (effects (font (size 1.27 1.27))))'
        )
        lines.append(
            f'\t\t(property "Value" "{c.value}" (at {sx:.2f} {text_bottom:.2f} 0) (effects (font (size 1.27 1.27))))'
        )
        lines.append(
            f'\t\t(property "Footprint" "{lib_fp}:{fp_name}" (at {sx:.2f} {sy:.2f} 0) (effects (font (size 1.0 1.0)) hide))'
        )
        lines.append(
            f'\t\t(property "Datasheet" "" (at {sx:.2f} {sy:.2f} 0) (effects (font (size 1.0 1.0)) hide))'
        )
        seen_pnums = set()
        for pnum, _, _, _ in pins:
            if pnum in seen_pnums:
                continue
            seen_pnums.add(pnum)
            lines.append(f'\t\t(pin "{pnum}" (uuid "{uid(f"pin_{c.ref}_{pnum}")}"))')
        lines.append("\t)")

        # Attach global_label (or no_connect) directly at every pin's exact world position!
        # In KiCad schematic coords, symbol local Y is UP, sheet Y is DOWN -> world (sx + px, sy - py)
        for idx_p, (pnum, px, py, ang) in enumerate(pins):
            wx = sx + px
            wy = sy - py
            net = c.pins.get(pnum, "")
            if net:
                # Place a global_label directly at the pin tip (angle pointing away from symbol)
                lbl_ang = (int(ang) + 180) % 360
                lines.append(
                    f'\t(global_label "{net}" (shape passive) (at {wx:.2f} {wy:.2f} {lbl_ang}) '
                    f"(effects (font (size 0.8 0.8)) (justify {'left' if lbl_ang in (0, 90) else 'right'})) "
                    f'(uuid "{uid(f"gl_{c.ref}_{pnum}_{idx_p}")}"))'
                )
            else:
                lines.append(
                    f'\t(no_connect (at {wx:.2f} {wy:.2f}) (uuid "{uid(f"nc_{c.ref}_{pnum}_{idx_p}")}"))'
                )

    # Add PWR_FLAG on externally-fed / diode-ORed power rails so KiCad ERC knows they are driven!
    for i_pf, pnet in enumerate(["GND", "+12V_IGN", "+12V_PROT", "+5V", "USB_VBUS"]):
        px, py = 50.8 + i_pf * 25.4, 20.32
        lines.append(
            f'\t(symbol (lib_id "power:PWR_FLAG") (at {px:.2f} {py:.2f} 0) (unit 1) (in_bom yes) (on_board yes)'
        )
        lines.append(f'\t\t(uuid "{uid("pf_" + pnet)}")')
        lines.append(
            f'\t\t(property "Reference" "#FLG0{i_pf + 1}" (at {px:.2f} {py + 2:.2f} 0) (effects (font (size 1.27 1.27)) hide))'
        )
        lines.append(
            f'\t\t(property "Value" "PWR_FLAG" (at {px:.2f} {py - 3:.2f} 0) (effects (font (size 1.27 1.27))))'
        )
        lines.append(
            f'\t\t(property "Footprint" "" (at {px:.2f} {py:.2f} 0) (effects (font (size 1.0 1.0)) hide))'
        )
        lines.append(
            f'\t\t(property "Datasheet" "" (at {px:.2f} {py:.2f} 0) (effects (font (size 1.0 1.0)) hide))'
        )
        lines.append(f'\t\t(pin "1" (uuid "{uid("pfpin_" + pnet)}"))')
        lines.append("\t)")
        lines.append(
            f'\t(global_label "{pnet}" (shape passive) (at {px:.2f} {py:.2f} 0) '
            f'(effects (font (size 0.8 0.8)) (justify left)) (uuid "{uid("pflbl_" + pnet)}"))'
        )

    lines.append('\t(sheet_instances (path "/" (page "1")))')
    lines.append(")")
    out_path.write_text("\n".join(lines) + "\n")
    print(
        f"Generated real-symbol KiCad schematic: {out_path} ({len(needed_syms)} official KiCad library symbols)"
    )


def iter_sexpr_blocks(txt: str, prefix: str):
    pos = 0
    while True:
        idx = txt.find(prefix, pos)
        if idx == -1:
            break
        d = 0
        j = idx
        while j < len(txt):
            if txt[j] == "(":
                d += 1
            elif txt[j] == ")":
                d -= 1
                if d == 0:
                    yield txt[idx : j + 1]
                    pos = j + 1
                    break
            j += 1
        else:
            break


def check_netlist_parity(erc_sch: Path, pcb_path: Path) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        net_path = Path(tmp) / "schematic.net"
        subprocess.run(
            ["kicad-cli", "sch", "export", "netlist", "--format", "kicadsexpr"]
            + ["-o", str(net_path), str(erc_sch)],
            check=True,
            capture_output=True,
            text=True,
        )
        net_txt = net_path.read_text()
    nets_section_idx = net_txt.find("\t(nets\n")
    assert nets_section_idx != -1, "Missing (nets section in KiCad netlist"
    sch_nets: dict[str, set[tuple[str, str]]] = {}
    for blk in iter_sexpr_blocks(net_txt[nets_section_idx:], "\t\t(net\n"):
        mn = re.search(r'\(name\s+"([^"]+)"\)', blk)
        if not mn:
            continue
        nname = mn.group(1).lstrip("/")
        if nname.startswith("unconnected-"):
            continue
        nodes = set(
            re.findall(
                r'\(node\s+\(ref\s+"([^"]+)"\)\s+\(pin\s+"([^"]+)"\)', blk, re.DOTALL
            )
        )
        nodes = {(r, p) for (r, p) in nodes if not r.startswith("#FLG")}
        if nodes:
            sch_nets[nname] = nodes

    pcb_txt = pcb_path.read_text()
    pcb_nets: dict[str, set[tuple[str, str]]] = {}
    for fblk in iter_sexpr_blocks(pcb_txt, "\t(footprint "):
        mref = re.search(r'\(property\s+"Reference"\s+"([^"]+)"', fblk)
        if not mref:
            continue
        ref = mref.group(1)
        for pblk in iter_sexpr_blocks(fblk, "(pad "):
            mpn = re.search(r'\(pad\s+"([^"]+)"', pblk)
            mnet = re.search(r'\(net\s+(?:\d+\s+)?"([^"]+)"\)', pblk)
            if mpn and mnet and mnet.group(1):
                pcb_nets.setdefault(mnet.group(1), set()).add((ref, mpn.group(1)))

    mism = 0
    all_n = sorted(set(sch_nets) | set(pcb_nets))
    assert len(all_n) >= 60, f"Expected >= 60 nets, parsed only {len(all_n)}"
    for n in all_n:
        s = sch_nets.get(n, set())
        p = pcb_nets.get(n, set())
        if s != p:
            print(
                f"  [FAIL] Net {n}: sch-only={sorted(s - p)}, pcb-only={sorted(p - s)}"
            )
            mism += 1
    print(
        f"Schematic-to-PCB Netlist Parity ({len(all_n)} nets, {sum(len(v) for v in sch_nets.values())} pin connections): {mism} mismatches"
    )
    return mism


def main() -> int:
    erc_sch = HERE / "cruise_switch_can.kicad_sch"
    erc_rpt = HERE / "manufacturing" / "erc_report.txt"
    build_real_erc_schematic(erc_sch)
    # Save in the file format of the installed KiCad, so that the checks use the final file
    subprocess.run(
        ["kicad-cli", "sch", "upgrade", "--force", str(erc_sch)],
        check=True,
        capture_output=True,
        text=True,
    )

    print("\n=== Running KiCad 10 Native C++ ERC (kicad-cli sch erc) ===")
    subprocess.run(
        ["kicad-cli", "sch", "erc", "--severity-all", "-o", str(erc_rpt), str(erc_sch)],
        check=False,
        capture_output=True,
        text=True,
    )
    rpt = erc_rpt.read_text()
    non_lib = [
        ln
        for ln in rpt.splitlines()
        if ln.startswith("[")
        and "lib_symbol_issues" not in ln
        and "footprint_link_issues" not in ln
        and "lib_symbol_mismatch" not in ln  # kicad_libs.py check examines these
    ]
    print(f"ERC non-library electrical issues: {len(non_lib)}")
    for ln in non_lib:
        print(" ", ln)
    for ln in rpt.splitlines():
        if "ERC messages:" in ln:
            print(ln.strip())

    print("\n=== Running Real-Symbol Schematic vs .kicad_pcb Netlist Parity ===")
    mism = check_netlist_parity(erc_sch, HERE / "cruise_switch_can.kicad_pcb")
    return 1 if (non_lib or mism) else 0


if __name__ == "__main__":
    raise SystemExit(main())
