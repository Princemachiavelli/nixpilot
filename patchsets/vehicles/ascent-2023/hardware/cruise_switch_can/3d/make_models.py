#!/usr/bin/env python3
"""Write simple 3D models (STEP) for the parts that have no model in the KiCad library.

The shapes are our own. They use the outline of the KiCad footprint and the height of the part.
They show the size, the position and the open side of a part, not the details. The only shape is
an extruded convex polygon, so this file needs no CAD library.

Coordinates: mm, footprint origin, x to the right, y up (a footprint file has y down), z up.
"""

from __future__ import annotations

import math
from pathlib import Path

BLACK, METAL = (0.05, 0.05, 0.05), (0.70, 0.70, 0.70)
GOLD, GRAY, LIGHT = (0.85, 0.58, 0.15), (0.30, 0.30, 0.30), (0.42, 0.42, 0.42)

Point = tuple[float, float, float]
Solid = tuple[tuple[float, float, float], list[list[Point]]]  # color, faces (outward)


def prism(color: tuple, axis: str, outline: list[tuple], lo: float, hi: float) -> Solid:
    """Extrude a convex outline, in (y, z) for axis x, (x, z) for axis y, or (x, y) for axis z."""

    def at(p: tuple, h: float) -> Point:
        return {"x": (h, *p), "y": (p[0], h, p[1]), "z": (*p, h)}[axis]

    area = sum(
        a[0] * b[1] - b[0] * a[1]
        for a, b in zip(outline, outline[1:] + outline[:1], strict=True)
    )
    if (area < 0) != (axis == "y"):  # (x, z) is a left-handed pair for axis y
        outline = outline[::-1]
    low, high = [at(p, lo) for p in outline], [at(p, hi) for p in outline]
    n = len(outline)
    sides = [[low[i], low[(i + 1) % n], high[(i + 1) % n], high[i]] for i in range(n)]
    return color, [low[::-1], high, *sides]


def box(color: tuple, x: tuple, y: tuple, z: tuple) -> Solid:
    return prism(
        color, "z", [(x[0], y[0]), (x[1], y[0]), (x[1], y[1]), (x[0], y[1])], *z
    )


def ngon(r: float, n: int) -> list[tuple]:
    return [
        (r * math.cos(2 * math.pi * k / n), r * math.sin(2 * math.pi * k / n))
        for k in range(n)
    ]


def header(cols: int) -> list[Solid]:
    """Vertical 2-row header, 3.00 mm pitch, with side ears and a latch hook (Micro-Fit 3.0)."""
    last = 3.0 * (cols - 1)
    x0, x1, y0, y1, top = -1.9, last + 1.9, -4.9, 1.97, 10.0
    out = [box(BLACK, (x0, x1), (y0, y1), (0, 3))]
    for wall in ((y0, -4.3), (-1.7, -1.3), (1.3, y1)):
        out.append(box(BLACK, (x0, x1), wall, (3, top)))
    for row in ((-4.3, -1.7), (-1.3, 1.3)):
        for i in range(cols + 1):
            a = x0 if i == 0 else 3 * i - 1.7
            b = x1 if i == cols else 3 * i - 1.3
            out.append(box(BLACK, (a, b), row, (3, top)))
    out.append(box(BLACK, (-3.575, x0), (y0, y1), (0, 7)))
    out.append(box(BLACK, (x1, last + 3.575), (y0, y1), (0, 7)))
    hook = [(y0, top), (-6.3, 8.2), (-6.3, 7.5), (y0, 7.5)]
    out.append(prism(BLACK, "x", hook, last / 2 - 0.7, last / 2 + 0.7))
    for i in range(cols):
        for y in (0, -3):
            x = 3 * i
            out.append(box(GOLD, (x - 0.32, x + 0.32), (y - 0.32, y + 0.32), (3, 8.5)))
            out.append(box(GOLD, (x - 0.32, x + 0.32), (y - 0.32, y + 0.32), (-3.2, 0)))
    return out


def usb_c() -> list[Solid]:
    """Horizontal USB-C receptacle, 8.94 x 7.30 x 3.20 mm. The open side is at y = -3.65."""

    def outline(half: float, z0: float, z1: float, r: float) -> list[tuple]:
        pts = []
        for cx, cz, start in (
            (half - r, z1 - r, 0),
            (r - half, z1 - r, 90),
            (r - half, z0 + r, 180),
            (half - r, z0 + r, 270),
        ):
            for k in range(7):
                a = math.radians(start + 15 * k)
                pts.append((cx + r * math.cos(a), cz + r * math.sin(a)))
        return pts

    outer, inner = outline(4.47, 0, 3.2, 1.3), outline(4.17, 0.3, 2.9, 1.0)
    n = len(outer)
    out = [
        prism(
            METAL, "y",
            [outer[i], outer[(i + 1) % n], inner[(i + 1) % n], inner[i]], -3.65, 3.65,
        )
        for i in range(n)
    ]  # fmt: skip
    out.append(prism(BLACK, "y", inner, 2.8, 3.6))
    out.append(box(BLACK, (-3.3, 3.3), (-2.6, 2.8), (1.25, 1.95)))
    for x in (-3.25, -2.45, 2.45, 3.25):
        out.append(box(GOLD, (x - 0.25, x + 0.25), (3.65, 4.6), (0, 0.2)))
    for k in range(8):
        x = -1.75 + 0.5 * k
        out.append(box(GOLD, (x - 0.12, x + 0.12), (3.65, 4.6), (0, 0.2)))
    for x in ((-4.47, -4.17), (4.17, 4.47)):
        for y in ((2.4, 3.6), (-1.5, -0.6)):
            out.append(box(METAL, x, y, (-1.2, 1.4)))
    return out


def inductor() -> list[Solid]:
    """Shielded power inductor, 7.3 x 7.3 x 4.2 mm."""
    h, c = 3.65, 1.0
    body = [(h, c - h), (h, h - c), (h - c, h), (c - h, h),
            (-h, h - c), (-h, c - h), (c - h, -h), (h - c, -h)]  # fmt: skip
    return [
        prism(GRAY, "z", body, 0.25, 4.1),
        prism(LIGHT, "z", ngon(2.8, 32), 4.1, 4.2),
        box(METAL, (-3.75, -2.6), (-1, 1), (0, 0.25)),
        box(METAL, (2.6, 3.75), (-1, 1), (0, 0.25)),
    ]


def step(name: str, solids: list[Solid]) -> str:
    """STEP AP214 file: one product, one solid with flat faces for each prism."""
    rows: list[str] = []

    def add(text: str) -> str:
        rows.append(f"#{len(rows) + 1}={text};")
        return f"#{len(rows)}"

    def num(v: float) -> str:
        return f"{round(v, 5) + 0.0:.5f}"

    def direction(v: Point) -> str:
        return add(f"DIRECTION('',({','.join(num(c) for c in v)}))")

    ctx = add("APPLICATION_CONTEXT('automotive design')")
    add(f"APPLICATION_PROTOCOL_DEFINITION('','automotive_design',2000,{ctx})")
    pctx = add(f"PRODUCT_CONTEXT('',{ctx},'mechanical')")
    prod = add(f"PRODUCT('{name}','{name}','',({pctx}))")
    form = add(f"PRODUCT_DEFINITION_FORMATION('','',{prod})")
    dctx = add(f"PRODUCT_DEFINITION_CONTEXT('part definition',{ctx},'design')")
    pdef = add(f"PRODUCT_DEFINITION('design','',{form},{dctx})")
    shape = add(f"PRODUCT_DEFINITION_SHAPE('','',{pdef})")
    mm = add("(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.))")
    rad = add("(NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.))")
    sr = add("(NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT())")
    tol = add(
        f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-5),{mm},'distance_accuracy_value','')"
    )
    rep = add(
        "(GEOMETRIC_REPRESENTATION_CONTEXT(3) "
        f"GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT(({tol})) "
        f"GLOBAL_UNIT_ASSIGNED_CONTEXT(({mm},{rad},{sr})) REPRESENTATION_CONTEXT('',''))"
    )
    breps, styled = [], []
    for color, faces in solids:
        points: dict[Point, tuple[str, str]] = {}
        edges: dict[tuple, str] = {}

        def vertex(p: Point, points: dict = points) -> tuple[str, str]:
            if p not in points:
                c = add(f"CARTESIAN_POINT('',({','.join(num(v) for v in p)}))")
                points[p] = (c, add(f"VERTEX_POINT('',{c})"))
            return points[p]

        shell = []
        for f in faces:
            f = [tuple(round(v, 5) for v in p) for p in f]
            loop = []
            for a, b in zip(f, f[1:] + f[:1], strict=True):
                same = (b, a) not in edges
                if same:
                    va, vb = vertex(a), vertex(b)
                    length = math.dist(a, b)
                    d = direction(
                        tuple((q - p) / length for p, q in zip(a, b, strict=True))
                    )
                    vec = add(f"VECTOR('',{d},1.)")
                    line = add(f"LINE('',{va[0]},{vec})")
                    edges[a, b] = add(f"EDGE_CURVE('',{va[1]},{vb[1]},{line},.T.)")
                e = edges[a, b] if same else edges[b, a]
                loop.append(
                    add(f"ORIENTED_EDGE('',*,*,{e},{'.T.' if same else '.F.'})")
                )
            u = [q - p for p, q in zip(f[0], f[1], strict=True)]
            w = [q - p for p, q in zip(f[1], f[2], strict=True)]
            normal = (
                u[1] * w[2] - u[2] * w[1],
                u[2] * w[0] - u[0] * w[2],
                u[0] * w[1] - u[1] * w[0],
            )
            size, ulen = math.hypot(*normal), math.hypot(*u)
            axes = add(
                f"AXIS2_PLACEMENT_3D('',{vertex(f[0])[0]},"
                f"{direction(tuple(v / size for v in normal))},"
                f"{direction(tuple(v / ulen for v in u))})"
            )
            plane = add(f"PLANE('',{axes})")
            bound = add(
                f"FACE_OUTER_BOUND('',{add(f"EDGE_LOOP('',({','.join(loop)}))")},.T.)"
            )
            shell.append(add(f"ADVANCED_FACE('',({bound}),{plane},.T.)"))
        closed = add(f"CLOSED_SHELL('',({','.join(shell)}))")
        brep = add(f"MANIFOLD_SOLID_BREP('',{closed})")
        rgb = add(f"COLOUR_RGB('',{','.join(num(c) for c in color)})")
        fill = add(f"FILL_AREA_STYLE('',({add(f"FILL_AREA_STYLE_COLOUR('',{rgb})")}))")
        side = add(
            f"SURFACE_SIDE_STYLE('',({add(f'SURFACE_STYLE_FILL_AREA({fill})')}))"
        )
        usage = add(f"SURFACE_STYLE_USAGE(.BOTH.,{side})")
        style = add(f"PRESENTATION_STYLE_ASSIGNMENT(({usage}))")
        styled.append(add(f"STYLED_ITEM('',({style}),{brep})"))
        breps.append(brep)
    origin = add("CARTESIAN_POINT('',(0.,0.,0.))")
    place = add(
        f"AXIS2_PLACEMENT_3D('',{origin},{direction((0, 0, 1))},{direction((1, 0, 0))})"
    )
    body = add(
        f"ADVANCED_BREP_SHAPE_REPRESENTATION('',({','.join([place, *breps])}),{rep})"
    )
    add(f"SHAPE_DEFINITION_REPRESENTATION({shape},{body})")
    add(
        "MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION('',"
        f"({','.join(styled)}),{rep})"
    )
    head = (
        "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('simple model'),'2;1');\n"
        f"FILE_NAME('{name}.step','',(''),(''),'make_models.py','','');\n"
        "FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n"
    )
    return head + "\n".join(rows) + "\nENDSEC;\nEND-ISO-10303-21;\n"


if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "models"
    out.mkdir(exist_ok=True)
    for ref, solids in (
        ("J1", header(2)),
        ("J2", header(3)),
        ("J3", usb_c()),
        ("L1", inductor()),
    ):
        (out / f"{ref}.step").write_text(step(ref, solids))
