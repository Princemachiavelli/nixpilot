#!/usr/bin/env python3
"""Resistance and heat of the copper: all nets and the two planes.

KiCad DRC examines only the width of a track. This check calculates:

  1. The temperature rise of the narrowest track of each supply net, at the largest current that the
     fuse or the converter permits (IPC-2221).
  2. The resistance of each net. The tracks, vias and pads of layout.json are a network of resistors.
  3. The full path of the two buttons that have no resistor: EyeSight must see less than 1 ohm.
  4. The resistance of the GND and +3V3 planes in the Gerber files, on a grid of 0.1 mm.

All values are for hot copper. The copper areas on the outer layers are not included, so the real
resistance of a net is not higher. Needs python3 with numpy, scipy, gerbonara and shapely.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import numpy as np
import shapely
from scipy.sparse import coo_matrix, csc_matrix, diags
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import splu

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_board as gb
from checks import Report
from circuit import BUCK_ILIM_MAX, RON_MAX
from verify_gerber import COPPER, NAME, gerber_shapes

RHO = 1.72e-8 * 1.3  # ohm m: copper at approx. 100 C
OUTER, INNER, PLATING = 35e-6, 15.2e-6, 18e-6  # m: 1 oz, 0.5 oz, wall of a hole
BOARD_THICKNESS = 1.6e-3
JOINT = 1e-7  # ohm: a track end in a pad

F1_TRIP = 1.0  # A: the PTC holds 0.5 A and trips at 1.0 A
# Net -> largest current (A) and its cause
CURRENT: dict[str, tuple[float, str]] = {
    "+12V_IGN": (F1_TRIP, "trip current of F1"),
    "+12V_FUSED": (F1_TRIP, "trip current of F1"),
    "+12V_PROT": (F1_TRIP, "trip current of F1"),
    "BUCK_SW": (BUCK_ILIM_MAX, "current limit of U8"),
    "+5V_BUCK": (BUCK_ILIM_MAX, "current limit of U8"),
    "+5V": (BUCK_ILIM_MAX, "current limit of U8"),
    "USB_VBUS": (0.5, "USB port"),
    "CRG": (F1_TRIP, "supply return, if the GND wire of J1 is open"),
}
MAX_RISE = 30.0  # K

# Net, source pad -> largest resistance (ohm) to each other part of the net
SUPPLY: dict[tuple[str, str], float] = {
    ("+12V_IGN", "J1.1"): 0.020,
    ("+12V_FUSED", "F1.2"): 0.020,
    ("+12V_PROT", "D1.1"): 0.060,
    ("BUCK_SW", "U8.6"): 0.025,
    ("+5V_BUCK", "L1.2"): 0.025,
    ("+5V", "D4.1"): 0.060,
    ("USB_VBUS", "J3.A4"): 0.060,
}
MAX_SIGNAL = 0.30  # ohm between two pads of any other net
# Button without a resistor -> EyeSight line: net, connector pad, drain. Return: source, connector pad
DIRECT_BUTTONS = {
    "DIST-": ("ES_CR_P", "J2.4", "Q6.3", "Q6.2", "J2.6"),
    "MAIN": ("ES_CRM", "J2.5", "Q7.3", "Q7.2", "J2.6"),
}
CONTACTS = 0.060  # ohm: two contacts of J2
MAX_DIRECT = 0.5  # ohm: the service manual says less than 1 ohm
# Layer -> net and the pad where its current comes in. MAX_PLANE: ohm to each via and pin.
PLANES = {"In1.Cu": ("GND", "J1.2"), "In2.Cu": ("+3V3", "U9.2")}
MAX_PLANE = 0.010
GRID = 0.1  # mm

Point = tuple[float, float]


def track_resistance(length: float, width: float) -> float:
    return RHO / OUTER * length / width


def via_resistance(drill: float) -> float:
    return RHO * BOARD_THICKNESS / (math.pi * drill * 1e-3 * PLATING)


def temperature_rise(current: float, width: float) -> float:
    """IPC-2221, outer layer: I = 0.048 * dT^0.44 * A^0.725, A in square mil."""
    area = width * (OUTER * 1e3) / 0.0254**2
    return (current / (0.048 * area**0.725)) ** (1 / 0.44)


@dataclass
class Network:
    """Resistance between the pads of one net. A missing connection has the value inf."""

    pads: list[str]
    ohm: np.ndarray

    def between(self, a: str, b: str) -> float:
        return float(self.ohm[self.pads.index(a), self.pads.index(b)])

    def worst(self) -> tuple[float, str, str]:
        i, j = np.unravel_index(np.argmax(self.ohm), self.ohm.shape)
        return float(self.ohm[i, j]), self.pads[i], self.pads[j]


def network(net: str, plane: bool = False) -> Network:
    """plane: all vias and plated holes of the net are also connected to "plane"."""
    nodes: dict[tuple, int] = {}
    links: list[tuple[int, int, float]] = []

    def link(a: tuple, b: tuple, ohm: float) -> None:
        i, j = (nodes.setdefault(k, len(nodes)) for k in (a, b))
        links.append((i, j, ohm))

    tracks = [t for t in gb.all_tracks() if t[6] == net]
    vias = [v for v in gb.all_vias() if v[4] == net]
    points: dict[str, set[Point]] = {"F.Cu": set(), "B.Cu": set()}
    for x1, y1, x2, y2, _, layer, _ in tracks:
        points[layer] |= {(x1, y1), (x2, y2)}
    for x, y, _, drill, _ in vias:
        for on_layer in points.values():
            on_layer.add((x, y))
        link(("F.Cu", (x, y)), ("B.Cu", (x, y)), via_resistance(drill))
        if plane:
            link(("F.Cu", (x, y)), ("pad", "plane"), via_resistance(drill))
    # A track can also connect to points between its two ends
    for x1, y1, x2, y2, width, layer, _ in tracks:
        length = math.dist((x1, y1), (x2, y2))
        on = []
        for x, y in points[layer]:
            along = ((x - x1) * (x2 - x1) + (y - y1) * (y2 - y1)) / length
            aside = abs((x - x1) * (y2 - y1) - (y - y1) * (x2 - x1)) / length
            if -1e-6 <= along <= length + 1e-6 and aside < width / 2:
                on.append((along, (x, y)))
        on.sort()
        for (a, start), (b, end) in pairwise(on):
            ohm = max(track_resistance(b - a, width), JOINT)
            link((layer, start), (layer, end), ohm)
    names = ["plane"] if plane else []
    for comp in gb.COMPONENTS:
        for p in gb.parse_footprint_pads(comp)[1]:
            if p.net != net:
                continue
            names.append(f"{p.comp_ref}.{p.pad_num}")
            key = ("pad", names[-1])
            nodes.setdefault(key, len(nodes))
            if plane and p.is_th:
                link(key, ("pad", "plane"), JOINT)
            for layer in points if p.is_th else (comp.layer,):
                for x, y in points[layer]:
                    if abs(x - p.wx) <= p.sx / 2 and abs(y - p.wy) <= p.sy / 2:
                        link(key, (layer, (x, y)), JOINT)
    names = list(dict.fromkeys(names))  # USB-C: pads with the same number
    return Network(names, solve(len(nodes), links, [nodes["pad", n] for n in names]))


def solve(
    size: int, links: list[tuple[int, int, float]], pads: list[int]
) -> np.ndarray:
    """Resistance between each two pads."""
    siemens = np.zeros((size, size))
    for i, j, ohm in links:
        siemens[[i, j], [i, j]] += 1 / ohm
        siemens[[i, j], [j, i]] -= 1 / ohm
    _, part = connected_components(siemens != 0)
    out = np.full((len(pads), len(pads)), np.inf)
    for k in set(part[pads]):
        nodes = np.flatnonzero(part == k)
        at = [i for i, p in enumerate(pads) if part[p] == k]
        # The first node is at 0 V
        inverse = np.zeros((len(nodes), len(nodes)))
        inverse[1:, 1:] = np.linalg.inv(siemens[np.ix_(nodes[1:], nodes[1:])])
        inverse = inverse[np.ix_(*[np.searchsorted(nodes, np.array(pads)[at])] * 2)]
        own = np.diag(inverse)
        out[np.ix_(at, at)] = own[:, None] + own[None, :] - 2 * inverse
    return out


def check_heat(rep: Report) -> None:
    for net, (current, why) in CURRENT.items():
        width = min(t[4] for t in gb.all_tracks() if t[6] == net)
        rise = temperature_rise(current, width)
        rep.check(
            rise <= MAX_RISE,
            f"{net}: {width} mm gets {rise:.0f} K warmer at {current} A, {why} (limit {MAX_RISE:.0f} K)",
        )


def check_nets(rep: Report) -> None:
    for (net, source), limit in SUPPLY.items():
        found = network(net)
        ohm = {p: found.between(source, p) for p in found.pads if p != source}
        pad = max(ohm, key=lambda p: ohm[p])
        rep.check(
            ohm[pad] <= limit,
            f"{net} from {source}: {ohm[pad] * 1e3:.0f} mOhm or less, {pad} is the highest "
            f"(limit {limit * 1e3:.0f} mOhm)",
        )
    planes = {net for net, _ in PLANES.values()}
    others = {t[6] for t in gb.all_tracks()} - planes - {net for net, _ in SUPPLY}
    worst, a, b, net = max((*network(n).worst(), n) for n in others)
    rep.check(
        worst <= MAX_SIGNAL,
        f"{len(others)} other nets: {worst * 1e3:.0f} mOhm or less, {net} from {a} to {b} is the "
        f"highest (limit {MAX_SIGNAL * 1e3:.0f} mOhm)",
    )
    for net in sorted(planes):
        found = network(net, plane=True)
        ohms = {p: found.between("plane", p) for p in found.pads}
        tracks = {p: r for p, r in ohms.items() if r < math.inf}
        pad = max(tracks, key=lambda p: tracks[p])
        rep.check(
            tracks[pad] <= MAX_PLANE * 5,
            f"{net} pads to the plane: {tracks[pad] * 1e3:.0f} mOhm or less, {pad} is the highest; "
            f"{len(ohms) - len(tracks)} pads use only the copper area of their layer",
        )


def check_direct_buttons(rep: Report) -> None:
    crg = network("CRG")
    for name, (net, line, drain, source, back) in DIRECT_BUTTONS.items():
        tracks = network(net).between(line, drain) + crg.between(source, back)
        ohm = tracks + RON_MAX + CONTACTS
        rep.check(
            ohm <= MAX_DIRECT,
            f"{name}: EyeSight sees {ohm:.2f} ohm with {tracks:.2f} ohm of tracks "
            f"(limit {MAX_DIRECT} ohm, service manual 1 ohm)",
        )


def plane_resistance(
    area: shapely.Geometry, source: shapely.Geometry, loads: list[shapely.Geometry]
) -> list[float]:
    """Resistance from the source to each load through one copper area (inf: not connected)."""
    x1, y1, x2, y2 = area.bounds
    xs, ys = np.meshgrid(
        np.arange(x1, x2, GRID), np.arange(y1, y2, GRID), indexing="ij"
    )
    copper = shapely.contains_xy(area, xs, ys)
    index = np.full(copper.shape, -1)
    index[copper] = np.arange(copper.sum())
    pairs = [(index[:-1], index[1:]), (index[:, :-1], index[:, 1:])]
    a, b = (
        np.concatenate([p[k][(p[0] >= 0) & (p[1] >= 0)] for p in pairs]) for k in (0, 1)
    )
    size = int(copper.sum())
    siemens = coo_matrix(
        (np.full(len(a), INNER / RHO), (a, b)), shape=(size, size)
    ).tocsr()
    siemens = siemens + siemens.T
    _, part = connected_components(siemens)
    cells = [index[copper & shapely.contains_xy(s, xs, ys)] for s in (source, *loads)]
    if not len(cells[0]):
        return [math.inf] * len(loads)
    nodes = np.flatnonzero(part == part[cells[0][0]])
    laplace = (diags(np.asarray(siemens.sum(axis=1)).ravel()) - siemens)[nodes][
        :, nodes
    ]
    solver = splu(csc_matrix(laplace[1:, 1:]))

    def current(at: np.ndarray) -> np.ndarray:
        out = np.zeros(size)
        out[at] = 1 / len(at)
        return out[nodes]

    out = []
    for at in cells[1:]:
        if not len(at) or part[at[0]] != part[cells[0][0]]:
            out.append(math.inf)
            continue
        flow = current(cells[0]) - current(at)
        volt = np.concatenate([[0.0], solver.solve(flow[1:])])
        out.append(float(flow @ volt))
    return out


def check_planes(rep: Report) -> None:
    pads = [p for c in gb.COMPONENTS for p in gb.parse_footprint_pads(c)[1]]
    for layer, (net, source) in PLANES.items():
        shapes = gerber_shapes(gb.GERBER_DIR / f"{NAME}-{COPPER[layer]}")
        area = max(shapes, key=lambda s: s.area)
        contacts = {
            f"via {x:g}, {y:g}": shapely.Point(x, -y).buffer(size / 2)
            for x, y, size, _, n in gb.all_vias()
            if n == net
        } | {
            f"{p.comp_ref}.{p.pad_num}": shapely.Point(p.wx, -p.wy).buffer(p.sx / 2)
            for p in pads
            if p.net == net and p.is_th
        }
        start = next(p for p in pads if f"{p.comp_ref}.{p.pad_num}" == source)
        # An SMD part: the current comes in at the nearest via
        at = min(
            contacts,
            key=lambda n: contacts[n].distance(shapely.Point(start.wx, -start.wy)),
        )
        loads = [n for n in contacts if n != at]
        ohms = plane_resistance(area, contacts[at], [contacts[n] for n in loads])
        ohm, name = max(zip(ohms, loads, strict=True))
        rep.check(
            ohm <= MAX_PLANE,
            f"{net} plane ({layer}) from {source}: {ohm * 1e3:.1f} mOhm or less to {len(loads)} vias "
            f"and pins, {name} is the highest (limit {MAX_PLANE * 1e3:.0f} mOhm)",
        )


def main() -> int:
    rep = Report()
    check_heat(rep)
    check_nets(rep)
    check_direct_buttons(rep)
    check_planes(rep)
    return rep.end("COPPER CHECK")


if __name__ == "__main__":
    raise SystemExit(main())
