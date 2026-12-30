#!/usr/bin/env python3
"""Route the board with freerouting and write the tracks and vias to layout.json.

Use this tool only after a change of the parts, the netlist, the placement or the board size.
The normal build (build.sh) uses the tracks in layout.json, so its output does not change.

The critical nets do not depend on the router. "critical_tracks" and "critical_vias" in
layout.json are manual tracks. They are locked: the router connects the other nets around them.
verify_design.py stops the build if a critical net does not obey its limits.
The router uses one thread, so the same input always gives the same tracks.

  1. Edit "placement" in layout.json (reference: [x mm, y mm, rotation]). If you move a part of a
     critical net, also edit the critical tracks.
  2. Run route_board.sh. It starts this file with the Python module of KiCad.
  3. Run build.sh. KiCad DRC finds unconnected pads and clearance errors.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pcbnew

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_board as gb


def mm(v: int) -> float:
    return round(pcbnew.ToMM(v), 4)


def make_board(work: Path) -> Path:
    raw, pads = {}, []
    for c in gb.COMPONENTS:
        raw[c.ref], p = gb.parse_footprint_pads(c)
        pads += p
    (work / "board.kicad_pro").write_text(gb.build_pro())
    pcb = work / "board.kicad_pcb"
    # Without the outer GND areas, the router gives each GND pad a via to the inner plane
    pcb.write_text(gb.build_pcb(pads, raw, outer_gnd=False))
    return pcb


def forbid_vias_in_pads(dsn: Path) -> None:
    """A via in a solder pad takes the solder away from the joint.

    Freerouting 2.6.0 permits vias in pads if the input contains locked vias, also with
    "attach off". Thus add a via keepout for each surface-mount pad.
    """
    keepouts = []
    for c in gb.COMPONENTS:
        pads = gb.parse_footprint_pads(c)[1]
        for p in pads:
            if p.is_npth or p.is_th:
                continue
            x1, x2 = (1000 * (p.wx + s * p.sx / 2) for s in (-1, 1))
            y1, y2 = (-1000 * (p.wy + s * p.sy / 2) for s in (1, -1))
            keepouts.append(
                f'    (via_keepout "" (rect {c.layer} {x1:.1f} {y1:.1f} {x2:.1f} {y2:.1f}))'
            )
    text = dsn.read_text()
    marker = '\n    (via "Via'  # last item of the structure section
    if text.count("(structure") != 1 or marker not in text:
        raise RuntimeError("Unknown DSN format: cannot add the via keepouts")
    head, tail = text.split(marker, 1)
    dsn.write_text(head + "\n" + "\n".join(keepouts) + marker + tail)


def main() -> int:
    ap = argparse.ArgumentParser(description="Route the board with freerouting")
    ap.add_argument("--passes", type=int, default=40)
    ap.add_argument("--layout", type=Path, default=gb.OUT_DIR / "layout.json")
    args = ap.parse_args()

    gb.LAYOUT.update(json.loads(args.layout.read_text()))
    gb.LAYOUT["tracks"], gb.LAYOUT["vias"] = [], []
    gb.BOARD_W, gb.BOARD_H = gb.LAYOUT["board"]
    gb.apply_layout()

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        board = pcbnew.LoadBoard(str(make_board(work)))
        dsn, ses = work / "board.dsn", work / "board.ses"
        if not pcbnew.ExportSpecctraDSN(board, str(dsn)):
            raise RuntimeError("DSN export failed")
        forbid_vias_in_pads(dsn)
        # No network: freerouting sends usage data and looks for updates
        run = subprocess.run(  # noqa: PLW1510
            [
                "unshare", "-rn", "freerouting", "-de", str(dsn), "-do", str(ses),
                "-mp", str(args.passes), "-mt", "1", "--gui.enabled=false",
                "--router.automatic_neckdown=false",
            ],
            cwd=work, capture_output=True, text=True,
        )  # fmt: skip
        print("\n".join(run.stdout.splitlines()[-6:]))
        if not ses.exists():
            print(run.stdout, run.stderr, file=sys.stderr)
            return 1
        if not pcbnew.ImportSpecctraSES(board, str(ses)):
            raise RuntimeError("SES import failed")
        tracks, vias = [], []
        for t in board.GetTracks():
            if t.IsLocked():
                continue
            if isinstance(t, pcbnew.PCB_VIA):
                p = t.GetPosition()
                size = mm(t.GetWidth(pcbnew.F_Cu))
                vias.append(
                    [mm(p.x), mm(p.y), size, mm(t.GetDrillValue()), t.GetNetname()]
                )
            else:
                a, b = t.GetStart(), t.GetEnd()
                tracks.append(
                    [mm(a.x), mm(a.y), mm(b.x), mm(b.y), mm(t.GetWidth()),
                     t.GetLayerName(), t.GetNetname()]
                )  # fmt: skip
        board.BuildConnectivity()
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())
        board.BuildConnectivity()
        unconnected = board.GetConnectivity().GetUnconnectedCount(True)

    gb.LAYOUT["tracks"], gb.LAYOUT["vias"] = sorted(tracks), sorted(vias)
    write_layout(args.layout, gb.LAYOUT)
    tracks, vias = gb.all_tracks(), gb.all_vias()
    length = sum(((t[0] - t[2]) ** 2 + (t[1] - t[3]) ** 2) ** 0.5 for t in tracks)
    print(
        f"{len(tracks)} tracks, {len(vias)} vias, {length:.0f} mm, {unconnected} unconnected"
    )
    return 1 if unconnected else 0


def write_layout(path: Path, layout: dict) -> None:
    """One item for each line, so that the diff is easy to review."""
    rows = [f'"{k}": {json.dumps(layout[k])}' for k in ("board", "holes")]
    place = ",\n".join(
        f"    {json.dumps(k)}: {json.dumps(v)}" for k, v in layout["placement"].items()
    )
    rows.append('"placement": {\n' + place + "\n  }")
    for key in (
        "front_text", "back_text", "critical_tracks", "critical_vias", "tracks", "vias",
    ):  # fmt: skip
        items = ",\n".join("    " + json.dumps(i) for i in layout[key])
        rows.append(f'"{key}": [\n{items}\n  ]')
    path.write_text("{\n  " + ",\n  ".join(rows) + "\n}\n")


if __name__ == "__main__":
    raise SystemExit(main())
