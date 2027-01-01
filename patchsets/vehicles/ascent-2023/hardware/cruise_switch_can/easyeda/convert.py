#!/usr/bin/env python3
"""Make manufacturing/cruise_switch_can.epro2, the board as an EasyEDA Pro project.

Use: convert.py OUTPUT.epro2

The converter of EasyEDA (kicad-to-easyeda, see package.nix) does most of the work. Version 1.0.9 has
faults that change the board. This script corrects them with the data of the KiCad files:

 * USB slots: written as round holes, and turned by 90 degrees.
 * Net tie NT1: the copper between the two pads is lost, which opens the connection.
 * Rounded pads: the corner radius is lost.
 * Solder mask and paste: open on all pads, also where KiCad has none (NT1, test points).
 * Copper areas: EasyEDA draws an area with a pen, which makes it larger on all sides. The converter
   does not take this into account: the distance to other copper became 0.08 mm in place of 0.18 mm.
 * Silkscreen texts: 35% smaller, because the font of EasyEDA is different. Here they are lines.
 * Part rotation: that of KiCad. JLCPCB uses the rotation in its own library, see cpl_jlcpcb.csv.
   Here the footprints have the position and the rotation of that library, so that an order from
   EasyEDA gives the same CPL. The copper does not move.
 * Design rules: those of EasyEDA in place of ours. "Rebuild copper" then makes different areas.
 * Silkscreen: filled areas become outlines, line widths are rounded to 1 mil, and the designators
   are added. Our designators are on the fabrication layer.
 * No-connect marks: written as loose wires. Here they are attributes of the pins.
 * Parts: the schematic and the board have different devices, without the LCSC part numbers. Here
   the two sides of a part have one device with the data of bom_jlcpcb.csv, for the JLCPCB BOM.
 * Records that the format check of EasyEDA refuses.

check.py reads the result with other programs and compares it with the KiCad files.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import shapely
from gerbonara import GerberFile
from gerbonara.cad.kicad.sexp import build_sexp, parse_sexp
from gerbonara.utils import MM

BOARD = Path(__file__).resolve().parent.parent
NAME = "cruise_switch_can"
EDITOR = "4.1.36"  # editVersion in the records of the converter
CLOSED = -1000  # mil: an opening that is smaller by this much does not exist
LAYERS = {
    "F.Cu": 1, "B.Cu": 2, "F.SilkS": 3, "B.SilkS": 4, "F.Mask": 5, "B.Mask": 6, "F.Paste": 7, "B.Paste": 8,
}  # fmt: skip
COPPER = {"F.Cu": 1, "In1.Cu": 15, "In2.Cu": 16, "B.Cu": 2}
ASSEMBLY = {"F": 9, "B": 10}  # designators
SHEET = ("A2", 594, 420)  # mm, for the schematic
DOCUMENT = 13  # fabrication and courtyard drawings

Record = tuple[dict[str, Any], dict[str, Any]]
Doc = list[Record]


# --- KiCad files ---------------------------------------------------------------------------------


def nodes(parent: list[Any], *names: str) -> list[list[Any]]:
    return [n for n in parent if isinstance(n, list) and str(n[0]) in names]


def node(parent: list[Any], name: str) -> list[Any]:
    """The values of the only child with this name; empty if there is none."""
    found = nodes(parent, name)
    if len(found) > 1:
        raise ValueError(f"{len(found)} times ({name} in ({parent[0]}")
    return found[0][1:] if found else []


def node_of(parent: list[Any], name: str) -> list[Any]:
    (found,) = nodes(parent, name)
    return found


def mil(mm: float) -> float:
    return round(float(mm) / 0.0254, 5)


def properties(part: list[Any]) -> dict[str, list[Any]]:
    return {str(p[1]): p for p in nodes(part, "property")}


# --- EasyEDA records -----------------------------------------------------------------------------


def read(text: str) -> list[Doc]:
    docs: list[Doc] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        head, body = (
            json.loads(part) for part in line.removesuffix("|").split("||", 1)
        )
        if head["type"] == "DOCHEAD":
            docs.append([])
        if "yAxisDirection" in body:
            raise ValueError("Y up in a schematic record: an .epro2 file has Y down")
        docs[-1].append((head, body))
    return docs


def write(docs: list[Doc]) -> str:
    def text(part: dict[str, Any]) -> str:
        return json.dumps(part, ensure_ascii=False, separators=(",", ":"))

    return "".join(
        f"{text(head)}||{text(body)}|\n" for doc in docs for head, body in doc
    )


def kind(doc: Doc) -> str:
    return str(doc[0][1]["docType"])


def uuid(doc: Doc) -> str:
    return str(doc[0][1]["uuid"])


def of(doc: Doc, *types: str) -> Doc:
    return [r for r in doc if r[0]["type"] in types]


def fixed_id(*parts: object) -> str:
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:16]


def add(doc: Doc, type_: str, body: dict[str, Any], *name: object) -> None:
    ticket = max(head.get("ticket", 0) for head, _ in doc) + 1
    doc.append(
        (
            {"type": type_, "ticket": ticket, "id": fixed_id(uuid(doc), type_, *name)},
            body,
        )
    )


def document(type_: str, ident: str, meta: dict[str, Any]) -> Doc:
    head = {"docType": type_, "client": fixed_id("client"), "uuid": ident, "updateTime": 0, "version": "0",
            "editVersion": EDITOR, "user": {}}  # fmt: skip
    return [
        ({"type": "DOCHEAD"}, head),
        ({"type": "META", "ticket": 1, "id": "META"}, meta),
    ]


def attributes(doc: Doc) -> dict[str, dict[str, dict[str, Any]]]:
    """parent -> key -> the body of the attribute"""
    found: dict[str, dict[str, dict[str, Any]]] = {}
    for _, body in of(doc, "ATTR"):
        found.setdefault(body["parentId"], {})[body["key"]] = body
    return found


# --- Corrections ---------------------------------------------------------------------------------


def correct_drawing(record: Record, shape: list[Any]) -> Doc:
    """A line, circle or polygon of KiCad: true width, and an area where KiCad fills it."""
    head, body = record
    (layer,) = node(shape, "layer")
    pen = node(node_of(shape, "stroke"), "width")[0]
    body["width"] = mil(pen)
    path = body["path"]
    body["path"] = path[0] if isinstance(path[0], list) else path
    if layer in ("F.Cu", "B.Cu", "F.Mask", "B.Mask", "F.Paste", "B.Paste"):
        raise ValueError(f"A drawing on {layer} is not in this conversion")
    if layer not in LAYERS and body["layerId"] != DOCUMENT:
        raise ValueError(f"{layer} is on EasyEDA layer {body['layerId']}")
    if layer not in LAYERS or [str(v) for v in node(shape, "fill")] not in (
        ["yes"],
        ["solid"],
    ):
        return [record]
    # An area of EasyEDA has no pen: add the outline if KiCad has one
    keep = ("groupId", "partitionId", "netName", "layerId", "locked", "zIndex")
    area = {k: body[k] for k in keep if k in body} | fill_of(body["path"])
    found = [({**head, "type": "FILL"}, area)]
    return (
        found + [({**head, "id": fixed_id(head["id"], "outline")}, body)]
        if pen
        else found
    )


def fill_of(path: list[Any], nets: Sequence[str] = ()) -> dict[str, Any]:
    return {"width": 0.2, "fillStyle": "SOLID", "path": [path], "isBridgingCopper": len(nets) > 1,
            "networkList": [*nets], "refs": []}  # fmt: skip


def net_tie(board: Doc, ref: str, part: list[Any], shape: list[Any]) -> None:
    """The copper that connects the nets of a net tie. EasyEDA has it on the board, with the nets."""
    x, y, *turn = node(part, "at")
    if (
        node(part, "layer") != ["F.Cu"]
        or node(shape, "layer") != ["F.Cu"]
        or any(turn)
        or str(shape[0]) != "fp_poly"
    ):
        raise ValueError(f"{ref}: this net tie is not in this conversion")
    nets = sorted({node(pad, "net")[0] for pad in nodes(part, "pad")})
    points = [(mil(x + px), -mil(y + py)) for _, px, py in node(shape, "pts")]
    path = [*points[0], "L", *(v for p in [*points[1:], points[0]] for v in p)]
    add(board, "FILL", {"partitionId": "", "groupId": 0, "netName": "", "layerId": LAYERS["F.Cu"], "locked": False, "zIndex": -1,
                        **fill_of(path, nets)}, ref)  # fmt: skip


def correct_pad(body: dict[str, Any], pad: list[Any], mask: float) -> None:
    _, number, _, shape = (str(v) for v in pad[:4])
    if str(body["num"]) != number or shape not in (
        "circle",
        "oval",
        "rect",
        "roundrect",
    ):
        raise ValueError(
            f"Pad {number} ({shape}) is pad {body['num']} in the EasyEDA file"
        )
    if special := nodes(
        pad, "solder_mask_margin", "solder_paste_margin", "chamfer_ratio", "offset"
    ):
        raise ValueError(f"Pad {number}: {special} is not in this conversion")
    if shape == "roundrect":
        # EasyEDA: percent of half of the short side. KiCad: part of the short side.
        body["defaultPad"]["radius"] = round(node(pad, "roundrect_rratio")[0] * 200, 3)
    drill = node(pad, "drill")
    if drill and str(drill[0]) == "oval" and drill[1] != drill[2]:
        across, up = drill[1:3]
        # The long side is the width. relativeAngle turns the slot in the pad.
        body["hole"] = {
            "holeType": "SLOT",
            "width": mil(max(across, up)),
            "height": mil(min(across, up)),
        }
        body["relativeAngle"] = 90 if up > across else 0
    opened = {str(name).partition(".")[2] for name in node(pad, "layers")} & {
        "Mask",
        "Paste",
    }
    # null: the rule of the board, see correct_rules. With a value for one of the four the editor
    # does not use the rule for the others. An SMD pad needs the same value on the two sides.
    by_rule = opened == ({"Mask"} if drill else {"Mask", "Paste"})
    for side in ("top", "bottom"):
        body[f"{side}SolderExpansion"] = (
            None if by_rule else mask if "Mask" in opened else CLOSED
        )
        body[f"{side}PasteExpansion"] = (
            None if by_rule else 0 if "Paste" in opened else CLOSED
        )


def correct_footprint(
    doc: Doc, part: list[Any], canvas: dict[str, Any], mask: float
) -> Doc:
    """`part` is one of the parts that have this footprint."""
    tie = bool(nodes(part, "net_tie_pad_groups"))
    shapes = nodes(part, "fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly")
    drawings = {
        head["id"]: shape
        for (head, _), shape in zip(of(doc, "POLY"), shapes, strict=True)
    }
    for (_, body), pad in zip(of(doc, "PAD"), nodes(part, "pad"), strict=True):
        correct_pad(body, pad, mask)
    new: Doc = []
    for head, body in doc:
        if head["type"] == "PART":  # belongs to a symbol
            continue
        if head["type"] == "CANVAS":
            body = {**canvas, **body}
        shape = drawings.get(head.get("id", ""))
        if shape and tie and node(shape, "layer") == ["F.Cu"]:
            continue  # see net_tie
        new += correct_drawing((head, body), shape) if shape else [(head, body)]
    return new


def text_lines(root: list[Any], work: Path) -> Doc:
    """The silkscreen texts as KiCad draws them, from its Gerber files of a board that has only the texts."""
    board = work / "texts.kicad_pcb"
    board.write_text(build_sexp([n for n in root if not isinstance(n, list) or str(n[0]) in (
        "version", "generator", "generator_version", "general", "paper", "layers", "setup", "gr_text")]), encoding="utf-8")  # fmt: skip
    layers = ("F.SilkS", "B.SilkS")
    subprocess.run(["kicad-cli", "pcb", "export", "gerbers", "--layers", ",".join(layers), "-o", f"{work}/texts/", str(board)],
                   check=True, stdout=subprocess.DEVNULL)  # fmt: skip
    found: Doc = []
    for layer in layers:
        (path,) = (work / "texts").glob(f"*{layer[0]}_Silk*")
        strokes: list[tuple[float, list[tuple[float, float]]]] = []
        for line in GerberFile.open(path).objects:
            width, a, b = (
                line.aperture.equivalent_width(MM),
                *(
                    (mil(x), mil(y))
                    for x, y in ((line.x1, line.y1), (line.x2, line.y2))
                ),
            )
            if strokes and strokes[-1][0] == width and strokes[-1][1][-1] == a:
                strokes[-1][1].append(b)
            else:
                strokes.append((width, [a, b]))
        for width, (first, *others) in strokes:
            head = {
                "type": "POLY",
                "ticket": 0,
                "id": fixed_id("text", layer, len(found)),
            }
            found.append((head, {"partitionId": "", "groupId": 0, "locked": False, "zIndex": -1, "netName": "", "layerId": LAYERS[layer],
                                 "width": mil(width), "path": [*first, "L", *(v for p in others for v in p)], "polyType": "NORMAL"}))  # fmt: skip
    return found


def moved_path(
    path: list[Any], place: Callable[[float, float], tuple[float, float]]
) -> list[Any]:
    if isinstance(path[0], list):
        return [moved_path(p, place) for p in path]
    if path[0] == "CIRCLE":
        return ["CIRCLE", *place(*path[1:3]), *path[3:]]
    new, rest = [], [*path]
    while rest:
        if isinstance(rest[0], str):
            new.append(word := rest.pop(0))
            if word not in ("L", "ARC"):
                raise ValueError(f"{word} in a path of a footprint")
            if word == "ARC":
                new.append(rest.pop(0))  # the angle
        new += place(rest.pop(0), rest.pop(0))
    return new


def use_jlc_frame(board: Doc, footprints: dict[str, Doc]) -> None:
    """Position and rotation of each part as in cpl_jlcpcb.csv, and the opposite change in its footprint."""
    with (BOARD / "manufacturing/cpl_jlcpcb.csv").open(
        encoding="utf-8", newline=""
    ) as f:
        wanted = {row["Designator"]: row for row in csv.DictReader(f)}
    places = {head["id"]: body for head, body in of(board, "COMPONENT")}
    changes: dict[str, tuple[float, float, float]] = {}
    for ident, mine in attributes(board).items():
        row = wanted.pop(mine["Designator"]["value"], None) if ident in places else None
        if ident not in places:
            continue
        place = places[ident]
        change = (0.0, 0.0, 0.0)
        if row:
            x, y = (mil(row[k].removesuffix("mm")) for k in ("Mid X", "Mid Y"))
            angle = math.radians(place["angle"])
            dx, dy = x - place["x"], y - place["y"]
            change = (round(dx * math.cos(angle) + dy * math.sin(angle), 2), round(dy * math.cos(angle) - dx * math.sin(angle), 2),
                      (float(row["Rotation"]) - place["angle"]) % 360)  # fmt: skip
            place |= {"x": x, "y": y, "angle": float(row["Rotation"]) % 360}
        if changes.setdefault(mine["Footprint"]["value"], change) != change:
            raise ValueError(
                f"{mine['Designator']['value']}: a second part with this footprint has a different JLCPCB rotation"
            )
    if wanted:
        raise ValueError(f"Not on the board: {sorted(wanted)}")
    for footprint, (x0, y0, turn) in changes.items():
        cos, sin = math.cos(math.radians(turn)), math.sin(math.radians(turn))

        def inside(
            x: float,
            y: float,
            x0: float = x0,
            y0: float = y0,
            cos: float = cos,
            sin: float = sin,
        ) -> tuple[float, float]:
            return round((x - x0) * cos + (y - y0) * sin, 5), round(
                (y - y0) * cos - (x - x0) * sin, 5
            )

        for head, body in footprints[footprint]:
            if "path" in body:
                body["path"] = moved_path(body["path"], inside)
            if head["type"] == "PAD":
                body["centerX"], body["centerY"] = inside(
                    body["centerX"], body["centerY"]
                )
                body["padAngle"] = (body["padAngle"] - turn) % 360


def correct_board(
    doc: Doc, root: list[Any], parts: dict[str, list[Any]], texts: Doc
) -> Doc:
    shapes = [
        n
        for n in nodes(root, "gr_line", "gr_rect", "gr_circle", "gr_arc", "gr_poly")
        if node(n, "layer") != ["Edge.Cuts"]
    ]
    drawn = [
        head["id"]
        for head, body in of(doc, "POLY")
        if body["polyType"] != "BOARD_OUTLINE"
    ]
    drawings = dict(zip(drawn, shapes, strict=True))
    for _, body in of(doc, "PREFERENCE"):
        body.setdefault("preferenceConfig", "")
    for _, body in of(doc, "ATTR"):
        if body["key"] != "Designator":
            continue
        part = parts[body["value"]]
        text = properties(part)["Reference"]
        x, y, *turn = node(part, "at")
        dx, dy, *text_turn = node(text, "at")
        angle = math.radians(turn[0] if turn else 0)
        (layer,) = node(text, "layer")
        if not str(layer).endswith(".Fab"):
            raise ValueError(f"The designator {body['value']} is on {layer}")
        body |= {
            "layerId": ASSEMBLY[str(layer)[0]],
            "x": mil(x + dx * math.cos(angle) + dy * math.sin(angle)),
            "y": -mil(y - dx * math.sin(angle) + dy * math.cos(angle)),
            "angle": (text_turn[0] if text_turn else 0) % 360,
            "origin": "CENTER_MIDDLE",
            "mirror": str(layer)[0] == "B",
            "fontSize": mil(node(node_of(node_of(text, "effects"), "font"), "size")[0]),
            "strokeWidth": mil(
                node(node_of(node_of(text, "effects"), "font"), "thickness")[0]
            ),
        }
    new: Doc = []
    for head, body in doc:
        if head["type"] == "RULE_SELECTOR" and not body:
            continue
        shape = drawings.get(head.get("id", ""))
        new += correct_drawing((head, body), shape) if shape else [(head, body)]
    strings = [r for r in new if r[0]["type"] == "STRING"]
    if len(strings) != len(nodes(root, "gr_text")) or any(
        body["layerId"] not in (3, 4) for _, body in strings
    ):
        raise ValueError("A text that is not on the silkscreen")
    ticket = max(head.get("ticket", 0) for head, _ in new)
    new = [r for r in new if r[0]["type"] != "STRING"]
    new += [
        ({**head, "ticket": ticket + n}, body)
        for n, (head, body) in enumerate(texts, 1)
    ]
    for ref, part in parts.items():
        if nodes(part, "net_tie_pad_groups"):
            for shape in nodes(
                part, "fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly"
            ):
                if str(node(shape, "layer")[0]).endswith(".Cu"):
                    net_tie(new, ref, part, shape)
    return new


def ring(line: shapely.LinearRing) -> list[Any]:
    """mm as a path of a copper area, which has units of 10 mil"""
    first, *others = [[round(v / 0.254, 3) for v in p] for p in line.coords]
    return [*first, "L", *(v for p in others for v in p)]


def correct_pours(doc: Doc, root: list[Any]) -> None:
    """The copper areas that KiCad calculated, smaller by half of the pen that EasyEDA draws them with."""
    zones = {
        COPPER[str(layer)]: z
        for z in nodes(root, "zone")
        if not nodes(z, "keepout")
        for layer in node(z, "layer") or node(z, "layers")
    }
    filled = {json.loads(head["id"])[1]: body for head, body in of(doc, "POURED")}
    for head, body in of(doc, "POUR"):
        zone = zones.pop(body["layerId"])
        # Whole mils. One less than in KiCad: at a round corner KiCad's areas are some micrometers narrower.
        pen = math.floor(mil(node(zone, "min_thickness")[0])) - 1
        body["pourType"] = {"pourType": "SOLID", "fineness": pen}
        body["width"] = 0.2
        areas: list[shapely.Polygon] = []
        for piece in nodes(zone, "filled_polygon"):
            if COPPER[str(node(piece, "layer")[0])] != body["layerId"]:
                continue
            outline = [(x, -y) for _, x, y in node(piece, "pts")]
            twice = sum(
                a[0] * b[1] - b[0] * a[1]
                for a, b in zip(outline, [*outline[1:], outline[0]], strict=True)
            )
            # KiCad connects the holes of an area with its edge. buffer(0) makes holes of them again.
            area = shapely.Polygon(outline).buffer(0)
            if abs(area.area - abs(twice) / 2) > 1e-3:
                raise ValueError(
                    f"Copper area on layer {body['layerId']}: {area.area} mm2, KiCad has {abs(twice) / 2} mm2"
                )
            half = pen * 0.0254 / 2
            inner = area.buffer(
                -half - 0.002, quad_segs=16
            )  # 2 um: no contact with the edge of a keep-out area
            # A round pen leaves sharp corners open, less than 0.001 mm2 each. All else must stay, in one part.
            lost = shapely.get_parts(
                area.difference(inner.buffer(half * 1.45, quad_segs=16))
            )
            if len(shapely.get_parts(inner)) != len(shapely.get_parts(area)) or any(
                p.area > 1e-3 for p in lost
            ):
                raise ValueError(
                    f"Copper area on layer {body['layerId']}: too narrow for a pen of {pen} mil"
                )
            areas.extend(shapely.get_parts(inner))
        filled[head["id"]]["pourFill"] = [
            {
                "id": fixed_id(head["id"], n),
                "strokeWidth": 0,
                "fill": True,
                "path": [*map(ring, [a.exterior, *a.interiors])],
            }
            for n, a in enumerate(areas)
        ]
    if zones:
        raise ValueError(
            f"No copper area in the EasyEDA file for the layers {sorted(zones)}"
        )


def correct_rules(doc: Doc, root: list[Any], mask: float) -> None:
    """The distances of cruise_switch_can.kicad_pro and of the zones."""
    settings = json.loads((BOARD / f"{NAME}.kicad_pro").read_text(encoding="utf-8"))
    board = settings["board"]["design_settings"]["rules"]
    zones = [z for z in nodes(root, "zone") if not nodes(z, "keepout")]
    (clearance,) = {c["clearance"] for c in settings["net_settings"]["classes"]}
    (zone,) = {node(node_of(z, "connect_pads"), "clearance")[0] for z in zones}
    (gap,) = {node(node_of(z, "fill"), "thermal_gap")[0] for z in zones}
    (spoke,) = {node(node_of(z, "fill"), "thermal_bridge_width")[0] for z in zones}
    rules = {
        tuple(json.loads(head["id"])[1:3]): body["ruleContext"]
        for head, body in of(doc, "RULE")
    }
    # Rows and columns: track, SMD pad, TH pad, SMD test point, TH test point, via, filled area,
    # copper area (7), slot region, line, text, board outline (11), hole (12)
    (table,) = rules["SAFE", "copperThickness1oz"]["safeSpacing"]
    for n, row in enumerate(table["content"]):
        edge = {
            11: board["min_copper_edge_clearance"],
            12: board["min_hole_clearance"],
        }.get(n)
        if n < 7 or edge:
            row[:] = [mil(edge or clearance)] * len(row)
        elif n == 7:
            row[:] = [mil(zone)] * len(row)
        else:
            row[7] = mil(zone)
    for layer in rules["TRACK", "copperThickness1oz"]["track"]["content"]:
        layer["stroMin"] = mil(board["min_track_width"])
    for kind_ in ("sglPad", "mulPad"):
        for layer in rules["COPPER", "copperRegion"][kind_]["content"]:
            layer |= {
                "connType": "DIVERGENCE",
                "spoSpac": mil(gap),
                "spoWidth": mil(spoke),
                "spoAng": 90,
            }
    rules["SOLDER", "solderMaskExpansion"] |= {
        "padTopExpan": mask,
        "padBotExpan": mask,
        "viaTopExpan": CLOSED,
        "viaBotExpan": CLOSED,
    }
    rules["PASTE", "pasteMaskExpansion"] |= {"padTopExpan": 0, "padBotExpan": 0}


def correct_sheet(
    doc: Doc, symbols: dict[str, Doc], open_pins: set[tuple[str, str]]
) -> Doc:
    """No-connect marks: an attribute of the pin in the symbol, in place of two lines that are no wire."""
    wires = {head["id"] for head, _ in of(doc, "WIRE")}
    new = [
        r
        for r in doc
        if not (r[0]["type"] == "LINE" and r[1]["lineGroup"] not in wires)
    ]
    removed = (len(doc) - len(new)) // 2
    users: dict[str, list[str]] = {}
    for mine in attributes(doc).values():
        if "Designator" in mine and "Symbol" in mine:
            users.setdefault(mine["Symbol"]["value"], []).append(
                mine["Designator"]["value"]
            )
    marked = set()
    for symbol, refs in users.items():
        for pin, its in attributes(symbols[symbol]).items():
            keys = (
                {(ref, its["Pin Number"]["value"]) for ref in refs}
                if "Pin Number" in its
                else set()
            )
            if keys & open_pins:
                if keys - open_pins:
                    raise ValueError(
                        f"A pin is open in one part and connected in a different part: {sorted(keys)}"
                    )
                marked |= keys
                add(
                    symbols[symbol],
                    "ATTR",
                    {**its["Pin Type"], "key": "NO_CONNECT", "value": "yes"},
                    pin,
                )
    if marked != open_pins or removed != len(open_pins):
        raise ValueError(
            f"{len(open_pins)} open pins, {removed} marks, {len(marked)} pins found"
        )
    return new


def part_data(
    ref: str, value: str, bom: dict[str, dict[str, str]], makers: dict[str, Any]
) -> dict[str, str]:
    """The attributes that the BOM of EasyEDA and JLCPCB uses."""
    data = {
        "Name": value,
        "Value": value,
        "Description": "",
        "Convert to PCB": "yes",
        "Add into BOM": "yes" if ref in bom else "no",
    }
    if ref in bom:
        number = bom[ref]["JLCPCB Part #"]
        data |= {
            "Supplier": "LCSC",
            "Supplier Part": number,
            "Manufacturer Part": makers[number]["mfr"],
        }
    return data


def join_parts(
    sheet: Doc, board: Doc, docs: list[Doc], parts: dict[str, list[Any]]
) -> list[Doc]:
    """One device for the two sides of a part: symbol, footprint and part number. Returns the devices."""
    with (BOARD / "manufacturing/bom_jlcpcb.csv").open(
        encoding="utf-8", newline=""
    ) as f:
        bom = {
            ref: row
            for row in csv.DictReader(f)
            for ref in row["Designator"].split(",")
        }
    makers = json.loads((BOARD / "jlc_parts.json").read_text(encoding="utf-8"))
    makers = makers.get("parts", makers)
    titles = {uuid(d): of(d, "META")[0][1]["title"] for d in docs}
    sides: dict[str, list[tuple[Doc, str, dict[str, dict[str, Any]]]]] = {}
    for doc in (sheet, board):
        for ident, mine in attributes(doc).items():
            if "Designator" in mine and "Device" in mine:
                sides.setdefault(mine["Designator"]["value"], []).append(
                    (doc, ident, mine)
                )
    if sides.keys() != parts.keys() or not bom.keys() <= parts.keys():
        raise ValueError(
            f"Parts differ: {sorted(sides.keys() ^ parts.keys())}, {sorted(bom.keys() - parts.keys())}"
        )
    places = {
        head["id"]: body
        for doc in (sheet, board)
        for head, body in of(doc, "COMPONENT")
    }
    # The editor gives each part of the schematic this number, and compares it with the board
    channels = {
        head["id"]: f"$1I{n}" for n, (head, _) in enumerate(of(sheet, "COMPONENT"), 1)
    }
    devices: dict[str, Doc] = {}
    for ref, both in sorted(sides.items()):
        symbol = next((m["Symbol"]["value"] for _, _, m in both if "Symbol" in m), "")
        footprint = next(m["Footprint"]["value"] for d, _, m in both if d is board)
        data = part_data(ref, str(properties(parts[ref])["Value"][2]), bom, makers)
        channel = next((channels[ident] for doc, ident, _ in both if doc is sheet), "")
        if not channel:  # screw holes
            data["Convert to PCB"] = "no"
        device = fixed_id("device", symbol, footprint, *data.values())
        label = data.get("Manufacturer Part", data["Name"])
        devices[device] = document("DEVICE", device, {
            "title": label, "description": "", "tags": [], "source": "", "images": [],
            "attributes": {"Symbol": symbol, "Footprint": footprint, "Designator": ref.rstrip("0123456789") + "?",
                           **data},
        })  # fmt: skip
        for doc, ident, mine in both:
            places[ident]["attrs"]["DeviceName"] = json.dumps(
                {"uuid": device, "name": label, "source": ""}, separators=(",", ":")
            )
            if doc is board:
                places[ident]["attrs"]["Channel ID"] = channel
            mine["Device"]["value"] = device
            mine["Footprint"]["value"] = footprint
            for key, value in data.items():
                if key in mine:
                    mine[key]["value"] = value
                else:
                    add(
                        doc,
                        "ATTR",
                        {**mine["Device"], "key": key, "value": value},
                        ident,
                        key,
                    )
        if footprint not in titles or (symbol and symbol not in titles):
            raise ValueError(f"{ref}: no document for the symbol or the footprint")
    return list(devices.values())


# --- Project -------------------------------------------------------------------------------------


def convert(work: Path) -> list[Doc]:
    source, project = work / "kicad", work / "easyeda"
    source.mkdir()
    for suffix in ("kicad_pcb", "kicad_sch", "kicad_pro"):
        shutil.copy(BOARD / f"{NAME}.{suffix}", source)
    # The converter knows only standard sheets, and uses A4 for all others
    text = (source / f"{NAME}.kicad_sch").read_text(encoding="utf-8")
    size = re.search(r'\(paper "User" ([\d.]+) ([\d.]+)\)', text)
    if not size or any(
        float(mine) > limit
        for mine, limit in zip(size.groups(), SHEET[1:], strict=True)
    ):
        raise ValueError(
            f"The sheet of the schematic has no size of its own, or is larger than {SHEET[0]}"
        )
    text = text.replace(size[0], f'(paper "{SHEET[0]}")', 1)
    (source / f"{NAME}.kicad_sch").write_text(text, encoding="utf-8")
    subprocess.run(
        ["kicad-to-easyeda", "convert", str(source), str(project), "--project-name", NAME],
        check=True, stdout=subprocess.DEVNULL,
    )  # fmt: skip
    root = parse_sexp((BOARD / f"{NAME}.kicad_pcb").read_text(encoding="utf-8"))
    parts = {str(properties(p)["Reference"][2]): p for p in nodes(root, "footprint")}
    mask = mil(node(node_of(root, "setup"), "pad_to_mask_clearance")[0])
    index = json.loads((project / f"{NAME}.eprj3").read_text(encoding="utf-8"))[
        "profile"
    ]
    (pairing,) = index["boards"].values()

    docs = [d for path in ("sch/*/*.ecfg", "sch/*/*.esch2", "pcb/*.epcb2") for p in sorted(project.glob(path))
            for d in read(p.read_text(encoding="utf-8"))]  # fmt: skip
    (config,), (sheet,), (board,) = (
        [d for d in docs if kind(d) == k] for k in ("SCH", "SCH_PAGE", "PCB")
    )
    symbols = {uuid(d): d for d in docs if kind(d) == "SYMBOL"}
    (canvas,) = (body for _, body in of(board, "CANVAS"))
    of(board, "META")[0][1]["title"] = NAME

    users = {
        m["Footprint"]["value"]: m["Designator"]["value"]
        for m in attributes(board).values()
        if "Designator" in m and "Device" in m
    }
    footprints = [
        correct_footprint(d, parts[users[uuid(d)]], canvas, mask)
        for d in docs
        if kind(d) == "FOOTPRINT"
    ]
    open_pins = {
        (ref, str(pad[1]))
        for ref, part in parts.items()
        for pad in nodes(part, "pad")
        if "".join(map(str, node(pad, "net"))).startswith("unconnected-")
    }
    sheet = correct_sheet(sheet, symbols, open_pins)
    board = correct_board(board, root, parts, text_lines(root, work))
    use_jlc_frame(board, {uuid(d): d for d in footprints})
    correct_pours(board, root)
    correct_rules(board, root, mask)
    devices = join_parts(sheet, board, [*symbols.values(), *footprints], parts)
    # Devices of power symbols, net labels and the sheet frame. Our parts have new devices.
    used = {m["Device"]["value"] for m in attributes(sheet).values() if "Device" in m}
    devices += [d for d in docs if kind(d) == "DEVICE" and uuid(d) in used]
    return [
        document("CONFIG", "CONFIG", {"defaultSheet": ""}),
        *footprints,
        *symbols.values(),
        *devices,
        document("BOARD", pairing["uuid"], {"title": NAME, "zIndex": 1}),
        config,
        sheet,
        board,
    ]


def pack(path: Path, docs: list[Doc]) -> None:
    project = {
        "uuid": "",
        "title": NAME,
        "cbb_project": False,
        "editorVersion": EDITOR,
        "introduction": "",
        "description": "",
        "custom_tags": "",
    }
    with zipfile.ZipFile(path, "w") as z:
        for name, text in (
            ("project2.json", json.dumps(project, indent=2)),
            (f"{NAME}.epru", write(docs)),
        ):
            z.writestr(
                zipfile.ZipInfo(name), text, zipfile.ZIP_DEFLATED
            )  # ZipInfo: date 1980-01-01


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as work:
        docs = convert(Path(work))
    pack(Path(sys.argv[1]), docs)
    print(f"  {sys.argv[1]}: {len(docs)} documents, {sum(map(len, docs))} records")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
