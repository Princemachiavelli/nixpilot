#!/usr/bin/env python3
"""Compare the EasyEDA Pro project with the KiCad files and with the files for the JLCPCB order.

Use: check.py PROJECT.epro2

This script does not use code of the converter (kicad-to-easyeda):

  1. The format check of EasyEDA (easyeda-validate) finds no problem.
  2. Each layer, drawn from the EasyEDA records, is the same as in gerbers.zip: copper, solder mask,
     paste, silkscreen, outline and holes. EasyEDA draws the copper areas with a pen.
  3. EasyEDA_conv, a reader of EasyEDA files by a different author, finds the same pads, tracks,
     vias, keep-out areas and nets as in cruise_switch_can.kicad_pcb, and the same net on each pin of
     the schematic. Each net symbol has a wire.
  4. The part data give the same BOM and CPL as bom_jlcpcb.csv and cpl_jlcpcb.csv, and the schematic
     and the board have the same device and the same number for each part.

The EasyEDA editor is not a part of this check. README.md tells how to do the test with the editor.
"""

from __future__ import annotations

import csv
import json
import math
import re
import subprocess
import sys
import tempfile
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

import shapely
from easyeda_conv import easyeda_pro, kicad_easyeda
from shapely import Geometry as Shape
from shapely import affinity

BOARD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BOARD))
from checks import Report
from verify_gerber import COPPER, DRILLS, NAME, OTHER, gerber_shapes, holes

MIL = 0.0254
TOLERANCE = 0.01  # mm
LAYERS = {
    "F.Cu": 1, "B.Cu": 2, "F.SilkS": 3, "B.SilkS": 4, "F.Mask": 5, "B.Mask": 6, "F.Paste": 7, "B.Paste": 8,
    "Edge.Cuts": 11, "In1.Cu": 15, "In2.Cu": 16,
}  # fmt: skip
ALL = 12  # layer of a pad that goes through the board
OPENINGS = {
    "topSolder": "F.Mask",
    "bottomSolder": "B.Mask",
    "topPaste": "F.Paste",
    "bottomPaste": "B.Paste",
}
# What kicad_easyeda compares and this script draws: texts are lines in the EasyEDA file
DRAWN = {"figures on silkscreen, mask and stencil"}

Attributes = dict[str, dict[str, str]]


class Project:
    def __init__(self, path: Path) -> None:
        with zipfile.ZipFile(path) as z:
            self.text = z.read(f"{NAME}.epru").decode()
        self.docs: list[list[tuple[dict[str, Any], dict[str, Any]]]] = []
        for line in self.text.splitlines():
            head, body = (json.loads(t) for t in line.removesuffix("|").split("||", 1))
            if head["type"] == "DOCHEAD":
                self.docs.append([])
            self.docs[-1].append((head, body))

    def documents(
        self, kind: str
    ) -> dict[str, list[tuple[dict[str, Any], dict[str, Any]]]]:
        return {d[0][1]["uuid"]: d for d in self.docs if d[0][1]["docType"] == kind}

    def one(self, kind: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        (doc,) = self.documents(kind).values()
        return doc


def parts_of(
    doc: list[tuple[dict[str, Any], dict[str, Any]]],
) -> tuple[dict[str, dict[str, Any]], Attributes]:
    """The components with a designator, and their attributes"""
    values: Attributes = defaultdict(dict)
    for head, body in doc:
        if head["type"] == "ATTR":
            values[body.get("parentId", "")][body["key"]] = body["value"]
    places = {head["id"]: body for head, body in doc if head["type"] == "COMPONENT"}
    named = {
        values[i]["Designator"]: i
        for i in places
        if values[i].get("Designator", "").strip("#")
    }
    named = {ref: i for ref, i in named.items() if not ref.startswith("#")}
    return {ref: places[i] for ref, i in named.items()}, {
        ref: values[i] for ref, i in named.items()
    }


# --- Layers as EasyEDA draws them ----------------------------------------------------------------


def points(path: list[Any]) -> list[tuple[float, float]]:
    """A path of lines and arcs as points, in the units of the file"""
    found = [(path[0], path[1])]
    at, word = 2, ""
    while at < len(path):
        if isinstance(path[at], str):
            word, at = path[at], at + 1
        if word == "ARC":
            angle, (x0, y0), (x1, y1) = (
                math.radians(path[at]),
                found[-1],
                path[at + 1 : at + 3],
            )
            at += 3
            mx, my, k = (x0 + x1) / 2, (y0 + y1) / 2, 0.5 / math.tan(angle / 2)
            cx, cy = mx - k * (y1 - y0), my + k * (x1 - x0)
            steps = max(2, math.ceil(abs(angle) / 0.05))
            turns = [angle * n / steps for n in range(1, steps + 1)]
            found += [
                (
                    cx + (x0 - cx) * math.cos(t) - (y0 - cy) * math.sin(t),
                    cy + (x0 - cx) * math.sin(t) + (y0 - cy) * math.cos(t),
                )
                for t in turns
            ]
        elif word == "L":
            found.append((path[at], path[at + 1]))
            at += 2
        else:
            raise ValueError(f"Unknown path: {path[:6]}")
    return found


def line(path: list[Any], width: float) -> Shape:
    if path[0] == "CIRCLE":
        return (
            shapely.Point(path[1:3])
            .buffer(path[3], quad_segs=64)
            .exterior.buffer(width / 2)
        )
    if path[0] == "R":
        x, y, w, h = path[1:5]  # from the top left corner down
        return shapely.box(x, y - h, x + w, y).exterior.buffer(width / 2)
    return shapely.LineString(points(path)).buffer(width / 2)


def area(path: list[Any]) -> Shape:
    """The first ring without the others"""
    rings = [shapely.Point(r[1:3]).buffer(r[3], quad_segs=64) if r[0] == "CIRCLE" else shapely.Polygon(points(r)).buffer(0)
             for r in (path if isinstance(path[0], list) else [path])]  # fmt: skip
    return rings[0].difference(shapely.union_all(rings[1:]))


def rounded(width: float, height: float, percent: float, more: float) -> Shape:
    """A rectangle with round corners (100: the short sides are half circles), larger by `more`"""
    radius = min(width, height) / 2 * percent / 100
    core = shapely.box(
        radius - width / 2, radius - height / 2, width / 2 - radius, height / 2 - radius
    )
    return core.buffer(radius, quad_segs=32).buffer(more, quad_segs=32)


def pad_shapes(body: dict[str, Any], rules: dict[str, float]) -> dict[str, Shape]:
    """The openings and the copper ("") of a pad in its own position"""
    pad = body["defaultPad"]
    if (
        pad["padType"] not in ("RECT", "OVAL", "ELLIPSE")
        or body["specialPad"]
        or body["padOffsetX"]
        or body["padOffsetY"]
    ):
        raise ValueError(f"Unknown pad: {body}")
    percent = pad["radius"] if pad["padType"] == "RECT" else 100
    given = {side: body[f"{side}Expansion"] for side in OPENINGS}
    # With one value given, the editor does not use the rules for the others
    use = (
        rules
        if all(v is None for v in given.values())
        else {side: v or 0.0 for side, v in given.items()}
    )
    sides = {ALL: ("top", "bottom"), 1: ("top",), 2: ("bottom",)}[body["layerId"]]
    shapes = {OPENINGS[side]: rounded(pad["width"], pad["height"], percent, more) for side, more in use.items()
              if side.startswith(sides) and not (body["hole"] and side.endswith("Paste"))}  # fmt: skip
    return {"": rounded(pad["width"], pad["height"], percent, 0.0)} | shapes


def draw(project: Project) -> dict[str, Shape]:
    board, footprints = project.one("PCB"), project.documents("FOOTPRINT")
    names = {number: name for name, number in LAYERS.items()}
    found: dict[str, list[Shape]] = defaultdict(list)
    setup = {
        json.loads(head["id"])[1]: body["ruleContext"]
        for head, body in board
        if head["type"] == "RULE"
    }
    rules = {
        f"{side}{what}": setup[what.upper()][f"pad{side.title()[:3]}Expan"]
        for side in ("top", "bottom")
        for what in ("Solder", "Paste")
    }
    if min(setup["SOLDER"][f"via{side}Expan"] for side in ("Top", "Bot")) > -100:
        raise ValueError("The solder mask is open on the vias")
    places, values = parts_of(board)
    records: list[tuple[dict[str, Any], str, dict[str, Any] | None]] = [
        (body, head["type"], None) for head, body in board
    ]
    for ref, part in places.items():
        records += [
            (body, head["type"], part)
            for head, body in footprints[values[ref]["Footprint"]]
        ]
    pens = {head["id"]: body for head, body in board if head["type"] == "POUR"}

    def put(name: str, shape: Shape, place: dict[str, Any] | None) -> None:
        if place:
            if (
                place["layerId"] == LAYERS["B.Cu"]
            ):  # the footprint is a view from the side of the part
                shape = affinity.scale(shape, -1, 1, origin=(0, 0))
                name = {"F.": "B.", "B.": "F."}.get(name[:2], name[:2]) + name[2:]
            shape = affinity.translate(
                affinity.rotate(shape, place["angle"], origin=(0, 0)),
                place["x"],
                place["y"],
            )
        found[name].append(affinity.scale(shape, MIL, MIL, origin=(0, 0)))

    for head, body in board:
        if head["type"] == "POURED":
            pour = pens[json.loads(head["id"])[1]]
            for piece in body["pourFill"]:  # units of 10 mil
                shape = affinity.scale(area(piece["path"]), 10, 10, origin=(0, 0))
                put(
                    names[pour["layerId"]],
                    shape.buffer(pour["pourType"]["fineness"] / 2, quad_segs=16),
                    None,
                )
    for body, kind, place in records:
        layer = names.get(body.get("layerId", 0), "")
        if kind == "LINE" and layer:
            put(
                layer,
                shapely.LineString(
                    [(body["startX"], body["startY"]), (body["endX"], body["endY"])]
                ).buffer(body["width"] / 2),
                place,
            )
        elif kind == "POLY" and layer:
            put(layer, line(body["path"], body["width"]), place)
        elif kind == "FILL" and layer:
            put(layer, area(body["path"]), place)
        elif kind == "VIA":
            centre = shapely.Point(body["centerX"], body["centerY"])
            for name in COPPER:
                put(name, centre.buffer(body["viaDiameter"] / 2, quad_segs=32), place)
            put("PTH", centre.buffer(body["holeDiameter"] / 2, quad_segs=32), place)
        elif kind == "PAD":
            at = lambda s, turn=0.0, body=body: affinity.translate(
                affinity.rotate(s, body["padAngle"] + turn, origin=(0, 0)),
                body["centerX"],
                body["centerY"],
            )
            hole = body["hole"]
            if hole:
                put(
                    "PTH" if body["plated"] else "NPTH",
                    at(
                        rounded(hole["width"], hole["height"], 100, 0.0),
                        body["relativeAngle"],
                    ),
                    place,
                )
            for name, shape in pad_shapes(body, rules).items():
                if name:
                    put(name, at(shape), place)
                elif body["plated"]:
                    for copper in COPPER if body["layerId"] == ALL else [layer]:
                        put(copper, at(shape), place)
        elif kind in ("ARC", "STRING", "IMAGE") and layer:
            raise ValueError(f"{kind} on {layer}: this script cannot draw it")
    return {name: shapely.union_all(shapes) for name, shapes in found.items()}


def ordered(folder: Path) -> dict[str, Shape]:
    """The same layers from gerbers.zip"""
    with zipfile.ZipFile(BOARD / "manufacturing/gerbers.zip") as z:
        z.extractall(folder)
    found = {
        name: shapely.union_all(gerber_shapes(folder / f"{NAME}-{file}"))
        for name, file in {**COPPER, **OTHER}.items()
    }
    for name, file in DRILLS.items():
        found[name] = shapely.union_all(
            [
                place.buffer(size / 2, quad_segs=32)
                for place, size in holes(folder / f"{NAME}-{file}")
            ]
        )
    return found


def center(outline: Shape) -> Shape:
    """The board inside the center of the outline. The width of the line has no meaning."""
    (hole,) = outline.interiors
    return shapely.Polygon(outline.exterior).buffer(
        -outline.area / (outline.exterior.length + hole.length), join_style="mitre"
    )


def unlike(a: Shape, b: Shape) -> float:
    """Area in mm2 that only one of the two has, without a rim as wide as the tolerance"""
    return sum(
        one.difference(other.buffer(TOLERANCE)).area for one, other in ((a, b), (b, a))
    )


# --- Checks --------------------------------------------------------------------------------------


def rows(name: str) -> list[dict[str, str]]:
    with (BOARD / "manufacturing" / name).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def check_format(rep: Report, project: Project, work: Path) -> None:
    (work / f"{NAME}.epru").write_text(project.text, encoding="utf-8")
    out = subprocess.run(
        ["easyeda-validate", str(work / f"{NAME}.epru"), "--json"],
        check=False,  # the result has the problems
        capture_output=True,
        text=True,
    ).stdout
    result = json.loads(out)
    rep.no_problems(
        [json.dumps(p) for p in result["problems"]]
        + ([] if result["ok"] else ["not accepted"]),
        "EasyEDA accepts the format",
    )


def check_layers(rep: Report, project: Project, work: Path) -> None:
    ours, theirs = ordered(work / "gerbers"), draw(project)
    nothing = shapely.Polygon()
    bad = []
    for name in sorted(ours.keys() | theirs.keys()):
        a, b = (layers.get(name, nothing) for layers in (ours, theirs))
        if name == "Edge.Cuts":
            a, b = center(a), center(b)
        if name in COPPER:  # the drill removes this copper
            a, b = (s.difference(theirs["NPTH"].buffer(TOLERANCE)) for s in (a, b))
        if a.is_empty != b.is_empty or unlike(a, b) > 1e-3:
            bad.append(
                f"{name}: {a.area:.3f} mm2 in gerbers.zip, {b.area:.3f} mm2 in EasyEDA, {unlike(a, b):.3f} mm2 different"
            )
    rep.no_problems(
        bad,
        f"{len(ours)} layers and drill files are the same as in gerbers.zip ({TOLERANCE} mm)",
    )


def check_nets(rep: Report, path: Path, work: Path) -> None:
    source = kicad_easyeda.read_source(BOARD / f"{NAME}.kicad_pcb", "kicad-cli", work)
    differences = kicad_easyeda.board_off(source.sent, easyeda_pro.read_board(path))
    rep.no_problems([x for what, lines in differences.items() if what not in DRAWN for x in lines],
          f"The objects and nets of the board are the same as in KiCad ({len(source.sent.pads)} pads, {len(source.sent.segments)} tracks)")  # fmt: skip
    pins = {
        p: n
        for p, n in kicad_easyeda._pins(easyeda_pro.read_schematic(path)).items()
        if not p[0].startswith("#")
    }
    rep.no_problems([f"{p}: {source.pins.get(p)} in KiCad, {pins.get(p)} in EasyEDA" for p in sorted({*pins, *source.pins})
           if p not in pins or p not in source.pins or (pins[p] or None) != (source.pins[p] or None)],
          f"The {len(source.pins)} pins of the schematic have the same nets as in KiCad")  # fmt: skip


def check_parts(rep: Report, project: Project) -> None:
    """LCSC numbers, positions and properties of the parts."""
    places, board = parts_of(project.one("PCB"))
    _, sheet = parts_of(project.one("SCH_PAGE"))
    bom = {ref: r for r in rows("bom_jlcpcb.csv") for ref in r["Designator"].split(",")}
    rep.no_problems([f"{ref}: {a.get('Supplier Part')}, {a['Add into BOM']}" for ref, a in sorted(board.items())
           if (a.get("Supplier Part"), a["Add into BOM"]) != ((bom[ref]["JLCPCB Part #"], "yes") if ref in bom else (None, "no"))]
          + [f"{ref}: not in EasyEDA" for ref in bom.keys() - board.keys()],
          f"{len(bom)} parts have the LCSC number of bom_jlcpcb.csv, the other parts are not in the BOM")  # fmt: skip
    cpl = rows("cpl_jlcpcb.csv")
    rep.no_problems([f"{r['Designator']}: {r}, EasyEDA {where}" for r in cpl
           if (where := tuple(places[r["Designator"]][k] for k in ("x", "y", "angle", "layerId")))
           and (math.dist([v * MIL for v in where[:2]], [float(r[k].removesuffix("mm")) for k in ("Mid X", "Mid Y")]) > 1e-3
                or where[2] % 360 != float(r["Rotation"]) % 360 or where[3] != {"Top": 1, "Bottom": 2}[r["Layer"]])],
          f"{len(cpl)} parts have the position and rotation of cpl_jlcpcb.csv")  # fmt: skip
    keys = {k for a in sheet.values() for k in a} & {
        k for a in board.values() for k in a
    }
    rep.no_problems([f"{ref}: {k}" for ref in sheet.keys() | board.keys() for k in sorted(keys)
           if (sheet.get(ref, {}).get(k) != board.get(ref, {}).get(k) if ref in sheet else k == "Convert to PCB" and board[ref][k] != "no")],
          f"The schematic and the board have the same data for {len(sheet)} parts")  # fmt: skip


def check_symbols(rep: Report, project: Project) -> None:
    """Two faults that EasyEDA_conv does not find, but the DRC of the editor does."""
    places, _ = parts_of(project.one("PCB"))
    _, sheet = parts_of(project.one("SCH_PAGE"))
    drawn = project.one("SCH_PAGE")
    symbols = [
        (head["id"], body) for head, body in drawn if head["type"] == "COMPONENT"
    ]
    flags = {body["parentId"]: body["value"] for head, body in drawn
             if head["type"] == "ATTR" and body["key"] == "Global Net Name"}  # fmt: skip
    ends = {(round(body[x], 2), round(body[y], 2)) for head, body in drawn if head["type"] == "LINE"
            for x, y in (("startX", "startY"), ("endX", "endY"))}  # fmt: skip
    rep.no_problems([f"{flags[i]} at {at}" for i, body in symbols
           if i in flags and (at := (round(body["x"], 2), round(body["y"], 2))) not in ends],
          f"{len(flags)} net symbols of the schematic have a wire")  # fmt: skip
    # The editor gives this number to each part of the schematic: $1I<number>, or the letters of an ID such as "gge3"
    numbers = {}
    for n, (i, _) in enumerate(symbols, 1):
        short = re.fullmatch(r"([a-zA-Z]+)\d+", i)
        numbers[i] = f"$1{short[1] if short else 'I'}{n}"
    names = {body["value"]: body["parentId"] for head, body in drawn
             if head["type"] == "ATTR" and body["key"] == "Designator"}  # fmt: skip
    rep.no_problems([f"{ref}: {mine}, in the editor {numbers[names[ref]]}" for ref in sorted(sheet)
           if (mine := places[ref]["attrs"]["Channel ID"]) != numbers[names[ref]]],
          "The parts of the board have the numbers of the parts in the schematic")  # fmt: skip


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    project = Project(path)
    rep = Report()
    with tempfile.TemporaryDirectory() as tmp:
        check_format(rep, project, Path(tmp))
        check_layers(rep, project, Path(tmp))
        check_nets(rep, path, Path(tmp))
    check_parts(rep, project)
    check_symbols(rep, project)
    return 1 if rep.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
