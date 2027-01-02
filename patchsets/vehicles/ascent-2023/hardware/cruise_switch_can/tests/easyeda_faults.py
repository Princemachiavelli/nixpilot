"""Faults in the EasyEDA Pro project. Each function changes the records of the project."""

from __future__ import annotations

import json
import math
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path

Record = tuple[str, dict, dict]  # document type, head, body


class Project:
    """The records of cruise_switch_can.epru. Each line is HEAD||BODY| with two JSON objects."""

    def __init__(self, path: Path) -> None:
        with zipfile.ZipFile(path) as z:
            self.files = {n: z.read(n).decode() for n in z.namelist()}
        self.records: list[Record] = []
        kind = ""
        for line in self.files["cruise_switch_can.epru"].splitlines():
            head, body = (
                json.loads(t or "{}") for t in line.removesuffix("|").split("||", 1)
            )
            if head["type"] == "DOCHEAD":
                kind = body["docType"]
            self.records.append((kind, head, body))

    def save(self, path: Path) -> None:
        lines = [f"{json.dumps(h)}||{json.dumps(b)}|\n" for _, h, b in self.records]
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for name, text in self.files.items():
                z.writestr(name, "".join(lines) if name.endswith(".epru") else text)

    def all(self, kind: str, doc: str = "", **want: object) -> Iterator[dict]:
        """Bodies of the records of one type, in one type of document, with these values."""
        for d, head, body in self.records:
            here = head["type"] == kind and doc in ("", d)
            if here and all(body.get(k) == v for k, v in want.items()):
                yield body

    def first(self, kind: str, doc: str = "", **want: object) -> dict:
        return next(self.all(kind, doc, **want))

    def remove(self, body: dict) -> None:
        self.records = [r for r in self.records if r[2] is not body]

    def slot(self) -> dict:
        return next(
            p for p in self.all("PAD") if (p["hole"] or {}).get("holeType") == "SLOT"
        )

    def component(self, doc: str, ref: str) -> dict:
        part = self.first("ATTR", doc, key="Designator", value=ref)["parentId"]
        return next(
            b
            for _, h, b in self.records
            if h["type"] == "COMPONENT" and h["id"] == part
        )


def slot_is_round(p: Project) -> None:
    p.slot()["hole"].update(holeType="ROUND", width=23.62205)


def slot_is_turned(p: Project) -> None:
    p.slot()["relativeAngle"] = 0


def net_tie_is_open(p: Project) -> None:
    p.remove(p.first("FILL", isBridgingCopper=True))


def copper_pen_is_thick(p: Project) -> None:
    p.first("POUR")["pourType"]["fineness"] = 7


def copper_area_is_empty(p: Project) -> None:
    p.first("POURED")["pourFill"] = []


def copper_area_lost_a_part(p: Project) -> None:
    parts = p.first("POURED")["pourFill"]
    parts.remove(min(parts, key=lambda x: len(json.dumps(x))))


def copper_area_has_other_net(p: Project) -> None:
    p.first("POUR", netName="GND")["netName"] = "+3V3"


def track_has_other_net(p: Project) -> None:
    p.first("LINE", "PCB", netName="GND")["netName"] = "+3V3"


def track_is_moved(p: Project) -> None:
    p.first("LINE", "PCB", layerId=1)["startX"] += 2


def track_is_lost(p: Project) -> None:
    # The longest one: a short track can be fully on a pad
    p.remove(
        max(
            p.all("LINE", "PCB", layerId=1),
            key=lambda t: math.hypot(t["endX"] - t["startX"], t["endY"] - t["startY"]),
        )
    )


def via_is_small(p: Project) -> None:
    p.first("VIA")["holeDiameter"] = 8


def pads_have_exchanged_nets(p: Project) -> None:
    a, b = list(p.all("PAD_NET"))[:2]
    a["padNet"], b["padNet"] = b["padNet"], a["padNet"]


def pad_has_square_corners(p: Project) -> None:
    pads = (b["defaultPad"] for b in p.all("PAD"))
    next(d for d in pads if d["padType"] == "RECT" and d["radius"] > 20)["radius"] = 0


def mask_is_open(p: Project) -> None:
    sides = ("topSolder", "bottomSolder", "topPaste", "bottomPaste")
    pad = p.first("PAD", topSolderExpansion=-1000)
    pad.update(dict.fromkeys([f"{s}Expansion" for s in sides]))


def paste_is_closed(p: Project) -> None:
    pad = p.first("PAD", layerId=1, topSolderExpansion=None)
    pad.update(topPasteExpansion=-1000, bottomPasteExpansion=-1000)


def silkscreen_line_is_lost(p: Project) -> None:
    p.remove(list(p.all("POLY", "PCB", layerId=4))[-1])


def outline_is_small(p: Project) -> None:
    p.first("POLY", "PCB", layerId=11)["path"][3] -= 2


def part_is_turned(p: Project) -> None:
    p.component("PCB", "D3")["angle"] += 180


def pin_has_other_net(p: Project) -> None:
    flags = p.all("ATTR", "SCH_PAGE", key="Global Net Name", value="+5V")
    list(flags)[-1]["value"] = "+3V3"


def wire_is_lost(p: Project) -> None:
    p.remove(list(p.all("LINE", "SCH_PAGE"))[40])


def symbol_is_moved(p: Project) -> None:
    p.component("SCH_PAGE", "R4")["x"] += 10


def lcsc_number_is_wrong(p: Project) -> None:
    p.first("ATTR", "PCB", key="Supplier Part")["value"] = "C1"


def device_is_different(p: Project) -> None:
    p.first("ATTR", "PCB", key="Device")["value"] = "0123456789abcdef"


def part_number_is_wrong(p: Project) -> None:
    p.component("PCB", "C6")["attrs"]["Channel ID"] = "$1I1"


# Fault -> text in the error
FAULTS: dict[Callable[[Project], None], str] = {
    slot_is_round: "layers and drill files",
    slot_is_turned: "layers and drill files",
    net_tie_is_open: "layers and drill files",
    copper_pen_is_thick: "layers and drill files",
    copper_area_is_empty: "layers and drill files",
    copper_area_lost_a_part: "layers and drill files",
    copper_area_has_other_net: "objects and nets",
    track_has_other_net: "objects and nets",
    track_is_moved: "layers and drill files",
    track_is_lost: "layers and drill files",
    via_is_small: "layers and drill files",
    pads_have_exchanged_nets: "objects and nets",
    pad_has_square_corners: "layers and drill files",
    mask_is_open: "layers and drill files",
    paste_is_closed: "layers and drill files",
    silkscreen_line_is_lost: "layers and drill files",
    outline_is_small: "layers and drill files",
    part_is_turned: "position and rotation",
    pin_has_other_net: "pins of the schematic",
    wire_is_lost: "have a wire",
    symbol_is_moved: "pins of the schematic",
    lcsc_number_is_wrong: "LCSC number",
    device_is_different: "the same data",
    part_number_is_wrong: "numbers of the parts",
}
