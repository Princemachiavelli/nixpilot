#!/usr/bin/env python3
"""Extract a real frame + synchronized rlog.zst state snapshot and render it via `nixpilot-ui --render-frame`.

Usage example:
  python3 scripts/render-route-ui.py \
    --rlog /tmp/seg5/rlog.zst \
    --video /tmp/seg5/ecamera.hevc \
    --time 15.0 \
    --ui-bin ./result/bin/nixpilot-ui \
    --out /tmp/route67_seg5.png
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import zstandard as zstd


def _decode_nv12_frame(
    video_path: Path, frame_idx: int, out_nv12: Path
) -> tuple[int, int]:
    """Probe video dimensions and extract a single frame as raw packed NV12 via ffmpeg."""
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(video_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    stream = json.loads(probe.stdout)["streams"][0]
    width, height = int(stream["width"]), int(stream["height"])

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(video_path),
            "-vf",
            f"select=eq(n\\,{frame_idx})",
            "-vframes",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "nv12",
            str(out_nv12),
        ],
        check=True,
    )
    expected = width * height * 3 // 2
    actual = out_nv12.stat().st_size
    if actual < expected:
        raise RuntimeError(
            f"ffmpeg extracted {actual} bytes for frame {frame_idx}, expected {expected}"
        )
    return width, height


def _extract_rlog_snapshot(
    rlog_path: Path,
    target_time_s: float | None,
    target_encode_idx: int | None,
    use_wide: bool,
) -> tuple[dict, int]:
    """Parse rlog.zst up to the target video frame and build a `nixpilot-ui --render-frame` spec."""
    try:
        from openpilot.cereal import log as log_capnp
    except ImportError:
        from cereal import log as log_capnp

    dctx = zstd.ZstdDecompressor()
    with rlog_path.open("rb") as f:
        raw = dctx.stream_reader(f).read()

    spec: dict = {
        "started": True,
        "ignition": True,
        "engageable": True,
        "calib_height": 1.22,
        "calibrated": True,
        "use_wide": use_wide,
    }
    encode_topics = (
        ("wideRoadEncodeIdx",) if use_wide else ("narrowRoadEncodeIdx", "roadEncodeIdx")
    )
    t0_ns: int | None = None
    chosen_encode_idx = 0
    chosen_frame_id: int | None = None

    # First pass: locate the target video encode index and its logMonoTime
    encode_entries: list[
        tuple[int, int, int]
    ] = []  # (segmentNum/idx, frameId, logMonoTime)
    for ev in log_capnp.Event.read_multiple_bytes(raw):
        if t0_ns is None:
            t0_ns = ev.logMonoTime
        w = ev.which()
        if w in encode_topics:
            ei = getattr(ev, w)
            encode_entries.append(
                (len(encode_entries), int(ei.frameId), int(ev.logMonoTime))
            )

    if not encode_entries:
        raise RuntimeError(f"No {encode_topics} messages found in {rlog_path}")

    if target_encode_idx is not None:
        idx = max(0, min(target_encode_idx, len(encode_entries) - 1))
    else:
        t_off_ns = int((target_time_s if target_time_s is not None else 10.0) * 1e9)
        target_ns = encode_entries[0][2] + t_off_ns
        idx = min(
            range(len(encode_entries)),
            key=lambda i: abs(encode_entries[i][2] - target_ns),
        )

    chosen_encode_idx, chosen_frame_id, stop_ns = encode_entries[idx]

    # Second pass: accumulate latest UI state up to stop_ns (and exact modelV2 matching frameId when available)
    for ev in log_capnp.Event.read_multiple_bytes(raw):
        t_ev = int(ev.logMonoTime)
        if t_ev > 0 and t_ev > stop_ns + 50_000_000:
            break
        w = ev.which()
        if w == "carParams":
            cp = ev.carParams
            spec["openpilot_long"] = bool(cp.openpilotLongitudinalControl)
            spec["alternative_experience"] = int(cp.alternativeExperience)
        elif w == "selfdriveState":
            ss = ev.selfdriveState
            spec["engaged"] = bool(ss.enabled)
            spec["engageable"] = bool(ss.engageable)
            spec["personality"] = (
                int(ss.personality.raw) if hasattr(ss.personality, "raw") else 1
            )
            st_str = str(ss.state)
            if not ss.enabled:
                spec["status"] = "disengaged"
            elif st_str in ("overriding", "preEnabled"):
                spec["status"] = "override"
            else:
                spec["status"] = "engaged"
            size_raw = int(ss.alertSize.raw) if hasattr(ss.alertSize, "raw") else 0
            if size_raw > 0:
                spec["alert"] = {
                    "text1": str(ss.alertText1),
                    "text2": str(ss.alertText2),
                    "alert_type": str(ss.alertType),
                    "status": int(ss.alertStatus.raw)
                    if hasattr(ss.alertStatus, "raw")
                    else 0,
                    "size": size_raw,
                    "hud_visual": int(ss.alertHudVisual.raw)
                    if hasattr(ss.alertHudVisual, "raw")
                    else 0,
                }
            else:
                spec.pop("alert", None)
        elif w == "carState":
            cs = ev.carState
            spec["v_ego"] = float(cs.vEgo)
            spec["v_ego_cluster"] = float(cs.vEgoCluster)
            spec["v_cruise_cluster"] = float(cs.vCruiseCluster)
            spec["steering_angle_deg"] = float(cs.steeringAngleDeg)
            spec["brake_pressed"] = bool(cs.brakePressed)
            spec["left_blinker"] = bool(cs.leftBlinker)
            spec["right_blinker"] = bool(cs.rightBlinker)
            spec["cruise_enabled"] = bool(cs.cruiseState.enabled)
        elif w == "carControl":
            cc = ev.carControl
            spec["cc_enabled"] = bool(cc.enabled)
            spec["lat_active"] = bool(cc.latActive)
        elif w == "carOutput":
            spec["actuator_torque"] = float(ev.carOutput.actuatorsOutput.torque)
        elif w == "controlsState":
            cs = ev.controlsState
            spec["curvature"] = float(cs.curvature)
            spec["desired_curvature"] = float(cs.desiredCurvature)
            spec["lat_is_angle_or_curv"] = cs.lateralControlState.which() in (
                "angleState",
                "curvatureState",
            )
        elif w == "vehicleParameters":
            spec["roll"] = float(ev.vehicleParameters.roll)
        elif w == "extrinsicsCalibration":
            cal = ev.extrinsicsCalibration
            if len(cal.rpyCalib) >= 3:
                spec["rpy_calib"] = [float(cal.rpyCalib[i]) for i in range(3)]
            if len(cal.wideFromDeviceEuler) >= 3:
                spec["wide_from_device_euler"] = [
                    float(cal.wideFromDeviceEuler[i]) for i in range(3)
                ]
            if len(cal.height) >= 1:
                spec["calib_height"] = float(cal.height[0])
            spec["calibrated"] = bool(ev.valid and str(cal.calStatus) == "calibrated")
        elif w == "modelV2":
            m = ev.modelV2
            if int(m.frameId) > chosen_frame_id and spec.get("path_x"):
                continue
            spec["path_x"] = [float(v) for v in m.position.x]
            spec["path_y"] = [float(v) for v in m.position.y]
            spec["path_z"] = [float(v) for v in m.position.z]
            spec["vel_x"] = [float(v) for v in m.velocity.x]
            spec["accel_x"] = [float(v) for v in m.acceleration.x]
            spec["lane_lines"] = [
                [[float(x), float(y), float(z)] for x, y, z in zip(ll.x, ll.y, ll.z)]
                for ll in list(m.laneLines)[:4]
            ]
            spec["lane_line_probs"] = [float(p) for p in list(m.laneLineProbs)[:4]]
            spec["road_edges"] = [
                [[float(x), float(y), float(z)] for x, y, z in zip(re.x, re.y, re.z)]
                for re in list(m.roadEdges)[:2]
            ]
            spec["road_edge_stds"] = [float(s) for s in list(m.roadEdgeStds)[:2]]
            spec["leads_v3"] = [
                [
                    float(l.prob),
                    float(l.x[0]) if len(l.x) else 0.0,
                    float(l.y[0]) if len(l.y) else 0.0,
                ]
                for l in list(m.leadsV3)[:2]
            ]
            dp = m.meta.disengagePredictions
            b_probs = list(dp.brakeDisengageProbs)
            s_probs = list(dp.steerOverrideProbs)
            spec["disengage_brake_max"] = float(max(b_probs)) if b_probs else 1.0
            spec["disengage_steer_max"] = float(max(s_probs)) if s_probs else 1.0
            spec["desire_state"] = [float(v) for v in m.meta.desireState]
        elif w == "radarState":
            if ev.valid:
                rs = ev.radarState
                spec["lead_one"] = {
                    "present": bool(rs.leadOne.present),
                    "d_rel": float(rs.leadOne.dRel),
                    "y_rel": float(rs.leadOne.yRel),
                    "v_rel": float(rs.leadOne.vRel),
                }
                spec["lead_two"] = {
                    "present": bool(rs.leadTwo.present),
                    "d_rel": float(rs.leadTwo.dRel),
                    "y_rel": float(rs.leadTwo.yRel),
                    "v_rel": float(rs.leadTwo.vRel),
                }
        elif w == "longitudinalPlan":
            spec["e2e_long_source"] = (
                str(ev.longitudinalPlan.longitudinalPlanSource) == "e2e"
            )
        elif w == "driverMonitoringState":
            dm = ev.driverMonitoringState
            spec["dm"] = {
                "valid": bool(ev.valid),
                "active_vision": str(dm.activePolicy) == "vision",
                "is_rhd": bool(dm.isRHD),
                "face_detected": bool(dm.visionPolicyState.faceDetected),
                "awareness_pct": float(dm.visionPolicyState.awarenessPercent),
                "pitch": float(dm.visionPolicyState.pose.pitch),
                "yaw": float(dm.visionPolicyState.pose.yaw),
            }
        elif w == "mapdOut":
            mp = ev.mapdOut
            spec["mapd"] = {
                "alive": True,
                "tile_loaded": bool(mp.tileLoaded),
                "speed_limit": float(mp.speedLimit),
                "next_speed_limit": float(mp.nextSpeedLimit),
                "next_speed_limit_dist": float(mp.nextSpeedLimitDistance),
                "curve_speed": float(mp.mapCurveSpeed),
                "road_name": str(mp.roadName or mp.wayName),
            }
        elif w == "nixpilotVasmState":
            vs = ev.nixpilotVasmState
            spec["vasm_left"] = bool(vs.active and vs.leftWarning)
            spec["vasm_right"] = bool(vs.active and vs.rightWarning)
        elif w == "nixpilotVisionSigns":
            vs = ev.nixpilotVisionSigns
            spec["cam_speed_limit_mps"] = (
                float(vs.speedLimitMps) if (vs.active and vs.speedLimitValid) else 0.0
            )
            spec["stop_sign_detected"] = bool(vs.active and vs.stopSignDetected)

    return spec, chosen_encode_idx


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Render a real route frame through nixpilot-ui --render-frame"
    )
    ap.add_argument("--rlog", required=True, type=Path, help="Path to rlog.zst")
    ap.add_argument(
        "--video", type=Path, default=None, help="Path to ecamera.hevc or fcamera.hevc"
    )
    ap.add_argument("--camera", choices=["wide", "narrow", "auto"], default="auto")
    ap.add_argument(
        "--time",
        type=float,
        default=None,
        help="Seconds offset into segment (default 10.0)",
    )
    ap.add_argument(
        "--frame",
        type=int,
        default=None,
        help="Exact video frame index (overrides --time)",
    )
    ap.add_argument(
        "--ui-bin", type=Path, default=None, help="Path to nixpilot-ui binary"
    )
    ap.add_argument("--out", required=True, type=Path, help="Output 536x240 PNG path")
    ap.add_argument(
        "--save-spec",
        type=Path,
        default=None,
        help="Optional path to save extracted JSON spec",
    )
    args = ap.parse_args()

    if args.camera == "auto":
        use_wide = args.video is not None and "ecamera" in args.video.name
    else:
        use_wide = args.camera == "wide"

    ui_bin = args.ui_bin or Path(
        os.environ.get("NIXPILOT_UI_BIN")
        or shutil.which("nixpilot-ui")
        or "nixpilot-ui"
    )

    spec, encode_idx = _extract_rlog_snapshot(
        args.rlog, args.time, args.frame, use_wide
    )
    with tempfile.TemporaryDirectory(prefix="render-route-ui-") as td:
        td_path = Path(td)
        if args.video is not None:
            nv12_path = td_path / "frame.nv12"
            w, h = _decode_nv12_frame(args.video, encode_idx, nv12_path)
            spec["nv12_path"] = str(nv12_path)
            spec["nv12_width"] = w
            spec["nv12_height"] = h
            spec["nv12_stride"] = w
        spec_path = args.save_spec or (td_path / "spec.json")
        spec_path.write_text(json.dumps(spec, indent=2))
        subprocess.run(
            [str(ui_bin), "--render-frame", str(spec_path), str(args.out)], check=True
        )
        print(
            f"Rendered {args.out} (camera={'wide' if use_wide else 'narrow'}, encode_idx={encode_idx}, "
            f"v_ego={spec.get('v_ego', 0.0):.1f} m/s, engaged={spec.get('engaged')})"
        )


if __name__ == "__main__":
    main()
