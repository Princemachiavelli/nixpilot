"""Deterministic Pillow GIF renderers for nixpilot sim-viewer.

Renders the exact same 960x540 dark-theme telemetry & HIL verification
dashboards as the interactive browser UI directly from real JSON trajectories
and real QEMU/Renode sandbox logs.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

# Palette matching the nixpilot dark aesthetic
BG = "#0D1117"
CARD = "#111827"
CARD_INNER = "#0B1220"
BORDER = "#1F2937"
BORDER_HI = "#334155"
TEXT = "#F8FAFC"
TEXT_SUB = "#94A3B8"
TEXT_MUTED = "#64748B"
CYAN = "#38BDF8"
BLUE = "#3B82F6"
GREEN = "#10B981"
GREEN_BRIGHT = "#34D399"
AMBER = "#F59E0B"
RED = "#EF4444"
PINK = "#EC4899"
PURPLE = "#A855F7"
RAINBOW = ["#7C3AED", "#3B82F6", "#10B981", "#F59E0B", "#EC4899"]


def _find_font_file(bold: bool = False, mono: bool = True) -> str | None:
    candidates: list[Path] = []
    env_dir = os.environ.get("NIXPILOT_FONT_DIR")
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.extend(
        [
            Path("/usr/share/fonts/truetype/dejavu"),
            Path("/usr/share/fonts/TTF"),
            Path("/run/current-system/sw/share/X11/fonts"),
        ]
    )
    if mono:
        names = (
            ["DejaVuSansMono-Bold.ttf", "DejaVuSansMono.ttf"]
            if bold
            else ["DejaVuSansMono.ttf", "DejaVuSansMono-Bold.ttf"]
        )
    else:
        names = (
            ["DejaVuSans-Bold.ttf", "DejaVuSans.ttf"]
            if bold
            else ["DejaVuSans.ttf", "DejaVuSans-Bold.ttf"]
        )
    for base in candidates:
        if not base.exists():
            continue
        for name in names:
            p = base / name
            if p.exists():
                return str(p)
            for found in base.rglob(name):
                return str(found)
    return None


class Fonts:
    def __init__(self) -> None:
        self.mono_path = _find_font_file(bold=False, mono=True)
        self.mono_bold_path = _find_font_file(bold=True, mono=True)
        self.sans_path = _find_font_file(bold=False, mono=False)
        self.sans_bold_path = _find_font_file(bold=True, mono=False)
        self._cache: dict[
            tuple[str, int], ImageFont.FreeTypeFont | ImageFont.ImageFont
        ] = {}

    def get(
        self, style: str, size: int
    ) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        key = (style, size)
        if key not in self._cache:
            path = {
                "mono": self.mono_path,
                "mono_bold": self.mono_bold_path or self.mono_path,
                "sans": self.sans_path or self.mono_path,
                "sans_bold": self.sans_bold_path
                or self.sans_path
                or self.mono_bold_path,
            }.get(style)
            if path:
                self._cache[key] = ImageFont.truetype(path, size)
            else:
                self._cache[key] = ImageFont.load_default()
        return self._cache[key]


def _draw_rainbow_header(
    draw: ImageDraw.ImageDraw,
    fonts: Fonts,
    width: int,
    subtitle: str,
    pill_text: str,
    pill_color: str,
) -> None:
    seg_w = width / len(RAINBOW)
    for i, col in enumerate(RAINBOW):
        draw.rectangle([i * seg_w, 0, (i + 1) * seg_w + 1, 5], fill=col)

    draw.text((18, 12), "nixpilot", fill=TEXT, font=fonts.get("sans_bold", 20))
    draw.text((114, 17), subtitle, fill=CYAN, font=fonts.get("sans", 13))

    # Right status pill
    pf = fonts.get("mono_bold", 11)
    bbox = draw.textbbox((0, 0), pill_text, font=pf)
    tw = bbox[2] - bbox[0]
    pw = tw + 24
    px1 = width - 18
    px0 = px1 - pw
    draw.rounded_rectangle(
        [px0, 12, px1, 36], radius=12, fill="#111827", outline=pill_color, width=1
    )
    draw.text((px0 + 12, 18), pill_text, fill=pill_color, font=pf)


def _trunc(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max(1, max_chars - 1)] + "…"


def _phase_color(phase_kind: str) -> str:
    return {
        "override": PINK,
        "clamp": AMBER,
        "turn": CYAN,
        "active": GREEN_BRIGHT,
        "idle": TEXT_SUB,
    }.get(phase_kind, CYAN)


def _draw_bi_bar(
    draw: ImageDraw.ImageDraw,
    fonts: Fonts,
    bx0: int,
    bx1: int,
    y_top: int,
    label: str,
    val: float,
    max_abs: float,
    fill_col: str,
    eps_stop: float,
    eps_fault_deg: float,
    show_limits: bool = False,
) -> None:
    bw = bx1 - bx0
    bmid = (bx0 + bx1) / 2.0
    draw.text((bx0, y_top - 15), label, fill=TEXT_SUB, font=fonts.get("mono", 10))
    val_str = f"{val:+6.1f}°"
    vb = draw.textbbox((0, 0), val_str, font=fonts.get("mono_bold", 11))
    draw.text(
        (bx1 - (vb[2] - vb[0]), y_top - 16),
        val_str,
        fill=fill_col,
        font=fonts.get("mono_bold", 11),
    )
    draw.rounded_rectangle(
        [bx0, y_top, bx1, y_top + 16],
        radius=4,
        fill=CARD_INNER,
        outline=BORDER_HI,
        width=1,
    )
    if show_limits:
        lim_px = (eps_stop / max_abs) * (bw / 2.0)
        draw.rectangle([bx0 + 1, y_top + 1, bmid - lim_px, y_top + 15], fill="#3B151B")
        draw.rectangle([bmid + lim_px, y_top + 1, bx1 - 1, y_top + 15], fill="#3B151B")
    clamped = max(-max_abs, min(max_abs, val))
    px = bmid + (clamped / max_abs) * (bw / 2.0)
    x_a, x_b = (min(bmid, px), max(bmid, px))
    if x_b - x_a >= 1:
        draw.rectangle([x_a, y_top + 2, x_b, y_top + 14], fill=fill_col)
    draw.line([(bmid, y_top), (bmid, y_top + 16)], fill=TEXT_MUTED, width=1)
    if show_limits:
        for lim_val, tick_col in ((eps_stop, RED), (eps_fault_deg, "#F87171")):
            for sgn in (-1, 1):
                tx_l = bmid + (sgn * lim_val / max_abs) * (bw / 2.0)
                if bx0 <= tx_l <= bx1:
                    draw.line(
                        [(tx_l, y_top - 2), (tx_l, y_top + 18)],
                        fill=tick_col,
                        width=2,
                    )


def _to_trace_xy(
    t_val: float,
    ang_val: float,
    px0: int,
    py0: int,
    px1: int,
    py1: int,
    t_max: float,
    max_ang_trace: float,
) -> tuple[float, float]:
    sx = px0 + (t_val / t_max) * (px1 - px0)
    sy = py0 + (py1 - py0) * 0.5 - (ang_val / max_ang_trace) * ((py1 - py0) * 0.46)
    return sx, max(py0 + 1, min(py1 - 1, sy))


def _draw_terminal(
    draw: ImageDraw.ImageDraw,
    fonts: Fonts,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    header: str,
    src_label: str,
    visible_events: list[dict[str, Any]],
) -> None:
    draw.rounded_rectangle(
        [x0, y0, x1, y1], radius=10, fill="#0B111A", outline=BORDER_HI, width=1
    )
    for di, dc in enumerate(("#EF4444", "#F59E0B", "#10B981")):
        draw.ellipse([x0 + 14 + di * 14, y0 + 11, x0 + 22 + di * 14, y0 + 19], fill=dc)
    draw.text((x0 + 62, y0 + 10), header, fill=TEXT_SUB, font=fonts.get("mono", 10))
    draw.line([(x0 + 1, y0 + 30), (x1 - 1, y0 + 30)], fill=BORDER, width=1)
    draw.text(
        (x0 + 12, y0 + 37),
        _trunc(f"$ {src_label}", 58),
        fill=TEXT_MUTED,
        font=fonts.get("mono", 10),
    )

    max_rows = 12
    slice_ev = visible_events[-max_rows:]
    for ri, ev in enumerate(slice_ev):
        ty = y0 + 56 + ri * 18
        draw.text(
            (x0 + 12, ty),
            _trunc(ev["text"], 58),
            fill=_log_kind_color(ev["kind"]),
            font=fonts.get("mono", 10),
        )


def render_turn_gif(
    traj: dict[str, Any],
    out_path: str | Path,
    width: int = 960,
    height: int = 540,
    fps: int = 16,
) -> Path:
    """Render a 960x540 animated GIF directly from a real closed-loop trajectory JSON."""
    pts: list[dict[str, Any]] = traj["path"]
    if not pts:
        raise ValueError("Cannot render GIF from empty trajectory")

    fonts = Fonts()
    eps_cap = float(traj.get("eps_cap_deg", 198.0))
    eps_stop = float(traj.get("eps_hard_stop_deg", 200.0))
    eps_fault_deg = float(traj.get("eps_fault_deg", 223.0))
    curb = traj.get("curb")

    # Precompute equal-aspect 2D projection inside the left card
    left_x0, left_y0, left_x1, left_y1 = 16, 48, 514, 524
    map_x0, map_y0, map_x1, map_y1 = (
        left_x0 + 14,
        left_y0 + 38,
        left_x1 - 14,
        left_y1 - 32,
    )
    map_w = map_x1 - map_x0
    map_h = map_y1 - map_y0

    xs = [p["x_m"] for p in pts]
    ys = [p["y_m"] for p in pts]
    if curb and len(curb) >= 3:
        xs.extend([float(curb[0]), float(curb[1])])
        ys.append(float(curb[2]))
    x_min, x_max = min(xs) - 3.0, max(xs) + 3.5
    y_min, y_max = min(ys) - 3.5, max(ys) + 3.5
    span_x = max(x_max - x_min, 8.0)
    span_y = max(y_max - y_min, 8.0)
    scale = min(map_w / span_x, map_h / span_y)
    mid_x = 0.5 * (x_min + x_max)
    mid_y = 0.5 * (y_min + y_max)
    vx_min = mid_x - (map_w / scale) * 0.5
    vy_min = mid_y - (map_h / scale) * 0.5

    def to_px(xm: float, ym: float) -> tuple[float, float]:
        return (
            map_x0 + (xm - vx_min) * scale,
            map_y1 - (ym - vy_min) * scale,
        )

    all_xy = [to_px(p["x_m"], p["y_m"]) for p in pts]
    t_max = max(pts[-1]["t_s"], 0.1)
    max_ang_trace = max(
        260.0,
        max(abs(p["wheel_deg"]) for p in pts) + 30.0,
        max(abs(p["lkas_ang_deg"]) for p in pts) + 30.0,
    )

    # Sample up to ~120 frames evenly + hold 14 frames at end
    n_pts = len(pts)
    if n_pts <= 125:
        frame_indices = list(range(n_pts))
    else:
        frame_indices = [round(i * (n_pts - 1) / 119) for i in range(120)]
    frame_indices.extend([n_pts - 1] * 14)

    frames: list[Image.Image] = []
    for idx in frame_indices:
        pt = pts[idx]
        im = Image.new("RGB", (width, height), BG)
        draw = ImageDraw.Draw(im)

        pill_col = _phase_color(pt["phase_kind"])
        _draw_rainbow_header(
            draw,
            fonts,
            width,
            "100 Hz Closed-Loop E2E & Subaru Ascent EPS Safety Sim",
            pt["phase"],
            pill_col,
        )

        # ---- LEFT CARD: 2D Bird's-Eye Map ----
        draw.rounded_rectangle(
            [left_x0, left_y0, left_x1, left_y1],
            radius=10,
            fill=CARD,
            outline=BORDER_HI,
            width=1,
        )
        draw.text(
            (left_x0 + 14, left_y0 + 12),
            _trunc(traj["title"], 58),
            fill=TEXT,
            font=fonts.get("sans_bold", 12),
        )
        draw.rectangle(
            [map_x0, map_y0, map_x1, map_y1], fill=CARD_INNER, outline=BORDER, width=1
        )

        # Grid lines every 5 m
        gx = math.ceil(vx_min / 5.0) * 5.0
        while gx <= vx_min + map_w / scale:
            sx, _ = to_px(gx, vy_min)
            if map_x0 < sx < map_x1:
                draw.line([(sx, map_y0), (sx, map_y1)], fill="#141C2B", width=1)
            gx += 5.0
        gy = math.ceil(vy_min / 5.0) * 5.0
        while gy <= vy_min + map_h / scale:
            _, sy = to_px(vx_min, gy)
            if map_y0 < sy < map_y1:
                draw.line([(map_x0, sy), (map_x1, sy)], fill="#141C2B", width=1)
            gy += 5.0

        # Smooth road corridor underlay along the real path (zero Pillow miter notches)
        road_w = max(18, int(3.4 * scale))
        road_r = road_w / 2.0
        if len(all_xy) >= 2:
            for i in range(len(all_xy) - 1):
                x1, y1 = all_xy[i]
                x2, y2 = all_xy[i + 1]
                dx, dy = x2 - x1, y2 - y1
                seg_len = math.hypot(dx, dy)
                if seg_len > 1e-4:
                    nx, ny = -dy / seg_len * road_r, dx / seg_len * road_r
                    draw.polygon(
                        [
                            (x1 + nx, y1 + ny),
                            (x2 + nx, y2 + ny),
                            (x2 - nx, y2 - ny),
                            (x1 - nx, y1 - ny),
                        ],
                        fill="#1B2638",
                    )
            for px_r, py_r in all_xy:
                draw.ellipse(
                    [px_r - road_r, py_r - road_r, px_r + road_r, py_r + road_r],
                    fill="#1B2638",
                )
            # Dashed centerline
            for i in range(0, len(all_xy) - 1, 2):
                draw.line([all_xy[i], all_xy[i + 1]], fill="#2E3D54", width=1)

        # Optional real curb boundary
        if curb and len(curb) >= 3:
            c0 = to_px(float(curb[0]), float(curb[2]))
            c1 = to_px(float(curb[1]), float(curb[2]))
            draw.line([c0, c1], fill=AMBER, width=3)

        # Entry speed label near start
        sx0, sy0 = all_xy[0]
        draw.text(
            (max(map_x0 + 6, min(map_x1 - 120, sx0 - 10)), max(map_y0 + 6, sy0 - 28)),
            f"ENTRY ({pts[0]['v_mph']:.0f} mph)",
            fill=CYAN,
            font=fonts.get("mono", 10),
        )

        # Driven trajectory trail colored by real phase at each segment
        for i in range(1, idx + 1):
            seg_col = _phase_color(pts[i]["phase_kind"])
            draw.line([all_xy[i - 1], all_xy[i]], fill=seg_col, width=3)

        # Rotating top-down car sprite at current (x, y, yaw)
        cx, cy = all_xy[idx]
        yaw_rad = math.radians(pt["yaw_deg"])
        # Screen y is inverted relative to world y
        fx, fy = math.cos(yaw_rad), -math.sin(yaw_rad)
        rx, ry = -fy, fx
        car_l = max(14.0, min(28.0, 2.5 * scale))
        car_w = max(8.0, min(15.0, 1.2 * scale))
        corners = [
            (cx + fx * car_l + rx * car_w, cy + fy * car_l + ry * car_w),
            (cx + fx * car_l - rx * car_w, cy + fy * car_l - ry * car_w),
            (cx - fx * car_l - rx * car_w, cy - fy * car_l - ry * car_w),
            (cx - fx * car_l + rx * car_w, cy - fy * car_l + ry * car_w),
        ]
        body_fill = (
            "#5C3D2E" if pt["phase_kind"] in ("clamp", "override") else "#1E3A5F"
        )
        draw.polygon(corners, fill=body_fill, outline=TEXT)
        # Front headlight edge
        draw.line([corners[0], corners[1]], fill="#FDE047", width=3)

        # Bottom coordinate bar
        draw.text(
            (left_x0 + 16, left_y1 - 24),
            f"t={pt['t_s']:4.2f}s   x={pt['x_m']:5.1f}m   y={pt['y_m']:+5.1f}m   yaw={pt['yaw_deg']:+6.1f}°",
            fill=TEXT_SUB,
            font=fonts.get("mono", 11),
        )

        # ---- TOP-RIGHT CARD: Subaru Ascent EPS / 0x124 ----
        rx0, rx1 = 528, 944
        ep_y0, ep_y1 = 48, 224
        draw.rounded_rectangle(
            [rx0, ep_y0, rx1, ep_y1], radius=10, fill=CARD, outline=BORDER_HI, width=1
        )
        draw.text(
            (rx0 + 14, ep_y0 + 10),
            "Subaru Ascent EPS · 0x124 ES_LKAS_ANGLE",
            fill=CYAN,
            font=fonts.get("sans_bold", 13),
        )

        # Steering wheel dial
        wcx, wcy, wr = rx0 + 74, ep_y0 + 96, 44
        rim_col = pill_col
        draw.ellipse([wcx - wr, wcy - wr, wcx + wr, wcy + wr], outline=rim_col, width=4)
        # 3 spokes rotated by -wheel_deg (openpilot + = CCW left, - = CW right)
        w_rad = math.radians(-pt["wheel_deg"])
        for base_ang in (-math.pi / 2, math.pi / 6, 5 * math.pi / 6):
            a = base_ang + w_rad
            draw.line(
                [
                    (wcx, wcy),
                    (wcx + math.cos(a) * (wr - 4), wcy + math.sin(a) * (wr - 4)),
                ],
                fill=TEXT_SUB,
                width=3,
            )
        # Top marker dot on rim
        top_a = -math.pi / 2 + w_rad
        tx = wcx + math.cos(top_a) * wr
        ty = wcy + math.sin(top_a) * wr
        draw.ellipse(
            [tx - 4, ty - 4, tx + 4, ty + 4],
            fill=PINK if pt["driver_override"] else "#FDE047",
        )
        draw.ellipse(
            [wcx - 7, wcy - 7, wcx + 7, wcy + 7],
            fill=CARD_INNER,
            outline=AMBER,
            width=2,
        )
        draw.text(
            (wcx - 38, wcy + wr + 10),
            f"WHEEL {pt['wheel_deg']:+6.1f}°",
            fill=TEXT_SUB,
            font=fonts.get("mono", 10),
        )

        # Horizontal bars: Actual Rack Angle & 0x124 Active Cmd
        bx0, bx1 = rx0 + 148, rx1 - 18
        _draw_bi_bar(
            draw,
            fonts,
            bx0,
            bx1,
            ep_y0 + 54,
            "Actual Rack Angle (±360°)",
            pt["wheel_deg"],
            360.0,
            TEXT,
            eps_stop,
            eps_fault_deg,
        )
        cmd_val = pt["lkas_ang_deg"] if pt["lkas_req"] else 0.0
        cmd_col = AMBER if abs(cmd_val) >= eps_cap - 1.0 else CYAN
        _draw_bi_bar(
            draw,
            fonts,
            bx0,
            bx1,
            ep_y0 + 98,
            f"0x124 Active Cmd (cap ±{eps_cap:.0f}°)",
            cmd_val,
            360.0,
            cmd_col,
            eps_stop,
            eps_fault_deg,
            show_limits=True,
        )

        draw.text(
            (bx0, ep_y0 + 128),
            f"Red ticks: ±{eps_stop:.0f}° EPS HW stop (fault ≥{eps_fault_deg:.0f}°)",
            fill="#F87171",
            font=fonts.get("mono", 10),
        )
        req_s = f"LKAS_Request={1 if pt['lkas_req'] else 0}"
        flt_s = f"EPS_Fault={1 if traj['eps_fault'] else 0}"
        sat_s = f"SatAlert={1 if pt['saturated'] else 0}"
        draw.text(
            (bx0, ep_y0 + 148),
            req_s,
            fill=GREEN_BRIGHT if pt["lkas_req"] else TEXT_MUTED,
            font=fonts.get("mono", 10),
        )
        draw.text(
            (bx0 + 102, ep_y0 + 148),
            flt_s,
            fill=RED if traj["eps_fault"] else GREEN_BRIGHT,
            font=fonts.get("mono", 10),
        )
        draw.text(
            (bx0 + 190, ep_y0 + 148),
            sat_s,
            fill=AMBER if pt["saturated"] else TEXT_MUTED,
            font=fonts.get("mono", 10),
        )

        # ---- MID-RIGHT CARD: Angle Trace ----
        tr_y0, tr_y1 = 236, 386
        draw.rounded_rectangle(
            [rx0, tr_y0, rx1, tr_y1], radius=10, fill=CARD, outline=BORDER_HI, width=1
        )
        draw.text(
            (rx0 + 14, tr_y0 + 10),
            "Angle Trace (100 Hz Sim)",
            fill=TEXT,
            font=fonts.get("sans_bold", 12),
        )
        draw.line(
            [(rx1 - 178, tr_y0 + 16), (rx1 - 162, tr_y0 + 16)], fill=TEXT, width=2
        )
        draw.text(
            (rx1 - 157, tr_y0 + 10), "Wheel", fill=TEXT_SUB, font=fonts.get("mono", 10)
        )
        draw.line([(rx1 - 104, tr_y0 + 16), (rx1 - 88, tr_y0 + 16)], fill=CYAN, width=2)
        draw.text(
            (rx1 - 83, tr_y0 + 10), "0x124 Cmd", fill=CYAN, font=fonts.get("mono", 10)
        )

        px0, py0, px1, py1 = rx0 + 46, tr_y0 + 32, rx1 - 16, tr_y1 - 14
        draw.rectangle([px0, py0, px1, py1], fill=CARD_INNER, outline=BORDER, width=1)

        # Zero and +/-200 deg reference lines
        _, y_zero = _to_trace_xy(0.0, 0.0, px0, py0, px1, py1, t_max, max_ang_trace)
        draw.line([(px0, y_zero), (px1, y_zero)], fill=BORDER_HI, width=1)
        draw.text(
            (rx0 + 26, y_zero - 5), "0", fill=TEXT_MUTED, font=fonts.get("mono", 9)
        )
        for ref_a, lbl in ((200.0, "+200"), (-200.0, "-200")):
            _, yr = _to_trace_xy(0.0, ref_a, px0, py0, px1, py1, t_max, max_ang_trace)
            draw.line([(px0, yr), (px1, yr)], fill="#7F1D1D", width=1)
            draw.text(
                (rx0 + 10, yr - 5), lbl, fill="#F87171", font=fonts.get("mono", 9)
            )

        if idx >= 1:
            wheel_line = [
                _to_trace_xy(
                    pts[i]["t_s"],
                    pts[i]["wheel_deg"],
                    px0,
                    py0,
                    px1,
                    py1,
                    t_max,
                    max_ang_trace,
                )
                for i in range(idx + 1)
            ]
            cmd_line = [
                _to_trace_xy(
                    pts[i]["t_s"],
                    pts[i]["lkas_ang_deg"] if pts[i]["lkas_req"] else 0.0,
                    px0,
                    py0,
                    px1,
                    py1,
                    t_max,
                    max_ang_trace,
                )
                for i in range(idx + 1)
            ]
            draw.line(wheel_line, fill=TEXT, width=2)
            draw.line(cmd_line, fill=CYAN, width=2)

        # ---- BOTTOM-RIGHT CARD: DesireHelper · MADS · Safety Gates ----
        br_y0, br_y1 = 398, 524
        draw.rounded_rectangle(
            [rx0, br_y0, rx1, br_y1], radius=10, fill=CARD, outline=BORDER_HI, width=1
        )
        draw.text(
            (rx0 + 14, br_y0 + 10),
            "DesireHelper · MADS · Panda Safety Gates",
            fill=TEXT,
            font=fonts.get("sans_bold", 12),
        )

        nav_str = (
            f"{pt['nav_dist_m']:+.1f} m" if pt["nav_dist_m"] is not None else "n/a"
        )
        mads_str = "PAUSED" if pt["mads_paused"] else "ACTIVE"
        mads_col = PINK if pt["mads_paused"] else GREEN_BRIGHT
        flt_txt = "FAULT" if traj["eps_fault"] else "0 (CLEAN)"
        flt_col = RED if traj["eps_fault"] else GREEN_BRIGHT
        tiles = [
            ("SPEED", f"{pt['v_mph']:.1f} mph", TEXT),
            ("NAV DIST", nav_str, CYAN),
            (
                "DESIRE",
                pt["desire"],
                GREEN_BRIGHT if pt["desire"] != "none" else TEXT_SUB,
            ),
            ("MADS", mads_str, mads_col),
            (
                "MAX 0x124",
                f"{traj['max_abs_lkas_active']:.1f}° / ±{eps_cap:.0f}°",
                AMBER,
            ),
            ("STEER FAULT", flt_txt, flt_col),
        ]
        tw_tile = (rx1 - rx0 - 28 - 16) // 3
        th_tile = 38
        for ti, (k, v, vc) in enumerate(tiles):
            col_i = ti % 3
            row_i = ti // 3
            tx0 = rx0 + 14 + col_i * (tw_tile + 8)
            ty0 = br_y0 + 34 + row_i * (th_tile + 6)
            draw.rounded_rectangle(
                [tx0, ty0, tx0 + tw_tile, ty0 + th_tile],
                radius=6,
                fill=CARD_INNER,
                outline=BORDER,
                width=1,
            )
            draw.text((tx0 + 8, ty0 + 5), k, fill=TEXT_MUTED, font=fonts.get("mono", 9))
            draw.text(
                (tx0 + 8, ty0 + 19),
                _trunc(v, 16),
                fill=vc,
                font=fonts.get("mono_bold", 11),
            )

        frames.append(
            im.quantize(
                colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE
            )
        )

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(
        out,
        save_all=True,
        append_images=frames[1:],
        duration=max(20, int(1000 / max(1, fps))),
        loop=0,
        optimize=True,
    )
    return out


def _log_kind_color(kind: str) -> str:
    return {
        "ok": GREEN_BRIGHT,
        "fail": RED,
        "warn": AMBER,
        "cyan": CYAN,
        "accent": AMBER,
        "purple": "#C084FC",
        "info": "#CBD5E1",
        "muted": TEXT_MUTED,
    }.get(kind, TEXT_SUB)


def render_hil_gif(
    vm_data: dict[str, Any],
    panda_data: dict[str, Any],
    out_path: str | Path,
    width: int = 960,
    height: int = 540,
    fps: int = 10,
) -> Path:
    """Render a 960x540 HIL verification GIF directly from real QEMU console.log + Renode test.log."""
    fonts = Fonts()
    vm_events = vm_data.get("events") or []
    panda_events = panda_data.get("events") or []
    total_steps = max(len(vm_events), len(panda_events), 12)
    # 2 animation sub-frames per log step so pipeline pulses animate smoothly + hold at end
    n_frames = min(96, max(36, total_steps * 2))
    hold_frames = 14

    frames: list[Image.Image] = []
    for fi in range(n_frames + hold_frames):
        prog = min(1.0, fi / max(1, n_frames - 1))
        vm_count = max(1, min(len(vm_events), math.ceil(prog * len(vm_events))))
        panda_count = max(
            1, min(len(panda_events), math.ceil(prog * len(panda_events)))
        )

        vm_stage = max((e["stage"] for e in vm_events[:vm_count]), default=0)
        panda_stage = max((e["stage"] for e in panda_events[:panda_count]), default=0)
        finished = prog >= 0.999

        im = Image.new("RGB", (width, height), BG)
        draw = ImageDraw.Draw(im)

        all_pass = bool(panda_data["meta"].get("all_ok", True)) and bool(
            vm_data.get("done", True)
        )
        if finished:
            pill_txt = "ALL HIL CHECKS PASSED" if all_pass else "HIL CHECKS COMPLETE"
            pill_col = GREEN_BRIGHT if all_pass else AMBER
        else:
            pill_txt = f"REPLAYING REAL LOGS {int(prog * 100):3d}%"
            pill_col = AMBER

        _draw_rainbow_header(
            draw,
            fonts,
            width,
            "Virtualized Hardware-in-the-Loop Verification",
            pill_txt,
            pill_col,
        )

        # ---- TOP-LEFT CARD: QEMU aarch64 Device VM Pipeline ----
        lx0, ly0, lx1, ly1 = 16, 48, 472, 224
        draw.rounded_rectangle(
            [lx0, ly0, lx1, ly1], radius=10, fill=CARD, outline=BORDER_HI, width=1
        )
        draw.text(
            (lx0 + 14, ly0 + 10),
            _trunc(vm_data["title"], 48),
            fill=CYAN,
            font=fonts.get("sans_bold", 13),
        )

        stages = vm_data["stages"]
        box_w = 96
        box_h = 62
        gap = 12
        by0 = ly0 + 38
        for si, st in enumerate(stages[:4]):
            bx0 = lx0 + 14 + si * (box_w + gap)
            is_done = (si < vm_stage) or (finished and st.get("reached", True))
            is_act = si == vm_stage and not finished
            outline = GREEN_BRIGHT if is_done else (AMBER if is_act else BORDER_HI)
            fill = "#0E2220" if is_done else ("#261E0F" if is_act else CARD_INNER)
            draw.rounded_rectangle(
                [bx0, by0, bx0 + box_w, by0 + box_h],
                radius=7,
                fill=fill,
                outline=outline,
                width=2 if (is_act or is_done) else 1,
            )
            draw.text(
                (bx0 + 7, by0 + 8),
                _trunc(st["title"], 13),
                fill=TEXT if (is_done or is_act) else TEXT_MUTED,
                font=fonts.get("sans_bold", 11),
            )
            draw.text(
                (bx0 + 7, by0 + 26),
                _trunc(st["sub"], 14),
                fill=TEXT_SUB,
                font=fonts.get("mono", 9),
            )
            st_lbl = "OK" if is_done else ("BOOT..." if is_act else "WAIT")
            st_col = GREEN_BRIGHT if is_done else (AMBER if is_act else TEXT_MUTED)
            draw.text(
                (bx0 + 7, by0 + 44), st_lbl, fill=st_col, font=fonts.get("mono_bold", 9)
            )

            if si < 3:
                ax0, ax1 = bx0 + box_w + 1, bx0 + box_w + gap - 1
                ay = by0 + box_h // 2
                acol = GREEN_BRIGHT if is_done else BORDER_HI
                draw.line([(ax0, ay), (ax1, ay)], fill=acol, width=2)
                if is_act:
                    dot_x = ax0 + ((fi % 6) / 5.0) * (ax1 - ax0)
                    draw.ellipse([dot_x - 3, ay - 3, dot_x + 3, ay + 3], fill=AMBER)

        # Real extracted VM metadata bar below boxes
        vm_meta = vm_data["meta"]
        info1 = f"kernel={vm_meta.get('kernel', '?')}  cgroup={vm_meta.get('cgroup') or 'cgroup2'}"
        info2 = f"pid1_cpus={vm_meta.get('pid1_cpus') or '?'}  version={vm_meta.get('version') or 'nixos'}  lines={vm_data.get('total_lines', 0)}"
        draw.rounded_rectangle(
            [lx0 + 14, ly0 + 114, lx1 - 14, ly1 - 12],
            radius=6,
            fill=CARD_INNER,
            outline=GREEN if finished else BORDER,
            width=1,
        )
        draw.text(
            (lx0 + 24, ly0 + 123),
            _trunc(info1, 54),
            fill=CYAN,
            font=fonts.get("mono", 10),
        )
        draw.text(
            (lx0 + 24, ly0 + 141),
            _trunc(info2, 54),
            fill=GREEN_BRIGHT if finished else TEXT_SUB,
            font=fonts.get("mono", 10),
        )

        # ---- TOP-RIGHT CARD: Renode STM32H725 Pipeline ----
        rx0, ry0, rx1, ry1 = 488, 48, 944, 224
        draw.rounded_rectangle(
            [rx0, ry0, rx1, ry1], radius=10, fill=CARD, outline=BORDER_HI, width=1
        )
        draw.text(
            (rx0 + 14, ry0 + 10),
            panda_data["title"],
            fill=PURPLE,
            font=fonts.get("sans_bold", 13),
        )

        pmeta = panda_data["meta"]
        # Host box
        hx0, hy0, hx1, hy1 = rx0 + 14, ry0 + 38, rx0 + 124, ry0 + 108
        draw.rounded_rectangle(
            [hx0, hy0, hx1, hy1], radius=7, fill="#0D1D2C", outline=CYAN, width=2
        )
        draw.text(
            (hx0 + 8, hy0 + 9), "Host Test", fill=CYAN, font=fonts.get("sans_bold", 11)
        )
        draw.text(
            (hx0 + 8, hy0 + 27), "panda.py", fill=TEXT_SUB, font=fonts.get("mono", 9)
        )
        draw.text(
            (hx0 + 8, hy0 + 40), "USB/IP 1-0", fill=TEXT_SUB, font=fonts.get("mono", 9)
        )
        draw.text(
            (hx0 + 8, hy0 + 53),
            "RSA verify",
            fill=GREEN_BRIGHT if panda_stage >= 1 else TEXT_MUTED,
            font=fonts.get("mono", 9),
        )

        # STM32H725 MCU box
        mx0, my0, mx1, my1 = rx0 + 158, ry0 + 38, rx0 + 304, ry0 + 108
        mcu_out = GREEN_BRIGHT if finished else PURPLE
        draw.rounded_rectangle(
            [mx0, my0, mx1, my1], radius=7, fill="#19122B", outline=mcu_out, width=2
        )
        draw.text(
            (mx0 + 8, my0 + 8),
            "STM32H725 MCU",
            fill="#D8B4FE",
            font=fonts.get("sans_bold", 11),
        )
        draw.text(
            (mx0 + 8, my0 + 25),
            "0x08000000 bootstub",
            fill=CYAN,
            font=fonts.get("mono", 9),
        )
        draw.text(
            (mx0 + 8, my0 + 38),
            "0x08020000 panda_h7",
            fill=GREEN_BRIGHT,
            font=fonts.get("mono", 9),
        )
        draw.text(
            (mx0 + 8, my0 + 52),
            _trunc(f"HW: {pmeta.get('hw_type', 'CUATRO')}", 20),
            fill=AMBER,
            font=fonts.get("mono", 9),
        )

        # Animated USB/IP link between Host and MCU
        ly_mid = (hy0 + hy1) // 2
        draw.line([(hx1 + 1, ly_mid), (mx0 - 1, ly_mid)], fill=CYAN, width=2)
        pulse_x = hx1 + 4 + ((fi % 8) / 7.0) * (mx0 - hx1 - 8)
        draw.ellipse([pulse_x - 3, ly_mid - 3, pulse_x + 3, ly_mid + 3], fill="#FDE047")

        # 3x FDCAN Bus boxes
        bus_cols = [AMBER, CYAN, GREEN_BRIGHT]
        for bi in range(3):
            fx0, fx1 = rx0 + 340, rx1 - 14
            fy0 = ry0 + 36 + bi * 26
            fy1 = fy0 + 21
            b_ok = panda_stage >= 2 and (
                finished or pmeta["buses"].get(bi, {}).get("ok", False)
            )
            b_col = bus_cols[bi] if panda_stage >= 2 else BORDER_HI
            draw.rounded_rectangle(
                [fx0, fy0, fx1, fy1], radius=5, fill=CARD_INNER, outline=b_col, width=1
            )
            status_tag = "OK" if b_ok else ".."
            draw.text(
                (fx0 + 7, fy0 + 5),
                f"FDCAN {bi} 0x10{bi} {status_tag}",
                fill=b_col if panda_stage >= 2 else TEXT_MUTED,
                font=fonts.get("mono_bold", 9),
            )
            by_m = (fy0 + fy1) // 2
            draw.line([(mx1 + 1, by_m), (fx0 - 1, by_m)], fill=b_col, width=2)
            if panda_stage >= 2:
                px_b = mx1 + 3 + (((fi + bi * 2) % 8) / 7.0) * (fx0 - mx1 - 6)
                draw.ellipse(
                    [px_b - 3, by_m - 3, px_b + 3, by_m + 3], fill=bus_cols[bi]
                )

        # Real extracted Panda summary bar below pipeline
        fw_v = pmeta.get("fw_version") or "panda_h7.bin.signed"
        v_mv = pmeta.get("voltage_mv")
        c_ma = pmeta.get("current_ma")
        health_s = (
            f"{v_mv / 1000:.2f}V {c_ma}mA"
            if (v_mv is not None and c_ma is not None)
            else "USB/IP live"
        )
        p_sum = f"fw={_trunc(fw_v, 28)} | {health_s} | {pmeta['checks_passed']} ok"
        draw.rounded_rectangle(
            [rx0 + 14, ry0 + 118, rx1 - 14, ry1 - 12],
            radius=6,
            fill=CARD_INNER,
            outline=GREEN if finished else BORDER,
            width=1,
        )
        draw.text(
            (rx0 + 22, ry0 + 132),
            _trunc(p_sum, 56),
            fill=GREEN_BRIGHT if finished else AMBER,
            font=fonts.get("mono", 10),
        )

        # ---- BOTTOM TERMINAL PANES (100% real log lines) ----
        _draw_terminal(
            draw,
            fonts,
            16,
            238,
            472,
            524,
            "qemu-system-aarch64 · serial console",
            f"log: {Path(vm_data['source_path']).name}",
            vm_events[:vm_count],
        )
        _draw_terminal(
            draw,
            fonts,
            488,
            238,
            944,
            524,
            "renode + test.py · STM32H725 USB/IP",
            f"log: {Path(panda_data['source_path']).name}",
            panda_events[:panda_count],
        )

        frames.append(
            im.quantize(
                colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE
            )
        )

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(
        out,
        save_all=True,
        append_images=frames[1:],
        duration=max(40, int(1000 / max(1, fps))),
        loop=0,
        optimize=True,
    )
    return out
