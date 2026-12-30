#!/usr/bin/env python3
"""Write logo.json: the DuckPilot logo for the top silkscreen.

The shapes are a manual trace of the splash image duckpilot-splash.png (git commit a5b3248),
without the dust and the ground. The unit of the coordinates is 1/3 pixel of that image. The
script removes all lines and gaps that are too narrow for the silkscreen process.

  nix shell --impure --expr 'with (builtins.getFlake "nixpkgs").legacyPackages.${builtins.currentSystem};
    python3.withPackages (p: [ p.shapely ])' -c python3 make_logo.py
"""

from __future__ import annotations

import json
from pathlib import Path

from shapely import affinity
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

X, Y, HEIGHT = 37.0, 0.5, 6.5  # mm on the board: upper left corner and height
MIN_LINE = 0.15  # mm
TOP, BOTTOM, LEFT = -239, 1675, 35
SCALE = HEIGHT / (BOTTOM - TOP)
GAP = 0.16 / SCALE  # dark line around each shape


def smooth(pts: list, closed: bool = True, rounds: int = 3) -> list:
    """Chaikin corner cutting."""
    for _ in range(rounds):
        pairs = list(zip(pts, pts[1:] + pts[:1] if closed else pts[1:]))
        out = [] if closed else [pts[0]]
        for (ax, ay), (bx, by) in pairs:
            out += [(0.75 * ax + 0.25 * bx, 0.75 * ay + 0.25 * by)]
            out += [(0.25 * ax + 0.75 * bx, 0.25 * ay + 0.75 * by)]
        pts = out if closed else [*out, pts[-1]]
    return pts


def poly(*pts: tuple) -> Polygon:
    return Polygon(smooth(list(pts))).buffer(0)


def line(width: float, *pts: tuple) -> Polygon:
    return LineString(smooth(list(pts), closed=False)).buffer(width / 2)


def ellipse(cx: float, cy: float, rx: float, ry: float, angle: float = 0) -> Polygon:
    return affinity.rotate(affinity.scale(Point(cx, cy).buffer(1), rx, ry), angle)


art = Polygon()


def white(shape: Polygon) -> None:
    """Add a shape in front of the others, with a dark line around it."""
    global art
    art = art.difference(shape.buffer(GAP)).union(shape)


def dark(shape: Polygon) -> None:
    global art
    art = art.difference(shape)


def head(shape: Polygon) -> Polygon:
    return affinity.translate(
        affinity.scale(shape, 1.45, 1.45, origin=(1000, 694)), 0, 12
    )


# fmt: off
# Seat
white(poly((1230, 540), (1290, 512), (1400, 512), (1510, 540), (1560, 585), (1552, 700), (1530, 800), (1440, 800), (1390, 700), (1300, 610)))
dark(line(GAP, (1440, 550), (1480, 640), (1462, 800)))
# Rear wheel and fender
white(poly((1690, 905), (1745, 935), (1760, 1000), (1742, 1080), (1690, 1145), (1620, 1190), (1500, 1225), (1520, 1130), (1570, 1010), (1630, 930)))
dark(ellipse(1690, 1050, 24, 42, 25))
white(poly((1440, 910), (1480, 835), (1560, 792), (1640, 805), (1722, 868), (1640, 895), (1580, 980), (1530, 1090), (1500, 1215), (1470, 1230), (1420, 1170), (1430, 1010)))
# Sleeve
white(poly((1290, 620), (1350, 655), (1400, 730), (1440, 830), (1430, 865), (1290, 850), (1265, 780), (1240, 720), (1262, 650)))
# Side of the car
white(poly((1125, 1010), (1160, 1035), (1230, 1055), (1300, 1040), (1400, 960), (1430, 930), (1422, 1010), (1408, 1190), (1170, 1350), (1165, 1290), (1100, 1220), (1020, 1190), (890, 1210), (960, 1160), (1110, 1130)))
# Front wheel on the far side
white(poly((300, 1055), (200, 1070), (110, 1145), (52, 1260), (36, 1370), (52, 1475), (110, 1530), (230, 1552), (350, 1525), (320, 1400), (280, 1200)))
dark(poly((290, 1200), (235, 1270), (208, 1370), (228, 1460), (290, 1505), (380, 1510), (330, 1400)))
# Hood
white(poly((305, 1035), (370, 960), (480, 870), (600, 818), (720, 803), (850, 828), (960, 880), (1060, 960), (1118, 1020), (1118, 1125), (1040, 1135), (900, 1180), (780, 1270), (690, 1390), (600, 1585), (480, 1565), (375, 1535), (330, 1450), (285, 1300), (272, 1180), (285, 1090)))
dark(line(GAP, (300, 1060), (420, 1125), (600, 1145), (760, 1115), (960, 1040)))
dark(line(GAP, (420, 1290), (480, 1370), (570, 1380), (650, 1330)))
# Front wheel on the near side
white(poly((1000, 1200), (1080, 1222), (1150, 1290), (1174, 1390), (1152, 1500), (1080, 1612), (990, 1672), (900, 1678), (828, 1612), (796, 1500), (816, 1370), (880, 1260), (940, 1212)))
dark(ellipse(1052, 1480, 72, 135, 12))
white(ellipse(1052, 1480, 24, 48, 12))
# Head: eyes, beak, cap, goggles. It is larger than in the image, so that the face stays clear
white(head(poly((1190, 330), (1275, 390), (1255, 470), (1190, 470), (1200, 400))))
white(head(ellipse(815, 405, 66, 112)))
white(head(ellipse(1045, 405, 132, 112)))
dark(head(ellipse(824, 408, 26, 44)))
dark(head(ellipse(1010, 393, 36, 36)))
white(head(poly((688, 580), (720, 548), (830, 512), (835, 468), (890, 450), (960, 478), (1050, 512), (1150, 480), (1200, 452), (1255, 470), (1265, 520), (1220, 575), (1100, 645), (1030, 685), (930, 694), (885, 665), (865, 625), (820, 618), (730, 622))))
dark(head(poly((745, 584), (800, 562), (880, 570), (980, 600), (1060, 604), (1135, 585), (1060, 634), (990, 648), (925, 640), (880, 606), (830, 588))))
white(head(poly((775, 160), (825, 90), (890, 55), (970, 42), (1060, 52), (1150, 105), (1215, 180), (1250, 240), (1310, 300), (1290, 380), (1180, 325), (1100, 296), (900, 288), (790, 300), (740, 338), (670, 346), (645, 320), (690, 296), (765, 270), (725, 225), (730, 165))))
dark(head(poly((762, 150), (762, 222), (838, 212), (850, 124))))
dark(head(poly((886, 118), (882, 212), (1030, 232), (1046, 160))))
dark(head(line(26, (1040, 190), (1130, 200), (1210, 235), (1310, 330))))
# Handlebar, hands and steering wheel
white(poly((330, 735), (330, 785), (480, 808), (480, 752)))
white(poly((480, 715), (540, 682), (625, 670), (662, 710), (680, 750), (625, 800), (600, 822), (505, 840), (468, 790)))
dark(line(30, (545, 730), (535, 790), (550, 850)))
white(line(46, (640, 790), (690, 755), (780, 742), (900, 762), (1000, 818), (1070, 880), (1082, 935)))
white(poly((1235, 850), (1455, 872), (1448, 935), (1235, 905)))
white(poly((1115, 735), (1200, 740), (1265, 768), (1298, 840), (1240, 880), (1225, 938), (1150, 945), (1080, 870), (1062, 820)))
dark(line(30, (1165, 830), (1150, 880), (1160, 950)))
# fmt: on

art = affinity.translate(art, -LEFT, -TOP)
art = affinity.scale(art, SCALE, SCALE, origin=(0, 0))
r = MIN_LINE / 2 - 0.005
art = art.buffer(-r).buffer(r)  # remove narrow lines
art = art.buffer(r * 0.9).buffer(-r * 0.9)  # fill narrow gaps
art = affinity.translate(art, X, Y).simplify(0.008)


def without_holes(shape: Polygon) -> list[Polygon]:
    """A KiCad polygon has no holes: cut through each hole. The parts overlap by 0.01 mm."""
    if not shape.interiors:
        return [shape]
    cx = Polygon(shape.interiors[0]).centroid.x
    x0, y0, x1, y1 = shape.bounds
    parts = [box(x0, y0, cx + 0.005, y1), box(cx - 0.005, y0, x1, y1)]
    out = []
    for part in parts:
        cut = shape.intersection(part)
        for g in getattr(cut, "geoms", [cut]):
            if g.area > 1e-4:
                out += without_holes(g)
    return out


polys = [
    [[round(x, 3), round(y, 3)] for x, y in p.exterior.coords[:-1]]
    for g in getattr(art, "geoms", [art])
    if g.area > MIN_LINE**2
    for p in without_holes(unary_union(g))
]
path = Path(__file__).resolve().parent / "logo.json"
path.write_text("[\n" + ",\n".join(json.dumps(p) for p in polys) + "\n]\n")
print(f"{path}: {len(polys)} polygons, bounds {[round(v, 2) for v in art.bounds]} mm")
