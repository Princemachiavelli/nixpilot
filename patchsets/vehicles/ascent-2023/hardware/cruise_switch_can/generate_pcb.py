"""Draw the PCB with the Python interface of KiCad (kicad-python). generate_board.py uses this file and
has the parts, the nets, the placement and the tracks."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TypeVar

import generate_board as gb
from generate_board import BOARD_H, BOARD_W, LAYOUT, uid
from kicad_session import mm, with_id
from kipy import KiCad
from kipy.annotation import ForwardAnnotationSettings
from kipy.board import Board
from kipy.board_types import (
    BoardCircle,
    BoardItem,
    BoardLayer,
    BoardPolygon,
    BoardRectangle,
    BoardText,
    Footprint3DModel,
    FootprintInstance,
    Pad,
    PadStackLayer,
    Track,
    Via,
    Zone,
)
from kipy.common_types import TitleBlockInfo
from kipy.geometry import Angle, PolygonWithHoles, PolyLineNode, Vector3D
from kipy.proto.board.board_types_pb2 import (
    PadStackShape,
    PadStackType,
    PadType,
    ZoneType,
)
from kipy.proto.common.commands.editor_commands_pb2 import SetPageSettings
from kipy.proto.common.types import base_types_pb2
from kipy.proto.common.types.base_types_pb2 import DocumentType, PageSize
from kipy.proto.common.types.enums_pb2 import HorizontalAlignment, VerticalAlignment
from kipy.util.board_layer import layer_from_canonical_name
from kipy.util.units import from_mm, to_mm
from kipy.wrapper import Item

# M3 screw holes [x, y]: not plated, no copper on any layer below the screw head or the post
HOLES = LAYOUT["holes"]
HOLE_DRILL, HOLE_KEEPOUT = 3.2, 6.4  # diameters in mm
# Polygons of the logo on the top silkscreen. make_logo.py writes this file.
LOGO = json.loads((gb.OUT_DIR / "logo.json").read_text())
COPPER = [
    BoardLayer.BL_F_Cu,
    BoardLayer.BL_In1_Cu,
    BoardLayer.BL_In2_Cu,
    BoardLayer.BL_B_Cu,
]
# The other layers of the board
LAYERS = [
    layer_from_canonical_name(f"{side}.{name}")
    for name in ("Adhes", "Paste", "SilkS", "Mask", "CrtYd", "Fab")
    for side in ("F", "B")
] + [
    BoardLayer.BL_Edge_Cuts,
    BoardLayer.BL_Margin,
    BoardLayer.BL_Dwgs_User,
    BoardLayer.BL_Cmts_User,
]
# The KiCad library has no 3D model for these parts: 3d/make_models.py makes a simple one
MODELS_3D = {"J1", "J2", "J3", "L1"}


# Silkscreen text: height, width, line width (mm). JLCPCB minimum: 1.0 mm high, 0.15 mm line.
SMALL_TEXT = (1.0, 0.8, 0.15)


def back_labels() -> list[tuple[str, float, float, float, float, float]]:
    """Pin names of J1 and J2, SWD pads and a summary, for the bottom silkscreen:
    text, x, y, height, width, line width."""
    labels = []
    comps = {c.ref: c for c in gb.COMPONENTS}
    names = gb.WIRE_NAMES
    for ref in ("J1", "J2"):
        pads = [
            p
            for p in gb.parse_footprint_pads(comps[ref])[1]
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
    for c in gb.COMPONENTS:
        if c.ref.startswith("TP"):
            name = {"SWCLK_BOOT0": "CLK", "SWDIO": "DIO", "NRST": "RST", "+3V3": "3V3"}
            labels.append((name.get(c.value, c.value), c.x, c.y - 1.7, *SMALL_TEXT))
    return labels + [
        (t.format(rev=gb.BOARD_REV), *at) for t, *at in LAYOUT["back_text"]
    ]


AnyItem = TypeVar("AnyItem", bound=BoardItem)


def on_net(item: AnyItem, net: str) -> AnyItem:
    item.proto.net.name = net
    return item


def outline(points: Iterable[tuple[float, float]]) -> PolygonWithHoles:
    polygon = PolygonWithHoles()
    for x, y in points:
        polygon.outline.append(PolyLineNode.from_point(mm(x, y)))
    polygon.outline.closed = True
    return polygon


def rectangle(x1: float, y1: float, x2: float, y2: float) -> PolygonWithHoles:
    return outline([(x1, y1), (x2, y1), (x2, y2), (x1, y2)])


def draw_edge() -> BoardItem:
    edge = with_id(BoardRectangle(), "edge")
    edge.layer = BoardLayer.BL_Edge_Cuts
    edge.top_left, edge.bottom_right = mm(0, 0), mm(BOARD_W, BOARD_H)
    edge.attributes.stroke.width = from_mm(0.15)
    return edge


def draw_text(
    seed: str, layer: BoardLayer.ValueType, value: str, x: float, y: float,
    height: float, width: float, line: float, rot: float = 0,
) -> BoardItem:  # fmt: skip
    text = with_id(BoardText(), seed)
    text.layer, text.value, text.position = layer, value, mm(x, y)
    text.attributes.size = mm(width, height)
    text.attributes.stroke_width = from_mm(line)
    text.attributes.angle = rot
    text.attributes.mirrored = layer == BoardLayer.BL_B_SilkS
    text.attributes.horizontal_alignment = HorizontalAlignment.HA_CENTER
    text.attributes.vertical_alignment = VerticalAlignment.VA_CENTER
    return text


def draw_logo() -> Iterator[BoardItem]:
    for i, points in enumerate(LOGO):
        shape = with_id(BoardPolygon(), f"logo_{i}")
        shape.layer = BoardLayer.BL_F_SilkS
        shape.polygons.append(outline(points))
        shape.attributes.fill.filled = True
        shape.attributes.stroke.width = 0
        yield shape


def place_part(comp: gb.Comp, part: FootprintInstance) -> None:
    """Move a part to its position, with fixed IDs and the changes for this board."""
    part.id.value = uid("fp_" + comp.ref)
    part.layer = BoardLayer.BL_F_Cu
    part.position = mm(comp.x, comp.y)
    part.orientation = Angle.from_degrees(comp.rot)
    for i, item in enumerate(part.definition.items):
        if isinstance(item, Item):
            item.id.value = uid(f"{comp.ref}_{i}")
        if isinstance(item, Footprint3DModel) and comp.ref in MODELS_3D:
            item.filename = f"${{KIPRJMOD}}/3d/models/{comp.ref}.step"
            item.offset = item.rotation = Vector3D.from_xyz(0, 0, 0)
            item.scale = Vector3D.from_xyz(1, 1, 1)
    for pad in part.definition.pads:
        if comp.ref == "K1":
            widen_relay_pad(pad)
        if comp.drill:
            pad.padstack.drill.diameter = mm(comp.drill, comp.drill)
    # The parts are too close for reference text on the silkscreen. See front_text in layout.json. The
    # library footprints have a second text with the reference on F.Fab.
    part.reference_field.visible = part.value_field.visible = False


def draw_parts(kicad: KiCad, board: Board) -> None:
    """KiCad adds the footprints, the values, the nets and the pin names from the schematic."""
    options = ForwardAnnotationSettings()
    options.update_fields = True
    report = kicad.update_board_from_schematic(options)
    parts = {p.reference_field.text.value: p for p in board.get_footprints()}
    if report.error_count or parts.keys() != {c.ref for c in gb.COMPONENTS}:
        raise RuntimeError(
            f"The board does not agree with the schematic:\n{report.report}"
        )
    board.remove_items(list(parts.values()))  # the ID of an item on the board is fixed
    for comp in gb.COMPONENTS:
        place_part(comp, parts[comp.ref])
    board.create_items(list(parts.values()))
    board.flip_items([parts[c.ref] for c in gb.COMPONENTS if c.layer == "B.Cu"])


def widen_relay_pad(pad: Pad) -> None:
    """Land pattern for the two sources: Omron G6K-2F-Y (pad 2.6..4.4 mm from the center line) and
    Hongfa HFD4-S (recommended pad 2.1..4.25 mm). The pad is the union: 2.1..4.4 mm."""
    shape = pad.padstack.copper_layers[0]
    if shape.size != mm(1.8, 0.8) or abs(pad.position.x) != from_mm(3.5):
        raise RuntimeError("unexpected G6K-2F-Y footprint")
    shape.size = mm(2.3, 0.8)
    pad.position = mm(math.copysign(3.25, pad.position.x), to_mm(pad.position.y))


def draw_hole(number: int, x: float, y: float) -> FootprintInstance:
    """M3 screw hole. It is not in the schematic."""
    hole = with_id(FootprintInstance(), f"hole_{number}")
    hole.layer = BoardLayer.BL_F_Cu
    hole.position = mm(x, y)
    hole.definition.id.name = "MountingHole_3.2mm_M3"
    hole.reference_field.text.value = f"H{number}"
    hole.reference_field.layer = BoardLayer.BL_F_Fab
    hole.reference_field.visible = False
    hole.attributes.not_in_schematic = True
    hole.attributes.exclude_from_bill_of_materials = True
    hole.attributes.exclude_from_position_files = True
    edge = with_id(BoardCircle(), f"hole_crtyd_{number}")
    edge.layer = BoardLayer.BL_F_CrtYd
    edge.center, edge.radius_point = mm(0, 0), mm(HOLE_KEEPOUT / 2, 0)
    edge.attributes.stroke.width = from_mm(0.05)
    pad = with_id(Pad(), f"hole_pad_{number}")
    pad.pad_type = PadType.PT_NPTH
    pad.padstack.layers = [*COPPER, BoardLayer.BL_F_Mask, BoardLayer.BL_B_Mask]
    pad.padstack.drill.diameter = mm(HOLE_DRILL, HOLE_DRILL)
    pad.padstack.type = PadStackType.PST_NORMAL
    copper = PadStackLayer(proto_ref=pad.padstack.proto.copper_layers.add())
    copper.layer, copper.shape = BoardLayer.BL_F_Cu, PadStackShape.PSS_CIRCLE
    copper.size = mm(HOLE_DRILL, HOLE_DRILL)
    hole.definition.add_item(edge)
    hole.definition.add_item(pad)
    return hole


def draw_rule_area(
    seed: str,
    name: str,
    layers: list[BoardLayer.ValueType],
    area: PolygonWithHoles,
    keepout: bool,
) -> BoardItem:
    """An area without copper, or only a named area for the rules in cruise_switch_can.kicad_dru."""
    zone = with_id(Zone(), seed)
    zone.type = ZoneType.ZT_RULE_AREA
    zone.name, zone.layers, zone.outline = name, layers, area
    rules = zone.proto.rule_area_settings
    rules.keepout_tracks = rules.keepout_vias = rules.keepout_copper = keepout
    return zone


def draw_rule_areas() -> Iterator[BoardItem]:
    r = HOLE_KEEPOUT / 2 / math.cos(math.pi / 32)  # the polygon is outside the circle
    for i, (x, y) in enumerate(HOLES, 1):
        angles = [k * math.pi / 16 for k in range(32)]
        area = outline((x + r * math.cos(a), y + r * math.sin(a)) for a in angles)
        yield draw_rule_area(f"hole_zone_{i}", f"H{i}", COPPER, area, keepout=True)
    # Space for a finger in front of the J2 latch. cruise_switch_can.kicad_dru keeps C1, the only
    # part that is higher than the latch, out of this area.
    j2 = next(c for c in gb.COMPONENTS if c.ref == "J2")
    area = rectangle(j2.x - 17, j2.y - 4.2, j2.x - 6.8, j2.y + 4.8)
    yield draw_rule_area(
        "latch_zone", "J2_LATCH", [BoardLayer.BL_F_Cu], area, keepout=False
    )


def draw_tracks() -> Iterator[BoardItem]:
    for i, (x1, y1, x2, y2, width, layer, net) in enumerate(gb.all_tracks()):
        track = on_net(with_id(Track(), f"seg_{i}"), net)
        track.start, track.end, track.width = mm(x1, y1), mm(x2, y2), from_mm(width)
        track.layer = layer_from_canonical_name(layer)
        track.locked = i < len(gb.critical_tracks())
        yield track
    for i, (x, y, size, drill, net) in enumerate(gb.all_vias()):
        via = on_net(with_id(Via(), f"via_{i}"), net)
        via.position = mm(x, y)
        via.diameter, via.drill_diameter = from_mm(size), from_mm(drill)
        via.locked = i < len(LAYOUT["critical_vias"])
        yield via


def draw_planes(outer_gnd: bool) -> Iterator[BoardItem]:
    """In1 is a full GND plane and In2 is a full +3V3 plane. GND also fills the free area of the two
    outer layers."""
    e = 0.4
    for layer, net in (
        ("F.Cu", "GND"),
        ("In1.Cu", "GND"),
        ("In2.Cu", "+3V3"),
        ("B.Cu", "GND"),
    ):
        if layer in ("F.Cu", "B.Cu") and not outer_gnd:
            continue
        zone = with_id(Zone(), "zone_" + layer)
        zone.layers = [layer_from_canonical_name(layer)]
        zone.net_name = net
        zone.outline = rectangle(e, e, BOARD_W - e, BOARD_H - e)
        zone.clearance = zone.min_thickness = from_mm(0.18)
        spokes = zone.proto.copper_settings.connection.thermal_spokes
        spokes.gap.value_nm, spokes.width.value_nm = from_mm(0.2), from_mm(0.3)
        yield zone


def set_up_board(board: Board) -> None:
    board.set_enabled_layers(len(COPPER), LAYERS)
    rules = board.get_design_rules().rules
    rules.solder_mask_paste.mask_expansion = from_mm(0.05)
    board.set_design_rules(rules)
    title = TitleBlockInfo()
    title.title = "Ascent 2023 cruise switch interposer"
    title.revision = gb.BOARD_REV
    board.set_title_block_info(title)
    # A small page: viewers zoom to the page, and the board is only 45 x 40 mm
    page = SetPageSettings(document=board.document)
    page.page_settings.page_size = PageSize.PS_USER
    page.page_settings.user_page_size.CopyFrom(mm(130, 88).proto)
    board.client.send(page, base_types_pb2.PageSettings)


def build_pcb(kicad: KiCad, path: Path, outer_gnd: bool = True) -> Board:
    """Draw the board. The schematic of the same project must be open: the nets come from it. The zones
    have no fill: the DRC of build.sh fills them with the rules of the project."""
    path.unlink(missing_ok=True)
    kicad.create_document(str(path), DocumentType.DOCTYPE_PCB)
    board = kicad.get_board()
    set_up_board(board)
    draw_parts(kicad, board)
    board.create_items(
        [
            draw_edge(),
            *(
                draw_text(f"txt_{i}", BoardLayer.BL_B_SilkS, *t)
                for i, t in enumerate(back_labels())
            ),
            *(
                draw_text(f"ftxt_{i}", BoardLayer.BL_F_SilkS, *t)
                for i, t in enumerate(LAYOUT["front_text"])
            ),
            *draw_logo(),
            *(draw_hole(i, x, y) for i, (x, y) in enumerate(HOLES, 1)),
            *draw_rule_areas(),
            *draw_tracks(),
            *draw_planes(outer_gnd),
        ]
    )
    board.save()
    print(f"Wrote {path} ({len(gb.COMPONENTS)} parts)")
    return board
