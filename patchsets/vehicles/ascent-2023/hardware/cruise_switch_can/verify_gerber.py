#!/usr/bin/env python3
"""Bare-board test of the final order files: gerbers.zip and cpl_jlcpcb.csv.

KiCad makes the Gerber files and KiCad DRC examines its own board file, so these two cannot find an
error in the export, or an old file in the zip. This check reads the zip (the file that JLCPCB
gets) with a different Gerber reader (gerbonara), makes the copper shapes, and connects the layers
through the plated holes. Then it does the same work as the electrical test at the factory:

  1. Each pad of generate_board.py is on copper, and the copper connects exactly the pads of its net.
     CRG and GND are connected only at NT1.
  2. Distances on the finished board: copper to copper, copper to hole, hole to hole, annular ring,
     copper to board edge.
  3. Solder mask and paste: each pad is open, each SMD pad gets paste on its full area, no via is open.
  4. Each pad of the JLCPCB (EasyEDA) footprint, at the position and rotation in the CPL file, is
     on a paste opening (SMD) or a plated hole (THT), and on the copper of the correct net.

Needs python3 with gerbonara and shapely.
"""

from __future__ import annotations

import csv
import sys
import tempfile
import warnings
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import combinations, pairwise
from pathlib import Path

from gerbonara import ExcellonFile, GerberFile
from gerbonara.graphic_objects import Flash, Line
from gerbonara.utils import MM
from shapely import Geometry as Shape
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_board as gb
from checks import Report
from verify_jlc import PAD_ALIAS

Hole = tuple[Shape, float]  # center point or slot line, diameter

NAME = "cruise_switch_can"
COPPER = {"F.Cu": "F_Cu.gtl", "In1.Cu": "In1_Cu.g1", "In2.Cu": "In2_Cu.g2", "B.Cu": "B_Cu.gbl"}  # fmt: skip
OTHER = {
    "F.Mask": "F_Mask.gts",
    "B.Mask": "B_Mask.gbs",
    "F.Paste": "F_Paste.gtp",
    "B.Paste": "B_Paste.gbp",
    "F.SilkS": "F_Silkscreen.gto",
    "B.SilkS": "B_Silkscreen.gbo",
    "Edge.Cuts": "Edge_Cuts.gm1",
}
DRILLS = {"PTH": "PTH.drl", "NPTH": "NPTH.drl"}

# JLCPCB limits for a 4-layer board with 1 oz outer copper, with margin (mm)
MIN_COPPER_GAP = 0.13
MIN_HOLE_TO_COPPER = 0.20  # not plated hole, or plated hole to other copper
MIN_HOLE_TO_HOLE = 0.25
MIN_ANNULAR_RING = 0.12
MIN_EDGE = 0.30
MIN_TEXT_LINE = 0.15
MIN_TEXT_TO_MASK = 0.15  # JLCPCB removes silkscreen that is nearer to an opening
ARC_ERROR = 0.005
# Part of the pad rectangle that must be there. The corners of most pads are round.
MIN_COPPER, MIN_MASK, MIN_PASTE = 0.75, 0.80, 0.90


def shape_of(prim) -> Shape:
    """Shapely geometry of a gerbonara graphic primitive."""
    poly = prim.to_arc_poly().approximate_arcs(max_error=ARC_ERROR)
    return Polygon(poly.outline).buffer(0)


def parts(area: Shape) -> list[Shape]:
    return list(getattr(area, "geoms", [area]))


def gerber_shapes(path: Path) -> list[Shape]:
    """Separate areas of one layer, with the clear polarity applied in the file order."""
    dark: list[Shape] = []
    for obj in GerberFile.open(path).objects:
        for prim in obj.to_primitives(MM):
            if prim.is_zero_size():
                continue
            shape = shape_of(prim)
            if prim.polarity_dark:
                dark.append(shape)
            else:
                dark = [unary_union(dark).difference(shape)]
    return parts(unary_union(dark))


def text_shapes(path: Path) -> list[Shape]:
    """Silkscreen lines that are as wide as text. The part outlines of KiCad are 0.12 mm."""
    return [
        shape_of(prim)
        for obj in GerberFile.open(path).objects
        if isinstance(obj, Line) and obj.aperture.equivalent_width(MM) >= MIN_TEXT_LINE
        for prim in obj.to_primitives(MM)
    ]


def holes(path: Path) -> list[Hole]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        drill = ExcellonFile.open(path)
    out = []
    for o in drill.objects:
        d = o.tool.diameter if o.unit == MM else o.tool.diameter * 25.4
        mm = o.converted(MM)
        if isinstance(mm, Flash):
            out.append((Point(mm.x, mm.y), d))
        else:
            out.append((LineString([(mm.x1, mm.y1), (mm.x2, mm.y2)]), d))
    return out


def all_pads() -> list[gb.PadInfo]:
    return [p for c in gb.COMPONENTS for p in gb.parse_footprint_pads(c)[1]]


def layer_of(ref: str) -> str:
    return next(c.layer for c in gb.COMPONENTS if c.ref == ref)


def pad_box(p: gb.PadInfo) -> Shape:
    return box(p.wx - p.sx / 2, -p.wy - p.sy / 2, p.wx + p.sx / 2, -p.wy + p.sy / 2)


def net_tie_cut() -> Shape:
    """A cut through NT1 at the edge of its CRG pad: without it, CRG and GND are one net. The GND
    area touches the other part of the tie."""
    nt1 = [p for p in all_pads() if p.comp_ref == "NT1"]
    a, b = (Point(p.wx, -p.wy) for p in sorted(nt1, key=lambda p: p.net))
    ux, uy = (b.x - a.x) / a.distance(b), (b.y - a.y) / a.distance(b)
    at = Point(a.x + 0.23 * ux, a.y + 0.23 * uy)
    return LineString(
        [(at.x - 0.27 * uy, at.y + 0.27 * ux), (at.x + 0.27 * uy, at.y - 0.27 * ux)]
    ).buffer(0.02, cap_style="flat")


@dataclass
class Order:
    """Content of gerbers.zip."""

    copper: dict[str, list[Shape]]  # layer -> separate areas, with the cut through NT1
    other: dict[str, Shape]  # mask, paste and silkscreen
    edge: Shape
    text: dict[str, list[Shape]]  # side -> lines of the texts
    pth: list[Hole]
    npth: list[Hole]
    cut: Shape
    tie: Shape  # copper of NT1 in the cut


def read_order(rep: Report) -> Order | None:
    zip_path = gb.MFG_DIR / "gerbers.zip"
    files = {k: f"{NAME}-{v}" for k, v in {**COPPER, **OTHER, **DRILLS}.items()}
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(zip_path) as z:
        wrong = sorted(set(z.namelist()) ^ set(files.values()))
        rep.check(
            not wrong,
            f"{zip_path.name} has exactly the {len(files)} files for the order"
            + (f": {wrong}" if wrong else ""),
        )
        if wrong:
            return None
        z.extractall(tmp)
        path = {k: Path(tmp) / v for k, v in files.items()}
        rep.check(
            all(
                (gb.GERBER_DIR / p.name).read_bytes() == p.read_bytes()
                for p in path.values()
            ),
            "The files in the zip are the same as in gerbers/",
        )
        copper = {layer: gerber_shapes(path[layer]) for layer in COPPER}
        cut = net_tie_cut()
        front = unary_union(copper["F.Cu"])
        copper["F.Cu"] = parts(front.difference(cut))
        return Order(
            copper=copper,
            other={
                k: unary_union(gerber_shapes(path[k]))
                for k in OTHER
                if k != "Edge.Cuts"
            },
            edge=unary_union(gerber_shapes(path["Edge.Cuts"])),
            text={s: text_shapes(path[f"{s}.SilkS"]) for s in ("F", "B")},
            pth=holes(path["PTH"]),
            npth=holes(path["NPTH"]),
            cut=cut,
            tie=front.intersection(cut),
        )


Area = tuple[str, int]  # layer, number of the area in this layer


class Board:
    """The copper areas, connected through the plated holes (union-find)."""

    def __init__(self, order: Order) -> None:
        self.copper = order.copper
        self.parent: dict[Area, Area] = {}
        self.trees = {layer: STRtree(shapes) for layer, shapes in self.copper.items()}
        for line, d in order.pth:
            wall = line.buffer(d / 2 + 0.01).boundary
            for a, b in pairwise(self.touching(wall)):
                self.parent[self.find(a)] = self.find(b)
        # Copper of each net of the design, and the nets on each connected copper
        self.copper_of: dict[str, set[Area]] = {}
        self.nets_on: dict[Area, set[str]] = {}

    def find(self, a: Area) -> Area:
        self.parent.setdefault(a, a)
        while self.parent[a] != a:
            self.parent[a] = self.parent[self.parent[a]]
            a = self.parent[a]
        return a

    def touching(self, shape: Shape, layer: str = "") -> list[Area]:
        return [
            (name, int(i))
            for name in ([layer] if layer else self.copper)
            for i in self.trees[name].query(shape, predicate="intersects")
        ]

    def add_pad(self, net: str, area: Area) -> None:
        copper = self.find(area)
        self.copper_of.setdefault(net, set()).add(copper)
        self.nets_on.setdefault(copper, set()).add(net)

    def net_at(self, layer: str, point: Shape) -> str | None:
        """The net of the copper at this point. None: no copper, or not only one net."""
        found = self.touching(point, layer)
        nets = self.nets_on.get(self.find(found[0]), set()) if found else set()
        return next(iter(nets)) if len(nets) == 1 else None


def check_outline(rep: Report, order: Order) -> None:
    ring = parts(order.edge)[0]
    x1, y1, x2, y2 = ring.bounds
    half = (x2 - x1 - (ring.interiors[0].bounds[2] - ring.interiors[0].bounds[0])) / 4
    size = (round(x2 - x1 - 2 * half, 3), round(y2 - y1 - 2 * half, 3))
    rep.check(
        len(ring.interiors) == 1 and size == (gb.BOARD_W, gb.BOARD_H),
        f"The outline is one closed rectangle of {size[0]:g} x {size[1]:g} mm",
    )


def check_connections(rep: Report, order: Order, board: Board) -> None:
    """1. Each pad is on copper, and one connected copper for each net."""
    lost, small, unused = [], [], 0
    for p in all_pads():
        if p.is_npth:
            continue
        name = f"{p.comp_ref}.{p.pad_num}"
        for layer in ["F.Cu", "B.Cu"] if p.is_th else [layer_of(p.comp_ref)]:
            found = board.touching(Point(p.wx, -p.wy), layer)
            if not found:
                lost.append(f"{name} on {layer}")
                continue
            pad, copper = pad_box(p), board.copper[layer][found[0][1]]
            if copper.intersection(pad).area < MIN_COPPER * pad.area:
                small.append(f"{name} on {layer}")
            board.add_pad(p.net or f"open:{name}", found[0])
            unused += not p.net
    rep.check(
        not lost,
        f"All pads are on copper{': missing ' + ', '.join(lost) if lost else ''}",
    )
    rep.check(
        not small,
        f"All pads have their full size{': ' + ', '.join(small) if small else ''}",
    )
    opens = [n for n, areas in board.copper_of.items() if len(areas) > 1]
    shorts = [sorted(n) for n in board.nets_on.values() if len(n) > 1]
    n_nets = sum(not n.startswith("open:") for n in board.copper_of)
    rep.check(
        not opens,
        f"{n_nets} nets: no open connection{': ' + str(opens) if opens else ''}",
    )
    rep.check(
        not shorts,
        f"{n_nets} nets and {unused} unused pads: no short circuit"
        + (f": {shorts}" if shorts else " (CRG and GND separate without NT1)"),
    )
    rep.check(
        order.tie.area >= 0.04 * 0.45,
        f"NT1 connects CRG and GND ({order.tie.area / 0.04:.2f} mm wide)",
    )
    islands = sum(
        board.find((layer, i)) not in board.nets_on
        for layer, shapes in board.copper.items()
        for i in range(len(shapes))
    )
    rep.check(not islands, f"No copper without a net ({islands} islands)")


def check_copper_gaps(rep: Report, order: Order, board: Board) -> None:
    """2. Copper to copper and to the board edge."""
    for layer, shapes in board.copper.items():
        # The cut through NT1 is not on the real board
        near_cut = order.cut.buffer(0.35) if layer == "F.Cu" else Polygon()
        shapes = [s.difference(near_cut) for s in shapes]
        gap = min(
            (
                shapes[i].distance(shapes[j])
                for i in range(len(shapes))
                for j in board.trees[layer].query(shapes[i].buffer(0.3))
                if i < j and board.find((layer, i)) != board.find((layer, int(j)))
            ),
            default=9.0,
        )
        x1, y1, x2, y2 = unary_union(shapes).bounds
        edge_gap = min(x1, gb.BOARD_W - x2, -y2, gb.BOARD_H + y1)
        rep.check(
            gap >= MIN_COPPER_GAP and edge_gap >= MIN_EDGE - 1e-6,
            f"{layer}: copper gap {gap:.3f} mm (minimum {MIN_COPPER_GAP}), "
            f"to the board edge {edge_gap:.2f} mm (minimum {MIN_EDGE})",
        )


def check_holes(rep: Report, order: Order, board: Board) -> None:
    """2. Annular ring, hole to copper and hole to hole."""
    ring, clear = 9.0, 9.0
    for line, d in order.pth:
        hole = line.buffer(d / 2)
        own = {board.find(a) for a in board.touching(hole)}
        for layer, i in board.touching(hole.buffer(0.5)):
            shape = board.copper[layer][i]
            if board.find((layer, i)) not in own:
                clear = min(clear, shape.distance(hole))
            elif shape.covers(hole):
                ring = min(ring, shape.boundary.distance(hole))
            elif shape.intersects(hole):
                ring = 0.0
    for line, d in order.npth:
        hole = line.buffer(d / 2)
        for shapes in board.copper.values():
            clear = min(clear, *(s.distance(hole) for s in shapes))
    rep.check(
        ring >= MIN_ANNULAR_RING,
        f"Annular ring {ring:.3f} mm (minimum {MIN_ANNULAR_RING})",
    )
    rep.check(
        clear >= MIN_HOLE_TO_COPPER - 1e-3,
        f"Hole to other copper {clear:.3f} mm (minimum {MIN_HOLE_TO_COPPER})",
    )
    all_holes = [line.buffer(d / 2) for line, d in order.pth + order.npth]
    apart = min(a.distance(b) for a, b in combinations(all_holes, 2))
    rep.check(
        apart >= MIN_HOLE_TO_HOLE,
        f"{len(all_holes)} holes: {apart:.3f} mm apart (minimum {MIN_HOLE_TO_HOLE})",
    )


def sides(p: gb.PadInfo) -> Iterator[str]:
    """The sides of the board on which the pad is."""
    back = layer_of(p.comp_ref) == "B.Cu"
    for side in "FB":
        if p.is_th or p.is_npth or back == (side == "B"):
            yield side


def check_mask_and_paste(rep: Report, order: Order) -> None:
    """3. Each pad is open and each SMD pad gets paste, on the full area. No other opening."""
    bad_mask, bad_paste = [], []
    pad_areas: dict[str, list[Shape]] = {
        s: [line.buffer(d / 2 + 0.12) for line, d in order.npth] for s in "FB"
    }
    for p in all_pads():
        pad, name = pad_box(p), f"{p.comp_ref}.{p.pad_num}"
        for s in sides(p):
            pad_areas[s].append(pad.buffer(0.12))
            opening = order.other[f"{s}.Mask"].intersection(pad).area
            if p.comp_ref != "NT1" and opening < MIN_MASK * pad.area:
                bad_mask.append(f"{name} ({s})")
        paste = order.other[f"{next(sides(p))}.Paste"].intersection(pad).area
        if p.is_th or p.is_npth or p.comp_ref.startswith(("TP", "NT")):
            good = paste == 0
        else:
            good = paste >= MIN_PASTE * pad.area
        if not good:
            bad_paste.append(name)
    rep.check(
        not bad_mask,
        f"Solder mask: all pads are open{' except ' + str(bad_mask) if bad_mask else ''}",
    )
    rep.check(
        not bad_paste,
        f"Paste: on all SMD pads and only there{': wrong ' + str(bad_paste) if bad_paste else ''}",
    )
    rep.check(order.other["B.Paste"].is_empty, "No paste on the bottom side")
    for s, pads in pad_areas.items():
        rest = order.other[f"{s}.Mask"].difference(unary_union(pads)).area
        rep.check(
            rest < 0.01, f"{s}.Mask: no opening outside the pads ({rest:.3f} mm²)"
        )
    for s, lines in order.text.items():
        near = min((t.distance(order.other[f"{s}.Mask"]) for t in lines), default=0.0)
        rep.check(
            near >= MIN_TEXT_TO_MASK - 1e-3,
            f"{s}.SilkS: text {near:.3f} mm from the mask openings (minimum {MIN_TEXT_TO_MASK})",
        )


def check_cpl(rep: Report, order: Order, board: Board) -> None:
    """4. The pads of the JLCPCB parts at the CPL position, against the copper and the paste."""
    lock = gb.load_jlc_parts()
    comps = {c.ref: c for c in gb.COMPONENTS}
    with (gb.MFG_DIR / "cpl_jlcpcb.csv").open(newline="", encoding="utf-8") as f:
        cpl = {r["Designator"]: r for r in csv.DictReader(f)}
    placed = {c.ref for c in gb.COMPONENTS if c.lcsc and not c.dnp}
    rep.check(
        set(cpl) == placed, f"The CPL file has the {len(placed)} parts of the BOM"
    )
    plated = unary_union([line.buffer(d / 2) for line, d in order.pth])
    wrong = []
    for ref, row in cpl.items():
        c = comps[ref]
        cx, cy = (float(row[k].removesuffix("mm")) for k in ("Mid X", "Mid Y"))
        through = {
            p.pad_num: p.is_th for p in gb.parse_footprint_pads(c)[1] if not p.is_npth
        }
        for num, x, y, _, _ in lock[c.lcsc]["pads"]:
            dx, dy = gb.kicad_rot_point(x, y, float(row["Rotation"]))
            at = Point(cx + dx, cy - dy)
            pads = PAD_ALIAS.get(c.lcsc, {}).get(num, {num})
            want = {c.pins.get(k) or f"open:{ref}.{k}" for k in pads}
            got = board.net_at("F.Cu", at)
            target = plated if all(through[k] for k in pads) else order.other["F.Paste"]
            if got not in want or not target.intersects(at.buffer(0.15)):
                wrong.append(f"{ref} pad {num}: on {got}, expected {sorted(want)}")
    rep.check(
        not wrong,
        f"{len(cpl)} parts at the CPL position are on the correct nets{': ' + '; '.join(wrong) if wrong else ''}",
    )


def main() -> int:
    rep = Report()
    if order := read_order(rep):
        board = Board(order)
        check_outline(rep, order)
        check_connections(rep, order, board)
        check_copper_gaps(rep, order, board)
        check_holes(rep, order, board)
        check_mask_and_paste(rep, order)
        check_cpl(rep, order, board)
    return rep.end("BARE-BOARD TEST")


if __name__ == "__main__":
    raise SystemExit(main())
