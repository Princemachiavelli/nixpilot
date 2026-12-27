#!/usr/bin/env python3
"""Deep offline analyzer for openpilot drive rlogs, qlogs, segments, and routes.

Subcommands:
  summary     Comprehensive telemetry, timing/RT, Panda/CAN, controls, alerts, and nav summary.
  events      Chronological timeline of state transitions, alerts, disengagements, faults, and errors.
  topics      Message counts, effective Hz, and inter-arrival dt (p50/p95/p99/max) per cereal topic.
  timeseries  Sample dotted cereal fields over an optional time window (table, CSV, or JSONL).
  can         Analyze raw `can` / `sendcan` traffic by bus & hex address, rate, gaps, and payloads.
  compare     Side-by-side comparison of two routes, segments, or saved JSON summaries.
  pull        Moving-vehicle-safe segment/log puller from a comma device over SSH (or list routes).
"""

from __future__ import annotations

import argparse
import bz2
import contextlib
import csv
import json
import math
import os
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

MPS_TO_MPH = 2.2369362920544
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
    "JetlinkLink",
    "AlphaLongitudinalEnabled",
    "NavigationEnabled",
)


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return float(s[0])
    pos = (len(s) - 1) * q
    lo = math.floor(pos)
    hi = min(len(s) - 1, lo + 1)
    frac = pos - lo
    return float(s[lo] * (1.0 - frac) + s[hi] * frac)


def _stats(values: list[float], digits: int = 2) -> dict[str, Any]:
    if not values:
        return {
            "count": 0,
            "min": None,
            "mean": None,
            "p50": None,
            "p95": None,
            "p99": None,
            "max": None,
        }
    return {
        "count": len(values),
        "min": round(min(values), digits),
        "mean": round(statistics.fmean(values), digits),
        "p50": round(_percentile(values, 0.50) or 0.0, digits),
        "p95": round(_percentile(values, 0.95) or 0.0, digits),
        "p99": round(_percentile(values, 0.99) or 0.0, digits),
        "max": round(max(values), digits),
    }


def _load_log_capnp(schema_dir: str | None = None):
    """Load openpilot `log.capnp` schema without requiring a full openpilot build."""
    candidates: list[Path] = []
    if schema_dir:
        candidates.append(Path(schema_dir))
    env_dir = os.environ.get("NIXPILOT_CAPNP_SCHEMA_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))

    for base in candidates:
        cereal_dir = base / "openpilot" / "cereal"
        car_dir = base / "opendbc_repo" / "opendbc" / "car"
        if not cereal_dir.is_dir():
            cereal_dir = base
        if not car_dir.is_dir():
            car_dir = base / "opendbc" / "car"
        log_file = cereal_dir / "log.capnp"
        if log_file.is_file():
            import capnp

            capnp.remove_import_hook()
            imports = [str(cereal_dir)]
            if car_dir.is_dir():
                imports.insert(0, str(car_dir))
            return capnp.load(str(log_file), imports=imports)

    try:
        from openpilot.cereal import log as log_capnp

        return log_capnp
    except ImportError:
        pass
    try:
        from cereal import log as log_capnp

        return log_capnp
    except ImportError:
        pass

    # Sibling workspace fallback (../openpilot + ../opendbc)
    repo_parent = Path(__file__).resolve().parents[3]
    sib_cereal = repo_parent / "openpilot" / "openpilot" / "cereal"
    sib_car = repo_parent / "opendbc" / "opendbc" / "car"
    if (sib_cereal / "log.capnp").is_file() and (sib_car / "car.capnp").is_file():
        import capnp

        capnp.remove_import_hook()
        return capnp.load(
            str(sib_cereal / "log.capnp"), imports=[str(sib_car), str(sib_cereal)]
        )

    raise RuntimeError(
        "Unable to locate cereal log.capnp schema. Run via `nix run .#drive-analyze`, "
        "pass `--schema-dir`, or set `NIXPILOT_CAPNP_SCHEMA_DIR` / `PYTHONPATH`."
    )


def _seg_sort_key(path: Path) -> tuple[str, int, str]:
    name = path.parent.name if path.is_file() else path.name
    if "--" in name:
        head, tail = name.rsplit("--", 1)
        if tail.isdigit():
            return (head, int(tail), str(path))
    if name.isdigit():
        return (
            path.parent.parent.name if path.is_file() else path.parent.name,
            int(name),
            str(path),
        )
    return (name, 0, str(path))


def resolve_log_files(
    targets: list[str],
    *,
    prefer_qlog: bool = False,
    route_filter: str | None = None,
) -> list[Path]:
    """Expand files, segment directories, or route/realdata directories into sorted log files."""
    order = (
        ("qlog.zst", "qlog.bz2", "qlog", "rlog.zst", "rlog.bz2", "rlog")
        if prefer_qlog
        else ("rlog.zst", "rlog.bz2", "rlog", "qlog.zst", "qlog.bz2", "qlog")
    )

    def _pick_in_dir(d: Path) -> Path | None:
        for cand in order:
            p = d / cand
            if p.is_file():
                return p
        return None

    found: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        rp = p.resolve()
        if rp not in seen:
            seen.add(rp)
            found.append(p)

    for raw in targets:
        p = Path(raw)
        if not p.exists():
            raise FileNotFoundError(f"Path not found: {p}")
        if p.is_file():
            _add(p)
            continue
        direct = _pick_in_dir(p)
        if direct is not None:
            _add(direct)
            continue
        # Walk immediate or nested segment subdirectories (handles both realdata/ and R2 raw/<dongle>/<route>/<seg>/)
        children = sorted(
            (c for c in p.iterdir() if c.is_dir()),
            key=_seg_sort_key,
        )
        matched_any = False
        for c in children:
            if route_filter and not c.name.startswith(route_filter):
                continue
            picked = _pick_in_dir(c)
            if picked is not None:
                _add(picked)
                matched_any = True
        if not matched_any:
            for c in sorted(p.rglob("*")):
                if c.is_dir():
                    if route_filter and route_filter not in str(c):
                        continue
                    picked = _pick_in_dir(c)
                    if picked is not None:
                        _add(picked)

    found.sort(key=_seg_sort_key)
    return found


def _read_raw_log_bytes(log_path: Path) -> bytes:
    suffix = log_path.suffix.lower()
    if suffix == ".zst":
        import zstandard as zstd

        dctx = zstd.ZstdDecompressor()
        with log_path.open("rb") as f:
            return dctx.stream_reader(f).read()
    if suffix == ".bz2":
        with bz2.open(log_path, "rb") as f:
            return f.read()
    return log_path.read_bytes()


def iter_log_events(
    log_path: Path,
    log_capnp: Any,
    *,
    warnings: list[str] | None = None,
) -> Iterator[Any]:
    """Yield Cap'n Proto Event structs from a single log file, tolerating truncated tails."""
    import capnp

    raw = _read_raw_log_bytes(log_path)
    try:
        yield from log_capnp.Event.read_multiple_bytes(
            raw, traversal_limit_in_words=2**62
        )
    except capnp.KjException as exc:
        if warnings is not None:
            warnings.append(f"{log_path.name}: truncated or malformed tail ({exc})")


def _safe_which(ev: Any) -> str | None:
    try:
        return str(ev.which())
    except Exception:  # noqa: BLE001
        return None


def _safe_getattr(obj: Any, attr: str, default: Any = None) -> Any:
    try:
        return getattr(obj, attr)
    except Exception:  # noqa: BLE001
        return default


def _resolve_field_path(msg: Any, path_parts: list[str]) -> Any:
    cur = msg
    for part in path_parts:
        if cur is None:
            return None
        if part.isdigit():
            idx = int(part)
            try:
                cur = cur[idx]
            except (IndexError, TypeError, KeyError):
                return None
        else:
            cur = _safe_getattr(cur, part, None)
    if cur is None:
        return None
    if isinstance(cur, (bool, int, float, str)):
        return cur
    if isinstance(cur, (bytes, bytearray)):
        return cur.hex()
    try:
        return str(cur)
    except Exception:  # noqa: BLE001
        return None


def _in_window(rel_s: float, start_s: float | None, end_s: float | None) -> bool:
    if start_s is not None and rel_s < start_s:
        return False
    return not (end_s is not None and rel_s > end_s)


def analyze_summary(
    log_files: list[Path],
    log_capnp: Any,
    *,
    start_s: float | None = None,
    end_s: float | None = None,
) -> dict[str, Any]:
    """Compute a comprehensive diagnostic summary across one or more log files."""
    warnings: list[str] = []
    sw: dict[str, Any] = {
        "git_commit": "",
        "git_branch": "",
        "version": "",
        "dirty": None,
        "device_type": "",
        "dongle_id": "",
        "params": {},
    }
    car: dict[str, Any] = {
        "car_fingerprint": "",
        "openpilot_longitudinal": None,
        "pcm_cruise": None,
        "flags": None,
        "steer_ratio": None,
        "steer_actuator_delay": None,
        "safety_configs": [],
    }

    t_origin: float | None = None
    t_first: float | None = None
    t_last: float | None = None
    prev_cs_t: float | None = None

    # Driving & controls metrics
    speeds_mph: list[float] = []
    standstill_s = 0.0
    high_speed_s = 0.0
    min_steer = 0.0
    max_steer = 0.0
    steer_abs: list[float] = []
    can_timeout_cnt = 0
    can_invalid_cnt = 0
    car_state_cnt = 0
    steer_fault_perm_cnt = 0
    steer_fault_temp_cnt = 0
    steering_pressed_cnt = 0
    gas_pressed_cnt = 0
    brake_pressed_cnt = 0
    cruise_avail_cnt = 0
    cruise_enabled_cnt = 0
    had_reverse = False

    cc_total = 0
    lat_active_cnt = 0
    long_active_cnt = 0
    cc_enabled_cnt = 0
    act_steer_deg: list[float] = []
    act_curv: list[float] = []
    act_accel: list[float] = []
    act_torque: list[float] = []

    # Timing & camera metrics
    cam_topics = (
        "narrowRoadCameraState",
        "roadCameraState",
        "wideRoadCameraState",
        "cabinCameraState",
        "driverCameraState",
    )
    cam_counts: Counter[str] = Counter()
    cam_drops: Counter[str] = Counter()
    cam_last_fid: dict[str, int | None] = {}

    model_exec_ms: list[float] = []
    model_drop_pct: list[float] = []
    dm_exec_ms: list[float] = []
    dm_face_cnt = 0
    dm_total_cnt = 0
    dm_awareness_min: float | None = None
    dm_distracted_cnt = 0

    # Device health
    gpu_pct: list[float] = []
    mem_pct: list[float] = []
    power_w: list[float] = []
    cpu_temp_max: list[float] = []
    gpu_temp_max: list[float] = []
    free_space_min: float | None = None
    thermal_statuses: Counter[str] = Counter()
    network_types: Counter[str] = Counter()

    # Panda & CAN safety
    panda_cnt = 0
    panda_controls_allowed_cnt = 0
    panda_types: set[str] = set()
    panda_safety_models: Counter[str] = Counter()
    panda_safety_params: set[int] = set()
    panda_tx_blocked_max = 0
    panda_rx_invalid_max = 0
    panda_spi_err_max = 0
    panda_fault_statuses: Counter[str] = Counter()
    panda_faults_seen: set[str] = set()
    panda_voltages: list[float] = []
    can_bus_errors: dict[str, dict[str, int]] = {
        f"can{i}": {
            "bus_off_events": 0,
            "err_passive_events": 0,
            "max_rx_err": 0,
            "max_tx_err": 0,
        }
        for i in range(3)
    }

    # Events, alerts, errors
    state_counts: Counter[str] = Counter()
    state_transitions: list[dict[str, Any]] = []
    last_sd_state: str | None = None
    alerts: Counter[str] = Counter()
    alert_timeline: list[dict[str, Any]] = []
    last_alert = ""
    onroad_event_counts: Counter[str] = Counter()
    error_log_messages: list[dict[str, Any]] = []

    # Calibration, GPS, Nav, custom nixpilot topics
    cal_status: str | None = None
    cal_perc: int | None = None
    cal_rpy: list[float] | None = None
    gps_start: tuple[float, float] | None = None
    gps_end: tuple[float, float] | None = None
    gps_prev: tuple[float, float] | None = None
    dist_m = 0.0
    streets_seen: list[str] = []
    maneuvers_seen: dict[tuple[str, str, str], dict[str, Any]] = {}
    mapd_cnt = 0
    mapd_tile_loaded_cnt = 0
    vasm_cnt = 0
    vision_signs_cnt = 0
    vision_signs_valid_cnt = 0
    vision_speeds_seen: Counter[float] = Counter()

    topic_counts: Counter[str] = Counter()
    segment_summaries: list[dict[str, Any]] = []

    for log_path in log_files:
        seg_events = 0
        seg_t0: float | None = None
        seg_t1: float | None = None
        for ev in iter_log_events(log_path, log_capnp, warnings=warnings):
            w = _safe_which(ev)
            if not w:
                continue
            t = ev.logMonoTime / 1e9
            seg_events += 1
            if w not in ("initData", "carParams") and t > 0:
                if t_origin is None:
                    t_origin = t
                if seg_t0 is None:
                    seg_t0 = t
                seg_t1 = t

            # Always capture initData & carParams even before time window starts
            if w == "initData":
                id_msg = ev.initData
                if not sw["git_commit"]:
                    sw["git_commit"] = str(
                        _safe_getattr(id_msg, "gitCommit", "") or ""
                    )[:12]
                    sw["git_branch"] = str(_safe_getattr(id_msg, "gitBranch", "") or "")
                    sw["version"] = str(_safe_getattr(id_msg, "version", "") or "")
                    sw["dirty"] = bool(_safe_getattr(id_msg, "dirty", False))
                    sw["device_type"] = str(
                        _safe_getattr(id_msg, "deviceType", "") or ""
                    )
                    sw["dongle_id"] = str(_safe_getattr(id_msg, "dongleId", "") or "")
                with contextlib.suppress(Exception):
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
                topic_counts[w] += 1
                continue

            if w == "carParams":
                cp = ev.carParams
                if not car["car_fingerprint"]:
                    car["car_fingerprint"] = str(
                        _safe_getattr(cp, "carFingerprint", "") or ""
                    )
                    car["openpilot_longitudinal"] = bool(
                        _safe_getattr(cp, "openpilotLongitudinalControl", False)
                    )
                    car["pcm_cruise"] = bool(_safe_getattr(cp, "pcmCruise", False))
                    flags = _safe_getattr(cp, "flags", None)
                    car["flags"] = f"0x{int(flags):x}" if flags is not None else None
                    sr = _safe_getattr(cp, "steerRatio", None)
                    if sr is not None:
                        car["steer_ratio"] = round(float(sr), 3)
                    sad = _safe_getattr(cp, "steerActuatorDelay", None)
                    if sad is not None:
                        car["steer_actuator_delay"] = round(float(sad), 3)
                    with contextlib.suppress(Exception):
                        car["safety_configs"] = [
                            {
                                "safety_model": str(sc.safetyModel),
                                "safety_param": int(sc.safetyParam),
                            }
                            for sc in cp.safetyConfigs
                        ]
                topic_counts[w] += 1
                continue

            rel_s = (t - t_origin) if t_origin is not None else 0.0
            if not _in_window(rel_s, start_s, end_s):
                continue

            if t_first is None:
                t_first = t
            t_last = t
            topic_counts[w] += 1

            if w == "carState":
                cs = ev.carState
                car_state_cnt += 1
                v_mph = float(cs.vEgo) * MPS_TO_MPH
                speeds_mph.append(v_mph)
                if prev_cs_t is not None and 0.0 < (t - prev_cs_t) < 2.0:
                    dt = t - prev_cs_t
                    if v_mph < 0.5:
                        standstill_s += dt
                    if v_mph >= 55.0:
                        high_speed_s += dt
                prev_cs_t = t

                ang = float(cs.steeringAngleDeg)
                min_steer = min(min_steer, ang)
                max_steer = max(max_steer, ang)
                steer_abs.append(abs(ang))

                if bool(_safe_getattr(cs, "canTimeout", False)):
                    can_timeout_cnt += 1
                if not bool(_safe_getattr(cs, "canValid", True)):
                    can_invalid_cnt += 1
                if bool(_safe_getattr(cs, "steerFaultPermanent", False)):
                    steer_fault_perm_cnt += 1
                if bool(_safe_getattr(cs, "steerFaultTemporary", False)):
                    steer_fault_temp_cnt += 1
                if bool(_safe_getattr(cs, "steeringPressed", False)):
                    steering_pressed_cnt += 1
                if bool(_safe_getattr(cs, "gasPressed", False)):
                    gas_pressed_cnt += 1
                if bool(_safe_getattr(cs, "brakePressed", False)):
                    brake_pressed_cnt += 1
                if str(_safe_getattr(cs, "gearShifter", "")) == "reverse":
                    had_reverse = True
                cruise = _safe_getattr(cs, "cruiseState", None)
                if cruise is not None:
                    if bool(_safe_getattr(cruise, "available", False)):
                        cruise_avail_cnt += 1
                    if bool(_safe_getattr(cruise, "enabled", False)):
                        cruise_enabled_cnt += 1

            elif w == "carControl":
                cc = ev.carControl
                cc_total += 1
                if bool(_safe_getattr(cc, "enabled", False)):
                    cc_enabled_cnt += 1
                if bool(_safe_getattr(cc, "latActive", False)):
                    lat_active_cnt += 1
                if bool(_safe_getattr(cc, "longActive", False)):
                    long_active_cnt += 1
                act = _safe_getattr(cc, "actuators", None)
                if act is not None:
                    sd = _safe_getattr(act, "steeringAngleDeg", None)
                    if sd is not None and math.isfinite(float(sd)):
                        act_steer_deg.append(float(sd))
                    cv = _safe_getattr(act, "curvature", None)
                    if cv is not None and math.isfinite(float(cv)):
                        act_curv.append(float(cv))
                    ac = _safe_getattr(act, "accel", None)
                    if ac is not None and math.isfinite(float(ac)):
                        act_accel.append(float(ac))
                    tq = _safe_getattr(act, "torque", None)
                    if tq is not None and math.isfinite(float(tq)):
                        act_torque.append(float(tq))

            elif w in cam_topics:
                cam = getattr(ev, w)
                cam_counts[w] += 1
                fid = int(_safe_getattr(cam, "frameId", 0))
                prev_fid = cam_last_fid.get(w)
                if prev_fid is not None and fid > prev_fid + 1:
                    cam_drops[w] += fid - prev_fid - 1
                cam_last_fid[w] = fid

            elif w == "modelV2":
                m2 = ev.modelV2
                et = _safe_getattr(m2, "modelExecutionTime", None)
                if et is not None and float(et) > 0:
                    model_exec_ms.append(float(et) * 1000.0)
                fdp = _safe_getattr(m2, "frameDropPerc", None)
                if fdp is not None and math.isfinite(float(fdp)):
                    model_drop_pct.append(float(fdp))

            elif w == "driverStateV2":
                ds2 = ev.driverStateV2
                et = _safe_getattr(ds2, "modelExecutionTime", None)
                if et is not None and float(et) > 0:
                    dm_exec_ms.append(float(et) * 1000.0)

            elif w == "driverMonitoringState":
                dms = ev.driverMonitoringState
                dm_total_cnt += 1
                if bool(_safe_getattr(dms, "faceDetected", False)):
                    dm_face_cnt += 1
                aw = _safe_getattr(dms, "awarenessStatus", None)
                if aw is not None and math.isfinite(float(aw)):
                    dm_awareness_min = (
                        float(aw)
                        if dm_awareness_min is None
                        else min(dm_awareness_min, float(aw))
                    )
                if bool(_safe_getattr(dms, "isDistracted", False)):
                    dm_distracted_cnt += 1

            elif w == "deviceState":
                ds = ev.deviceState
                gpu = _safe_getattr(ds, "gpuUsagePercent", None)
                if gpu is not None:
                    gpu_pct.append(float(gpu))
                mem = _safe_getattr(ds, "memoryUsagePercent", None)
                if mem is not None:
                    mem_pct.append(float(mem))
                pw = _safe_getattr(ds, "powerDrawW", None)
                if pw is not None and float(pw) > 0:
                    power_w.append(float(pw))
                ct = _safe_getattr(ds, "cpuTempC", None)
                if ct:
                    cpu_temp_max.append(max(float(x) for x in ct))
                gt = _safe_getattr(ds, "gpuTempC", None)
                if gt:
                    gpu_temp_max.append(max(float(x) for x in gt))
                fs = _safe_getattr(ds, "freeSpacePercent", None)
                if fs is not None and float(fs) > 0:
                    free_space_min = (
                        float(fs)
                        if free_space_min is None
                        else min(free_space_min, float(fs))
                    )
                ts = _safe_getattr(ds, "thermalStatus", None)
                if ts is not None:
                    thermal_statuses[str(ts)] += 1
                nt = _safe_getattr(ds, "networkType", None)
                if nt is not None:
                    network_types[str(nt)] += 1

            elif w == "pandaStates":
                pss = ev.pandaStates
                if pss:
                    ps = pss[0]
                    panda_cnt += 1
                    panda_types.add(str(_safe_getattr(ps, "pandaType", "unknown")))
                    panda_safety_models[
                        str(_safe_getattr(ps, "safetyModel", "unknown"))
                    ] += 1
                    sp = _safe_getattr(ps, "safetyParam", None)
                    if sp is not None:
                        panda_safety_params.add(int(sp))
                    if bool(_safe_getattr(ps, "controlsAllowed", False)):
                        panda_controls_allowed_cnt += 1
                    panda_tx_blocked_max = max(
                        panda_tx_blocked_max,
                        int(_safe_getattr(ps, "safetyTxBlocked", 0) or 0),
                    )
                    rx_inv = _safe_getattr(ps, "safetyRxInvalid", None)
                    if rx_inv is None:
                        rx_inv = _safe_getattr(ps, "safetyRxChecksInvalid", 0)
                    panda_rx_invalid_max = max(panda_rx_invalid_max, int(rx_inv or 0))
                    panda_spi_err_max = max(
                        panda_spi_err_max,
                        int(_safe_getattr(ps, "spiErrorCount", 0) or 0),
                    )
                    panda_fault_statuses[
                        str(_safe_getattr(ps, "faultStatus", "none"))
                    ] += 1
                    with contextlib.suppress(Exception):
                        for flt in ps.faults:
                            panda_faults_seen.add(str(flt))
                    volt = _safe_getattr(ps, "voltage", None)
                    if volt is not None and float(volt) > 0:
                        panda_voltages.append(float(volt) / 1000.0)
                    for i, attr in enumerate(("canState0", "canState1", "canState2")):
                        cstate = _safe_getattr(ps, attr, None)
                        if cstate is not None:
                            rec = can_bus_errors[f"can{i}"]
                            if bool(_safe_getattr(cstate, "busOff", False)):
                                rec["bus_off_events"] += 1
                            if bool(_safe_getattr(cstate, "errorPassive", False)):
                                rec["err_passive_events"] += 1
                            rec["max_rx_err"] = max(
                                rec["max_rx_err"],
                                int(_safe_getattr(cstate, "receiveErrorCnt", 0) or 0),
                            )
                            rec["max_tx_err"] = max(
                                rec["max_tx_err"],
                                int(_safe_getattr(cstate, "transmitErrorCnt", 0) or 0),
                            )

            elif w == "selfdriveState":
                ss = ev.selfdriveState
                st = str(_safe_getattr(ss, "state", ""))
                state_counts[st] += 1
                if st != last_sd_state:
                    state_transitions.append(
                        {"t_s": round(rel_s, 2), "from": last_sd_state, "to": st}
                    )
                    last_sd_state = st
                a1 = str(_safe_getattr(ss, "alertText1", "") or "").strip()
                a2 = str(_safe_getattr(ss, "alertText2", "") or "").strip()
                alert_str = f"{a1} | {a2}".strip(" |")
                if alert_str:
                    alerts[alert_str] += 1
                if alert_str != last_alert:
                    if alert_str:
                        alert_timeline.append(
                            {
                                "t_s": round(rel_s, 2),
                                "status": str(_safe_getattr(ss, "alertStatus", "")),
                                "text": alert_str,
                            }
                        )
                    last_alert = alert_str

            elif w == "onroadEvents":
                with contextlib.suppress(Exception):
                    for oe in ev.onroadEvents:
                        onroad_event_counts[str(oe.name)] += 1

            elif w == "errorLogMessage":
                msg_txt = str(_safe_getattr(ev, "errorLogMessage", "") or "").strip()
                if msg_txt and len(error_log_messages) < 50:
                    error_log_messages.append(
                        {"t_s": round(rel_s, 2), "message": msg_txt[:300]}
                    )

            elif w == "liveCalibration":
                lc = ev.liveCalibration
                cal_status = str(_safe_getattr(lc, "calStatus", ""))
                cal_perc = int(_safe_getattr(lc, "calPerc", 0) or 0)
                rpy = _safe_getattr(lc, "rpyCalib", None)
                if rpy:
                    cal_rpy = [round(math.degrees(float(x)), 3) for x in rpy]

            elif w == "gpsLocationExternal":
                g = ev.gpsLocationExternal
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
                ni = ev.navInstruction
                mtype = str(_safe_getattr(ni, "maneuverType", "") or "").strip()
                mmod = str(_safe_getattr(ni, "maneuverModifier", "") or "").strip()
                street = str(_safe_getattr(ni, "maneuverPrimaryText", "") or "").strip()
                nav_dist = float(_safe_getattr(ni, "maneuverDistance", 999.0) or 999.0)
                if street and street not in streets_seen:
                    streets_seen.append(street)
                if mtype:
                    key = (mtype, mmod, street)
                    cur = maneuvers_seen.get(key)
                    if cur is None or (
                        math.isfinite(nav_dist) and nav_dist < cur["min_dist_m"]
                    ):
                        maneuvers_seen[key] = {
                            "type": mtype,
                            "modifier": mmod,
                            "street": street,
                            "min_dist_m": round(nav_dist, 1)
                            if math.isfinite(nav_dist)
                            else 999.0,
                            "t_s": round(rel_s, 1),
                        }

            elif w == "mapdOut":
                mapd_cnt += 1
                if bool(_safe_getattr(ev.mapdOut, "tileLoaded", False)):
                    mapd_tile_loaded_cnt += 1

            elif w == "nixpilotVasmState":
                vasm_cnt += 1

            elif w == "nixpilotVisionSigns":
                vs = ev.nixpilotVisionSigns
                vision_signs_cnt += 1
                if bool(_safe_getattr(vs, "speedLimitValid", False)):
                    vision_signs_valid_cnt += 1
                    mps = float(_safe_getattr(vs, "speedLimitMps", 0.0) or 0.0)
                    if mps > 0:
                        vision_speeds_seen[round(mps * MPS_TO_MPH, 0)] += 1

        seg_dur = (
            round(seg_t1 - seg_t0, 2)
            if (seg_t0 is not None and seg_t1 is not None and seg_t1 >= seg_t0)
            else 0.0
        )
        segment_summaries.append(
            {
                "file": str(log_path),
                "events": seg_events,
                "duration_s": seg_dur,
            }
        )

    duration_s = (
        round(t_last - t_first, 2)
        if (t_first is not None and t_last is not None and t_last >= t_first)
        else 0.0
    )
    dur_safe = max(duration_s, 1e-6)

    # Anomaly detection (fast operator triage)
    anomalies: list[str] = []
    for cam, drops in cam_drops.items():
        if drops > 0:
            anomalies.append(f"camera drops on {cam}: {drops}")
    if can_timeout_cnt > 0:
        anomalies.append(f"carState.canTimeout occurred {can_timeout_cnt} ticks")
    if can_invalid_cnt > 0:
        anomalies.append(f"carState.canValid=False on {can_invalid_cnt} ticks")
    if steer_fault_perm_cnt > 0:
        anomalies.append(f"steerFaultPermanent on {steer_fault_perm_cnt} ticks")
    if steer_fault_temp_cnt > 0:
        anomalies.append(f"steerFaultTemporary on {steer_fault_temp_cnt} ticks")
    if panda_tx_blocked_max > 0:
        anomalies.append(f"panda safetyTxBlocked max={panda_tx_blocked_max}")
    if panda_rx_invalid_max > 0:
        anomalies.append(f"panda safetyRxInvalid max={panda_rx_invalid_max}")
    if panda_spi_err_max > 0:
        anomalies.append(f"panda spiErrorCount max={panda_spi_err_max}")
    if panda_faults_seen:
        anomalies.append(f"panda faults seen: {sorted(panda_faults_seen)}")
    for bus, bstat in can_bus_errors.items():
        if bstat["bus_off_events"] > 0:
            anomalies.append(f"{bus} busOff events={bstat['bus_off_events']}")
        if bstat["err_passive_events"] > 0:
            anomalies.append(f"{bus} errorPassive events={bstat['err_passive_events']}")
    if error_log_messages:
        anomalies.append(f"errorLogMessage count={len(error_log_messages)}")
    m2_p99 = _percentile(model_exec_ms, 0.99)
    if m2_p99 is not None and m2_p99 > 45.0:
        anomalies.append(f"modelV2 execution p99={m2_p99:.1f}ms (>45ms budget)")
    if mem_pct and max(mem_pct) >= 85.0:
        anomalies.append(f"high device memory usage peak={max(mem_pct):.1f}%")
    if warnings:
        anomalies.extend(warnings)

    cameras_summary = {
        cam: {
            "frames": cam_counts[cam],
            "hz": round(cam_counts[cam] / dur_safe, 2),
            "drops": cam_drops[cam],
        }
        for cam in cam_topics
        if cam_counts[cam] > 0
    }

    return {
        "files": segment_summaries,
        "window": {"start_s": start_s, "end_s": end_s},
        "duration_s": duration_s,
        "distance_m": round(dist_m, 1),
        "software": sw,
        "car": car,
        "driving": {
            "speed_mph": _stats(speeds_mph, 1),
            "standstill_s": round(standstill_s, 1),
            "high_speed_s": round(high_speed_s, 1),
            "had_reverse": had_reverse,
            "min_steer_deg": round(min_steer, 2),
            "max_steer_deg": round(max_steer, 2),
            "abs_steer_deg": _stats(steer_abs, 2),
            "car_state_ticks": car_state_cnt,
            "cruise_avail_pct": round(
                100.0 * cruise_avail_cnt / max(1, car_state_cnt), 1
            ),
            "cruise_enabled_pct": round(
                100.0 * cruise_enabled_cnt / max(1, car_state_cnt), 1
            ),
            "steering_pressed_ticks": steering_pressed_cnt,
            "gas_pressed_ticks": gas_pressed_cnt,
            "brake_pressed_ticks": brake_pressed_cnt,
            "can_timeout_ticks": can_timeout_cnt,
            "can_invalid_ticks": can_invalid_cnt,
            "steer_fault_permanent_ticks": steer_fault_perm_cnt,
            "steer_fault_temporary_ticks": steer_fault_temp_cnt,
        },
        "controls": {
            "car_control_ticks": cc_total,
            "enabled_pct": round(100.0 * cc_enabled_cnt / max(1, cc_total), 1),
            "lat_active_pct": round(100.0 * lat_active_cnt / max(1, cc_total), 1),
            "long_active_pct": round(100.0 * long_active_cnt / max(1, cc_total), 1),
            "actuator_steer_deg": _stats(act_steer_deg, 2),
            "actuator_curvature": _stats(act_curv, 5),
            "actuator_accel": _stats(act_accel, 3),
            "actuator_torque": _stats(act_torque, 3),
            "calibration": {
                "status": cal_status,
                "percent": cal_perc,
                "rpy_deg": cal_rpy,
            },
        },
        "timing": {
            "cameras": cameras_summary,
            "modelV2": {
                "hz": round(topic_counts["modelV2"] / dur_safe, 2),
                "exec_ms": _stats(model_exec_ms, 2),
                "frame_drop_pct_max": round(max(model_drop_pct), 2)
                if model_drop_pct
                else None,
            },
            "driverStateV2": {
                "hz": round(topic_counts["driverStateV2"] / dur_safe, 2),
                "exec_ms": _stats(dm_exec_ms, 2),
            },
            "driverMonitoring": {
                "samples": dm_total_cnt,
                "face_detected_pct": round(
                    100.0 * dm_face_cnt / max(1, dm_total_cnt), 1
                )
                if dm_total_cnt
                else None,
                "awareness_min": round(dm_awareness_min, 3)
                if dm_awareness_min is not None
                else None,
                "distracted_ticks": dm_distracted_cnt,
            },
            "topic_hz": {
                k: round(topic_counts[k] / dur_safe, 2)
                for k in (
                    "carState",
                    "carControl",
                    "controlsState",
                    "selfdriveState",
                    "longitudinalPlan",
                    "radarState",
                    "pandaStates",
                    "can",
                    "sendcan",
                )
                if topic_counts[k] > 0
            },
        },
        "device": {
            "gpu_pct": _stats(gpu_pct, 1),
            "mem_pct": _stats(mem_pct, 1),
            "power_w": _stats(power_w, 2),
            "cpu_temp_max_c": _stats(cpu_temp_max, 1),
            "gpu_temp_max_c": _stats(gpu_temp_max, 1),
            "free_space_min_pct": round(free_space_min, 1)
            if free_space_min is not None
            else None,
            "thermal_statuses": dict(thermal_statuses),
            "network_types": dict(network_types),
        },
        "panda": {
            "samples": panda_cnt,
            "types": sorted(panda_types),
            "safety_models": dict(panda_safety_models),
            "safety_params_hex": [f"0x{p:x}" for p in sorted(panda_safety_params)],
            "controls_allowed_pct": round(
                100.0 * panda_controls_allowed_cnt / max(1, panda_cnt), 1
            )
            if panda_cnt
            else None,
            "tx_blocked_max": panda_tx_blocked_max,
            "rx_invalid_max": panda_rx_invalid_max,
            "spi_error_max": panda_spi_err_max,
            "fault_statuses": dict(panda_fault_statuses),
            "faults_seen": sorted(panda_faults_seen),
            "voltage_v": _stats(panda_voltages, 2),
            "can_buses": can_bus_errors,
        },
        "events": {
            "selfdrive_states": dict(state_counts),
            "state_transitions": state_transitions[:80],
            "alerts": dict(alerts.most_common(30)),
            "alert_timeline": alert_timeline[:80],
            "onroad_events": dict(onroad_event_counts.most_common(40)),
            "error_log_messages": error_log_messages,
        },
        "navigation_and_features": {
            "gps_start": list(gps_start) if gps_start else None,
            "gps_end": list(gps_end) if gps_end else None,
            "streets": streets_seen,
            "maneuvers": sorted(maneuvers_seen.values(), key=lambda x: x["t_s"]),
            "mapd_msgs": mapd_cnt,
            "mapd_tile_loaded_pct": round(100.0 * mapd_tile_loaded_cnt / mapd_cnt, 1)
            if mapd_cnt
            else None,
            "vasm_msgs": vasm_cnt,
            "vision_signs_msgs": vision_signs_cnt,
            "vision_signs_valid_msgs": vision_signs_valid_cnt,
            "vision_speeds_mph": {
                str(int(k)): v for k, v in vision_speeds_seen.most_common(10)
            },
        },
        "anomalies": anomalies,
    }


def _print_summary(data: dict[str, Any]) -> None:
    sw = data["software"]
    car = data["car"]
    drv = data["driving"]
    ctl = data["controls"]
    tm = data["timing"]
    dev = data["device"]
    pnd = data["panda"]
    evs = data["events"]
    nav = data["navigation_and_features"]

    print(
        f"=== DRIVE SUMMARY ({len(data['files'])} log file(s), "
        f"duration={data['duration_s']:.1f}s, distance={data['distance_m'] / 1609.344:.2f} mi / {data['distance_m']:.0f} m) ==="
    )
    print(
        f"software: version={sw['version'] or '?'} commit={sw['git_commit'] or '?'} "
        f"branch={sw['git_branch'] or '?'} dirty={sw['dirty']} device={sw['device_type'] or '?'}"
    )
    if sw["params"]:
        p_str = " ".join(f"{k}={v}" for k, v in sorted(sw["params"].items()))
        print(f"params:   {p_str}")
    print(
        f"vehicle:  fp={car['car_fingerprint'] or '?'} openpilotLong={car['openpilot_longitudinal']} "
        f"pcmCruise={car['pcm_cruise']} flags={car['flags']} steerRatio={car['steer_ratio']} delay={car['steer_actuator_delay']}"
    )

    spd = drv["speed_mph"]
    print("\n--- DRIVING & CONTROLS ---")
    print(
        f"speed:    max={spd['max']} mph  mean={spd['mean']} mph  p95={spd['p95']} mph  "
        f"standstill={drv['standstill_s']}s  >=55mph={drv['high_speed_s']}s  reverse={drv['had_reverse']}"
    )
    print(
        f"steering: range=[{drv['min_steer_deg']:+.1f}, {drv['max_steer_deg']:+.1f}] deg  "
        f"p99|ang|={drv['abs_steer_deg']['p99']} deg  "
        f"overrides(steer/gas/brake)={drv['steering_pressed_ticks']}/{drv['gas_pressed_ticks']}/{drv['brake_pressed_ticks']}"
    )
    print(
        f"control:  enabled={ctl['enabled_pct']}%  latActive={ctl['lat_active_pct']}%  "
        f"longActive={ctl['long_active_pct']}%  cruiseAvail={drv['cruise_avail_pct']}%  cruiseEn={drv['cruise_enabled_pct']}%"
    )
    if (
        drv["can_timeout_ticks"]
        or drv["can_invalid_ticks"]
        or drv["steer_fault_permanent_ticks"]
        or drv["steer_fault_temporary_ticks"]
    ):
        print(
            f"faults:   canTimeout={drv['can_timeout_ticks']} canInvalid={drv['can_invalid_ticks']} "
            f"steerFaultPerm={drv['steer_fault_permanent_ticks']} steerFaultTemp={drv['steer_fault_temporary_ticks']}"
        )
    cal = ctl["calibration"]
    if cal["status"]:
        print(
            f"calib:    status={cal['status']} ({cal['percent']}%) rpy_deg={cal['rpy_deg']}"
        )

    print("\n--- TIMING, CAMERAS & MODELS ---")
    for cam, cs in tm["cameras"].items():
        print(
            f"  {cam:24s} {cs['frames']:5d} frames ({cs['hz']:5.2f} Hz)  drops={cs['drops']}"
        )
    m2 = tm["modelV2"]
    m2e = m2["exec_ms"]
    print(
        f"  {'modelV2':24s} {m2['hz']:5.2f} Hz  "
        f"exec_ms avg={m2e['mean']} p50={m2e['p50']} p95={m2e['p95']} p99={m2e['p99']} max={m2e['max']}  "
        f"dropPctMax={m2['frame_drop_pct_max']}"
    )
    dm = tm["driverStateV2"]
    dme = dm["exec_ms"]
    print(
        f"  {'driverStateV2':24s} {dm['hz']:5.2f} Hz  "
        f"exec_ms avg={dme['mean']} p50={dme['p50']} p95={dme['p95']} p99={dme['p99']} max={dme['max']}"
    )
    if tm["topic_hz"]:
        hz_line = "  ".join(f"{k}={v}Hz" for k, v in tm["topic_hz"].items())
        print(f"  rates: {hz_line}")

    print("\n--- DEVICE & PANDA HEALTH ---")
    print(
        f"device:   gpu={dev['gpu_pct']['mean']}% (max {dev['gpu_pct']['max']}%)  "
        f"mem={dev['mem_pct']['mean']}% (max {dev['mem_pct']['max']}%)  "
        f"power={dev['power_w']['mean']}W (max {dev['power_w']['max']}W)  "
        f"cpuTempMax={dev['cpu_temp_max_c']['max']}C  gpuTempMax={dev['gpu_temp_max_c']['max']}C  "
        f"freeDiskMin={dev['free_space_min_pct']}%"
    )
    if dev["thermal_statuses"] or dev["network_types"]:
        print(
            f"          thermal={dev['thermal_statuses']}  net={dev['network_types']}"
        )
    if pnd["samples"]:
        print(
            f"panda:    types={pnd['types']} safety={pnd['safety_models']} params={pnd['safety_params_hex']} "
            f"controlsAllowed={pnd['controls_allowed_pct']}%  V=[{pnd['voltage_v']['min']},{pnd['voltage_v']['max']}]V"
        )
        print(
            f"          txBlockedMax={pnd['tx_blocked_max']} rxInvalidMax={pnd['rx_invalid_max']} "
            f"spiErrMax={pnd['spi_error_max']} faultStatus={pnd['fault_statuses']} faults={pnd['faults_seen']}"
        )

    print("\n--- EVENTS & ALERTS ---")
    print(f"states:   {evs['selfdrive_states']}")
    if evs["alerts"]:
        print("alerts:")
        for txt, cnt in list(evs["alerts"].items())[:15]:
            print(f"  [{cnt:4d}x] {txt}")
    if evs["onroad_events"]:
        ev_str = ", ".join(
            f"{k}:{v}" for k, v in list(evs["onroad_events"].items())[:15]
        )
        print(f"onroad:   {ev_str}")
    if evs["error_log_messages"]:
        print(f"errors:   {len(evs['error_log_messages'])} errorLogMessage entries:")
        for e in evs["error_log_messages"][:5]:
            print(f"  t={e['t_s']:6.2f}s  {e['message']}")

    if (
        nav["streets"]
        or nav["mapd_msgs"]
        or nav["vision_signs_msgs"]
        or nav["vasm_msgs"]
    ):
        print("\n--- NAVIGATION & FEATURES ---")
        if nav["streets"]:
            print(f"streets:  {', '.join(nav['streets'][:10])}")
        if nav["maneuvers"]:
            m_str = "; ".join(
                f"t={m['t_s']}s {m['type']}/{m['modifier']} {m['street']} (min {m['min_dist_m']}m)"
                for m in nav["maneuvers"][:8]
            )
            print(f"maneuvers:{m_str}")
        if nav["mapd_msgs"] or nav["vision_signs_msgs"] or nav["vasm_msgs"]:
            print(
                f"features: mapd={nav['mapd_msgs']} (tileLoaded={nav['mapd_tile_loaded_pct']}%)  "
                f"vasm={nav['vasm_msgs']}  visionSigns={nav['vision_signs_msgs']} "
                f"(valid={nav['vision_signs_valid_msgs']}, speeds_mph={nav['vision_speeds_mph']})"
            )

    print("\n--- ANOMALIES ---")
    if data["anomalies"]:
        for a in data["anomalies"]:
            print(f"  [!] {a}")
    else:
        print("  none detected")


def cmd_summary(args: argparse.Namespace) -> int:
    log_capnp = _load_log_capnp(args.schema_dir)
    files = resolve_log_files(
        args.paths, prefer_qlog=args.prefer_qlog, route_filter=args.route
    )
    if not files:
        raise SystemExit("error: no rlog/qlog files found in given path(s)")
    summary = analyze_summary(files, log_capnp, start_s=args.start, end_s=args.end)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        _print_summary(summary)
    return 0


def analyze_events(
    log_files: list[Path],
    log_capnp: Any,
    *,
    start_s: float | None = None,
    end_s: float | None = None,
) -> list[dict[str, Any]]:
    """Extract a chronological timeline of state transitions, alerts, faults, and errors."""
    timeline: list[dict[str, Any]] = []
    t_origin: float | None = None
    cur_v_mph = 0.0
    cur_steer = 0.0
    cur_lat = False
    cur_long = False
    last_state: str | None = None
    last_alert = ""
    last_onroad: set[str] = set()
    last_can_timeout = False
    last_steer_fault = (False, False)
    last_tx_blocked = 0
    last_rx_invalid = 0

    def _emit(
        rel_s: float,
        seg_label: str,
        kind: str,
        detail: str,
    ) -> None:
        timeline.append(
            {
                "t_s": round(rel_s, 2),
                "segment": seg_label,
                "kind": kind,
                "v_mph": round(cur_v_mph, 1),
                "steer_deg": round(cur_steer, 1),
                "lat": cur_lat,
                "long": cur_long,
                "detail": detail,
            }
        )

    for log_path in log_files:
        seg_label = log_path.parent.name
        for ev in iter_log_events(log_path, log_capnp):
            w = _safe_which(ev)
            if not w or w in ("initData", "carParams"):
                continue
            t = ev.logMonoTime / 1e9
            if t <= 0:
                continue
            if t_origin is None:
                t_origin = t
            rel_s = t - t_origin
            if not _in_window(rel_s, start_s, end_s):
                continue

            if w == "carState":
                cs = ev.carState
                cur_v_mph = float(cs.vEgo) * MPS_TO_MPH
                cur_steer = float(cs.steeringAngleDeg)
                ct = bool(_safe_getattr(cs, "canTimeout", False))
                if ct != last_can_timeout:
                    _emit(rel_s, seg_label, "can_timeout", f"canTimeout={ct}")
                    last_can_timeout = ct
                sf = (
                    bool(_safe_getattr(cs, "steerFaultTemporary", False)),
                    bool(_safe_getattr(cs, "steerFaultPermanent", False)),
                )
                if sf != last_steer_fault:
                    _emit(
                        rel_s,
                        seg_label,
                        "steer_fault",
                        f"temp={sf[0]} perm={sf[1]}",
                    )
                    last_steer_fault = sf

            elif w == "carControl":
                cc = ev.carControl
                cur_lat = bool(_safe_getattr(cc, "latActive", False))
                cur_long = bool(_safe_getattr(cc, "longActive", False))

            elif w == "selfdriveState":
                ss = ev.selfdriveState
                st = str(_safe_getattr(ss, "state", ""))
                if st != last_state:
                    _emit(
                        rel_s,
                        seg_label,
                        "state",
                        f"{last_state or 'init'} -> {st}",
                    )
                    last_state = st
                a1 = str(_safe_getattr(ss, "alertText1", "") or "").strip()
                a2 = str(_safe_getattr(ss, "alertText2", "") or "").strip()
                alert_str = f"{a1} | {a2}".strip(" |")
                if alert_str != last_alert:
                    if alert_str:
                        status = str(_safe_getattr(ss, "alertStatus", ""))
                        _emit(rel_s, seg_label, "alert", f"[{status}] {alert_str}")
                    elif last_alert:
                        _emit(
                            rel_s,
                            seg_label,
                            "alert_clear",
                            f"cleared: {last_alert}",
                        )
                    last_alert = alert_str

            elif w == "onroadEvents":
                names: set[str] = set()
                with contextlib.suppress(Exception):
                    names = {str(oe.name) for oe in ev.onroadEvents}
                added = sorted(names - last_onroad)
                removed = sorted(last_onroad - names)
                if added:
                    _emit(rel_s, seg_label, "onroad_event+", ", ".join(added))
                if removed:
                    _emit(rel_s, seg_label, "onroad_event-", ", ".join(removed))
                last_onroad = names

            elif w == "pandaStates" and ev.pandaStates:
                ps = ev.pandaStates[0]
                txb = int(_safe_getattr(ps, "safetyTxBlocked", 0) or 0)
                if txb > last_tx_blocked:
                    _emit(
                        rel_s,
                        seg_label,
                        "panda_tx_blocked",
                        f"safetyTxBlocked {last_tx_blocked} -> {txb}",
                    )
                    last_tx_blocked = txb
                rxi = _safe_getattr(ps, "safetyRxInvalid", None)
                if rxi is None:
                    rxi = _safe_getattr(ps, "safetyRxChecksInvalid", 0)
                rxi = int(rxi or 0)
                if rxi > last_rx_invalid:
                    _emit(
                        rel_s,
                        seg_label,
                        "panda_rx_invalid",
                        f"safetyRxInvalid {last_rx_invalid} -> {rxi}",
                    )
                    last_rx_invalid = rxi

            elif w == "errorLogMessage":
                txt = str(_safe_getattr(ev, "errorLogMessage", "") or "").strip()
                if txt:
                    _emit(rel_s, seg_label, "error_log", txt[:240])

    return timeline


def cmd_events(args: argparse.Namespace) -> int:
    log_capnp = _load_log_capnp(args.schema_dir)
    files = resolve_log_files(
        args.paths, prefer_qlog=args.prefer_qlog, route_filter=args.route
    )
    if not files:
        raise SystemExit("error: no rlog/qlog files found in given path(s)")
    timeline = analyze_events(files, log_capnp, start_s=args.start, end_s=args.end)
    if args.kind:
        allowed = set(args.kind)
        timeline = [e for e in timeline if e["kind"] in allowed]
    if args.limit:
        timeline = timeline[: args.limit]
    if args.json:
        print(json.dumps(timeline, indent=2))
        return 0
    print(f"Timeline ({len(timeline)} events):")
    for e in timeline:
        flags = f"{'L' if e['lat'] else '-'}{'G' if e['long'] else '-'}"
        print(
            f"  t={e['t_s']:7.2f}s  [{flags}]  {e['v_mph']:5.1f}mph  "
            f"{e['steer_deg']:+6.1f}deg  {e['kind']:16s}  {e['detail']}"
        )
    return 0


def analyze_topics(
    log_files: list[Path],
    log_capnp: Any,
    *,
    start_s: float | None = None,
    end_s: float | None = None,
) -> dict[str, dict[str, Any]]:
    """Compute message counts, rates, and inter-arrival dt stats per cereal topic."""
    t_origin: float | None = None
    last_t: dict[str, float] = {}
    first_rel: dict[str, float] = {}
    last_rel: dict[str, float] = {}
    counts: Counter[str] = Counter()
    dts_ms: dict[str, list[float]] = defaultdict(list)

    for log_path in log_files:
        for ev in iter_log_events(log_path, log_capnp):
            w = _safe_which(ev)
            if not w:
                continue
            t = ev.logMonoTime / 1e9
            if t_origin is None and w not in ("initData", "carParams") and t > 0:
                t_origin = t
            rel_s = (t - t_origin) if (t_origin is not None and t > 0) else 0.0
            if not _in_window(rel_s, start_s, end_s):
                continue
            counts[w] += 1
            if w not in first_rel:
                first_rel[w] = rel_s
            last_rel[w] = rel_s
            if w in last_t and t > last_t[w]:
                dt = (t - last_t[w]) * 1000.0
                if dt < 10000.0:
                    dts_ms[w].append(dt)
            last_t[w] = t

    out: dict[str, dict[str, Any]] = {}
    for topic, cnt in counts.most_common():
        span = max(last_rel[topic] - first_rel[topic], 0.0)
        hz = round(cnt / span, 2) if span > 0.05 else 0.0
        dt_st = _stats(dts_ms.get(topic, []), 2)
        out[topic] = {
            "count": cnt,
            "hz": hz,
            "first_s": round(first_rel[topic], 2),
            "last_s": round(last_rel[topic], 2),
            "dt_ms": dt_st,
        }
    return out


def cmd_topics(args: argparse.Namespace) -> int:
    log_capnp = _load_log_capnp(args.schema_dir)
    files = resolve_log_files(
        args.paths, prefer_qlog=args.prefer_qlog, route_filter=args.route
    )
    if not files:
        raise SystemExit("error: no rlog/qlog files found in given path(s)")
    stats = analyze_topics(files, log_capnp, start_s=args.start, end_s=args.end)
    if args.json:
        print(json.dumps(stats, indent=2))
        return 0
    print(
        f"{'TOPIC':28s} {'COUNT':>7s} {'HZ':>7s} {'DT_P50':>8s} {'DT_P95':>8s} {'DT_P99':>8s} {'DT_MAX':>8s}"
    )
    print("-" * 82)
    for topic, st in stats.items():
        dt = st["dt_ms"]
        print(
            f"{topic:28s} {st['count']:7d} {st['hz']:7.2f} "
            f"{dt['p50']!s:>8s} {dt['p95']!s:>8s} {dt['p99']!s:>8s} {dt['max']!s:>8s}"
        )
    return 0


def cmd_timeseries(args: argparse.Namespace) -> int:
    log_capnp = _load_log_capnp(args.schema_dir)
    files = resolve_log_files(
        args.paths, prefer_qlog=args.prefer_qlog, route_filter=args.route
    )
    if not files:
        raise SystemExit("error: no rlog/qlog files found in given path(s)")

    field_specs: list[tuple[str, str, list[str]]] = []
    wanted_topics: set[str] = set()
    for spec in args.fields.split(","):
        s = spec.strip()
        if not s:
            continue
        parts = s.split(".")
        if len(parts) < 2:
            raise SystemExit(
                f"error: field '{s}' must be '<topic>.<field>[.<subfield>...]' (e.g. carState.vEgo)"
            )
        field_specs.append((s, parts[0], parts[1:]))
        wanted_topics.add(parts[0])

    if not field_specs:
        raise SystemExit("error: --fields must specify at least one topic.field")

    t_origin: float | None = None
    last_emit_s: float | None = None
    latest: dict[str, Any] = {name: None for name, _, _ in field_specs}
    rows: list[dict[str, Any]] = []

    for log_path in files:
        for ev in iter_log_events(log_path, log_capnp):
            w = _safe_which(ev)
            if not w:
                continue
            t = ev.logMonoTime / 1e9
            if t_origin is None and w not in ("initData", "carParams") and t > 0:
                t_origin = t
            if w not in wanted_topics or t_origin is None:
                continue
            rel_s = t - t_origin
            if not _in_window(rel_s, args.start, args.end):
                continue

            msg = _safe_getattr(ev, w, None)
            for full, topic, subparts in field_specs:
                if topic == w:
                    latest[full] = _resolve_field_path(msg, subparts)

            if args.step > 0:
                if last_emit_s is not None and (rel_s - last_emit_s) < args.step:
                    continue
                last_emit_s = rel_s

            row: dict[str, Any] = {"t_s": round(rel_s, 3)}
            row.update(latest)
            rows.append(row)
            if args.limit and len(rows) >= args.limit:
                break
        if args.limit and len(rows) >= args.limit:
            break

    cols = ["t_s"] + [name for name, _, _ in field_specs]
    if args.format == "jsonl":
        for r in rows:
            print(json.dumps(r))
    elif args.format == "csv":
        writer = csv.DictWriter(sys.stdout, fieldnames=cols)
        writer.writeheader()
        writer.writerows(rows)
    else:
        widths = [
            max(
                len(c),
                *(
                    len(f"{r[c]:.4f}" if isinstance(r[c], float) else str(r[c]))
                    for r in rows[:200]
                ),
            )
            if rows
            else len(c)
            for c in cols
        ]
        widths = [min(max(w, 6), 28) for w in widths]
        hdr = "  ".join(f"{c:{w}s}" for c, w in zip(cols, widths, strict=True))
        print(hdr)
        print("  ".join("-" * w for w in widths))
        for r in rows:
            vals = []
            for c, w in zip(cols, widths, strict=True):
                v = r[c]
                sv = f"{v:.4f}" if isinstance(v, float) else str(v)
                vals.append(f"{sv[:w]:{w}s}")
            print("  ".join(vals))
    return 0


def _parse_addr_set(spec: str | None) -> set[int] | None:
    if not spec:
        return None
    out: set[int] = set()
    for tok in spec.split(","):
        tok = tok.strip()
        if not tok:
            continue
        out.add(int(tok, 0))
    return out


def analyze_can(
    log_files: list[Path],
    log_capnp: Any,
    *,
    topic: str = "can",
    addrs: set[int] | None = None,
    buses: set[int] | None = None,
    start_s: float | None = None,
    end_s: float | None = None,
    dump_limit: int = 0,
    changes_only: bool = False,
) -> dict[str, Any]:
    """Analyze raw `can` or `sendcan` frames by (bus, address)."""
    t_origin: float | None = None
    counts: Counter[tuple[int, int]] = Counter()
    last_t: dict[tuple[int, int], float] = {}
    dts_ms: dict[tuple[int, int], list[float]] = defaultdict(list)
    last_dat: dict[tuple[int, int], bytes] = {}
    unique_payloads: dict[tuple[int, int], set[bytes]] = defaultdict(set)
    samples: list[dict[str, Any]] = []
    t_first: float | None = None
    t_last: float | None = None

    for log_path in log_files:
        for ev in iter_log_events(log_path, log_capnp):
            w = _safe_which(ev)
            if not w:
                continue
            t = ev.logMonoTime / 1e9
            if t_origin is None and w not in ("initData", "carParams") and t > 0:
                t_origin = t
            if w != topic or t_origin is None:
                continue
            rel_s = t - t_origin
            if not _in_window(rel_s, start_s, end_s):
                continue
            if t_first is None:
                t_first = t
            t_last = t

            frames = getattr(ev, topic)
            for frame in frames:
                src = int(frame.src)
                addr = int(frame.address)
                if buses is not None and src not in buses:
                    continue
                if addrs is not None and addr not in addrs:
                    continue
                dat = bytes(frame.dat)
                key = (src, addr)
                counts[key] += 1
                if len(unique_payloads[key]) < 64:
                    unique_payloads[key].add(dat)
                if key in last_t and t > last_t[key]:
                    dt = (t - last_t[key]) * 1000.0
                    if dt < 10000.0:
                        dts_ms[key].append(dt)
                last_t[key] = t
                changed = last_dat.get(key) != dat
                last_dat[key] = dat

                if (
                    dump_limit > 0
                    and len(samples) < dump_limit
                    and (not changes_only or changed)
                ):
                    samples.append(
                        {
                            "t_s": round(rel_s, 3),
                            "bus": src,
                            "addr": f"0x{addr:03x}",
                            "len": len(dat),
                            "dat": dat.hex(),
                        }
                    )

    dur = max(
        (t_last - t_first) if (t_first is not None and t_last is not None) else 0.0,
        1e-6,
    )
    summary = []
    for (src, addr), cnt in sorted(counts.items()):
        dt_st = _stats(dts_ms.get((src, addr), []), 2)
        p50 = dt_st["p50"]
        gap_anomalies = 0
        if p50 and p50 > 0:
            gap_anomalies = sum(
                1 for x in dts_ms.get((src, addr), []) if x > 3.0 * p50 and x > 25.0
            )
        summary.append(
            {
                "bus": src,
                "addr": f"0x{addr:03x}",
                "count": cnt,
                "hz": round(cnt / dur, 2),
                "unique_payloads": len(unique_payloads[(src, addr)]),
                "dt_p50_ms": dt_st["p50"],
                "dt_max_ms": dt_st["max"],
                "gap_anomalies": gap_anomalies,
                "last_hex": last_dat[(src, addr)].hex(),
            }
        )
    return {
        "topic": topic,
        "duration_s": round(dur, 2),
        "messages": summary,
        "samples": samples,
    }


def cmd_can(args: argparse.Namespace) -> int:
    log_capnp = _load_log_capnp(args.schema_dir)
    files = resolve_log_files(
        args.paths, prefer_qlog=args.prefer_qlog, route_filter=args.route
    )
    if not files:
        raise SystemExit("error: no rlog/qlog files found in given path(s)")
    addrs = _parse_addr_set(args.addr)
    buses = _parse_addr_set(args.bus)
    res = analyze_can(
        files,
        log_capnp,
        topic=args.topic,
        addrs=addrs,
        buses=buses,
        start_s=args.start,
        end_s=args.end,
        dump_limit=args.dump,
        changes_only=args.changes_only,
    )
    if args.json:
        print(json.dumps(res, indent=2))
        return 0
    print(
        f"=== {res['topic']} SUMMARY (duration={res['duration_s']}s, {len(res['messages'])} bus/addr pairs) ==="
    )
    print(
        f"{'BUS':>3s} {'ADDR':>6s} {'COUNT':>8s} {'HZ':>7s} {'UNIQ':>5s} {'P50ms':>7s} {'MAXms':>7s} {'GAPS':>5s}  LAST_HEX"
    )
    print("-" * 82)
    for m in res["messages"]:
        print(
            f"{m['bus']:3d} {m['addr']:>6s} {m['count']:8d} {m['hz']:7.2f} {m['unique_payloads']:5d} "
            f"{m['dt_p50_ms']!s:>7s} {m['dt_max_ms']!s:>7s} {m['gap_anomalies']:5d}  {m['last_hex']}"
        )
    if res["samples"]:
        print(f"\n--- SAMPLES ({len(res['samples'])}) ---")
        for s in res["samples"]:
            print(
                f"  t={s['t_s']:7.3f}s  bus={s['bus']}  {s['addr']}  [{s['len']}]  {s['dat']}"
            )
    return 0


def _load_or_summarize(
    target: str, schema_dir: str | None, prefer_qlog: bool
) -> dict[str, Any]:
    p = Path(target)
    if p.is_file() and p.suffix.lower() == ".json":
        return json.loads(p.read_text(encoding="utf-8"))
    log_capnp = _load_log_capnp(schema_dir)
    files = resolve_log_files([target], prefer_qlog=prefer_qlog)
    if not files:
        raise SystemExit(f"error: no log files found in '{target}'")
    return analyze_summary(files, log_capnp)


def cmd_compare(args: argparse.Namespace) -> int:
    a = _load_or_summarize(args.baseline, args.schema_dir, args.prefer_qlog)
    b = _load_or_summarize(args.candidate, args.schema_dir, args.prefer_qlog)

    def _get(d: dict[str, Any], path: str) -> Any:
        cur: Any = d
        for part in path.split("."):
            if isinstance(cur, dict):
                cur = cur.get(part)
            else:
                return None
        return cur

    metrics = [
        ("duration_s", "duration_s"),
        ("modelV2 Hz", "timing.modelV2.hz"),
        ("modelV2 avg ms", "timing.modelV2.exec_ms.mean"),
        ("modelV2 p95 ms", "timing.modelV2.exec_ms.p95"),
        ("modelV2 p99 ms", "timing.modelV2.exec_ms.p99"),
        ("modelV2 max ms", "timing.modelV2.exec_ms.max"),
        ("driverStateV2 avg ms", "timing.driverStateV2.exec_ms.mean"),
        ("driverStateV2 p99 ms", "timing.driverStateV2.exec_ms.p99"),
        ("GPU avg %", "device.gpu_pct.mean"),
        ("Mem max %", "device.mem_pct.max"),
        ("Power avg W", "device.power_w.mean"),
        ("CPU temp max C", "device.cpu_temp_max_c.max"),
        ("latActive %", "controls.lat_active_pct"),
        ("canTimeout ticks", "driving.can_timeout_ticks"),
        ("steerFaultPerm ticks", "driving.steer_fault_permanent_ticks"),
        ("steerFaultTemp ticks", "driving.steer_fault_temporary_ticks"),
        ("panda txBlocked max", "panda.tx_blocked_max"),
        ("panda rxInvalid max", "panda.rx_invalid_max"),
    ]

    rows = []
    for label, path in metrics:
        va = _get(a, path)
        vb = _get(b, path)
        delta = (
            round(float(vb) - float(va), 3)
            if isinstance(va, (int, float)) and isinstance(vb, (int, float))
            else None
        )
        rows.append({"metric": label, "baseline": va, "candidate": vb, "delta": delta})

    drops_a = sum(
        v.get("drops", 0) for v in (a.get("timing", {}).get("cameras") or {}).values()
    )
    drops_b = sum(
        v.get("drops", 0) for v in (b.get("timing", {}).get("cameras") or {}).values()
    )
    rows.append(
        {
            "metric": "total camera drops",
            "baseline": drops_a,
            "candidate": drops_b,
            "delta": drops_b - drops_a,
        }
    )

    if args.json:
        print(
            json.dumps(
                {
                    "baseline": args.baseline,
                    "candidate": args.candidate,
                    "baseline_commit": a.get("software", {}).get("git_commit"),
                    "candidate_commit": b.get("software", {}).get("git_commit"),
                    "metrics": rows,
                    "baseline_anomalies": a.get("anomalies", []),
                    "candidate_anomalies": b.get("anomalies", []),
                },
                indent=2,
            )
        )
        return 0

    print(
        f"Baseline:  {args.baseline} (commit={a.get('software', {}).get('git_commit') or '?'})\n"
        f"Candidate: {args.candidate} (commit={b.get('software', {}).get('git_commit') or '?'})\n"
    )
    print(f"{'METRIC':24s} {'BASELINE':>12s} {'CANDIDATE':>12s} {'DELTA':>12s}")
    print("-" * 64)
    for r in rows:
        d_str = (
            f"{r['delta']:+.3f}"
            if isinstance(r["delta"], float)
            else (f"{r['delta']:+d}" if isinstance(r["delta"], int) else "-")
        )
        print(
            f"{r['metric']:24s} {r['baseline']!s:>12s} {r['candidate']!s:>12s} {d_str:>12s}"
        )
    return 0


def _ssh_base_cmd(host: str, ssh_key: str | None) -> list[str]:
    cmd = ["ssh", "-o", "ConnectTimeout=10", "-o", "ControlPath=none"]
    if ssh_key:
        cmd.extend(["-i", ssh_key])
    cmd.append(host)
    return cmd


def _check_device_motion_state(host: str, ssh_key: str | None) -> dict[str, Any]:
    """Read-only cereal check for moving-vehicle safety before pulling large logs."""
    probe = r"""
if command -v nixpilot-python >/dev/null 2>&1; then
  PY=nixpilot-python
elif [ -x /usr/local/venv/bin/python3 ]; then
  export PYTHONPATH="/data/openpilot${PYTHONPATH:+:$PYTHONPATH}"
  PY=/usr/local/venv/bin/python3
else
  export PYTHONPATH="/data/openpilot${PYTHONPATH:+:$PYTHONPATH}"
  PY=python3
fi
"$PY" - <<'PY'
import json, time
try:
  from openpilot.cereal import messaging
except ImportError:
  from cereal import messaging

sm = messaging.SubMaster(["deviceState", "carState"])
t0 = time.monotonic()
while time.monotonic() - t0 < 1.2:
  sm.update(100)
  if sm.seen["deviceState"] and (not sm["deviceState"].started or sm.seen["carState"]):
    break
started = bool(sm["deviceState"].started) if sm.seen["deviceState"] else False
v_ego = float(sm["carState"].vEgo) if sm.seen["carState"] else 0.0
print(json.dumps({"started": started, "v_ego": round(v_ego, 3), "moving": started and v_ego >= 0.1}))
PY
"""
    proc = subprocess.run(
        [*_ssh_base_cmd(host, ssh_key), "bash -s"],
        input=probe,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return {
            "started": None,
            "v_ego": None,
            "moving": None,
            "error": proc.stderr.strip(),
        }
    for line in reversed(proc.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    return {"started": None, "v_ego": None, "moving": None, "error": "no telemetry"}


def cmd_pull(args: argparse.Namespace) -> int:
    host = args.host
    if "@" not in host:
        host = f"comma@{host}"
    ssh_key = args.ssh_key or os.environ.get("NIXPILOT_SSH_KEY") or None
    remote_dir = args.remote_dir

    if args.list:
        list_script = f"""
set -euo pipefail
cd {remote_dir!r}
ls -1dt *--* 2>/dev/null | head -n {int(args.limit)} | while read -r d; do
  [ -d "$d" ] || continue
  sz=$(du -sh "$d" 2>/dev/null | awk '{{print $1}}')
  files=$(ls -1 "$d" 2>/dev/null | tr '\n' ',' | sed 's/,$//')
  printf '%-28s  %6s  %s\\n' "$d" "$sz" "$files"
done
"""
        proc = subprocess.run(
            [*_ssh_base_cmd(host, ssh_key), "bash -s"],
            input=list_script,
            text=True,
            check=False,
        )
        return proc.returncode

    if not args.out:
        raise SystemExit("error: pull requires --out <local-dir> (or pass --list)")

    # Enforce AGENTS.md Live Moving-Vehicle Safety gate
    motion = _check_device_motion_state(host, ssh_key)
    is_moving = bool(motion.get("moving"))
    if is_moving and not args.qlog_only:
        raise SystemExit(
            f"REFUSED (Live Moving-Vehicle Safety): device {host} is currently moving "
            f"(vEgo={motion.get('v_ego')} m/s). Pulling large rlog.zst / HEVC files while moving "
            "can trigger memory pressure and CAN stalls on a 3.6 GB SDM845. "
            "Wait until parked, or re-run with `--qlog-only` to pull only tiny qlog.zst (~1 MB)."
        )
    if motion.get("error"):
        print(
            f"warning: could not confirm vehicle motion state ({motion['error']}); proceeding carefully",
            file=sys.stderr,
        )

    wanted = ["qlog.zst"] if args.qlog_only else ["qlog.zst", "rlog.zst"]
    if args.include_video and not args.qlog_only:
        wanted.append("qcamera.ts")
    if args.include_hevc and not args.qlog_only:
        wanted.extend(["fcamera.hevc", "ecamera.hevc"])

    # Discover matching remote segments (never decompressing anything on-device)
    prefix = args.route or ""
    discover = f"""
set -euo pipefail
cd {remote_dir!r}
ls -1dt *--* 2>/dev/null | grep -E '^{prefix}' | head -n {int(args.limit)}
"""
    proc = subprocess.run(
        [*_ssh_base_cmd(host, ssh_key), "bash -s"],
        input=discover,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"error listing remote segments: {proc.stderr.strip()}")

    segs = [s.strip() for s in proc.stdout.splitlines() if s.strip()]
    if not segs:
        print("No matching remote segments found.")
        return 0

    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)
    pulled = 0
    for seg in sorted(segs):
        local_seg = out_root / seg
        local_seg.mkdir(parents=True, exist_ok=True)
        for fname in wanted:
            dst = local_seg / fname
            if dst.exists() and not args.force:
                continue
            scp_cmd = ["scp", "-q", "-o", "ConnectTimeout=10", "-o", "ControlPath=none"]
            if ssh_key:
                scp_cmd.extend(["-i", ssh_key])
            scp_cmd.extend([f"{host}:{remote_dir}/{seg}/{fname}", str(dst)])
            rc = subprocess.run(scp_cmd, check=False).returncode
            if rc == 0 and dst.exists():
                pulled += 1
                print(
                    f"pulled {seg}/{fname} ({dst.stat().st_size:,} bytes)", flush=True
                )

    print(
        f"Done: pulled {pulled} file(s) across {len(segs)} segment(s) into {out_root}"
    )
    return 0


def _add_common_log_flags(sp: argparse.ArgumentParser) -> None:
    sp.add_argument(
        "paths",
        nargs="+",
        help="Path(s) to rlog.zst / qlog.zst file, segment dir, or route/realdata dir.",
    )
    sp.add_argument("--route", help="Filter segment dirs by route prefix.")
    sp.add_argument(
        "--prefer-qlog",
        action="store_true",
        help="Prefer qlog.zst over rlog.zst when given directories (faster coarse scan).",
    )
    sp.add_argument(
        "--start", type=float, help="Window start offset in seconds from route start."
    )
    sp.add_argument(
        "--end", type=float, help="Window end offset in seconds from route start."
    )
    sp.add_argument(
        "--schema-dir", help="Override Cap'n Proto cereal schema root directory."
    )
    sp.add_argument(
        "--json", action="store_true", help="Emit machine-readable JSON output."
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="drive-analyze",
        description="Deep diagnostic analyzer for openpilot rlog/qlog files, routes, CAN frames, and drive telemetry.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_sum = sub.add_parser(
        "summary",
        help="Comprehensive summary of timing, cameras, models, controls, Panda/CAN, alerts, and anomalies.",
    )
    _add_common_log_flags(sp_sum)
    sp_sum.set_defaults(func=cmd_summary)

    sp_ev = sub.add_parser(
        "events",
        help="Chronological timeline of state transitions, alerts, disengagements, faults, and errors.",
    )
    _add_common_log_flags(sp_ev)
    sp_ev.add_argument(
        "--kind",
        action="append",
        help="Filter event kinds (state, alert, alert_clear, onroad_event+, onroad_event-, can_timeout, steer_fault, panda_tx_blocked, panda_rx_invalid, error_log).",
    )
    sp_ev.add_argument(
        "--limit", type=int, default=200, help="Max events to display (0 = unlimited)."
    )
    sp_ev.set_defaults(func=cmd_events)

    sp_top = sub.add_parser(
        "topics",
        help="List cereal topics with message count, effective Hz, and inter-arrival dt percentiles.",
    )
    _add_common_log_flags(sp_top)
    sp_top.set_defaults(func=cmd_topics)

    sp_ts = sub.add_parser(
        "timeseries",
        help="Extract dotted cereal fields (e.g. carState.vEgo,carControl.actuators.steeringAngleDeg).",
    )
    sp_ts.add_argument(
        "paths",
        nargs="+",
        help="Path(s) to rlog.zst / qlog.zst file, segment dir, or route/realdata dir.",
    )
    sp_ts.add_argument(
        "--fields",
        required=True,
        help="Comma-separated dotted cereal fields (e.g. carState.vEgo,carState.steeringAngleDeg).",
    )
    sp_ts.add_argument("--route", help="Filter segment dirs by route prefix.")
    sp_ts.add_argument("--prefer-qlog", action="store_true")
    sp_ts.add_argument("--start", type=float, help="Window start offset (seconds).")
    sp_ts.add_argument("--end", type=float, help="Window end offset (seconds).")
    sp_ts.add_argument(
        "--step",
        type=float,
        default=0.1,
        help="Minimum output interval in seconds (default: 0.1; 0 for every matching event).",
    )
    sp_ts.add_argument(
        "--limit", type=int, default=500, help="Max rows (0 = unlimited)."
    )
    sp_ts.add_argument(
        "--format",
        choices=("table", "csv", "jsonl"),
        default="table",
        help="Output format (default: table).",
    )
    sp_ts.add_argument("--schema-dir", help="Override Cap'n Proto cereal schema root.")
    sp_ts.set_defaults(func=cmd_timeseries)

    sp_can = sub.add_parser(
        "can",
        help="Inspect raw `can` / `sendcan` bus traffic by bus & hex address, rate, gaps, and payloads.",
    )
    _add_common_log_flags(sp_can)
    sp_can.add_argument(
        "--topic",
        choices=("can", "sendcan"),
        default="can",
        help="Cereal CAN topic to inspect (default: can).",
    )
    sp_can.add_argument(
        "--addr", help="Comma-separated hex/dec CAN addresses (e.g. 0x124,0x122)."
    )
    sp_can.add_argument("--bus", help="Comma-separated CAN bus numbers (e.g. 0,2).")
    sp_can.add_argument(
        "--dump",
        type=int,
        default=0,
        help="Also print up to N matching raw frame samples.",
    )
    sp_can.add_argument(
        "--changes-only",
        action="store_true",
        help="When --dump is set, emit a sample only when payload bytes change.",
    )
    sp_can.set_defaults(func=cmd_can)

    sp_cmp = sub.add_parser(
        "compare",
        help="Compare timing, device, control, and safety metrics between two routes, segments, or summary JSONs.",
    )
    sp_cmp.add_argument("baseline", help="Baseline route/segment/rlog or summary JSON.")
    sp_cmp.add_argument(
        "candidate", help="Candidate route/segment/rlog or summary JSON."
    )
    sp_cmp.add_argument("--prefer-qlog", action="store_true")
    sp_cmp.add_argument("--schema-dir", help="Override Cap'n Proto cereal schema root.")
    sp_cmp.add_argument("--json", action="store_true")
    sp_cmp.set_defaults(func=cmd_compare)

    sp_pull = sub.add_parser(
        "pull",
        help="Safely list or pull compressed drive segments from a comma device over SSH (blocks rlog pull while moving).",
    )
    sp_pull.add_argument(
        "--host", required=True, help="SSH host (e.g. comma@<ip> or <ip>)."
    )
    sp_pull.add_argument(
        "--ssh-key", help="Optional SSH private key path (or $NIXPILOT_SSH_KEY)."
    )
    sp_pull.add_argument(
        "--remote-dir", default="/data/media/0/realdata", help="Remote realdata path."
    )
    sp_pull.add_argument("--route", help="Route ID prefix filter (e.g. 00000078).")
    sp_pull.add_argument(
        "--limit", type=int, default=10, help="Max most-recent segments (default: 10)."
    )
    sp_pull.add_argument(
        "--list",
        action="store_true",
        help="List remote segments and sizes without downloading.",
    )
    sp_pull.add_argument(
        "--out", help="Local destination directory for pulled segments."
    )
    sp_pull.add_argument(
        "--qlog-only",
        action="store_true",
        help="Pull only tiny qlog.zst (~1 MB); safe even while the vehicle is moving.",
    )
    sp_pull.add_argument(
        "--include-video",
        action="store_true",
        help="Also pull qcamera.ts preview video (when parked).",
    )
    sp_pull.add_argument(
        "--include-hevc",
        action="store_true",
        help="Also pull fcamera.hevc & ecamera.hevc (when parked).",
    )
    sp_pull.add_argument(
        "--force", action="store_true", help="Re-download existing local files."
    )
    sp_pull.set_defaults(func=cmd_pull)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
