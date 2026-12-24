"""Host behavioral, projection-parity, and headless rendering tests for `nixpilot-ui` (Rust)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

_UI_BIN_ENV = os.environ.get("NIXPILOT_UI_BIN")
if not _UI_BIN_ENV:
    pytest.skip("NIXPILOT_UI_BIN not set", allow_module_level=True)
UI_BIN = Path(_UI_BIN_ENV)

import numpy as np
from openpilot.common.transformations.camera import (
    DEVICE_CAMERAS,
    view_frame_from_device_frame,
)
from openpilot.common.transformations.orientation import rot_from_euler
from PIL import Image

LOGICAL_W = 536
LOGICAL_H = 240
SIDE_PANEL_W = 72.0
CAM_Y_OFFSET = 20.0

# Realistic calibration sampled from comma four route 00000067 seg 5
ROUTE67_RPY = [0.0, 0.0866, -0.0053]
ROUTE67_WIDE_FROM_DEV = [0.0, -0.0101, -0.0290]
ROUTE67_HEIGHT = 1.22


def _upstream_camera_and_model_transform(
    width: int,
    height: int,
    wide: bool,
    v_ego: float,
    rpy_calib: list[float],
    wide_from_device: list[float],
) -> tuple[tuple[float, float, float, float], np.ndarray]:
    """Reference math mirroring `mici/onroad/augmented_road_view.py:354-437`."""
    content_w = LOGICAL_W - SIDE_PANEL_W
    content_h = float(LOGICAL_H)

    cam = DEVICE_CAMERAS[("mici", "os04c10")]
    cam_cfg = cam.wide_road if wide else cam.narrow_road
    k_cam = cam_cfg.intrinsics
    assert cam_cfg.width == width and cam_cfg.height == height

    calib_rot = rot_from_euler(rpy_calib)
    dev_to_cam = (rot_from_euler(wide_from_device) @ calib_rot) if wide else calib_rot
    cam_from_car = k_cam @ view_frame_from_device_frame @ dev_to_cam

    vp_h = cam_from_car @ np.array([1000.0, 0.0, 0.0])
    vp_x = float(np.clip(vp_h[0] / vp_h[2], width * 0.25, width * 0.75))
    vp_y = float(np.clip(vp_h[1] / vp_h[2], height * 0.20, height * 0.80))

    if wide:
        base_zoom = 1.05
    else:
        t = float(np.clip((v_ego - 10.0) / 20.0, 0.0, 1.0))
        base_zoom = 0.8 + 0.2 * t
    min_scale = max(content_w / width, content_h / height)
    scale = max(base_zoom, min_scale)
    src_w = content_w / scale
    src_h = content_h / scale

    src_x0 = float(np.clip(vp_x - src_w * 0.5, 0.0, max(0.0, width - src_w)))
    src_y0 = float(
        np.clip(
            vp_y - (content_h * 0.5 - CAM_Y_OFFSET) / scale,
            0.0,
            max(0.0, height - src_h),
        )
    )

    video_m = np.array(
        [
            [scale, 0.0, -src_x0 * scale],
            [0.0, scale, -src_y0 * scale],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    return (src_x0, src_y0, src_w, src_h), video_m @ cam_from_car


def _run_project_json(tmp_path: Path, spec: dict) -> dict:
    spec_path = tmp_path / "project.json"
    spec_path.write_text(json.dumps(spec))
    proc = subprocess.run(
        [str(UI_BIN), "--project-json", str(spec_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(proc.stdout)


@pytest.mark.parametrize(
    "wide,v_ego", [(False, 28.0), (False, 5.0), (True, 28.0), (True, 3.0)]
)
def test_projection_parity_with_upstream_openpilot(
    tmp_path: Path, wide: bool, v_ego: float
):
    points = [
        [1000.0, 0.0, 0.0],  # vanishing point
        [8.0, 0.0, ROUTE67_HEIGHT],
        [20.0, 0.0, ROUTE67_HEIGHT],
        [50.0, 0.0, ROUTE67_HEIGHT],
        [12.0, -1.8, ROUTE67_HEIGHT],
        [12.0, 1.8, ROUTE67_HEIGHT],
        [35.0, -1.8, ROUTE67_HEIGHT],
        [35.0, 1.8, ROUTE67_HEIGHT],
    ]
    spec = {
        "width": 1344,
        "height": 760,
        "wide": wide,
        "v_ego": v_ego,
        "rpy_calib": ROUTE67_RPY,
        "wide_from_device_euler": ROUTE67_WIDE_FROM_DEV,
        "calib_height": ROUTE67_HEIGHT,
        "points": points,
    }
    got = _run_project_json(tmp_path, spec)
    ref_src, ref_m = _upstream_camera_and_model_transform(
        1344, 760, wide, v_ego, ROUTE67_RPY, ROUTE67_WIDE_FROM_DEV
    )

    for a, b in zip(got["src_rect"], ref_src):
        assert abs(a - b) < 0.25, (
            f"src_rect mismatch wide={wide} v={v_ego}: got={got['src_rect']} ref={ref_src}"
        )

    for pt, got_xy in zip(points, got["projected"]):
        p = ref_m @ np.array(pt, dtype=np.float64)
        ref_x = SIDE_PANEL_W + float(p[0] / p[2])
        ref_y = float(p[1] / p[2])
        assert got_xy is not None
        assert abs(got_xy[0] - ref_x) < 0.25, (
            f"x mismatch for {pt}: got={got_xy[0]} ref={ref_x}"
        )
        assert abs(got_xy[1] - ref_y) < 0.25, (
            f"y mismatch for {pt}: got={got_xy[1]} ref={ref_y}"
        )


def test_dump_png_all_screens(tmp_path: Path):
    out_dir = tmp_path / "dump"
    subprocess.run([str(UI_BIN), "--dump-png", str(out_dir)], check=True)
    expected = [
        "home",
        "onroad",
        "settings",
        "profiles",
        "driving",
        "network",
        "developer",
        "keyboard",
        "confirm",
    ]
    for name in expected:
        p = out_dir / f"{name}.png"
        assert p.is_file(), f"missing {p}"
        img = Image.open(p)
        assert img.size == (LOGICAL_W, LOGICAL_H), f"{name}: wrong size {img.size}"
        arr = np.asarray(img)
        assert arr[..., :3].max() > 40, f"{name}: rendered image is blank"


@pytest.mark.parametrize("use_wide", [False, True])
def test_render_frame_aligned_with_synthetic_nv12_road(tmp_path: Path, use_wide: bool):
    """Generate a synthetic 1344x760 NV12 road image with white lane stripes at y=+-1.8m, z=1.22m,
    render it through `nixpilot-ui --render-frame`, and verify the green model lane overlays
    land directly on top of the painted road markings."""
    w, h = 1344, 760
    y_plane = np.full((h, w), 48, dtype=np.uint8)
    uv_plane = np.full((h // 2, w), 128, dtype=np.uint8)

    # Paint synthetic bright white lane stripes in source camera coordinates using upstream math
    cam = DEVICE_CAMERAS[("mici", "os04c10")]
    k_cam = (cam.wide_road if use_wide else cam.narrow_road).intrinsics
    calib_rot = rot_from_euler(ROUTE67_RPY)
    dev_to_cam = (
        (rot_from_euler(ROUTE67_WIDE_FROM_DEV) @ calib_rot) if use_wide else calib_rot
    )
    cam_from_car = k_cam @ view_frame_from_device_frame @ dev_to_cam

    for x_m in np.linspace(5.0, 60.0, 200):
        for y_m in (-1.8, 1.8):
            p = cam_from_car @ np.array([x_m, y_m, ROUTE67_HEIGHT])
            u, v = round(p[0] / p[2]), round(p[1] / p[2])
            if 3 <= u < w - 3 and 3 <= v < h - 3:
                y_plane[v - 2 : v + 3, u - 2 : u + 3] = 235

    nv12_path = tmp_path / f"road_{'wide' if use_wide else 'narrow'}.nv12"
    nv12_path.write_bytes(y_plane.tobytes() + uv_plane.tobytes())

    xs = [0.0, 4.0, 8.0, 14.0, 22.0, 35.0, 55.0, 80.0]
    spec = {
        "started": True,
        "ignition": True,
        "engaged": True,
        "engageable": True,
        "lat_active": True,
        "cc_enabled": True,
        "cruise_enabled": True,
        "status": "engaged",
        "openpilot_long": True,
        "alternative_experience": 4,
        "early_e2e_nav": True,
        "v_ego": 28.0,
        "v_cruise_cluster": 105.0,
        "rpy_calib": ROUTE67_RPY,
        "wide_from_device_euler": ROUTE67_WIDE_FROM_DEV,
        "calib_height": ROUTE67_HEIGHT,
        "path_x": xs,
        "path_y": [0.0] * len(xs),
        "path_z": [0.0] * len(xs),
        "vel_x": [28.0] * len(xs),
        "accel_x": [0.0] * len(xs),
        "lane_lines": [
            [],
            [[x, -1.8, ROUTE67_HEIGHT] for x in xs],
            [[x, 1.8, ROUTE67_HEIGHT] for x in xs],
            [],
        ],
        "lane_line_probs": [0.0, 0.95, 0.95, 0.0],
        "road_edges": [
            [[x, -3.6, ROUTE67_HEIGHT] for x in xs],
            [[x, 3.6, ROUTE67_HEIGHT] for x in xs],
        ],
        "road_edge_stds": [0.2, 0.2],
        "disengage_brake_max": 0.05,
        "disengage_steer_max": 0.05,
        "mapd": {
            "alive": True,
            "tile_loaded": True,
            "speed_limit": 29.06,
            "next_speed_limit": 20.12,
            "next_speed_limit_dist": 120.0,
            "curve_speed": 18.0,
            "road_name": "I-280 N",
        },
        "vasm_left": True,
        "vasm_right": True,
        "cam_speed_limit_mps": 24.59,
        "stop_sign_detected": True,
        "dm": {
            "valid": True,
            "active_vision": True,
            "face_detected": True,
            "awareness_pct": 100.0,
        },
        "nv12_path": str(nv12_path),
        "nv12_width": w,
        "nv12_height": h,
        "use_wide": use_wide,
    }
    spec_path = tmp_path / "frame.json"
    out_png = tmp_path / f"out_{'wide' if use_wide else 'narrow'}.png"
    spec_path.write_text(json.dumps(spec))

    subprocess.run(
        [str(UI_BIN), "--render-frame", str(spec_path), str(out_png)], check=True
    )
    img = Image.open(out_png)
    assert img.size == (LOGICAL_W, LOGICAL_H)
    arr = np.asarray(img)

    # Sample projected lane line points at x=25m & x=40m (unobstructed above bottom-left STOP badge)
    # and assert the green lane-line overlay lands directly on top of the painted road markings!
    _, ref_m = _upstream_camera_and_model_transform(
        w, h, use_wide, 28.0, ROUTE67_RPY, ROUTE67_WIDE_FROM_DEV
    )
    for x_m in (25.0, 40.0):
        for y_m in (-1.8, 1.8):
            p = ref_m @ np.array([x_m, y_m, ROUTE67_HEIGHT])
            sx = round(SIDE_PANEL_W + p[0] / p[2])
            sy = round(p[1] / p[2])
            patch = arr[max(0, sy - 4) : sy + 5, max(0, sx - 4) : sx + 5, :3]
            green_mask = (
                patch[..., 1].astype(int) - patch[..., 0].astype(int) > 35
            ) & (patch[..., 1] > 120)
            assert green_mask.sum() >= 6, (
                f"wide={use_wide} x_m={x_m} y_m={y_m}: expected green lane overlay at ({sx}, {sy}), "
                f"patch max RGB={patch.reshape(-1, 3).max(axis=0)}"
            )

    # Verify HUD elements are present in their non-overlapping zones
    limit_patch = arr[12:94, 420:488, :3]
    assert (
        (limit_patch[..., 0] > 200)
        & (limit_patch[..., 1] > 200)
        & (limit_patch[..., 2] > 200)
    ).sum() > 800

    stop_patch = arr[184:226, 154:228, :3]
    assert (
        (stop_patch[..., 0] > 170)
        & (stop_patch[..., 1] < 60)
        & (stop_patch[..., 2] < 60)
    ).sum() > 300


def test_render_frame_critical_alert_and_offroad(tmp_path: Path):
    # 1. Critical takeover alert
    alert_spec = {
        "started": True,
        "ignition": True,
        "engaged": True,
        "status": "engaged",
        "alert": {
            "text1": "TAKE CONTROL IMMEDIATELY",
            "text2": "System Unresponsive",
            "alert_type": "criticalTimeout",
            "status": 2,
            "size": 3,
            "hud_visual": 2,
        },
    }
    p_spec = tmp_path / "alert.json"
    p_png = tmp_path / "alert.png"
    p_spec.write_text(json.dumps(alert_spec))
    subprocess.run([str(UI_BIN), "--render-frame", str(p_spec), str(p_png)], check=True)
    arr = np.asarray(Image.open(p_png))
    top_band = arr[2:45, 95:490, :3]
    red_px = (
        (top_band[..., 0] > 160) & (top_band[..., 1] < 50) & (top_band[..., 2] < 50)
    ).sum()
    assert red_px > 2000, f"expected prominent red alert banner, got {red_px} red px"

    # 2. Offroad screen ("start the car")
    off_spec = {"started": False, "ignition": False}
    p_off = tmp_path / "offroad.json"
    p_off_png = tmp_path / "offroad.png"
    p_off.write_text(json.dumps(off_spec))
    subprocess.run(
        [str(UI_BIN), "--render-frame", str(p_off), str(p_off_png)], check=True
    )
    arr_off = np.asarray(Image.open(p_off_png))
    road = arr_off[10:220, 80:520, :3]
    # No green driving path when offroad
    green_px = (
        (road[..., 1].astype(int) - road[..., 0].astype(int) > 50)
        & (road[..., 1] > 120)
    ).sum()
    assert green_px == 0, f"offroad must not draw green driving path (got {green_px})"
    # White prompt text present
    white_px = (
        (road[..., 0] > 180) & (road[..., 1] > 180) & (road[..., 2] > 180)
    ).sum()
    assert white_px > 200, f"offroad prompt text missing (got {white_px} white px)"
