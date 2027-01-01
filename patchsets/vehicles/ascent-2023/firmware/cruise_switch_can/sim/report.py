#!/usr/bin/env python3
"""Print the measurement table of the co-simulation and draw the EyeSight pin voltages.

Usage: report.py <output directory of sim/run.sh>
Exit code 1 if a check failed. The plot needs matplotlib; without it only the table is made.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

# Names of the voltage windows at the EyeSight pin
WINDOWS = {
    "crp": {
        "IDLE": "idle",
        "RES": "RES/+",
        "DIST_UP": "DIST+",
        "SET": "SET/-",
        "DIST_DN": "DIST-",
    },
    "crm": {"IDLE": "idle", "LKAS": "lane centering", "MAIN": "CRUISE main"},
}
SURFACE, INK, INK_2, GRID = "#ffffff", "#191919", "#666666", "#e4e4e4"
SERIES = {"crp": "#257de0", "crm": "#f47230"}


def plot(out: Path, rows: list[dict], marks: list) -> Path | None:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib is not available: no plot")
        return None
    windows = json.loads((out / "analog_table.json").read_text())["windows"]
    t = [int(r["t_ms"]) / 1000.0 for r in rows]
    fig, axes = plt.subplots(2, 1, figsize=(15, 7.5), sharex=True, facecolor=SURFACE)
    panels = (
        ("crp", "CR+ line (EyeSight pin 19)"),
        ("crm", "CRM line (EyeSight pin 20)"),
    )
    for ax, (line, title) in zip(axes, panels):
        ax.set_facecolor(SURFACE)
        for state, name in WINDOWS[line].items():
            lo, hi = windows[state]
            ax.axhspan(lo, hi, color="#efefef", lw=0)
            ax.text(
                t[-1] + 0.12,
                (lo + hi) / 2,
                f"{name}  {lo:.1f}-{hi:.1f} V",
                va="center",
                fontsize=8.5,
                color=INK_2,
            )
        ax.plot(
            t,
            [float(r[f"v_es_{line}"]) for r in rows],
            color=SERIES[line],
            lw=1.6,
            solid_joinstyle="round",
        )
        for t_ms, _text in marks:
            ax.axvline(t_ms / 1000.0, color=GRID, lw=1, zorder=0)
        ax.set_ylim(-0.12, 3.05)
        ax.set_xlim(0, t[-1])
        ax.set_ylabel("Voltage at the EyeSight pin (V)", color=INK_2, fontsize=9)
        ax.set_title(
            title, loc="left", fontsize=11, color=INK, pad=16 if line == "crp" else 6
        )
        ax.tick_params(colors=INK_2, labelsize=8.5, length=0)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color(GRID)
    for t_ms, text in marks:
        axes[0].text(
            t_ms / 1000.0 + 0.04,
            3.09,
            text.split(".")[0],
            fontsize=9,
            color=INK,
            va="bottom",
        )
    axes[1].set_xlabel(
        "Simulated time (s). The numbers at the top are the test steps of the table.",
        color=INK_2,
        fontsize=9,
    )
    fig.suptitle(
        "Simulated: firmware in Renode + ngspice model of the board. Gray bands: service manual windows.",
        x=0.01,
        ha="left",
        fontsize=12,
        color=INK,
    )
    fig.tight_layout(rect=(0, 0, 0.93, 0.96))
    path = out / "eyesight_pin_voltage.png"
    fig.savefig(path, dpi=110, facecolor=SURFACE)
    return path


def main() -> int:
    out = Path(sys.argv[1])
    failed = 0
    lines = ["# Co-simulation measurements", ""]
    main_marks: list = []
    for mode in ("main", "listen_only"):
        doc = json.loads((out / f"results_{mode}.json").read_text())
        marks = doc["marks"]
        if mode == "main":
            main_marks = marks
        lines += [
            f"## Firmware build: {'default (status frame on)' if mode == 'main' else 'listen only (CAN_TX_ENABLE=0)'}",
            "",
            f"Simulated time {doc['sim_ms'] / 1000:.1f} s, {doc['frames_sent']} CAN frames sent by the firmware.",
            "",
            "| Check | Measured | Expected | Result |",
            "|---|---|---|---|",
        ]
        for r in doc["results"]:
            failed += 0 if r["pass"] else 1
            unit = f" {r['unit']}" if r["unit"] else ""
            expected = r["expected"] + (unit if r["expected"] != "yes" else "")
            measured = r["measured"] + (
                unit if r["expected"] != "yes" or r["unit"] else ""
            )
            lines.append(
                f"| {r['name']} | {measured} | {expected} | {'PASS' if r['pass'] else 'FAIL'} |"
            )
        lines.append("")
        lines += (
            ["Test steps:", ""]
            + [f"- {t_ms / 1000:.1f} s: {text}" for t_ms, text in marks]
            + [""]
        )
    with (out / "trace_main.csv").open() as f:
        rows = list(csv.DictReader(f))
    png = plot(out, rows, main_marks)
    (out / "measurements.md").write_text("\n".join(lines))
    total = sum(1 for ln in lines if ln.endswith(("| PASS |", "| FAIL |")))
    print(
        f"{total} checks, {failed} failed. Table: {out / 'measurements.md'}"
        + (f", plot: {png}" if png else "")
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
