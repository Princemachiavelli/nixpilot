"""Deterministic telemetry-based openpilot segment classifier.

Classifies any openpilot route segment (qlog.zst / rlog.zst) into structured
drive-type tags, maneuvers, GPS location, steering/speed metrics, and software
commit + settings metadata. Runs both locally and directly on a comma device.
"""

from __future__ import annotations

import contextlib
import math
import os
import re
from pathlib import Path
from typing import Any

FREEWAY_RE = re.compile(
    r"\b(I[\s-]\d+|US[\s-]\d+|SR[\s-]\d+|CA[\s-]\d+|Exit\s+\d+|Fwy|Freeway|Expressway)\b",
    re.IGNORECASE,
)

TRACKED_PARAMS = (
    "EarlyE2ENavEnabled",
    "EarlyE2EConfirmTurns",
    "LongitudinalPersonality",
    "AlwaysOnLateral",
    "AlwaysOnDM",
    "IsLdwEnabled",
    "OpenpilotEnabledToggle",
    "DisengageOnAccelerator",
    "RecordFront",
    "VasmEnabled",
    "VisionSignsEnabled",
)


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def classify_segment_metrics(metrics: dict[str, Any]) -> list[str]:
    """Derive deterministic multi-label drive-type tags from extracted segment metrics."""
    tags: list[str] = []
    max_v = float(metrics.get("max_v_mph", 0.0))
    freeway_s = float(metrics.get("high_speed_s", 0.0))
    min_steer = float(metrics.get("min_steer_deg", 0.0))
    max_steer = float(metrics.get("max_steer_deg", 0.0))
    abs_steer = max(abs(min_steer), abs(max_steer))
    streets = " ".join(metrics.get("streets") or [])
    maneuvers = metrics.get("maneuvers") or []
    m_mods = {str(m.get("modifier", "")).lower() for m in maneuvers}

    is_freeway = freeway_s >= 15.0 or (
        max_v >= 58.0 and bool(FREEWAY_RE.search(streets))
    )
    if is_freeway:
        tags.append("freeway")
    elif max_v >= 25.0:
        tags.append("urban_arterial")
    elif max_v >= 2.0:
        tags.append("low_speed_residential")
    else:
        tags.append("parked")

    if any(
        str(m.get("type", "")).lower() == "off ramp"
        and float(m.get("min_dist_m", 999.0)) <= 250.0
        for m in maneuvers
    ):
        tags.append("off_ramp")
    if any(
        str(m.get("type", "")).lower() == "on ramp"
        and float(m.get("min_dist_m", 999.0)) <= 250.0
        for m in maneuvers
    ):
        tags.append("on_ramp")

    has_nav_right = any(
        str(m.get("type", "")).lower() in ("turn", "end of road", "continue")
        and "right" in str(m.get("modifier", "")).lower()
        and float(m.get("min_dist_m", 999.0)) <= 60.0
        for m in maneuvers
    )
    has_nav_left = any(
        str(m.get("type", "")).lower() in ("turn", "end of road", "continue")
        and "left" in str(m.get("modifier", "")).lower()
        and float(m.get("min_dist_m", 999.0)) <= 60.0
        for m in maneuvers
    )

    if max_v >= 2.0 and (min_steer <= -90.0 or has_nav_right):
        tags.append("right_turn")
    if max_v >= 2.0 and (max_steer >= 90.0 or has_nav_left):
        tags.append("left_turn")
    if max_v >= 2.0 and abs_steer >= 195.0:
        tags.append("tight_turn_eps_limit")
    if metrics.get("has_lane_change"):
        tags.append("lane_change")
    if metrics.get("had_standstill") and max_v >= 6.0:
        tags.append("stop_and_go")
    if abs_steer >= 320.0 or metrics.get("had_reverse"):
        tags.append("parking_or_uturn")
    if metrics.get("turn_override_events", 0) > 0:
        tags.append("manual_override_in_turn")
    if metrics.get("turn_limit_alerts", 0) > 0:
        tags.append("turn_exceeds_limit_alert")
    if "uturn" in m_mods:
        tags.append("uturn")

    return sorted(set(tags))


def summarize_segment_dir(
    seg_dir: str | Path, prefer_rlog: bool = False
) -> dict[str, Any] | None:
    """Extract telemetry summary & tags from a single openpilot segment directory."""
    from openpilot.tools.lib.logreader import LogReader

    seg = Path(seg_dir)
    if not seg.is_dir():
        return None
    name = seg.name
    if "--" not in name:
        return None
    parts = name.rsplit("--", 1)
    if len(parts) != 2 or not parts[1].isdigit():
        return None
    route_id, seg_num = parts[0], int(parts[1])

    order = (
        ("rlog.zst", "qlog.zst", "rlog", "qlog")
        if prefer_rlog
        else ("qlog.zst", "rlog.zst", "qlog", "rlog")
    )
    log_path = None
    for cand in order:
        p = seg / cand
        if p.exists():
            log_path = p
            break
    if log_path is None:
        return None

    files = sorted(f.name for f in seg.iterdir() if f.is_file())

    sw: dict[str, Any] = {
        "git_commit": "",
        "git_branch": "",
        "version": "",
        "dirty": None,
        "device_type": "",
        "car_fingerprint": "",
        "openpilot_longitudinal": None,
        "params": {},
    }

    t_first: float | None = None
    t_last: float | None = None
    prev_cs_t: float | None = None

    max_v_mph = 0.0
    v_sum = 0.0
    v_cnt = 0
    high_speed_s = 0.0
    had_standstill = False
    had_reverse = False
    min_steer = 0.0
    max_steer = 0.0
    lat_active_cnt = 0
    lat_total_cnt = 0
    prev_lat_active = False
    lat_active = False
    turn_override_events = 0
    turn_limit_alerts = 0
    has_lane_change = False
    last_alert = ""

    gps_start: tuple[float, float] | None = None
    gps_end: tuple[float, float] | None = None
    gps_prev: tuple[float, float] | None = None
    dist_m = 0.0

    # key: (type, modifier, street) -> {type, modifier, street, min_dist_m, t_s}
    maneuvers_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    streets_seen: list[str] = []

    for m in LogReader(str(log_path)):
        w = m.which()
        t = m.logMonoTime / 1e9

        if w == "initData":
            id_msg = m.initData
            sw["git_commit"] = str(getattr(id_msg, "gitCommit", "") or "")[:12]
            sw["git_branch"] = str(getattr(id_msg, "gitBranch", "") or "")
            sw["version"] = str(getattr(id_msg, "version", "") or "")
            sw["dirty"] = bool(getattr(id_msg, "dirty", False))
            sw["device_type"] = str(getattr(id_msg, "deviceType", "") or "")
            with contextlib.suppress(AttributeError, KeyError, TypeError):
                for entry in id_msg.params.entries:
                    k = str(entry.key)
                    if k in TRACKED_PARAMS:
                        raw_v = entry.value
                        val = (
                            raw_v.decode("utf-8", errors="replace").strip()
                            if isinstance(raw_v, (bytes, bytearray))
                            else str(raw_v)
                        )
                        sw["params"][k] = val
            continue

        if w == "carParams":
            cp = m.carParams
            sw["car_fingerprint"] = str(getattr(cp, "carFingerprint", "") or "")
            sw["openpilot_longitudinal"] = bool(
                getattr(cp, "openpilotLongitudinalControl", False)
            )
            continue

        if t_first is None and w == "carState":
            t_first = t
        if t_first is not None:
            t_last = t

        if w == "carState":
            cs = m.carState
            v_mph = float(cs.vEgo) * 2.23694
            max_v_mph = max(max_v_mph, v_mph)
            v_sum += v_mph
            v_cnt += 1
            if v_mph < 0.5:
                had_standstill = True
            if str(getattr(cs, "gearShifter", "")) == "reverse":
                had_reverse = True
            if prev_cs_t is not None and 0.0 < (t - prev_cs_t) < 2.0 and v_mph >= 55.0:
                high_speed_s += t - prev_cs_t
            prev_cs_t = t

            ang = float(cs.steeringAngleDeg)
            min_steer = min(min_steer, ang)
            max_steer = max(max_steer, ang)

            if (
                prev_lat_active
                and not lat_active
                and abs(ang) >= 45.0
                and bool(cs.steeringPressed)
            ):
                turn_override_events += 1
            prev_lat_active = lat_active

        elif w == "carControl":
            lat_active = bool(m.carControl.latActive)
            lat_total_cnt += 1
            if lat_active:
                lat_active_cnt += 1

        elif w == "selfdriveState":
            al = (
                str(m.selfdriveState.alertText1)
                + " "
                + str(m.selfdriveState.alertText2)
            ).strip()
            if al != last_alert:
                if "turn exceeds limit" in al.lower():
                    turn_limit_alerts += 1
                if "changing lanes" in al.lower():
                    has_lane_change = True
                last_alert = al

        elif w == "modelV2":
            with contextlib.suppress(AttributeError, TypeError):
                lc = str(m.modelV2.meta.laneChangeState)
                if lc in ("laneChangeStarting", "laneChangeFinishing"):
                    has_lane_change = True

        elif w == "gpsLocationExternal":
            g = m.gpsLocationExternal
            lat, lon = float(g.latitude), float(g.longitude)
            if abs(lat) > 1e-4 and abs(lon) > 1e-4:
                if gps_start is None:
                    gps_start = (lat, lon)
                if gps_prev is not None:
                    step_d = _haversine_m(gps_prev[0], gps_prev[1], lat, lon)
                    if step_d < 200.0:
                        dist_m += step_d
                gps_prev = (lat, lon)
                gps_end = (lat, lon)

        elif w == "navInstruction":
            ni = m.navInstruction
            mtype = str(ni.maneuverType or "").strip()
            mmod = str(ni.maneuverModifier or "").strip()
            street = str(ni.maneuverPrimaryText or "").strip()
            nav_dist = float(ni.maneuverDistance)
            if street and street not in streets_seen:
                streets_seen.append(street)
            if mtype:
                key = (mtype, mmod, street)
                cur = maneuvers_map.get(key)
                if cur is None or (
                    math.isfinite(nav_dist) and nav_dist < cur["min_dist_m"]
                ):
                    maneuvers_map[key] = {
                        "type": mtype,
                        "modifier": mmod,
                        "street": street,
                        "min_dist_m": round(nav_dist, 1)
                        if math.isfinite(nav_dist)
                        else 999.0,
                        "t_s": round(t - (t_first or t), 1),
                    }

    duration_s = (
        round((t_last - t_first), 1)
        if (t_first is not None and t_last is not None and t_last >= t_first)
        else 0.0
    )
    maneuvers = sorted(maneuvers_map.values(), key=lambda x: x["t_s"])

    metrics = {
        "duration_s": duration_s,
        "distance_m": round(dist_m, 1),
        "max_v_mph": round(max_v_mph, 1),
        "mean_v_mph": round(v_sum / max(1, v_cnt), 1),
        "high_speed_s": round(high_speed_s, 1),
        "min_steer_deg": round(min_steer, 1),
        "max_steer_deg": round(max_steer, 1),
        "lat_active_pct": round(100.0 * lat_active_cnt / max(1, lat_total_cnt), 1),
        "had_standstill": had_standstill,
        "had_reverse": had_reverse,
        "has_lane_change": has_lane_change,
        "turn_override_events": turn_override_events,
        "turn_limit_alerts": turn_limit_alerts,
        "streets": streets_seen,
        "maneuvers": maneuvers,
    }
    tags = classify_segment_metrics(metrics)

    return {
        "segment_id": name,
        "route_id": route_id,
        "segment": seg_num,
        "log_file": log_path.name,
        "files": files,
        "mtime": int(os.path.getmtime(log_path)),
        "software": sw,
        "location": {
            "start_lat": round(gps_start[0], 6) if gps_start else None,
            "start_lon": round(gps_start[1], 6) if gps_start else None,
            "end_lat": round(gps_end[0], 6) if gps_end else None,
            "end_lon": round(gps_end[1], 6) if gps_end else None,
        },
        "metrics": metrics,
        "tags": tags,
    }
