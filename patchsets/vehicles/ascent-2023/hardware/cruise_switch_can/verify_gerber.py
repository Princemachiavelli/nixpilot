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
  3. Solder mask and paste: each pad is open, each SMD pad gets paste, no via is open.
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
from itertools import combinations, pairwise
from pathlib import Path

from gerbonara import ExcellonFile, GerberFile
from gerbonara.graphic_objects import Flash, Line
from gerbonara.utils import MM
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_board as gb
from verify_jlc import PAD_ALIAS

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


def shape_of(prim) -> object:
    """Shapely geometry of a gerbonara graphic primitive."""
    poly = prim.to_arc_poly().approximate_arcs(max_error=ARC_ERROR)
    return Polygon(poly.outline).buffer(0)


def gerber_shapes(path: Path) -> list:
    """Separate areas of one layer, with the clear polarity applied in the file order."""
    dark: list = []
    for obj in GerberFile.open(path).objects:
        for prim in obj.to_primitives(MM):
            if prim.is_zero_size():
                continue
            shape = shape_of(prim)
            if prim.polarity_dark:
                dark.append(shape)
            else:
                dark = [unary_union(dark).difference(shape)]
    area = unary_union(dark)
    return list(getattr(area, "geoms", [area]))


def text_shapes(path: Path) -> list:
    """Silkscreen lines that are as wide as text. The part outlines of KiCad are 0.12 mm."""
    return [
        shape_of(prim)
        for obj in GerberFile.open(path).objects
        if isinstance(obj, Line) and obj.aperture.equivalent_width(MM) >= MIN_TEXT_LINE
        for prim in obj.to_primitives(MM)
    ]


def holes(path: Path) -> list[tuple[object, float]]:
    """(center point or slot line, diameter) of each hole."""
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


class Net:
    """Union-find over the copper areas of all layers."""

    def __init__(self) -> None:
        self.parent: dict = {}

    def find(self, a):
        self.parent.setdefault(a, a)
        while self.parent[a] != a:
            self.parent[a] = self.parent[self.parent[a]]
            a = self.parent[a]
        return a

    def join(self, a, b) -> None:
        self.parent[self.find(a)] = self.find(b)


def main() -> int:
    errors: list[str] = []

    def check(good: bool, text: str) -> None:
        print(f"  [{'PASS' if good else 'FAIL'}] {text}")
        if not good:
            errors.append(text)

    zip_path = gb.MFG_DIR / "gerbers.zip"
    files = {k: f"{NAME}-{v}" for k, v in {**COPPER, **OTHER, **DRILLS}.items()}
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(zip_path) as z:
        names = set(z.namelist())
        check(
            names == set(files.values()),
            f"{zip_path.name} has exactly the {len(files)} files for the order"
            + (
                f": {sorted(names ^ set(files.values()))}"
                if names != set(files.values())
                else ""
            ),
        )
        if errors:
            return 1
        z.extractall(tmp)
        path = {k: Path(tmp) / v for k, v in files.items()}
        on_disk = gb.GERBER_DIR
        check(
            all(
                (on_disk / v).read_bytes() == (Path(tmp) / v).read_bytes()
                for v in names
            ),
            "The files in the zip are the same as in gerbers/",
        )
        nt1 = [p for p in all_pads() if p.comp_ref == "NT1"]
        # Cut NT1 open at the edge of its CRG pad. The GND area touches the other part of the tie.
        a, b = (Point(p.wx, -p.wy) for p in sorted(nt1, key=lambda p: p.net))
        ux, uy = (b.x - a.x) / a.distance(b), (b.y - a.y) / a.distance(b)
        at = Point(a.x + 0.23 * ux, a.y + 0.23 * uy)
        cut = LineString(
            [(at.x - 0.27 * uy, at.y + 0.27 * ux), (at.x + 0.27 * uy, at.y - 0.27 * ux)]
        ).buffer(0.02, cap_style="flat")
        copper: dict[str, list] = {}
        for layer in COPPER:
            shapes = gerber_shapes(path[layer])
            if layer == "F.Cu":
                whole = unary_union(shapes)
                tied = whole.intersection(cut)
                whole = whole.difference(cut)
                shapes = list(getattr(whole, "geoms", [whole]))
            copper[layer] = shapes
        other = {
            k: unary_union(gerber_shapes(path[k])) for k in OTHER if k != "Edge.Cuts"
        }
        edge = gerber_shapes(path["Edge.Cuts"])
        text = {s: text_shapes(path[f"{s}.SilkS"]) for s in ("F", "B")}
        pth, npth = holes(path["PTH"]), holes(path["NPTH"])

    # --- board outline
    frame = unary_union(edge)
    ring = frame.geoms[0] if hasattr(frame, "geoms") else frame
    x1, y1, x2, y2 = ring.bounds
    half = (x2 - x1 - (ring.interiors[0].bounds[2] - ring.interiors[0].bounds[0])) / 4
    size = (round(x2 - x1 - 2 * half, 3), round(y2 - y1 - 2 * half, 3))
    check(
        len(ring.interiors) == 1 and size == (gb.BOARD_W, gb.BOARD_H),
        f"The outline is one closed rectangle of {size[0]:g} x {size[1]:g} mm",
    )

    # --- connect the layers through the plated holes
    nets = Net()
    trees = {layer: STRtree(shapes) for layer, shapes in copper.items()}
    for line, d in pth:
        wall = line.buffer(d / 2 + 0.01).boundary
        joined = [
            (layer, int(i))
            for layer, shapes in copper.items()
            for i in trees[layer].query(wall, predicate="intersects")
        ]
        for a, b in pairwise(joined):
            nets.join(a, b)

    def area_at(layer: str, point: Point):
        found = trees[layer].query(point, predicate="intersects")
        return nets.find((layer, int(found[0]))) if len(found) else None

    # --- 1. each pad on copper, and one copper area for each net
    net_area: dict[str, set] = {}
    area_net: dict = {}
    lost, small, unused = [], [], 0
    for p in all_pads():
        if p.is_npth:
            continue
        name = f"{p.comp_ref}.{p.pad_num}"
        layers = ["F.Cu", "B.Cu"] if p.is_th else [layer_of(p.comp_ref)]
        for layer in layers:
            where = area_at(layer, Point(p.wx, -p.wy))
            if where is None:
                lost.append(f"{name} on {layer}")
                continue
            pad = box(
                p.wx - p.sx / 2, -p.wy - p.sy / 2, p.wx + p.sx / 2, -p.wy + p.sy / 2
            )
            i = int(trees[layer].query(Point(p.wx, -p.wy), predicate="intersects")[0])
            if copper[layer][i].intersection(pad).area < 0.75 * pad.area:
                small.append(f"{name} on {layer}")
            net = p.net or f"open:{name}"
            unused += not p.net
            net_area.setdefault(net, set()).add(where)
            area_net.setdefault(where, set()).add(net)
    check(
        not lost,
        f"All pads are on copper{': missing ' + ', '.join(lost) if lost else ''}",
    )
    check(
        not small,
        f"All pads have their full size{': ' + ', '.join(small) if small else ''}",
    )
    opens = [n for n, a in net_area.items() if len(a) > 1]
    shorts = [sorted(n) for n in area_net.values() if len(n) > 1]
    n_nets = sum(not n.startswith("open:") for n in net_area)
    check(
        not opens,
        f"{n_nets} nets: no open connection{': ' + str(opens) if opens else ''}",
    )
    check(
        not shorts,
        f"{n_nets} nets and {unused} unused pads: no short circuit"
        + (f": {shorts}" if shorts else " (CRG and GND separate without NT1)"),
    )
    check(
        tied.area >= 0.04 * 0.45,
        f"NT1 connects CRG and GND ({tied.area / 0.04:.2f} mm wide)",
    )
    islands = [
        (layer, i)
        for layer, shapes in copper.items()
        for i in range(len(shapes))
        if nets.find((layer, i)) not in area_net
    ]
    check(not islands, f"No copper without a net ({len(islands)} islands)")

    # --- 2. distances
    for layer, shapes in copper.items():
        # The cut through NT1 is not on the real board
        near_cut = cut.buffer(0.35) if layer == "F.Cu" else Polygon()
        shapes = [s.difference(near_cut) for s in shapes]
        gap = min(
            (
                shapes[i].distance(shapes[j])
                for i in range(len(shapes))
                for j in trees[layer].query(shapes[i].buffer(0.3))
                if i < j and nets.find((layer, i)) != nets.find((layer, int(j)))
            ),
            default=9.0,
        )
        edge_gap = min(
            min(
                s.bounds[0],
                gb.BOARD_W - s.bounds[2],
                -s.bounds[3],
                gb.BOARD_H + s.bounds[1],
            )
            for s in shapes
        )
        check(
            gap >= MIN_COPPER_GAP and edge_gap >= MIN_EDGE - 1e-6,
            f"{layer}: copper gap {gap:.3f} mm (minimum {MIN_COPPER_GAP}), "
            f"to the board edge {edge_gap:.2f} mm (minimum {MIN_EDGE})",
        )
    ring_min, clear_min = 9.0, 9.0
    for line, d in pth:
        hole = line.buffer(d / 2)
        own = {
            nets.find((layer, int(i)))
            for layer in copper
            for i in trees[layer].query(hole, predicate="intersects")
        }
        for layer, shapes in copper.items():
            for i in trees[layer].query(hole.buffer(0.5)):
                shape = shapes[int(i)]
                if nets.find((layer, int(i))) in own:
                    if shape.covers(hole):
                        ring_min = min(ring_min, shape.boundary.distance(hole))
                    elif shape.intersects(hole):
                        ring_min = 0.0
                else:
                    clear_min = min(clear_min, shape.distance(hole))
    for line, d in npth:
        hole = line.buffer(d / 2)
        for shapes in copper.values():
            clear_min = min(clear_min, *(s.distance(hole) for s in shapes))
    check(
        ring_min >= MIN_ANNULAR_RING,
        f"Annular ring {ring_min:.3f} mm (minimum {MIN_ANNULAR_RING})",
    )
    check(
        clear_min >= MIN_HOLE_TO_COPPER - 1e-3,
        f"Hole to other copper {clear_min:.3f} mm (minimum {MIN_HOLE_TO_COPPER})",
    )
    all_holes = [line.buffer(d / 2) for line, d in pth + npth]
    h2h = min(a.distance(b) for a, b in combinations(all_holes, 2))
    check(
        h2h >= MIN_HOLE_TO_HOLE,
        f"{len(all_holes)} holes: {h2h:.3f} mm apart (minimum {MIN_HOLE_TO_HOLE})",
    )

    # --- 3. solder mask and paste
    bad_mask, bad_paste, pad_areas = [], [], {"F": [], "B": []}
    for p in all_pads():
        side = "B" if layer_of(p.comp_ref) == "B.Cu" else "F"
        pad = box(p.wx - p.sx / 2, -p.wy - p.sy / 2, p.wx + p.sx / 2, -p.wy + p.sy / 2)
        for s in ("F", "B") if p.is_th or p.is_npth else (side,):
            pad_areas[s].append(pad.buffer(0.12))
            if p.comp_ref != "NT1" and not other[f"{s}.Mask"].covers(pad.centroid):
                bad_mask.append(f"{p.comp_ref}.{p.pad_num} ({s})")
        want = not (p.is_th or p.is_npth or p.comp_ref.startswith(("TP", "NT")))
        has = not other[f"{side}.Paste"].is_empty and other[f"{side}.Paste"].intersects(
            pad
        )
        if want != has:
            bad_paste.append(f"{p.comp_ref}.{p.pad_num}")
    check(
        not bad_mask,
        f"Solder mask: all pads are open{' except ' + str(bad_mask) if bad_mask else ''}",
    )
    check(
        not bad_paste,
        f"Paste: on all SMD pads and only there{': wrong ' + str(bad_paste) if bad_paste else ''}",
    )
    check(other["B.Paste"].is_empty, "No paste on the bottom side")
    for s in ("F", "B"):
        rest = other[f"{s}.Mask"].difference(
            unary_union([*pad_areas[s], *hole_rims(npth)])
        )
        check(
            rest.area < 0.01,
            f"{s}.Mask: no opening outside the pads ({rest.area:.3f} mm²)",
        )

    for s, lines in text.items():
        near = min((t.distance(other[f"{s}.Mask"]) for t in lines), default=0.0)
        check(
            near >= MIN_TEXT_TO_MASK - 1e-3,
            f"{s}.SilkS: text {near:.3f} mm from the mask openings (minimum {MIN_TEXT_TO_MASK})",
        )

    # --- 4. the CPL file against the copper and the paste
    lock = gb.load_jlc_parts()
    comps = {c.ref: c for c in gb.COMPONENTS}
    with (gb.MFG_DIR / "cpl_jlcpcb.csv").open(newline="", encoding="utf-8") as f:
        cpl = {r["Designator"]: r for r in csv.DictReader(f)}
    placed = {c.ref for c in gb.COMPONENTS if c.lcsc and not c.dnp}
    check(set(cpl) == placed, f"The CPL file has the {len(placed)} parts of the BOM")
    net_of_area = {a: next(iter(n)) for a, n in area_net.items() if len(n) == 1}
    plated = unary_union([line.buffer(d / 2) for line, d in pth])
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
            got = net_of_area.get(area_at("F.Cu", at))
            target = plated if all(through[k] for k in pads) else other["F.Paste"]
            if got not in want or not target.intersects(at.buffer(0.15)):
                wrong.append(f"{ref} pad {num}: on {got}, expected {sorted(want)}")
    check(
        not wrong,
        f"{len(cpl)} parts at the CPL position are on the correct nets{': ' + '; '.join(wrong) if wrong else ''}",
    )

    print(f"\n=== BARE-BOARD TEST: {len(errors)} ERRORS ===")
    return 1 if errors else 0


def hole_rims(npth: list) -> list:
    return [line.buffer(d / 2 + 0.12) for line, d in npth]


def all_pads() -> list[gb.PadInfo]:
    return [p for c in gb.COMPONENTS for p in gb.parse_footprint_pads(c)[1]]


def layer_of(ref: str) -> str:
    return next(c.layer for c in gb.COMPONENTS if c.ref == ref)


if __name__ == "__main__":
    raise SystemExit(main())
