#!/usr/bin/env python3
"""Draw the KiCad schematic from the part list of generate_board.py, with the symbols of the KiCad
libraries. generate_board.py calls this file.

This file does not examine the schematic. build.sh does that with kicad-cli: ERC, and DRC with
--schematic-parity, which compares the schematic with the board."""

from __future__ import annotations

import math
import sys
from pathlib import Path

from kipy import KiCad
from kipy.common_types import PageSettings, Rectangle, TitleBlockInfo
from kipy.geometry import Vector2
from kipy.proto.common.types.base_types_pb2 import DocumentType, PageSize
from kipy.proto.common.types.enums_pb2 import (
    HorizontalAlignment,
    StrokeLineStyle,
)
from kipy.proto.schematic.schematic_types_pb2 import (
    SchematicLabelShape,
    SchematicLabelSpinStyle,
    SchematicPinOrientation,
    SchematicSymbolOrientation,
)
from kipy.schematic_types import (
    GlobalLabel,
    NoConnectMarker,
    SchematicField,
    SchematicGraphicShape,
    SchematicItem,
    SchematicSymbol,
    SchematicSymbolInstance,
    SchematicText,
)
from kipy.util.units import from_mm, to_mm

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_board as gb
from kicad_session import mm, with_id


def symbol_name(c: gb.Comp) -> str:
    """The KiCad library symbol of a part."""
    ref = c.ref
    if ref == "U10":
        return "MCU_ST_STM32G0:STM32G0B1RBTx"
    if ref == "U7":
        return "Interface_CAN_LIN:TJA1042T-3"
    if ref == "U8":
        return "Regulator_Switching:LMR16006YQ"
    if ref == "U9":
        return "Regulator_Linear:XC6206PxxxMR"
    if ref == "K1":
        return "Relay:FINDER-30.22"
    if ref.startswith("Q"):
        return "Transistor_FET:AO3400A"
    if ref == "F1":
        return "Device:Polyfuse"
    if ref == "D7":
        return "Power_Protection:NUP2105L"
    if ref in ("D1", "D3", "D4", "D5"):
        return "Device:D_Schottky"
    if ref == "D2":
        return "Device:D_Zener"  # the TVS conducts in one direction only
    if ref == "D6":
        return "Device:D"
    if ref in ("LED1", "LED2"):
        return "Device:LED"
    if ref == "C1":
        return "Device:C_Polarized"
    if ref.startswith("C"):
        return "Device:C"
    if ref.startswith("R"):
        return "Device:R"
    if ref == "L1":
        return "Device:L"
    if ref == "X1":
        return "Device:Crystal_GND24"
    if ref in ("SW1", "SW2"):
        return "Switch:SW_Push"
    if ref == "J3":
        return "Connector:USB_C_Receptacle_USB2.0_16P"
    if ref.startswith("TP"):
        return "Connector:TestPoint"
    if ref == "J1":
        return "Connector_Generic:Conn_01x04"
    if ref == "J2":
        return "Connector_Generic:Conn_01x06"
    if ref == "JP1":
        return "Connector_Generic:Conn_01x02"
    if ref == "NT1":
        return "Device:NetTie_2"
    if ref.startswith("H"):
        return "Mechanical:MountingHole_Pad"
    raise ValueError(f"No official KiCad symbol mapped for {ref} ({c.value})")


# Width and height (mm) of the schematic page, and the height of the title block
PAPER = (515.0, 297.0)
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

# Rails that come from a connector or through a diode: the flag tells ERC that they have a source
POWER_FLAGS = ["GND", "+12V_IGN", "+12V_PROT", "+5V", "USB_VBUS"]

# Direction of the label at a pin: away from the symbol. A pin "to the right" starts at the left side.
LABEL_SPIN = {
    SchematicPinOrientation.SPO_RIGHT: SchematicLabelSpinStyle.SLSS_LEFT,
    SchematicPinOrientation.SPO_LEFT: SchematicLabelSpinStyle.SLSS_RIGHT,
    SchematicPinOrientation.SPO_UP: SchematicLabelSpinStyle.SLSS_BOTTOM,
    SchematicPinOrientation.SPO_DOWN: SchematicLabelSpinStyle.SLSS_UP,
}

Box = tuple[float, float, float, float]


def body_box(symbol: SchematicSymbol) -> Box:
    """Left, right, top and bottom of the drawing of a symbol, in mm (y points down)."""
    boxes = [
        child.item.shape.bounding_box()
        for child in symbol.items
        if isinstance(child.item, SchematicGraphicShape) and child.item.shape
    ]
    xs = [0, *(x for b in boxes for x in (b.pos.x, b.pos.x + b.size.x))]
    ys = [0, *(y for b in boxes for y in (b.pos.y, b.pos.y + b.size.y))]
    return to_mm(min(xs)), to_mm(max(xs)), to_mm(min(ys)), to_mm(max(ys))


def pack_block(
    comps: list[tuple[gb.Comp, SchematicSymbol]], max_width: float
) -> tuple[dict[str, tuple[float, float, float, float]], float, float]:
    """Put the symbols of one block in rows, in the given order, with space for the net labels.
    Return ref -> (x, y, y of the reference text, y of the value text), and the block size."""
    grid, text_h, gap = 1.27, 3.0, 2.54

    def snap(v: float) -> float:
        return math.ceil(v / grid) * grid

    result = {}
    x, y, row_h, width = gap, 7.62, 0.0, 0.0  # space for the title
    for c, symbol in comps:
        box = body_box(symbol)
        half_text = max(len(c.value), len(c.ref)) * 0.7
        left, right = max(half_text, 1 - box[0]), max(half_text, 1 + box[1])
        top, bottom = max(3.0, -box[2]), max(3.0, box[3])
        for pin in symbol.pins:
            px, py = to_mm(pin.position.x), to_mm(pin.position.y)
            spin = LABEL_SPIN[pin.orientation]
            space = dict.fromkeys(LABEL_SPIN.values(), 1.0)
            space[spin] = len(c.pins.get(pin.number, "")) * 0.75 + 2.5
            left = max(left, space[SchematicLabelSpinStyle.SLSS_LEFT] - px)
            right = max(right, space[SchematicLabelSpinStyle.SLSS_RIGHT] + px)
            top = max(top, space[SchematicLabelSpinStyle.SLSS_UP] - py)
            bottom = max(bottom, space[SchematicLabelSpinStyle.SLSS_BOTTOM] + py)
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
    comps: dict[str, tuple[gb.Comp, SchematicSymbol]],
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
        limit = PAPER[1] - margin - (TITLE_H if x + max_width > PAPER[0] - 110 else 0)
        if y + height > limit or x + max_width > PAPER[0] - margin:
            raise RuntimeError(
                f"No space for {title!r}: {y + height:.0f} > {limit:.0f} mm"
            )
        gx, gy = round(x / 1.27) * 1.27, round(y / 1.27) * 1.27
        for ref, (sx, sy, t1, t2) in inside.items():
            positions[ref] = (gx + sx, gy + sy, gy + t1, gy + t2)
        frames.append((title, gx, gy, max_width, height))
        bottom[column] = gy + height + gap
    return positions, frames


def text(
    field: SchematicField, value: str, x: float, y: float, shown: bool = True
) -> None:
    field.text.value = value
    field.text.position = mm(x, y)
    field.text.attributes.size = mm(1.27, 1.27)
    field.text.attributes.angle = 0
    field.text.attributes.horizontal_alignment = HorizontalAlignment.HA_CENTER
    field.visible = shown


def symbol_at(
    symbol: SchematicSymbol, seed: str, x: float, y: float
) -> SchematicSymbolInstance:
    instance = with_id(SchematicSymbolInstance(), seed)
    instance.definition = symbol
    instance.position = mm(x, y)
    instance.transform.orientation = SchematicSymbolOrientation.SSO_0
    instance.unit = 1
    for name in ("reference", "value", "footprint", "datasheet", "description"):
        setattr(instance, f"{name}_field", getattr(symbol, f"{name}_field"))
    return instance


def label_at(
    net: str, seed: str, position: Vector2, spin: SchematicLabelSpinStyle.ValueType
) -> GlobalLabel:
    label = with_id(GlobalLabel(), seed)
    label.position = position
    label.text.value = net
    label.text.attributes.size = mm(0.8, 0.8)
    label.spin_style = spin
    label.shape = SchematicLabelShape.SLSH_PASSIVE
    return label


def draw_frame(
    title: str, x: float, y: float, w: float, h: float
) -> list[SchematicItem]:
    frame = with_id(SchematicGraphicShape(), "frame_" + title)
    box = Rectangle.from_coords(mm(x, y), mm(x + w, y + h))
    box.attributes.stroke.width = from_mm(0.2)
    box.attributes.stroke.style = StrokeLineStyle.SLS_DASH
    frame.shape = box
    name = with_id(SchematicText(), "title_" + title)
    name.value = title
    name.position = mm(x + 2.54, y + 3.81)
    name.text.attributes.size = mm(1.8, 1.8)
    name.text.attributes.bold = True
    name.text.attributes.horizontal_alignment = HorizontalAlignment.HA_LEFT
    return [frame, name]


def draw_part(
    c: gb.Comp, symbol: SchematicSymbol, at: tuple[float, float, float, float]
) -> list[SchematicItem]:
    """The symbol, and at each pin a label with the net name or a no-connect mark."""
    x, y, y_reference, y_value = at
    part = symbol_at(symbol, "sym_" + c.ref, x, y)
    text(part.reference_field, c.ref, x, y_reference)
    text(part.value_field, c.value, x, y_value)
    text(part.footprint_field, c.footprint, x, y, shown=False)
    part.attributes.exclude_from_bill_of_materials = c.dnp
    items: list[SchematicItem] = [part]
    for i, pin in enumerate(symbol.pins):
        seed, position = f"{c.ref}_{pin.number}_{i}", part.pin_position(pin)
        if net := c.pins.get(pin.number):
            items.append(
                label_at(net, "gl_" + seed, position, LABEL_SPIN[pin.orientation])
            )
        else:
            mark = with_id(NoConnectMarker(), "nc_" + seed)
            mark.position = position
            items.append(mark)
    return items


def draw_power_flag(
    net: str, number: int, symbol: SchematicSymbol
) -> list[SchematicItem]:
    x, y = 25.4 + number * 25.4, 20.32
    flag = symbol_at(symbol, "pf_" + net, x, y)
    text(flag.reference_field, f"#FLG{number:02}", x, y + 2, shown=False)
    text(flag.value_field, "PWR_FLAG", x, y - 3)
    return [
        flag,
        label_at(net, "pflbl_" + net, mm(x, y), SchematicLabelSpinStyle.SLSS_RIGHT),
    ]


def build_schematic(kicad: KiCad, path: Path) -> None:
    path.unlink(missing_ok=True)
    kicad.create_document(str(path), DocumentType.DOCTYPE_SCHEMATIC)
    sheet = kicad.get_schematic()
    names = {c.ref: symbol_name(c) for c in gb.COMPONENTS}
    symbols = kicad.get_library_symbol(sorted({*names.values(), "power:PWR_FLAG"}))

    page = PageSettings()
    page.page_size = PageSize.PS_USER
    page.user_page_size = mm(*PAPER)
    sheet.set_page_settings(page)
    title = TitleBlockInfo()
    title.title = "Ascent 2023 cruise switch interposer"
    title.date = "2026-12-30"
    title.revision = gb.BOARD_REV
    title.company = "openpilot-nix / nixpilot"
    title.comments = {
        1: "STM32G0B1RBT6, TJA1042T/3 CAN, LMR16006X 5.36 V, XC6206 3.3 V",
        2: "Fail-Safe: Hongfa HFD4/5-SR DPDT NC Pass-Through + 6x AO3400A button MOSFETs",
    }
    sheet.set_title_block(title)

    parts = {c.ref: (c, symbols[names[c.ref]]) for c in gb.COMPONENTS}
    positions, frames = place_blocks(parts)
    items = [item for frame in frames for item in draw_frame(*frame)]
    for ref, (c, symbol) in parts.items():
        items += draw_part(c, symbol, positions[ref])
    for number, net in enumerate(POWER_FLAGS, 1):
        items += draw_power_flag(net, number, symbols["power:PWR_FLAG"])
    sheet.create_items(items)
    sheet.save()
    print(f"Wrote {path} ({len(parts)} parts, {len(symbols)} library symbols)")
