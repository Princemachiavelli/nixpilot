"""Closed-loop 2D lateral maneuver test suite for Subaru Ascent 2023 (LKAS_ANGLE) + Early E2E.

Runs real patched production modules together in closed loop at 100 Hz (50 Hz CAN 0x124, 20 Hz DesireHelper,
1 Hz navd ticks) against a 2D kinematic bicycle + empirical 2023 Subaru Ascent EPS rack model:
  - Hard active EPS wheel travel ceiling at +/-200.0 deg (verified by eps_test_stationary_sweep_20261220_085354)
  - Permanent Steer_Error_1 fault detector if active 0x124 >= 223 deg moving or >= 280 deg stationary
  - First-order EPS motor dynamics (tau=0.08 s, max slew 300 deg/s)
  - Decodes every real 0x124 ES_LKAS_ANGLE CAN frame via opendbc CANParser
  - Exercises DesireHelper, compute_turn_plan_weight, clip_curvature, LatControlAngle, Subaru CarController, and MADS
  - Records the 2D car path (x, y, yaw) and desired/output/actual steering angles along every maneuver

Scenarios:
  1. Palomar Airport Rd left turn (seg 74): preLaneChange cleared, 90-deg turn completes, zero false saturation alert.
  2. W Wardlow Rd stop-bar left turn (seg 6): no early cut-in at 19-22 m, dead-reckoned trigger <=18 m, clean 90-deg turn.
  3. I-405 S sweeping right on-ramp (seg 6): preLaneChange cleared at 24 mph, zero laneChangeRight oscillation, ~170 deg peak.
  4. Tight urban right turn exceeding +/-200 deg EPS cap (seg 3): 0x124 stays <=198 deg (zero EPS fault), saturation alerts
     properly above 5 m/s, driver manual -340 deg takeover pauses MADS and re-engages only back inside +/-198 deg.
  5. Brief opposing line-widening nudge (<0.25 s) preserves turn vs. sustained opposing pull (>=0.25 s) aborts cleanly.
  6. Non-nav manual blinker symmetry (left & right) across 12 mph (turn), 18 mph (neutral deadband), and 22 mph (preLaneChange).
  7. Route 0000004c seg 1 & 77 (Richmond St + Walnut right turn): stop-bar crawl & stale recurrent turnRight suppression,
     curb-edge clearance before right turn opens, and zero post-manual-turn re-pulse on MADS resume.
  8. Route 0000004c seg 3 (CA-163 N left turn): left turn at 17.8 m / 8.4 mph triggers cleanly with full 1.0 plan weight
     and completes a 90-deg left arc hands-off with zero MADS override pause.
  9. Route 0000004c right vs. left turn path & desired steering angle trajectory comparison (records 2D path + steer profile).
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import shutil
import subprocess
import sys
import types
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import SimpleNamespace
from xml.sax.saxutils import escape

import numpy as np

# modeld.py / controlsd.py import tinygrad at module import time; delegate to
# tests/host/_stubs.py when run in-tree, with a compact fallback for isolated Nix runs.
if "tinygrad" not in sys.modules and importlib.util.find_spec("tinygrad") is None:
    _stubs_path = Path(__file__).resolve().parents[1] / "host" / "_stubs.py"
    if _stubs_path.is_file():
        _spec = importlib.util.spec_from_file_location(
            "_nixpilot_test_stubs", _stubs_path
        )
        assert _spec is not None and _spec.loader is not None
        _stubs_mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_stubs_mod)
        _stubs_mod.install_tinygrad_stubs()
    else:
        for _name, _attrs in (
            ("tinygrad", {}),
            (
                "tinygrad.device",
                {"Buffer": object, "Device": SimpleNamespace(DEFAULT="CPU")},
            ),
            (
                "tinygrad.dtype",
                {
                    "DType": object,
                    "dtypes": SimpleNamespace(uint8="uint8", float32="float32"),
                },
            ),
            ("tinygrad.engine", {}),
            (
                "tinygrad.engine.jit",
                {"CapturedJit": object, "jit_load": lambda *a, **kw: None},
            ),
            ("tinygrad.engine.realize", {"run_linear": lambda *a, **kw: None}),
            ("tinygrad.nn", {}),
            (
                "tinygrad.nn.state",
                {"safe_load_metadata": lambda *a, **kw: (None, None, {})},
            ),
            ("tinygrad.codegen", {}),
            ("tinygrad.codegen.compile", {"lower_and_compile": lambda *a, **kw: None}),
            ("tinygrad.tensor", {"Tensor": object}),
            ("tinygrad.helpers", {"round_up": lambda x, n: ((x + n - 1) // n) * n}),
            ("tinygrad.uop", {}),
            ("tinygrad.uop.ops", {"UOp": object}),
        ):
            _m = types.ModuleType(_name)
            for _k, _v in _attrs.items():
                setattr(_m, _k, _v)
            sys.modules[_name] = _m

from opendbc.can.parser import CANParser
from opendbc.car import Bus, structs
from opendbc.car.subaru.carcontroller import MAX_ACTIVE_ANGLE_DEG, CarController
from opendbc.car.subaru.carstate import CarState
from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR, DBC
from opendbc.car.vehicle_model import VehicleModel
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.controls import controlsd
from openpilot.selfdrive.controls.lib.desire_helper import (
    DesireHelper,
    right_turn_approach_distance,
)
from openpilot.selfdrive.controls.lib.drive_helpers import clip_curvature
from openpilot.selfdrive.controls.lib.latcontrol_angle import (
    STEER_ANGLE_SATURATION_THRESHOLD,
    LatControlAngle,
)
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.selfdrive.modeld.modeld import (
    compute_right_turn_approach_curvature,
    compute_turn_plan_weight,
)

EPS_HARD_TRAVEL_DEG = 200.0
EPS_MOVING_FAULT_DEG = 223.0
EPS_STATIONARY_FAULT_DEG = 280.0
EPS_MOTOR_TAU_S = 0.08
EPS_MAX_SLEW_DEG_S = 300.0


@dataclass
class PathPoint:
    t_s: float
    x_m: float
    y_m: float
    yaw_deg: float
    v_mph: float
    nav_dist_m: float
    desire: str
    plan_weight: float
    desired_steer_deg: float
    output_steer_deg: float
    wheel_deg: float
    lkas_ang_deg: float = 0.0
    lkas_req: bool = False
    mads_paused: bool = False
    saturated: bool = False
    driver_override: bool = False
    left_blinker: bool = False
    right_blinker: bool = False


@dataclass
class SimResult:
    max_abs_lkas_active: float = 0.0
    max_abs_wheel_deg: float = 0.0
    eps_fault: bool = False
    eps_fault_reason: str = ""
    saturated_frames: int = 0
    turn_desire_frames: int = 0
    lc_desire_frames: int = 0
    prelane_in_turn_frames: int = 0
    early_stopbar_turn_frames: int = 0
    mads_pause_count: int = 0
    yaw_deg: float = 0.0
    nav_suppressed_ever: bool = False
    first_turn_dist_m: float | None = None
    max_active_ang_err_deg: float = 0.0
    path: list[PathPoint] = field(default_factory=list)


_DESIRE_LABELS = {
    int(log.Desire.none): "none",
    int(log.Desire.turnLeft): "turnLeft",
    int(log.Desire.turnRight): "turnRight",
    int(log.Desire.laneChangeLeft): "laneChgL",
    int(log.Desire.laneChangeRight): "laneChgR",
    int(log.Desire.keepLeft): "keepLeft",
    int(log.Desire.keepRight): "keepRight",
}


def _desire_label(desire: int) -> str:
    return _DESIRE_LABELS.get(int(desire), str(desire))


def render_ascii_path_map(
    title: str,
    series: list[tuple[str, str, list[PathPoint]]],
    width: int = 64,
    height: int = 18,
    curb_box: tuple[float, float, float] | None = None,
) -> str:
    """Render a top-down 2D bird's-eye ASCII path map (x forward ->, y left ^ / right v).

    Each series entry is (marker_char, legend_label, path_points). Optional curb_box
    (x_start, x_end, y_curb) draws the right-hand approach curb '#' for visual clearance context.
    """
    all_pts = [pt for _, _, pts in series for pt in pts]
    if not all_pts:
        return f"=== {title} (empty) ==="
    xs = [p.x_m for p in all_pts]
    ys = [p.y_m for p in all_pts]
    if curb_box is not None:
        xs.extend([curb_box[0], curb_box[1]])
        ys.append(curb_box[2])
    x_min, x_max = min(xs) - 0.5, max(xs) + 0.5
    y_min, y_max = min(ys) - 0.8, max(ys) + 0.8
    if x_max - x_min < 1.0:
        x_max = x_min + 1.0
    if y_max - y_min < 1.0:
        y_max = y_min + 1.0

    grid = [[" " for _ in range(width)] for _ in range(height)]

    def _to_rc(x: float, y: float) -> tuple[int, int]:
        c = round((x - x_min) / (x_max - x_min) * (width - 1))
        r = round((y_max - y) / (y_max - y_min) * (height - 1))
        return max(0, min(height - 1, r)), max(0, min(width - 1, c))

    # Draw y=0 centerline reference lightly
    r0, _ = _to_rc(x_min, 0.0)
    for c in range(width):
        grid[r0][c] = "."

    # Draw approach curb line if provided
    if curb_box is not None:
        cx0, cx1, cy = curb_box
        for i in range(40):
            cx = cx0 + (cx1 - cx0) * (i / 39.0)
            r, c = _to_rc(cx, cy)
            grid[r][c] = "#"

    # Plot each trajectory in order (later series overwrite overlaps so AFTER stands out)
    for marker, _, pts in series:
        for pt in pts:
            r, c = _to_rc(pt.x_m, pt.y_m)
            grid[r][c] = marker

    lines = [
        f"=== 2D PATH MAP: {title} ===",
        f"    x: [{x_min:+.1f}m .. {x_max:+.1f}m] (forward ->)   y: [{y_min:+.1f}m .. {y_max:+.1f}m] (+left ^ / -right v)",
        "    legend: "
        + "  |  ".join(f"'{m}' = {lbl}" for m, lbl, _ in series)
        + ("  |  '#' = right curb" if curb_box else ""),
        "  +" + "-" * width + "+",
    ]
    for r, row in enumerate(grid):
        y_val = y_max - (r / max(1, height - 1)) * (y_max - y_min)
        label = f"{y_val:+5.1f}m" if r in (0, height // 2, height - 1) else "      "
        lines.append(f"{label}|{''.join(row)}|")
    lines.append("  +" + "-" * width + "+")
    return "\n".join(lines)


def format_path_profile(title: str, res: SimResult, step: int = 5) -> str:
    """Format a compact 2D path + desired steering angle trajectory table."""
    lines = [
        f"--- {title} (samples={len(res.path)}, final_yaw={res.yaw_deg:+.1f} deg, max_0x124={res.max_abs_lkas_active:.1f} deg) ---",
        "   t(s)    x(m)    y(m)  yaw(deg) v(mph)  nav(m)  desire      w_pln  des_deg  0x124    wheel",
    ]
    if not res.path:
        return "\n".join(lines)
    idxs = list(range(0, len(res.path), max(1, step)))
    if idxs[-1] != len(res.path) - 1:
        idxs.append(len(res.path) - 1)
    for idx in idxs:
        p = res.path[idx]
        nav_str = f"{p.nav_dist_m:6.1f}" if math.isfinite(p.nav_dist_m) else "   n/a"
        lines.append(
            f"  {p.t_s:5.2f} {p.x_m:7.2f} {p.y_m:+7.2f} {p.yaw_deg:+8.1f} {p.v_mph:6.1f} {nav_str}  "
            f"{p.desire:10s}  {p.plan_weight:5.2f} {p.desired_steer_deg:+8.1f} {p.output_steer_deg:+7.1f} {p.wheel_deg:+8.1f}"
        )
    return "\n".join(lines)


def _sanitize_json_val(val):
    if isinstance(val, float) and not math.isfinite(val):
        return None
    if isinstance(val, dict):
        return {k: _sanitize_json_val(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_sanitize_json_val(v) for v in val]
    return val


def _maybe_dump_trajectory(
    name: str, res: SimResult, extra: dict | None = None
) -> None:
    """Optionally dump recorded 2D path + desired steer angle JSON when NIXPILOT_PATH_DUMP_DIR is set."""
    dump_dir = os.environ.get("NIXPILOT_PATH_DUMP_DIR")
    if not dump_dir:
        return
    out_dir = Path(dump_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "name": name,
        "yaw_deg": res.yaw_deg,
        "max_abs_lkas_active": res.max_abs_lkas_active,
        "max_abs_wheel_deg": res.max_abs_wheel_deg,
        "first_turn_dist_m": res.first_turn_dist_m,
        "mads_pause_count": res.mads_pause_count,
        "eps_fault": res.eps_fault,
        "eps_fault_reason": res.eps_fault_reason,
        "saturated_frames": res.saturated_frames,
        "turn_desire_frames": res.turn_desire_frames,
        "lc_desire_frames": res.lc_desire_frames,
        "eps_cap_deg": MAX_ACTIVE_ANGLE_DEG,
        "eps_hard_stop_deg": EPS_HARD_TRAVEL_DEG,
        "eps_fault_deg": EPS_MOVING_FAULT_DEG,
        "path": [asdict(pt) for pt in res.path],
    }
    if extra:
        payload.update(extra)
    (out_dir / f"{name}.json").write_text(
        json.dumps(_sanitize_json_val(payload), indent=2, allow_nan=False)
    )


def render_turn_comparison_svg(
    panels: list[dict],
    title: str = "Route 0000004c Closed-Loop 2D Car Paths & Desired Steering Angles",
) -> str:
    """Render a multi-panel publication-grade SVG with 2D bird's-eye paths (top) and steer angles (bottom).

    Each panel dict has:
      - title: str
      - subtitle: str
      - series: list of dicts {label, color, dashed, path: list[PathPoint], callout_side: int}
      - curb: optional tuple (x0, x1, y_curb, open_corner_y_end)
      - turn_window_series_idx: int (which series's active turnLeft/turnRight desire to shade)
    """
    n_cols = len(panels)
    col_w = 560
    pad_x = 28
    gap_x = 24
    header_h = 68
    top_h = 398
    gap_y = 24
    bot_h = 264
    footer_h = 36
    total_w = pad_x * 2 + n_cols * col_w + (n_cols - 1) * gap_x
    total_h = header_h + top_h + gap_y + bot_h + footer_h

    svg: list[str] = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_w}" height="{total_h}" '
            f'viewBox="0 0 {total_w} {total_h}">'
        ),
        "<defs>",
        "  <style>",
        "    .bg { fill: #0f172a; }",
        "    .card { fill: #1e293b; stroke: #334155; stroke-width: 1.2; rx: 10; }",
        "    .plot-bg { fill: #0b1220; stroke: #334155; stroke-width: 1; }",
        "    .title { fill: #f8fafc; font: 700 22px system-ui, -apple-system, sans-serif; }",
        "    .subtitle { fill: #94a3b8; font: 400 13px system-ui, -apple-system, sans-serif; }",
        "    .panel-title { fill: #f1f5f9; font: 700 15px system-ui, -apple-system, sans-serif; }",
        "    .panel-sub { fill: #94a3b8; font: 400 11.5px system-ui, -apple-system, sans-serif; }",
        "    .axis-lbl { fill: #94a3b8; font: 500 11px ui-monospace, SFMono-Regular, monospace; }",
        "    .tick-lbl { fill: #64748b; font: 400 10px ui-monospace, SFMono-Regular, monospace; }",
        "    .legend { fill: #e2e8f0; font: 500 11px system-ui, -apple-system, sans-serif; }",
        "    .callout-bg { fill: #0f172a; fill-opacity: 0.88; stroke-width: 1; rx: 3; }",
        "    .callout-txt { font: 700 10px ui-monospace, SFMono-Regular, monospace; }",
        "    .grid { stroke: #1e293b; stroke-width: 1; }",
        "    .zero-line { stroke: #475569; stroke-width: 1; stroke-dasharray: 4 4; }",
        "    .limit-line { stroke: #f59e0b; stroke-width: 1; stroke-dasharray: 5 3; opacity: 0.7; }",
        "    .curb { stroke: #f59e0b; stroke-width: 3; stroke-linecap: round; }",
        "  </style>",
        "</defs>",
        f'<rect class="bg" x="0" y="0" width="{total_w}" height="{total_h}"/>',
        f'<text class="title" x="{pad_x}" y="34">{escape(title)}</text>',
        (
            f'<text class="subtitle" x="{pad_x}" y="54">'
            "Top: Equal-aspect 2D bird's-eye car trajectory (x forward ->, y +left ^ / -right v) with desired steer angle callouts along path. "
            "Bottom: Desired steer angle (solid) vs. actual wheel angle (dotted) &amp; +/-198 deg Ascent EPS cap.</text>"
        ),
    ]

    for col_idx, panel in enumerate(panels):
        cx = pad_x + col_idx * (col_w + gap_x)
        series_list = panel["series"]
        curb = panel.get("curb")

        # --- TOP PANEL: 2D Bird's-Eye Path ---
        ty = header_h
        svg.append(
            f'<rect class="card" x="{cx}" y="{ty}" width="{col_w}" height="{top_h}"/>'
        )
        svg.append(
            f'<text class="panel-title" x="{cx + 16}" y="{ty + 24}">{escape(panel["title"])}</text>'
        )
        svg.append(
            f'<text class="panel-sub" x="{cx + 16}" y="{ty + 42}">{escape(panel["subtitle"])}</text>'
        )

        px0, py0 = cx + 52, ty + 62
        pw, ph = col_w - 70, top_h - 124
        svg.append(
            f'<rect class="plot-bg" x="{px0}" y="{py0}" width="{pw}" height="{ph}"/>'
        )

        all_pts = [pt for s in series_list for pt in s["path"]]
        xs = [p.x_m for p in all_pts]
        ys = [p.y_m for p in all_pts]
        if curb is not None:
            xs.extend([curb[0], curb[1]])
            ys.append(curb[2])
        raw_x_min, raw_x_max = min(xs) - 1.5, max(xs) + 2.5
        raw_y_min, raw_y_max = min(ys) - 2.2, max(ys) + 2.2

        # Preserve true 1:1 aspect ratio in meters so turn radii are geometrically accurate
        span_x = max(raw_x_max - raw_x_min, 6.0)
        span_y = max(raw_y_max - raw_y_min, 6.0)
        scale = min(pw / span_x, ph / span_y)
        mid_x = 0.5 * (raw_x_min + raw_x_max)
        mid_y = 0.5 * (raw_y_min + raw_y_max)
        x_min, x_max = mid_x - (pw / scale) * 0.5, mid_x + (pw / scale) * 0.5
        y_min, y_max = mid_y - (ph / scale) * 0.5, mid_y + (ph / scale) * 0.5

        def _map_xy(
            xm: float,
            ym: float,
            _px0: float = px0,
            _py0: float = py0,
            _ph: float = ph,
            _xmin: float = x_min,
            _ymin: float = y_min,
            _sc: float = scale,
        ) -> tuple[float, float]:
            return _px0 + (xm - _xmin) * _sc, _py0 + _ph - (ym - _ymin) * _sc

        # Choose clean 5m or 2m grid spacing
        step_m = 5.0 if max(x_max - x_min, y_max - y_min) > 18.0 else 2.0
        gx = math.ceil(x_min / step_m) * step_m
        while gx <= x_max:
            sx, _ = _map_xy(gx, y_min)
            svg.append(
                f'<line class="grid" x1="{sx:.1f}" y1="{py0}" x2="{sx:.1f}" y2="{py0 + ph}"/>'
            )
            svg.append(
                f'<text class="tick-lbl" x="{sx:.1f}" y="{py0 + ph + 14}" text-anchor="middle">{gx:.0f}m</text>'
            )
            gx += step_m
        gy = math.ceil(y_min / step_m) * step_m
        while gy <= y_max:
            _, sy = _map_xy(x_min, gy)
            svg.append(
                f'<line class="grid" x1="{px0}" y1="{sy:.1f}" x2="{px0 + pw}" y2="{sy:.1f}"/>'
            )
            svg.append(
                f'<text class="tick-lbl" x="{px0 - 6}" y="{sy + 3:.1f}" text-anchor="end">{gy:+.0f}m</text>'
            )
            gy += step_m

        # Centerline y=0
        if y_min <= 0.0 <= y_max:
            _, sy0 = _map_xy(x_min, 0.0)
            svg.append(
                f'<line class="zero-line" x1="{px0}" y1="{sy0:.1f}" x2="{px0 + pw}" y2="{sy0:.1f}"/>'
            )

        # Optional curb barrier + hatch ticks
        if curb is not None:
            cx0_m, cx1_m, cy_m = curb[0], curb[1], curb[2]
            sx0, sy_c = _map_xy(cx0_m, cy_m)
            sx1, _ = _map_xy(cx1_m, cy_m)
            # Clip curb line to plot box
            sx0_c = max(float(px0), min(float(px0 + pw), sx0))
            sx1_c = max(float(px0), min(float(px0 + pw), sx1))
            svg.append(
                f'<line class="curb" x1="{sx0_c:.1f}" y1="{sy_c:.1f}" x2="{sx1_c:.1f}" y2="{sy_c:.1f}"/>'
            )
            if len(curb) >= 4 and curb[3] is not None:
                # Corner turn-off curb edge extending downward after intersection opens
                sx_ap, sy_ap = _map_xy(cx1_m, cy_m)
                _, sy_end = _map_xy(cx1_m, curb[3])
                sy_end_c = min(float(py0 + ph), sy_end)
                svg.append(
                    f'<line class="curb" x1="{sx_ap:.1f}" y1="{sy_ap:.1f}" '
                    f'x2="{sx_ap:.1f}" y2="{sy_end_c:.1f}" stroke-dasharray="4 3"/>'
                )
            if sx0_c - px0 > 120:
                svg.append(
                    f'<text class="tick-lbl" x="{sx0_c - 6:.1f}" y="{sy_c + 3:.1f}" '
                    f'text-anchor="end" fill="#f59e0b">right curb ({cy_m:+.2f}m)</text>'
                )
            else:
                svg.append(
                    f'<text class="tick-lbl" x="{sx0_c + 4:.1f}" y="{sy_c + 14:.1f}" '
                    f'text-anchor="start" fill="#f59e0b">right curb (y={cy_m:+.2f}m)</text>'
                )

        # Plot each 2D trajectory polyline + heading arrow + desired steer angle callouts
        for s in series_list:
            pts = s["path"]
            if not pts:
                continue
            color = s["color"]
            dash = ' stroke-dasharray="7 4"' if s.get("dashed") else ""
            poly_pts = " ".join(
                f"{_map_xy(p.x_m, p.y_m)[0]:.1f},{_map_xy(p.x_m, p.y_m)[1]:.1f}"
                for p in pts
            )
            svg.append(
                f'<polyline fill="none" stroke="{color}" stroke-width="2.8"{dash} '
                f'stroke-linejoin="round" stroke-linecap="round" points="{poly_pts}"/>'
            )

            # Start dot and end arrowhead
            sx_s, sy_s = _map_xy(pts[0].x_m, pts[0].y_m)
            svg.append(
                f'<circle cx="{sx_s:.1f}" cy="{sy_s:.1f}" r="3.5" fill="{color}"/>'
            )
            p_end = pts[-1]
            sx_e, sy_e = _map_xy(p_end.x_m, p_end.y_m)
            ang = math.radians(p_end.yaw_deg)
            # Screen y is inverted relative to math y
            dx_a, dy_a = math.cos(ang), -math.sin(ang)
            ax1 = sx_e - 9 * dx_a - 4.5 * dy_a
            ay1 = sy_e - 9 * dy_a + 4.5 * dx_a
            ax2 = sx_e - 9 * dx_a + 4.5 * dy_a
            ay2 = sy_e - 9 * dy_a - 4.5 * dx_a
            svg.append(
                f'<polygon points="{sx_e:.1f},{sy_e:.1f} {ax1:.1f},{ay1:.1f} {ax2:.1f},{ay2:.1f}" fill="{color}"/>'
            )

            # Desired steer angle callouts at 4 evenly spaced waypoints along the arc
            side = s.get("callout_side", 1)
            callout_fracs = s.get("callout_fracs", [0.22, 0.45, 0.68, 0.90])
            for frac in callout_fracs:
                idx = min(len(pts) - 1, max(0, round(frac * (len(pts) - 1))))
                pt = pts[idx]
                px_c, py_c = _map_xy(pt.x_m, pt.y_m)
                svg.append(
                    f'<circle cx="{px_c:.1f}" cy="{py_c:.1f}" r="3.2" '
                    f'fill="#0f172a" stroke="{color}" stroke-width="1.8"/>'
                )
                # Offset badge normal to car yaw so callouts stay clear of the path
                yaw_rad = math.radians(pt.yaw_deg)
                nx, ny = -math.sin(yaw_rad) * side, -math.cos(yaw_rad) * side
                ox = px_c + nx * 24.0
                oy = py_c + ny * 18.0
                ox = max(px0 + 26.0, min(px0 + pw - 26.0, ox))
                oy = max(py0 + 14.0, min(py0 + ph - 10.0, oy))
                lbl = f"{pt.desired_steer_deg:+.0f}°"
                bw = 38 if abs(pt.desired_steer_deg) >= 100 else 32
                svg.append(
                    f'<line x1="{px_c:.1f}" y1="{py_c:.1f}" x2="{ox:.1f}" y2="{oy:.1f}" '
                    f'stroke="{color}" stroke-width="0.9" opacity="0.7"/>'
                )
                svg.append(
                    f'<rect class="callout-bg" x="{ox - bw / 2:.1f}" y="{oy - 8.5:.1f}" '
                    f'width="{bw}" height="15" stroke="{color}"/>'
                )
                svg.append(
                    f'<text class="callout-txt" x="{ox:.1f}" y="{oy + 2.5:.1f}" '
                    f'text-anchor="middle" fill="{color}">{escape(lbl)}</text>'
                )

        # Legend row cleanly below x-axis label
        leg_x = cx + 52
        leg_y = ty + top_h - 12
        for s in series_list:
            dash = ' stroke-dasharray="6 3"' if s.get("dashed") else ""
            svg.append(
                f'<line x1="{leg_x}" y1="{leg_y - 4}" x2="{leg_x + 20}" y2="{leg_y - 4}" '
                f'stroke="{s["color"]}" stroke-width="2.8"{dash}/>'
            )
            svg.append(
                f'<text class="legend" x="{leg_x + 26}" y="{leg_y}">{escape(s["label"])}</text>'
            )
            leg_x += 26 + len(s["label"]) * 6.5 + 18

        svg.append(
            f'<text class="axis-lbl" x="{px0 + pw / 2:.1f}" y="{py0 + ph + 28}" '
            f'text-anchor="middle">x forward (m)   [callouts = desired steer angle along path]</text>'
        )

        # --- BOTTOM PANEL: Desired Steer Angle vs Time ---
        by = header_h + top_h + gap_y
        svg.append(
            f'<rect class="card" x="{cx}" y="{by}" width="{col_w}" height="{bot_h}"/>'
        )
        svg.append(
            f'<text class="panel-title" x="{cx + 16}" y="{by + 23}">Desired Steer Angle vs. Time</text>'
        )
        svg.append(
            f'<text class="panel-sub" x="{cx + 16}" y="{by + 39}">'
            "Solid = desired steer | Dotted = actual wheel | Shaded = active DesireHelper turn</text>"
        )

        bx0, by0 = cx + 52, by + 50
        bw_p, bh_p = col_w - 70, bot_h - 86
        svg.append(
            f'<rect class="plot-bg" x="{bx0}" y="{by0}" width="{bw_p}" height="{bh_p}"/>'
        )

        t_max = max((p.t_s for p in all_pts), default=1.0)
        all_ang = [p.desired_steer_deg for p in all_pts] + [
            p.wheel_deg for p in all_pts
        ]
        ang_min = min(-210.0, min(all_ang) - 20.0) if min(all_ang) < -30.0 else -30.0
        ang_max = max(210.0, max(all_ang) + 20.0) if max(all_ang) > 30.0 else 30.0
        if ang_max - ang_min < 60.0:
            ang_min, ang_max = -60.0, 60.0

        def _map_ta(
            t_val: float,
            a_val: float,
            _bx0: float = bx0,
            _by0: float = by0,
            _bw: float = bw_p,
            _bh: float = bh_p,
            _tmax: float = t_max,
            _amin: float = ang_min,
            _amax: float = ang_max,
        ) -> tuple[float, float]:
            sx = _bx0 + (t_val / max(_tmax, 0.1)) * _bw
            sy = _by0 + _bh - ((a_val - _amin) / max(_amax - _amin, 1.0)) * _bh
            return sx, sy

        # Shade active DesireHelper turn window from designated series
        win_idx = panel.get("turn_window_series_idx", len(series_list) - 1)
        win_pts = series_list[min(win_idx, len(series_list) - 1)]["path"]
        in_win = False
        win_start = 0.0
        for p in win_pts:
            active_turn = p.desire in ("turnLeft", "turnRight")
            if active_turn and not in_win:
                in_win = True
                win_start = p.t_s
            elif not active_turn and in_win:
                in_win = False
                wx0, _ = _map_ta(win_start, 0.0)
                wx1, _ = _map_ta(p.t_s, 0.0)
                svg.append(
                    f'<rect x="{wx0:.1f}" y="{by0}" width="{max(1.0, wx1 - wx0):.1f}" '
                    f'height="{bh_p}" fill="#38bdf8" fill-opacity="0.11"/>'
                )
        if in_win and win_pts:
            wx0, _ = _map_ta(win_start, 0.0)
            wx1, _ = _map_ta(win_pts[-1].t_s, 0.0)
            svg.append(
                f'<rect x="{wx0:.1f}" y="{by0}" width="{max(1.0, wx1 - wx0):.1f}" '
                f'height="{bh_p}" fill="#38bdf8" fill-opacity="0.11"/>'
            )

        # Horizontal angle grid lines + 0 deg + +/-198 deg EPS limit lines
        ang_step = 60.0 if (ang_max - ang_min) > 220.0 else 50.0
        ga = math.ceil(ang_min / ang_step) * ang_step
        while ga <= ang_max:
            _, sy = _map_ta(0.0, ga)
            cls = "zero-line" if abs(ga) < 1e-6 else "grid"
            svg.append(
                f'<line class="{cls}" x1="{bx0}" y1="{sy:.1f}" x2="{bx0 + bw_p}" y2="{sy:.1f}"/>'
            )
            svg.append(
                f'<text class="tick-lbl" x="{bx0 - 6}" y="{sy + 3:.1f}" text-anchor="end">{ga:+.0f}°</text>'
            )
            ga += ang_step

        for eps_lim in (-198.0, 198.0):
            if ang_min <= eps_lim <= ang_max:
                _, sy_lim = _map_ta(0.0, eps_lim)
                svg.append(
                    f'<line class="limit-line" x1="{bx0}" y1="{sy_lim:.1f}" x2="{bx0 + bw_p}" y2="{sy_lim:.1f}"/>'
                )
                svg.append(
                    f'<text class="tick-lbl" x="{bx0 + bw_p - 4}" y="{sy_lim - 3:.1f}" '
                    f'text-anchor="end" fill="#f59e0b">EPS {eps_lim:+.0f}°</text>'
                )

        # Vertical time grid lines
        t_step = 1.0 if t_max <= 9.0 else 2.0
        gt = 0.0
        while gt <= t_max + 1e-6:
            sx, _ = _map_ta(gt, 0.0)
            svg.append(
                f'<line class="grid" x1="{sx:.1f}" y1="{by0}" x2="{sx:.1f}" y2="{by0 + bh_p}"/>'
            )
            svg.append(
                f'<text class="tick-lbl" x="{sx:.1f}" y="{by0 + bh_p + 14}" text-anchor="middle">{gt:.0f}s</text>'
            )
            gt += t_step

        # Plot desired steer (solid) and actual wheel angle (dotted) per series
        for s in series_list:
            pts = s["path"]
            if not pts:
                continue
            color = s["color"]
            des_pts = " ".join(
                f"{_map_ta(p.t_s, p.desired_steer_deg)[0]:.1f},{_map_ta(p.t_s, p.desired_steer_deg)[1]:.1f}"
                for p in pts
            )
            whl_pts = " ".join(
                f"{_map_ta(p.t_s, p.wheel_deg)[0]:.1f},{_map_ta(p.t_s, p.wheel_deg)[1]:.1f}"
                for p in pts
            )
            dash_des = ' stroke-dasharray="7 4"' if s.get("dashed") else ""
            svg.append(
                f'<polyline fill="none" stroke="{color}" stroke-width="2.4"{dash_des} points="{des_pts}"/>'
            )
            svg.append(
                f'<polyline fill="none" stroke="{color}" stroke-width="1.5" '
                f'stroke-dasharray="2 3" opacity="0.72" points="{whl_pts}"/>'
            )

        svg.append(
            f'<text class="axis-lbl" x="{bx0 + bw_p / 2:.1f}" y="{by0 + bh_p + 29}" '
            f'text-anchor="middle">time (s)   [+left / -right steer angle deg]</text>'
        )

    svg.append(
        f'<text class="tick-lbl" x="{pad_x}" y="{total_h - 12}">'
        "Generated by tests/sim-container/lateral_maneuvers_closed_loop.py (Subaru Ascent 2023 LKAS_ANGLE + Early E2E 0010)</text>"
    )
    svg.append("</svg>")
    return "\n".join(svg)


def _maybe_write_comparison_plot(
    right_before: SimResult,
    right_after: SimResult,
    r5_before: SimResult,
    r5_after: SimResult,
    left_after: SimResult,
) -> None:
    """When NIXPILOT_PATH_DUMP_DIR is set, export SVG (and PNG if rsvg-convert/magick is available)."""
    dump_dir = os.environ.get("NIXPILOT_PATH_DUMP_DIR")
    if not dump_dir:
        return
    out_dir = Path(dump_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    panels = [
        {
            "title": "1. Urban Right Turn (Curb Clearance)",
            "subtitle": "10 mph, solid curb until x=9m -> corner opens",
            "curb": (0.0, 10.0, -1.75, -14.0),
            "turn_window_series_idx": 1,
            "series": [
                {
                    "label": "BEFORE 0008 (w=1.0)",
                    "color": "#f87171",
                    "dashed": True,
                    "path": right_before.path,
                    "callout_side": -1,
                    "callout_fracs": [0.22, 0.42, 0.65],
                },
                {
                    "label": "AFTER 0010 (0.65 + curb guard)",
                    "color": "#34d399",
                    "dashed": False,
                    "path": right_after.path,
                    "callout_side": 1,
                    "callout_fracs": [0.20, 0.46, 0.72, 0.90],
                },
            ],
        },
        {
            "title": "2. R5 Walnut (Stale tr=1.00 After Turn)",
            "subtitle": "Mapbox finishes early; curb still closed (re=3.3m)",
            "curb": (0.0, 41.0, -1.75, None),
            "turn_window_series_idx": 1,
            "series": [
                {
                    "label": "BEFORE 0008 (curb dive)",
                    "color": "#f87171",
                    "dashed": True,
                    "path": r5_before.path,
                    "callout_side": -1,
                    "callout_fracs": [0.58, 0.76, 0.92],
                },
                {
                    "label": "AFTER 0010 (desire-gated)",
                    "color": "#34d399",
                    "dashed": False,
                    "path": r5_after.path,
                    "callout_side": 1,
                    "callout_fracs": [0.30, 0.62, 0.88],
                },
            ],
        },
        {
            "title": "3. L1 CA-163 N Left Turn (Seg 3)",
            "subtitle": "Triggers at 17.8m (18m RHT window) + full 1.0 weight",
            "curb": None,
            "turn_window_series_idx": 0,
            "series": [
                {
                    "label": "AFTER 0010 (hands-off 90 deg left)",
                    "color": "#38bdf8",
                    "dashed": False,
                    "path": left_after.path,
                    "callout_side": -1,
                    "callout_fracs": [0.20, 0.45, 0.70, 0.90],
                },
            ],
        },
    ]
    svg_path = out_dir / "turn_paths_and_steer_angles.svg"
    svg_path.write_text(render_turn_comparison_svg(panels))

    png_path = out_dir / "turn_paths_and_steer_angles.png"
    rsvg_env = os.environ.get("NIXPILOT_RSVG_CONVERT")
    rsvg = (
        rsvg_env
        if (rsvg_env and (Path(rsvg_env).is_file() or shutil.which(rsvg_env)))
        else shutil.which("rsvg-convert")
    )
    if rsvg:
        try:
            proc = subprocess.run(
                [rsvg, "-z", "1.5", "-o", str(png_path), str(svg_path)], check=False
            )
            if proc.returncode == 0:
                return
        except OSError:
            pass
    magick = shutil.which("magick")
    if magick:
        try:
            subprocess.run(
                [magick, "-density", "144", str(svg_path), str(png_path)], check=False
            )
        except OSError:
            pass


def _make_turn_blend_model_output(
    turn_left_prob: float,
    turn_right_prob: float,
    right_road_edge_y: float = 5.5,
) -> dict[str, np.ndarray]:
    desire_state = np.zeros((1, 8), dtype=np.float32)
    desire_state[0, int(log.Desire.turnLeft)] = turn_left_prob
    desire_state[0, int(log.Desire.turnRight)] = turn_right_prob
    road_edges = np.zeros((1, 2, ModelConstants.IDX_N, 2), dtype=np.float32)
    road_edges[0, 0, :, 0] = -6.0
    road_edges[0, 1, :, 0] = right_road_edge_y
    return {"desire_state": desire_state, "road_edges": road_edges}


class AscentClosedLoopHarness:
    """100 Hz closed-loop harness coupling real openpilot/opendbc modules to an Ascent EPS + bicycle plant."""

    def __init__(self, confirm_nav_turns: bool = True):
        self.CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        self.CI = CarInterface(self.CP)
        self.VM = VehicleModel(self.CP)
        self.cc = CarController(DBC[CAR.SUBARU_ASCENT_2023], self.CP)
        self.cs_obj = CarState(self.CP)
        self.cs_obj.es_dashstatus_msg = defaultdict(int)
        self.cs_obj.es_lkas_state_msg = defaultdict(int)
        self.cs_obj.es_infotainment_msg = defaultdict(int)
        self.cs_obj.es_distance_msg = defaultdict(int)
        self.cs_obj.dashlights_msgs = []
        self.cs_obj.es_lkas_alert_msg = None
        self.lac = LatControlAngle(self.CP.as_reader(), self.CI, DT_CTRL)
        self.dh = DesireHelper(early_e2e_nav=True, confirm_nav_turns=confirm_nav_turns)
        self.parser = CANParser(
            DBC[CAR.SUBARU_ASCENT_2023][Bus.pt], [("ES_LKAS_ANGLE", 0)], 0
        )

        # Plant state
        self.x = 0.0
        self.y = 0.0
        self.yaw = 0.0
        self.wheel_deg = 0.0
        self.wheel_rate_deg = 0.0
        self.desired_curvature = 0.0
        self.steer_limited_by_safety = False
        self.last_lkas_ang = 0.0
        self.last_lkas_req = False
        self.last_output_ang = 0.0
        self.last_plan_weight = 0.0

        # Production-aligned MADS state (uses exact controlsd.py thresholds & transitions)
        self.mads_paused = False
        self.mads_override_frames = 0
        self.mads_assist_frames = 0
        self.mads_stall_frames = 0
        self.mads_override_latched = False
        self.mads_resume_frames = 0
        self.last_turn_prob = 0.0
        self.last_model_curv = 0.0

        # 1 Hz navd tick cache
        self._last_nav_tick_frame = -1000
        self._published_nav = None

    def _make_nav(self, mtype: str, mmod: str, dist: float, text: str):
        return SimpleNamespace(
            maneuverType=mtype,
            maneuverModifier=mmod,
            maneuverDistance=dist,
            maneuverPrimaryText=text,
            lanes=[],
        )

    def _step_eps_and_bicycle(
        self,
        v_ego: float,
        lkas_ang: float,
        lkas_req: bool,
        driver_wheel_override: float | None,
        res: SimResult,
    ):
        # Hardware fault monitor (empirical Ascent 2023 EPS bounds)
        if lkas_req:
            res.max_abs_lkas_active = max(res.max_abs_lkas_active, abs(lkas_ang))
            if v_ego > 0.5 and abs(lkas_ang) >= EPS_MOVING_FAULT_DEG:
                res.eps_fault = True
                res.eps_fault_reason = (
                    f"moving active 0x124={lkas_ang:+.2f} deg >= {EPS_MOVING_FAULT_DEG}"
                )
            elif v_ego <= 0.5 and abs(lkas_ang) >= EPS_STATIONARY_FAULT_DEG:
                res.eps_fault = True
                res.eps_fault_reason = f"stationary active 0x124={lkas_ang:+.2f} deg >= {EPS_STATIONARY_FAULT_DEG}"

        prev_wheel = self.wheel_deg
        if driver_wheel_override is not None:
            # Driver manually steers wheel toward target
            delta = max(
                -EPS_MAX_SLEW_DEG_S * DT_CTRL,
                min(
                    EPS_MAX_SLEW_DEG_S * DT_CTRL, driver_wheel_override - self.wheel_deg
                ),
            )
            self.wheel_deg += delta
        elif lkas_req:
            # Ascent EPS firmware hard-clamps active motor travel at +/-200.0 deg
            eps_target = max(-EPS_HARD_TRAVEL_DEG, min(EPS_HARD_TRAVEL_DEG, lkas_ang))
            raw_step = (eps_target - self.wheel_deg) * (DT_CTRL / EPS_MOTOR_TAU_S)
            max_step = EPS_MAX_SLEW_DEG_S * DT_CTRL
            self.wheel_deg += max(-max_step, min(max_step, raw_step))
        else:
            # Natural self-aligning return toward 0 when moving and hands-off
            if v_ego > 1.0:
                self.wheel_deg += (-self.wheel_deg) * (DT_CTRL / 0.35)

        self.wheel_rate_deg = (self.wheel_deg - prev_wheel) / DT_CTRL
        res.max_abs_wheel_deg = max(res.max_abs_wheel_deg, abs(self.wheel_deg))

        # 2D kinematic bicycle integration (openpilot positive steering = left = +yaw)
        curv = self.VM.calc_curvature(
            math.radians(self.wheel_deg), max(v_ego, 0.5), 0.0
        )
        self.yaw += curv * v_ego * DT_CTRL
        self.x += v_ego * math.cos(self.yaw) * DT_CTRL
        self.y += v_ego * math.sin(self.yaw) * DT_CTRL
        res.yaw_deg = math.degrees(self.yaw)

    def step(
        self,
        frame: int,
        v_mph: float,
        target_curvature: float,
        left_blinker: bool = False,
        right_blinker: bool = False,
        steering_pressed: bool = False,
        steering_torque: float = 0.0,
        driver_wheel_override: float | None = None,
        nav_spec: tuple[str, str, float, str] | None = None,
        model_turn_prob_override: float | None = None,
        action_curvature: float | None = None,
        plan_curvature: float | None = None,
        right_road_edge_y: float = 5.5,
        stale_turn_right_prob: float = 0.0,
        stale_turn_left_prob: float = 0.0,
        legacy_unfiltered_plan_weight: bool = False,
        res: SimResult | None = None,
    ):
        if res is None:
            res = SimResult()
        v_ego = max(0.0, v_mph * CV.MPH_TO_MS)
        standstill = v_ego < 0.35

        # Publish navInstruction at 1 Hz (matching real navd Ratekeeper(1.0))
        if nav_spec is None:
            self._published_nav = None
        elif (frame - self._last_nav_tick_frame) >= 100 or self._published_nav is None:
            self._last_nav_tick_frame = frame
            self._published_nav = self._make_nav(*nav_spec)

        # Production-aligned MADS pause / resume logic (exact controlsd.py thresholds & gates)
        blinker_on = left_blinker != right_blinker
        e2e_turn_active = self.dh.early_e2e_nav and (
            self.last_turn_prob >= controlsd.MADS_E2E_STALE_TURN_PROB
            or (
                blinker_on
                and v_ego < controlsd.MADS_LOW_SPEED_BLINKER_MPH * CV.MPH_TO_MS
            )
        )
        # Production convention: angle_err = actuatorsOutput.steeringAngleDeg - steeringAngleDeg
        angle_err = self.last_output_ang - self.wheel_deg
        opposing_override = False
        assist_override = False
        eps_stall = False
        if not self.mads_paused and not standstill:
            err_thresh = (
                controlsd.MADS_OVERRIDE_BLINKER_ANGLE_DEG
                if blinker_on
                else controlsd.MADS_OVERRIDE_ANGLE_DEG
            )
            # Opposing driver torque override triggers even when steeringPressed is False
            if (
                (steering_torque * angle_err < 0.0)
                and abs(steering_torque) > controlsd.MADS_OVERRIDE_TORQUE
                and abs(angle_err) > err_thresh
            ):
                self.mads_override_frames += 1
            else:
                self.mads_override_frames = 0
            opposing_override = (
                self.mads_override_frames >= controlsd.MADS_OVERRIDE_FRAMES
            )

            if (
                steering_pressed
                and abs(steering_torque) > controlsd.MADS_OVERRIDE_TORQUE
                and abs(angle_err) > controlsd.MADS_ASSIST_OVERRIDE_ANGLE_DEG
            ):
                self.mads_assist_frames += 1
            else:
                self.mads_assist_frames = 0
            assist_override = (
                self.mads_assist_frames >= controlsd.MADS_ASSIST_OVERRIDE_FRAMES
            )

            if (not e2e_turn_active) and abs(
                angle_err
            ) > controlsd.MADS_EPS_STALL_ANGLE_DEG:
                self.mads_stall_frames += 1
            else:
                self.mads_stall_frames = 0
            eps_stall = self.mads_stall_frames >= controlsd.MADS_EPS_STALL_FRAMES
        else:
            self.mads_override_frames = 0
            self.mads_assist_frames = 0
            self.mads_stall_frames = 0

        max_angle_pause = (
            controlsd.MADS_E2E_MAX_ANGLE_PAUSE_DEG
            if e2e_turn_active
            else controlsd.MADS_MAX_ANGLE_PAUSE_DEG
        )
        excess_angle = abs(self.wheel_deg) > max_angle_pause
        low_speed_pause = standstill or v_ego < controlsd.MADS_E2E_STOP_SPEED_MS
        enter_pause = (
            opposing_override
            or assist_override
            or eps_stall
            or excess_angle
            or low_speed_pause
        )
        if enter_pause:
            if not self.mads_paused:
                res.mads_pause_count += 1
            self.mads_paused = True
            self.mads_resume_frames = 0
            self.mads_override_frames = 0
            self.mads_assist_frames = 0
            self.mads_stall_frames = 0
            if opposing_override or assist_override or eps_stall or excess_angle:
                self.mads_override_latched = True
        elif self.mads_paused:
            if self.dh.early_e2e_nav and not self.mads_override_latched:
                safe_to_resume = (
                    not steering_pressed
                    and not standstill
                    and v_ego >= controlsd.MADS_E2E_RESUME_SPEED_MS
                )
                resume_frames_req = controlsd.MADS_E2E_FAST_RESUME_FRAMES
            else:
                stale_turn_desire = False
                if (
                    self.dh.early_e2e_nav
                    and self.mads_override_latched
                    and self.last_turn_prob >= controlsd.MADS_E2E_STALE_TURN_PROB
                ):
                    model_angle = math.degrees(
                        self.VM.get_steer_from_curvature(
                            -self.last_model_curv, v_ego, 0.0
                        )
                    )
                    stale_turn_desire = (
                        abs(model_angle - self.wheel_deg)
                        > controlsd.MADS_E2E_RESUME_MAX_ERR_DEG
                    )
                safe_to_resume = (
                    not steering_pressed
                    and not stale_turn_desire
                    and abs(self.wheel_deg) < controlsd.MADS_RESUME_MAX_ANGLE_DEG
                    and abs(self.wheel_rate_deg) < controlsd.MADS_RESUME_MAX_RATE_DEG
                    and v_ego >= 2.0
                )
                resume_frames_req = controlsd.MADS_RESUME_FRAMES
            if safe_to_resume:
                self.mads_resume_frames += 1
                if self.mads_resume_frames >= resume_frames_req:
                    self.mads_paused = False
                    self.mads_override_latched = False
                    self.mads_resume_frames = 0
            else:
                self.mads_resume_frames = 0

        lat_active = not self.mads_paused

        # 20 Hz DesireHelper update (every 5th 100 Hz control frame)
        if frame % 5 == 0:
            cs_dh = SimpleNamespace(
                vEgo=v_ego,
            vEgoRaw=v_ego,
                leftBlinker=left_blinker,
                rightBlinker=right_blinker,
                steeringPressed=steering_pressed,
                steeringTorque=steering_torque,
                steeringAngleDeg=self.wheel_deg,
                standstill=standstill,
                leftBlindspot=False,
                rightBlindspot=False,
            )
            ds = [0.0] * 8
            if model_turn_prob_override is not None:
                if self.dh.desire == log.Desire.turnLeft:
                    ds[int(log.Desire.turnLeft)] = model_turn_prob_override
                elif self.dh.desire == log.Desire.turnRight:
                    ds[int(log.Desire.turnRight)] = model_turn_prob_override
            elif self.dh.desire in (log.Desire.turnLeft, log.Desire.turnRight):
                ds[int(self.dh.desire)] = 0.95
            if stale_turn_right_prob > 0.0:
                ds[int(log.Desire.turnRight)] = max(
                    ds[int(log.Desire.turnRight)], stale_turn_right_prob
                )
            if stale_turn_left_prob > 0.0:
                ds[int(log.Desire.turnLeft)] = max(
                    ds[int(log.Desire.turnLeft)], stale_turn_left_prob
                )

            # Compute modeld's plan-vs-action blend weight using the desire fed to this frame
            model_out = _make_turn_blend_model_output(
                ds[int(log.Desire.turnLeft)],
                ds[int(log.Desire.turnRight)],
                right_road_edge_y=right_road_edge_y,
            )
            if legacy_unfiltered_plan_weight:
                turn_prob_raw = (
                    ds[int(log.Desire.turnLeft)] + ds[int(log.Desire.turnRight)]
                )
                self.last_plan_weight = (
                    float(np.clip((turn_prob_raw - 0.15) / 0.35, 0.0, 1.0))
                    if v_ego <= 25.0 * CV.MPH_TO_MS
                    else 0.0
                )
            else:
                self.last_plan_weight = compute_turn_plan_weight(
                    model_out, self.dh.desire, v_ego, self.dh.early_e2e_nav
                )

            turn_prob = ds[int(log.Desire.turnLeft)] + ds[int(log.Desire.turnRight)]
            self.last_turn_prob = max(
                ds[int(log.Desire.turnLeft)], ds[int(log.Desire.turnRight)]
            )
            keep_prob = ds[int(log.Desire.keepLeft)] + ds[int(log.Desire.keepRight)]
            self.dh.update(
                cs_dh, lat_active, 0.0, turn_prob, keep_prob, self._published_nav, ds
            )

            if self.dh.desire in (log.Desire.turnLeft, log.Desire.turnRight):
                res.turn_desire_frames += 1
                if res.first_turn_dist_m is None and nav_spec is not None:
                    res.first_turn_dist_m = nav_spec[2]
                if nav_spec is not None and nav_spec[2] > 18.5 and v_mph < 12.0:
                    res.early_stopbar_turn_frames += 1
            if self.dh.desire in (
                log.Desire.laneChangeLeft,
                log.Desire.laneChangeRight,
            ):
                res.lc_desire_frames += 1
            if (
                self.dh.lane_change_state == log.LaneChangeState.preLaneChange
                and nav_spec is not None
                and nav_spec[2] <= 14.0
                and v_mph <= 25.0
            ):
                res.prelane_in_turn_frames += 1
            if self.dh.nav_suppressed:
                res.nav_suppressed_ever = True

        # Optionally blend Springbock action vs. plan curvature via real modeld weight
        eff_target_curv = target_curvature
        if action_curvature is not None and plan_curvature is not None:
            eff_target_curv = (
                1.0 - self.last_plan_weight
            ) * action_curvature + self.last_plan_weight * plan_curvature
        self.last_model_curv = eff_target_curv

        # 100 Hz clip_curvature + LatControlAngle + Subaru CarController
        cur_curv = -self.VM.calc_curvature(
            math.radians(self.wheel_deg), max(v_ego, 0.5), 0.0
        )
        raw_curv = eff_target_curv if lat_active else cur_curv
        self.desired_curvature, curvature_limited = clip_curvature(
            v_ego, self.desired_curvature, raw_curv, 0.0
        )

        CS = structs.CarState.new_message(
            vEgo=v_ego,
            vEgoRaw=v_ego,
            vEgoRaw=v_ego,
            steeringAngleDeg=self.wheel_deg,
            steeringRateDeg=self.wheel_rate_deg,
            steeringPressed=steering_pressed,
            steeringTorque=steering_torque,
            standstill=standstill,
            leftBlinker=left_blinker,
            rightBlinker=right_blinker,
        )
        params = log.VehicleParameters.new_message()
        _, desired_angle_deg, lac_log = self.lac.update(
            lat_active,
            CS,
            self.VM,
            params,
            self.steer_limited_by_safety,
            self.desired_curvature,
            curvature_limited,
            0.2,
        )
        if lac_log.saturated:
            res.saturated_frames += 1

        CC = structs.CarControl.new_message(enabled=True, latActive=lat_active)
        CC.actuators.steeringAngleDeg = float(desired_angle_deg)
        self.cs_obj.out = CS
        new_actuators, can_sends = self.cc.update(
            CC.as_reader(), self.cs_obj, frame * 10_000_000
        )

        self.last_output_ang = float(new_actuators.steeringAngleDeg)
        self.steer_limited_by_safety = (
            abs(CC.actuators.steeringAngleDeg - self.last_output_ang)
            > STEER_ANGLE_SATURATION_THRESHOLD
        )

        # Decode real 0x124 ES_LKAS_ANGLE frame emitted by Subaru CarController
        for addr, dat, _bus in can_sends:
            if addr == 0x124:
                self.parser.update([(0, [(addr, dat, 0)])])
                vl = self.parser.vl["ES_LKAS_ANGLE"]
                self.last_lkas_ang = float(vl["LKAS_Output"])
                self.last_lkas_req = bool(vl["LKAS_Request"])
                if self.last_lkas_req:
                    res.max_active_ang_err_deg = max(
                        res.max_active_ang_err_deg,
                        abs(self.wheel_deg - self.last_lkas_ang),
                    )

        self._step_eps_and_bicycle(
            v_ego, self.last_lkas_ang, self.last_lkas_req, driver_wheel_override, res
        )

        # Record 2D path + steering angle trajectory (20 Hz when dumping for viewer/GIFs, 10 Hz otherwise)
        record_stride = 5 if os.environ.get("NIXPILOT_PATH_DUMP_DIR") else 10
        if frame % record_stride == 0:
            res.path.append(
                PathPoint(
                    t_s=frame * DT_CTRL,
                    x_m=self.x,
                    y_m=self.y,
                    yaw_deg=res.yaw_deg,
                    v_mph=v_mph,
                    nav_dist_m=nav_spec[2] if nav_spec is not None else float("nan"),
                    desire=_desire_label(self.dh.desire),
                    plan_weight=self.last_plan_weight,
                    desired_steer_deg=float(desired_angle_deg),
                    output_steer_deg=self.last_output_ang,
                    wheel_deg=self.wheel_deg,
                    lkas_ang_deg=self.last_lkas_ang,
                    lkas_req=self.last_lkas_req,
                    mads_paused=self.mads_paused,
                    saturated=bool(lac_log.saturated),
                    driver_override=driver_wheel_override is not None,
                    left_blinker=left_blinker,
                    right_blinker=right_blinker,
                )
            )
        return res


def test_scenario_1_palomar_left_turn_no_prelane_no_false_saturation():
    """Route 00000048 seg 74: curved off-ramp (28->16 mph) into 90-deg left turn inside ISO 3 m/s^2."""
    h = AscentClosedLoopHarness(confirm_nav_turns=True)
    res = SimResult()
    dist = 60.0
    for f in range(900):  # 9.0 s
        t = f * DT_CTRL
        v_mph = max(16.0, 28.0 - 2.2 * t)
        v_ms = v_mph * CV.MPH_TO_MS
        dist -= v_ms * DT_CTRL
        if dist > 45.0:
            target_deg = 8.0
        elif dist > 15.0:
            target_deg = 8.0 + (45.0 - dist) * 1.6
        elif res.yaw_deg < 82.0:
            target_deg = min(130.0, 56.0 + (15.0 - dist) * 2.5)
        else:
            target_deg = max(0.0, 130.0 * max(0.0, (92.0 - res.yaw_deg) / 10.0))
        raw_curv = -h.VM.calc_curvature(math.radians(target_deg), v_ms, 0.0)
        max_comfort_curv = 2.4 / (max(v_ms, 1.0) ** 2)
        target_curv = max(-max_comfort_curv, min(max_comfort_curv, raw_curv))
        apex_assist = 0.0 <= dist <= 4.0
        h.step(
            f,
            v_mph,
            target_curv,
            left_blinker=True,
            steering_pressed=apex_assist,
            steering_torque=120.0 if apex_assist else 0.0,
            nav_spec=("turn", "left", dist, "Palomar Airport Rd"),
            res=res,
        )
    _maybe_dump_trajectory(
        "scenario_1_palomar_left",
        res,
        {
            "title": "Scenario 1: Palomar Airport Rd Left Turn (Seg 74)",
            "subtitle": "Curved off-ramp (28 -> 16 mph) into 90 deg left turn inside ISO 3 m/s^2",
        },
    )
    assert not res.eps_fault, res.eps_fault_reason
    assert res.lc_desire_frames == 0, (
        f"bogus laneChangeLeft fired ({res.lc_desire_frames} frames)"
    )
    assert res.prelane_in_turn_frames == 0, (
        "preLaneChange remained armed inside nav turn window"
    )
    assert res.turn_desire_frames > 15, "turnLeft never engaged"
    assert res.saturated_frames == 0, (
        f"spurious turn-exceeds-limit saturation ({res.saturated_frames} frames)"
    )
    assert 80.0 <= res.yaw_deg <= 105.0, f"incomplete turn yaw={res.yaw_deg:.1f} deg"
    assert res.max_abs_lkas_active <= MAX_ACTIVE_ANGLE_DEG + 0.05


def test_scenario_2_wardlow_stop_bar_no_early_cut_in():
    """Route 00000048 seg 6: red light stop 22 m back, accelerates into 90-deg left turn."""
    h = AscentClosedLoopHarness(confirm_nav_turns=True)
    res = SimResult()
    dist = 22.0
    for f in range(950):  # 9.5 s
        t = f * DT_CTRL
        if t < 1.0:
            v_mph = 0.0
        else:
            v_mph = min(16.0, (t - 1.0) * 3.5)
        dist -= (v_mph * CV.MPH_TO_MS) * DT_CTRL
        if h.dh.desire == log.Desire.turnLeft and res.yaw_deg < 84.0:
            target_deg = min(148.0, 20.0 + max(0.0, (18.0 - dist)) * 10.0)
        else:
            target_deg = 0.0
        target_curv = -h.VM.calc_curvature(
            math.radians(target_deg), max(v_mph * CV.MPH_TO_MS, 1.0), 0.0
        )
        h.step(
            f,
            v_mph,
            target_curv,
            left_blinker=True,
            nav_spec=("turn", "left", dist, "West Wardlow Road"),
            res=res,
        )
    _maybe_dump_trajectory(
        "scenario_2_wardlow_left",
        res,
        {
            "title": "Scenario 2: W Wardlow Rd Stop-Bar Left Turn (Seg 6)",
            "subtitle": "Red light stop 22 m back, dead-reckoned trigger <=18 m, clean 90 deg left turn",
        },
    )
    assert not res.eps_fault, res.eps_fault_reason
    assert res.early_stopbar_turn_frames == 0, (
        f"cut corner early from stop bar ({res.early_stopbar_turn_frames} frames)"
    )
    assert res.first_turn_dist_m is not None and res.first_turn_dist_m <= 18.5, (
        f"fired too early at {res.first_turn_dist_m}m"
    )
    assert res.turn_desire_frames > 20
    assert 75.0 <= res.yaw_deg <= 105.0, f"Wardlow turn yaw={res.yaw_deg:.1f} deg"
    assert res.max_abs_lkas_active <= MAX_ACTIVE_ANGLE_DEG + 0.05


def test_scenario_3_i405_sweeping_right_ramp_no_oscillation():
    """Route 00000048 seg 6: right blinker at 24.5 mph (44 m) into sweeping -170 deg ramp."""
    h = AscentClosedLoopHarness(confirm_nav_turns=True)
    res = SimResult()
    dist = 44.0
    for f in range(750):  # 7.5 s
        t = f * DT_CTRL
        v_mph = max(16.5, 24.5 - 1.4 * t)
        dist -= (v_mph * CV.MPH_TO_MS) * DT_CTRL
        if dist > 20.0:
            target_deg = 0.0
        elif abs(res.yaw_deg) < 82.0:
            target_deg = max(-175.0, -(20.0 - dist) * 7.5)
        else:
            target_deg = 0.0
        target_curv = -h.VM.calc_curvature(
            math.radians(target_deg), v_mph * CV.MPH_TO_MS, 0.0
        )
        nudge = 12.0 <= dist <= 15.0
        h.step(
            f,
            v_mph,
            target_curv,
            right_blinker=True,
            steering_pressed=nudge,
            steering_torque=-120.0 if nudge else 0.0,
            nav_spec=("turn", "right", dist, "I 405 South"),
            res=res,
        )
    _maybe_dump_trajectory(
        "scenario_3_i405_onramp",
        res,
        {
            "title": "Scenario 3: I-405 S Sweeping Right On-Ramp (Seg 6)",
            "subtitle": "24.5 mph right blinker into -170 deg ramp, zero laneChangeRight oscillation",
        },
    )
    assert not res.eps_fault, res.eps_fault_reason
    assert res.lc_desire_frames == 0, (
        f"laneChangeRight injected ({res.lc_desire_frames} frames)"
    )
    assert res.turn_desire_frames > 15
    assert res.max_abs_lkas_active >= 140.0
    assert res.max_abs_lkas_active <= MAX_ACTIVE_ANGLE_DEG + 0.05
    assert res.yaw_deg <= -70.0, f"I-405 ramp yaw={res.yaw_deg:.1f} deg"


def test_scenario_4_tight_340deg_right_turn_caps_198_alerts_and_recovers():
    """Route 00000048 seg 3: tight -340 deg urban right turn exceeds +/-200 deg Ascent EPS limit."""
    h = AscentClosedLoopHarness(confirm_nav_turns=True)
    res = SimResult()
    dist = 14.0
    for f in range(250):
        v_mph = 12.0
        dist -= (v_mph * CV.MPH_TO_MS) * DT_CTRL
        target_curv = -h.VM.calc_curvature(
            math.radians(-260.0), v_mph * CV.MPH_TO_MS, 0.0
        )
        h.step(
            f,
            v_mph,
            target_curv,
            right_blinker=True,
            nav_spec=("turn", "right", max(-10.0, dist), "Main Street"),
            res=res,
        )
    assert not res.eps_fault, res.eps_fault_reason
    assert res.max_abs_lkas_active <= MAX_ACTIVE_ANGLE_DEG + 0.05
    assert res.max_abs_lkas_active >= 195.0, (
        f"did not reach full +/-198 deg cap ({res.max_abs_lkas_active:.1f})"
    )
    assert res.saturated_frames > 0, (
        "failed to alert turn-exceeds-limit when hitting +/-198 deg cap"
    )

    for f in range(250, 450):
        t_b = (f - 250) * DT_CTRL
        driver_ang = (
            -340.0 if t_b < 0.8 else max(-340.0, min(0.0, -340.0 + (t_b - 0.8) * 320.0))
        )
        pressing = abs(driver_ang) > 40.0
        h.step(
            f,
            10.0,
            0.0,
            right_blinker=pressing,
            steering_pressed=pressing,
            steering_torque=-200.0 if pressing else 0.0,
            driver_wheel_override=driver_ang if pressing else None,
            nav_spec=("turn", "right", -12.0, "Santa Fe Avenue"),
            res=res,
        )
    for f in range(450, 550):
        h.step(
            f,
            14.0,
            0.0,
            nav_spec=("turn", "left", 300.0, "West Willow Street"),
            res=res,
        )

    _maybe_dump_trajectory(
        "scenario_4_eps_cap_340",
        res,
        {
            "title": "Scenario 4: Tight -340 deg Urban Right Turn & EPS Cap (Seg 3)",
            "subtitle": "0x124 capped at +/-198 deg (< +/-200 deg stop, < +/-223 deg fault), MADS pause & resume",
        },
    )
    assert not res.eps_fault, res.eps_fault_reason
    assert res.max_abs_wheel_deg >= 300.0
    assert res.max_abs_lkas_active <= MAX_ACTIVE_ANGLE_DEG + 0.05
    assert not h.mads_paused, (
        "MADS failed to resume cleanly after manual -340 deg unwind"
    )


def test_scenario_5_brief_widening_nudge_vs_sustained_abort():
    """Brief 0.15 s opposing adjustment keeps nav turn alive; sustained 0.35 s opposing pull aborts."""
    h_brief = AscentClosedLoopHarness(confirm_nav_turns=True)
    res_brief = SimResult()
    for f in range(150):
        nudge = 25 <= f < 40  # 0.15 s (< 0.25 s debounce)
        h_brief.step(
            f,
            12.0,
            0.01,
            right_blinker=True,
            steering_pressed=nudge,
            steering_torque=130.0 if nudge else 0.0,
            nav_spec=("turn", "right", max(1.0, 14.0 - f * 0.05), "Santa Fe Avenue"),
            res=res_brief,
        )
    assert not res_brief.nav_suppressed_ever, (
        "brief 0.15 s line-widening nudge suppressed nav turn"
    )
    assert res_brief.turn_desire_frames >= 20

    h_abort = AscentClosedLoopHarness(confirm_nav_turns=True)
    res_abort = SimResult()
    for f in range(150):
        pull = 25 <= f < 60  # 0.35 s (>= 0.25 s debounce)
        h_abort.step(
            f,
            12.0,
            0.01,
            right_blinker=True,
            steering_pressed=pull,
            steering_torque=180.0 if pull else 0.0,
            nav_spec=("turn", "right", max(1.0, 14.0 - f * 0.05), "Santa Fe Avenue"),
            res=res_abort,
        )
    assert res_abort.nav_suppressed_ever, (
        "sustained 0.35 s opposing pull failed to suppress nav turn"
    )


def test_scenario_6_non_nav_manual_blinker_symmetry():
    """Non-nav left & right blinkers behave symmetrically: <15 mph turn, 15-20 mph neutral, >=20 mph preLaneChange."""
    for is_left in (True, False):
        h_low = AscentClosedLoopHarness()
        res_low = SimResult()
        for f in range(50):
            h_low.step(
                f,
                12.0,
                0.0,
                left_blinker=is_left,
                right_blinker=not is_left,
                res=res_low,
            )
        assert res_low.turn_desire_frames > 0
        assert h_low.dh.lane_change_state == log.LaneChangeState.off

        h_mid = AscentClosedLoopHarness()
        res_mid = SimResult()
        for f in range(50):
            h_mid.step(
                f,
                18.0,
                0.0,
                left_blinker=is_left,
                right_blinker=not is_left,
                res=res_mid,
            )
        assert res_mid.turn_desire_frames == 0
        assert res_mid.lc_desire_frames == 0
        assert h_mid.dh.lane_change_state == log.LaneChangeState.off

        h_hi = AscentClosedLoopHarness()
        res_hi = SimResult()
        for f in range(50):
            h_hi.step(
                f,
                22.0,
                0.0,
                left_blinker=is_left,
                right_blinker=not is_left,
                res=res_hi,
            )
        assert res_hi.turn_desire_frames == 0
        assert h_hi.dh.lane_change_state == log.LaneChangeState.preLaneChange


def _run_route_4c_right_stale_curb(legacy: bool) -> SimResult:
    """Replay Route 0000004c seg 77 (R5 Walnut): nav finishes early while stale tr=1.00 persists at unopened curb."""
    h = AscentClosedLoopHarness(confirm_nav_turns=True)
    res = SimResult()
    # Start approaching early Mapbox node (dist=18m -> -18m) at 20->10 mph while curb is solid (re_right=3.3m)
    dist = 18.0
    for f in range(650):  # 6.5 s
        t = f * DT_CTRL
        v_mph = max(9.5, 20.5 - 1.9 * t)
        v_ms = v_mph * CV.MPH_TO_MS
        dist -= v_ms * DT_CTRL
        if dist > -18.0:
            nav = ("turn", "right", dist, "Turn right")
        else:
            # Mapbox advanced to next step (turn/left 31m) while car approaches crosswalk curb
            nav = ("turn", "left", 31.0 - max(0.0, (-18.0 - dist)), "Turn left")
        # Springbock recurrent tr=1.00 persists past crosswalk while plan bends +0.055 m^-1 into right curb
        approaching_curb = t >= 3.5
        action_k = 0.004 if approaching_curb else 0.0
        plan_k = 0.055 if approaching_curb else 0.0
        h.step(
            f,
            v_mph,
            0.0,
            right_blinker=True,
            nav_spec=nav,
            action_curvature=action_k,
            plan_curvature=plan_k,
            right_road_edge_y=3.3,
            stale_turn_right_prob=1.0 if t >= 0.8 else 0.0,
            legacy_unfiltered_plan_weight=legacy,
            res=res,
        )
    return res


def test_scenario_7_route_4c_right_turn_no_curb_cut_and_no_stale_dive():
    """Route 0000004c seg 77 (R5) & seg 1 (R1): no stale-recurrent curb dive and no stop-bar creep dive."""
    res_before = _run_route_4c_right_stale_curb(legacy=True)
    res_after = _run_route_4c_right_stale_curb(legacy=False)
    print(
        "\n"
        + render_ascii_path_map(
            "R5 Walnut Stale Right Turn (BEFORE vs AFTER)",
            [
                ("B", "BEFORE 0008 (stale tr=1.0)", res_before.path),
                ("A", "AFTER 0010 (gated)", res_after.path),
            ],
            curb_box=(0.0, 41.0, -1.75),
        )
    )
    print(
        "\n"
        + format_path_profile(
            "R5 Walnut BEFORE (0008 stale tr=1.0 curb dive)", res_before
        )
    )
    print(
        "\n"
        + format_path_profile("R5 Walnut AFTER  (0010 gated + curb guard)", res_after)
    )
    _maybe_dump_trajectory(
        "r5_walnut_before",
        res_before,
        {
            "title": "R5 Walnut BEFORE (Stale tr=1.00 Curb Dive)",
            "subtitle": "Mapbox finishes early; unfiltered plan dives into closed right curb",
            "curb": [0.0, 41.0, -1.75],
        },
    )
    _maybe_dump_trajectory(
        "r5_walnut_after",
        res_after,
        {
            "title": "R5 Walnut AFTER (Desire-Gated + Curb Guard)",
            "subtitle": "DesireHelper finishes -> plan weight drops to 0.0, car stays centered",
            "curb": [0.0, 41.0, -1.75],
        },
    )

    # Before fix: stale recurrent tr=1.00 drove -100+ deg into the right curb (y < -2.0 m)
    assert res_before.max_abs_lkas_active >= 90.0
    assert min(p.y_m for p in res_before.path) <= -2.0

    # After fix: once DesireHelper finishes, plan_weight drops to 0.0 -> car stays straight in lane!
    assert not res_after.eps_fault, res_after.eps_fault_reason
    assert res_after.max_abs_lkas_active <= 25.0, (
        f"stale right turn still dove to {res_after.max_abs_lkas_active:.1f} deg"
    )
    assert min(p.y_m for p in res_after.path) >= -1.2, (
        f"car drifted into right curb (min_y={min(p.y_m for p in res_after.path):.2f}m)"
    )

    # Part B: Route 0000004c seg 1 (R1 Richmond) stop-bar creep at 1.8 mph behind SUV (re_right=3.2m)
    h_r1 = AscentClosedLoopHarness(confirm_nav_turns=True)
    res_r1 = SimResult()
    dist_r1 = 11.0
    for f in range(300):  # 3.0 s creeping forward at 1.8 mph
        v_mph = 1.8
        dist_r1 -= (v_mph * CV.MPH_TO_MS) * DT_CTRL
        h_r1.step(
            f,
            v_mph,
            0.0,
            right_blinker=True,
            nav_spec=("turn", "right", dist_r1, "Richmond Street"),
            action_curvature=0.002,
            plan_curvature=0.028,
            right_road_edge_y=3.2,
            res=res_r1,
        )
    assert res_r1.max_abs_lkas_active <= 12.0, (
        f"stop-bar creep dove {res_r1.max_abs_lkas_active:.1f} deg into curb"
    )


def _run_route_4c_ca163_left(nav_dist_override: float | None = None) -> SimResult:
    """Replay Route 0000004c seg 3 (L1 CA-163 N): approach at 8.4->11.5 mph from 24m into 90-deg left."""
    h = AscentClosedLoopHarness(confirm_nav_turns=True)
    res = SimResult()
    dist = 24.0 if nav_dist_override is None else nav_dist_override
    for f in range(850):  # 8.5 s
        t = f * DT_CTRL
        v_mph = 8.4 if t < 2.0 else min(12.0, 8.4 + (t - 2.0) * 1.0)
        v_ms = v_mph * CV.MPH_TO_MS
        dist -= v_ms * DT_CTRL
        # Once DesireHelper fires turnLeft, Springbock action head understeers (-0.012) while plan curves -0.068 m^-1
        if h.dh.desire == log.Desire.turnLeft and res.yaw_deg < 84.0:
            action_k = -0.012
            plan_k = -0.068
        else:
            action_k = 0.0
            plan_k = 0.0
        h.step(
            f,
            v_mph,
            0.0,
            left_blinker=True,
            nav_spec=("turn", "left", dist, "CA 163 North"),
            action_curvature=action_k,
            plan_curvature=plan_k,
            right_road_edge_y=4.5,
            res=res,
        )
    return res


def test_scenario_8_route_4c_ca163_left_turn_engages_cleanly():
    """Route 0000004c seg 3 (L1 CA-163 N): left turn triggers by 17.8m and completes 90-deg arc hands-off."""
    res = _run_route_4c_ca163_left()
    print(
        "\n"
        + render_ascii_path_map(
            "L1 CA-163 N Left Turn (0010 18m window + full 1.0 plan weight)",
            [("L", "AFTER 0010 (turnLeft)", res.path)],
        )
    )
    print(
        "\n"
        + format_path_profile(
            "L1 CA-163 N Left Turn (0010 asymmetric 18m window + 1.0 plan weight)", res
        )
    )
    _maybe_dump_trajectory(
        "l1_ca163_left_after",
        res,
        {
            "title": "L1 CA-163 N Left Turn (Seg 3)",
            "subtitle": "Triggers at 17.8 m (18 m RHT window) + full 1.0 plan weight, hands-off 90 deg left",
        },
    )

    assert not res.eps_fault, res.eps_fault_reason
    assert (
        res.first_turn_dist_m is not None and 16.5 <= res.first_turn_dist_m <= 18.5
    ), f"left turn should trigger near 17.8m (got {res.first_turn_dist_m})"
    assert res.mads_pause_count == 0
    assert res.max_abs_lkas_active >= 140.0
    assert res.max_abs_lkas_active <= MAX_ACTIVE_ANGLE_DEG + 0.05
    assert 78.0 <= res.yaw_deg <= 105.0, (
        f"CA-163 N left turn incomplete: yaw={res.yaw_deg:.1f} deg"
    )


def _run_right_turn_curb_comparison(legacy: bool) -> SimResult:
    """2D urban right turn from rightmost lane (x=0..14m straight curb, corner opens at x=10m, 90-deg right)."""
    h = AscentClosedLoopHarness(confirm_nav_turns=True)
    res = SimResult()
    dist = 18.0
    for f in range(850):  # 8.5 s at 10 mph (~4.47 m/s)
        v_mph = 10.0
        v_ms = v_mph * CV.MPH_TO_MS
        dist -= v_ms * DT_CTRL
        # Solid right curb (re=3.3m) until x >= 9.0m, then corner apron opens smoothly to 6.0m
        re_right = 3.3 if h.x < 9.0 else min(6.0, 3.3 + (h.x - 9.0) * 0.65)
        if h.dh.desire == log.Desire.turnRight and res.yaw_deg > -85.0:
            # Springbock action head is gentler (+0.025 m^-1) while plan head cuts tightly (+0.095 m^-1)
            action_k = 0.025
            plan_k = 0.095
        else:
            action_k = 0.0
            plan_k = 0.0
        h.step(
            f,
            v_mph,
            0.0,
            right_blinker=True,
            nav_spec=("turn", "right", dist, "Walnut Avenue"),
            action_curvature=action_k,
            plan_curvature=plan_k,
            right_road_edge_y=re_right,
            legacy_unfiltered_plan_weight=legacy,
            res=res,
        )
    return res


def test_scenario_9_right_vs_left_turn_path_and_steer_angle_profile():
    """Compare 2D car path (x, y) & desired steer angle along right turn (before vs. after) and left turn."""
    right_before = _run_right_turn_curb_comparison(legacy=True)
    right_after = _run_right_turn_curb_comparison(legacy=False)
    left_after = _run_route_4c_ca163_left()

    print(
        "\n"
        + render_ascii_path_map(
            "Urban Right Turn Curb Clearance (BEFORE 0008 vs AFTER 0010)",
            [
                ("B", "BEFORE 0008 (1.0 plan)", right_before.path),
                ("A", "AFTER 0010 (0.65 + curb guard)", right_after.path),
            ],
            curb_box=(0.0, 10.0, -1.75),
        )
    )
    print(
        "\n"
        + format_path_profile(
            "Urban Right Turn BEFORE (0008 full 1.0 plan weight)", right_before
        )
    )
    print(
        "\n"
        + format_path_profile(
            "Urban Right Turn AFTER  (0010 0.65 cap + curb guard)", right_after
        )
    )
    _maybe_dump_trajectory(
        "right_turn_before",
        right_before,
        {
            "title": "Urban Right Turn BEFORE (Full 1.0 Plan Weight)",
            "subtitle": "10 mph urban right turn; cuts inside solid right curb before corner opens",
            "curb": [0.0, 10.0, -1.75],
        },
    )
    _maybe_dump_trajectory(
        "right_turn_after",
        right_after,
        {
            "title": "Urban Right Turn AFTER (0.65 Cap + Curb Guard)",
            "subtitle": "10 mph urban right turn; clears curb apex cleanly and completes 90 deg turn",
            "curb": [0.0, 10.0, -1.75],
        },
    )
    if os.environ.get("NIXPILOT_PATH_DUMP_DIR"):
        _maybe_write_comparison_plot(
            right_before=right_before,
            right_after=right_after,
            r5_before=_run_route_4c_right_stale_curb(legacy=True),
            r5_after=_run_route_4c_right_stale_curb(legacy=False),
            left_after=left_after,
        )

    # Check curb-corner clearance at x ~= 12m (curb apex) and deeper intersection entry (final x):
    def _y_at_x(path: list[PathPoint], target_x: float) -> float:
        for pt in path:
            if pt.x_m >= target_x:
                return pt.y_m
        return path[-1].y_m

    y12_before = _y_at_x(right_before.path, 12.0)
    y12_after = _y_at_x(right_after.path, 12.0)
    # After 0010, the car stays significantly wider (less negative y) passing the inside curb apex at x=12m
    assert y12_after > y12_before + 0.6, (
        f"expected wider right-turn curb clearance at x=12m: after={y12_after:+.2f}m vs before={y12_before:+.2f}m"
    )
    assert right_after.path[-1].x_m > right_before.path[-1].x_m + 2.0, (
        f"expected deeper intersection entry before turning right: after_x={right_after.path[-1].x_m:.2f}m vs before_x={right_before.path[-1].x_m:.2f}m"
    )
    # Still completes the full 90-deg right turn cleanly without EPS fault
    assert not right_after.eps_fault, right_after.eps_fault_reason
    assert right_after.yaw_deg <= -75.0, (
        f"right turn incomplete: yaw={right_after.yaw_deg:.1f} deg"
    )
    # Left turn still engages cleanly and completes a 90-deg left turn
    assert left_after.yaw_deg >= 78.0


def test_scenario_10_harbor_south_coast_wide_approach_and_early_trigger():
    """Route 00000056 seg 29 (Harbor -> South Coast Dr): blinker-confirmed 20m trigger + wide left-of-lane approach."""
    h = AscentClosedLoopHarness(confirm_nav_turns=True)
    res = SimResult()
    dist = 46.0
    max_left_shift_m = 0.0
    for f in range(1150):  # 11.5 s
        t = f * DT_CTRL
        v_mph = (
            max(6.0, 18.0 - 2.4 * t) if t < 5.0 else min(13.0, 6.0 + (t - 5.0) * 1.8)
        )
        v_ms = v_mph * CV.MPH_TO_MS
        dist -= v_ms * DT_CTRL
        # Solid right curb until x=26m, then wide arterial intersection opens onto South Coast Dr
        re_right = 2.6 if h.x < 26.0 else min(5.5, 2.6 + (h.x - 26.0) * 0.6)
        # Apply real compute_right_turn_approach_curvature before turnRight engages
        cs_app = SimpleNamespace(
            vEgo=v_ms,
            vEgoRaw=v_ms,
            rightBlinker=True,
            leftBlinker=False,
            leftBlindspot=False,
            steeringPressed=False,
        )
        nav_obj = SimpleNamespace(
            maneuverType="turn",
            maneuverModifier="right",
            maneuverDistance=dist,
        )
        app_dist = right_turn_approach_distance(
            nav_obj,
            cs_app,
            h.dh.desire,
            h.dh.lane_change_state,
            not h.mads_paused,
            h.dh.early_e2e_nav,
        )
        # Road/lane model shifted by current car lateral position h.y (+left -> lane center shifts right = +h.y)
        model_out = _make_turn_blend_model_output(
            0.0, 0.0, right_road_edge_y=re_right + h.y
        )
        lane_lines = np.zeros((1, 4, ModelConstants.IDX_N, 2), dtype=np.float32)
        lane_lines[0, 1, :, 0] = -1.75 + h.y
        lane_lines[0, 2, :, 0] = +1.75 + h.y
        ll_prob = np.zeros((1, 8), dtype=np.float32)
        ll_prob[0, 3] = 0.9
        ll_prob[0, 5] = 0.9
        model_out["lane_lines"] = lane_lines
        model_out["lane_lines_prob"] = ll_prob
        app_dk = compute_right_turn_approach_curvature(model_out, app_dist, v_ms)

        if h.dh.desire == log.Desire.turnRight and res.yaw_deg > -85.0:
            action_k = 0.025
            plan_k = 0.088
        else:
            # Driving model lane-centering (pulls y->0, yaw->0) plus bounded left approach bias
            lane_center_k = 0.014 * h.y + 0.09 * math.radians(res.yaw_deg)
            action_k = lane_center_k + app_dk
            plan_k = action_k
        h.step(
            f,
            v_mph,
            0.0,
            right_blinker=True,
            nav_spec=("turn", "right", dist, "South Coast Drive"),
            action_curvature=action_k,
            plan_curvature=plan_k,
            right_road_edge_y=re_right,
            res=res,
        )
        if dist > 15.0:
            max_left_shift_m = max(max_left_shift_m, h.y)

    _maybe_dump_trajectory(
        "scenario_10_harbor_south_coast",
        res,
        {
            "title": "Scenario 10: Harbor -> South Coast Dr (Wide Approach + 20m Trigger)",
            "subtitle": "Blinker-confirmed right turn fires at ~20m with gentle within-lane left shift",
            "curb": [0.0, 26.0, -2.0],
        },
    )
    assert not res.eps_fault, res.eps_fault_reason
    # Triggers around 19-20m (sooner than old 15m window)
    assert (
        res.first_turn_dist_m is not None and 17.5 <= res.first_turn_dist_m <= 21.0
    ), (
        f"expected earlier blinker-confirmed right-turn trigger (~19-20m), got {res.first_turn_dist_m}"
    )
    # Gentle left pre-positioning inside the source lane (0.15..0.55m left, never crosses left lane line)
    assert 0.15 <= max_left_shift_m <= 0.60, (
        f"unexpected approach left shift: {max_left_shift_m:.2f}m"
    )
    assert res.max_abs_lkas_active <= MAX_ACTIVE_ANGLE_DEG + 0.05
    assert res.yaw_deg <= -75.0, f"incomplete right turn: yaw={res.yaw_deg:.1f} deg"


def test_scenario_11_mads_production_guards_parity():
    """Verify closed-loop harness MADS matches controlsd.py on all 4 previously drifted guards."""
    # 1. Opposing override triggers even when steeringPressed=False, latches, and requires 50-frame resume & v >= 2.0 m/s
    h_ovr = AscentClosedLoopHarness()
    h_ovr.wheel_deg = 0.0
    h_ovr.last_output_ang = 15.0  # angle_err = +15 deg > 10 deg
    for f in range(controlsd.MADS_OVERRIDE_FRAMES):
        h_ovr.wheel_deg = 0.0
        h_ovr.last_output_ang = 15.0
        h_ovr.step(f, 25.0, 0.0, steering_pressed=False, steering_torque=-200.0)
    assert h_ovr.mads_paused and h_ovr.mads_override_latched

    # Low speed (< 2.0 m/s = 4.47 mph) blocks latched override resume even after 60 frames
    for f in range(60):
        h_ovr.step(100 + f, 3.0, 0.0)
    assert h_ovr.mads_paused

    # Stale turn desire diverging > 15 deg from wheel blocks latched override resume at 15 mph
    for f in range(60):
        h_ovr.last_turn_prob = 0.6
        h_ovr.last_model_curv = -0.025
        h_ovr.step(200 + f, 15.0, -0.025, stale_turn_left_prob=0.6)
    assert h_ovr.mads_paused

    # Clean unwind at 15 mph resumes strictly on frame 50 (not frame 10!)
    h_ovr.last_turn_prob = 0.0
    h_ovr.last_model_curv = 0.0
    for f in range(controlsd.MADS_RESUME_FRAMES - 1):
        h_ovr.step(300 + f, 15.0, 0.0)
        assert h_ovr.mads_paused, f"latched override resumed too early at frame {f}"
    h_ovr.step(300 + controlsd.MADS_RESUME_FRAMES - 1, 15.0, 0.0)
    assert not h_ovr.mads_paused and not h_ovr.mads_override_latched

    # 2. Non-turn max angle ceiling is 180 deg (pauses & latches at 190 deg without blinker/turn)
    h_ceil = AscentClosedLoopHarness()
    h_ceil.wheel_deg = 190.0
    h_ceil.step(0, 10.0, 0.0)
    assert h_ceil.mads_paused and h_ceil.mads_override_latched

    # 3. Non-turn EPS tracking stall (> 25 deg for 40 frames) pauses & latches
    h_stall = AscentClosedLoopHarness()
    for f in range(controlsd.MADS_EPS_STALL_FRAMES - 1):
        h_stall.wheel_deg = 0.0
        h_stall.last_output_ang = 35.0
        h_stall.step(f, 15.0, 0.0)
        assert not h_stall.mads_paused, f"EPS stall paused too early at frame {f}"
    h_stall.wheel_deg = 0.0
    h_stall.last_output_ang = 35.0
    h_stall.step(controlsd.MADS_EPS_STALL_FRAMES, 15.0, 0.0)
    assert h_stall.mads_paused and h_stall.mads_override_latched
