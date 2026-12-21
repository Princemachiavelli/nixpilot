"""Shared real-data loaders and log parsers for the nixpilot sim-viewer.

Both the interactive browser dashboard (`serve`) and the deterministic GIF
exporters (`render-turn-gif`, `render-hil-gif`) consume the exact same parsed
structures produced here — zero hardcoded or synthetic animation data.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\r")


def _clean_line(line: str) -> str:
    return ANSI_RE.sub("", line).rstrip()


def _finite_or_none(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def load_trajectory(json_path: str | Path) -> dict[str, Any]:
    """Load a real closed-loop trajectory JSON dumped by lateral_maneuvers_closed_loop.py."""
    path = Path(json_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    pts_raw = raw.get("path") or []
    if not pts_raw:
        raise ValueError(f"Trajectory file {path} contains no path samples")

    eps_cap = float(raw.get("eps_cap_deg", 198.0))
    eps_hard_stop = float(raw.get("eps_hard_stop_deg", 200.0))
    eps_fault_deg = float(raw.get("eps_fault_deg", 223.0))

    points: list[dict[str, Any]] = []
    for pt in pts_raw:
        wheel = float(pt.get("wheel_deg", 0.0))
        out_ang = float(pt.get("output_steer_deg", 0.0))
        lkas_ang = float(pt.get("lkas_ang_deg", out_ang))
        lkas_req = bool(pt.get("lkas_req", not bool(pt.get("mads_paused", False))))
        mads_paused = bool(pt.get("mads_paused", False))
        saturated = bool(pt.get("saturated", False))
        driver_override = bool(pt.get("driver_override", False))
        desire = str(pt.get("desire", "none"))

        if driver_override or mads_paused:
            phase = "DRIVER TAKEOVER · MADS PAUSED"
            phase_kind = "override"
        elif saturated or (lkas_req and abs(lkas_ang) >= eps_cap - 0.5):
            phase = f"EPS CLAMP ±{eps_cap:.0f}° + SAT ALERT"
            phase_kind = "clamp"
        elif desire in ("turnLeft", "turnRight"):
            phase = f"E2E {desire.upper()} ACTIVE"
            phase_kind = "turn"
        elif lkas_req:
            phase = "MADS ACTIVE · TRACKING"
            phase_kind = "active"
        else:
            phase = "STANDBY"
            phase_kind = "idle"

        points.append(
            {
                "t_s": float(pt.get("t_s", 0.0)),
                "x_m": float(pt.get("x_m", 0.0)),
                "y_m": float(pt.get("y_m", 0.0)),
                "yaw_deg": float(pt.get("yaw_deg", 0.0)),
                "v_mph": float(pt.get("v_mph", 0.0)),
                "nav_dist_m": _finite_or_none(pt.get("nav_dist_m")),
                "desire": desire,
                "plan_weight": float(pt.get("plan_weight", 0.0)),
                "desired_steer_deg": float(pt.get("desired_steer_deg", 0.0)),
                "output_steer_deg": out_ang,
                "wheel_deg": wheel,
                "lkas_ang_deg": lkas_ang,
                "lkas_req": lkas_req,
                "mads_paused": mads_paused,
                "saturated": saturated,
                "driver_override": driver_override,
                "left_blinker": bool(pt.get("left_blinker", False)),
                "right_blinker": bool(pt.get("right_blinker", False)),
                "phase": phase,
                "phase_kind": phase_kind,
            }
        )

    name = str(raw.get("name") or path.stem)
    title = str(raw.get("title") or name.replace("_", " ").title())
    subtitle = str(
        raw.get("subtitle") or "100 Hz Closed-Loop E2E & Subaru Ascent EPS Safety Sim"
    )

    return {
        "name": name,
        "title": title,
        "subtitle": subtitle,
        "source_path": str(path),
        "yaw_deg": float(raw.get("yaw_deg", points[-1]["yaw_deg"])),
        "max_abs_lkas_active": float(
            raw.get(
                "max_abs_lkas_active",
                max(
                    (abs(p["lkas_ang_deg"]) for p in points if p["lkas_req"]),
                    default=0.0,
                ),
            )
        ),
        "max_abs_wheel_deg": float(
            raw.get(
                "max_abs_wheel_deg",
                max((abs(p["wheel_deg"]) for p in points), default=0.0),
            )
        ),
        "first_turn_dist_m": _finite_or_none(raw.get("first_turn_dist_m")),
        "mads_pause_count": int(raw.get("mads_pause_count", 0)),
        "eps_fault": bool(raw.get("eps_fault", False)),
        "eps_fault_reason": str(raw.get("eps_fault_reason", "")),
        "saturated_frames": int(raw.get("saturated_frames", 0)),
        "eps_cap_deg": eps_cap,
        "eps_hard_stop_deg": eps_hard_stop,
        "eps_fault_deg": eps_fault_deg,
        "curb": raw.get("curb"),
        "path": points,
    }


def load_sim_dir(sim_dir: str | Path) -> list[dict[str, Any]]:
    """Load all trajectory JSON files from a directory in deterministic order."""
    root = Path(sim_dir)
    if not root.exists():
        return []
    scenarios: list[dict[str, Any]] = []
    # Put scenario_4 first if present, then scenario_1..3, then remaining sorted.
    json_files = sorted(root.glob("*.json"))
    priority = [
        "scenario_4_eps_cap_340.json",
        "scenario_1_palomar_left.json",
        "scenario_2_wardlow_left.json",
        "scenario_3_i405_onramp.json",
        "right_turn_after.json",
        "right_turn_before.json",
        "l1_ca163_left_after.json",
        "r5_walnut_after.json",
        "r5_walnut_before.json",
    ]
    order = {n: i for i, n in enumerate(priority)}
    json_files.sort(key=lambda p: (order.get(p.name, 999), p.name))

    for jf in json_files:
        try:
            data = load_trajectory(jf)
        except (OSError, ValueError, json.JSONDecodeError):
            data = None
        if data is not None:
            scenarios.append(data)
    return scenarios


def _classify_vm_line(line: str) -> tuple[int, str, bool]:
    """Return (stage_idx 0..3, color_kind, is_interesting) for a real QEMU console.log line."""
    s = line.strip()
    if not s:
        return (0, "muted", False)

    # Stage 0: TF-A EL3 firmware
    if (
        "Booting Trusted Firmware" in s
        or "NOTICE:  BL" in s
        or "BL1:" in s
        or "BL2:" in s
        or "BL31:" in s
    ):
        return (0, "info", True)

    # Stage 1: Linux kernel boot
    if (
        "Linux version " in s
        or "Booting Linux on physical CPU" in s
        or "Machine model:" in s
    ):
        return (1, "cyan", True)
    if (
        "Mounted root" in s
        or "Run /sbin/init" in s
        or "EXT4-fs" in s
        and "mounted filesystem" in s
    ):
        return (1, "cyan", True)

    # Stage 2: NixOS Stage 2 / systemd
    if "<<< NixOS Stage 2 >>>" in s or "Welcome to NixOS" in s:
        return (2, "ok", True)
    if "[  OK  ]" in s and any(
        k in s
        for k in (
            "Started ",
            "Created slice",
            "Reached target",
            "Mounted ",
            "openpilot",
            "mapd",
            "comma",
            "Network",
        )
    ):
        return (2, "ok", True)

    # Stage 3: nixpilot-vm checks / A/B OTA verification
    if "nixpilot-vm:" in s:
        kind = (
            "ok"
            if ("done" in s or " ok" in s or "present" in s or "jobs-running 0" in s)
            else "accent"
        )
        if "bad-exit" in s or "missing" in s:
            kind = "warn"
        return (3, kind, True)
    if any(
        k in s
        for k in ("slot", "abctl", "boot_a", "boot_b", "UFS", "reboot: Power down")
    ):
        return (3, "accent", True)

    return (-1, "muted", False)


def parse_vm_log(log_path: str | Path) -> dict[str, Any]:
    """Parse a real QEMU aarch64 Device VM console.log into stages, metadata, and real terminal lines."""
    path = Path(log_path)
    raw_lines = [
        _clean_line(ln)
        for ln in path.read_text(encoding="utf-8", errors="replace").splitlines()
    ]

    meta: dict[str, str] = {
        "tfa": "TF-A EL3",
        "kernel": "Linux aarch64",
        "nixos": "NixOS",
        "systemd": "",
        "cgroup": "",
        "pid1_cpus": "",
        "version": "",
        "camerad": "",
        "ab_info": "",
    }
    stage_seen = [False, False, False, False]
    done = False
    events: list[dict[str, Any]] = []

    for ln in raw_lines:
        s = ln.strip()
        if not s:
            continue

        # Extract real metadata values
        m = re.search(r"(?:Booting Trusted Firmware|BL1:|BL31:).*?(v[\d.]+)", s)
        if m:
            meta["tfa"] = f"BL1/BL31 {m.group(1)}"
        m = re.search(r"Linux version ([^\s]+)", s)
        if m:
            meta["kernel"] = m.group(1)
        m = re.search(r"nixpilot-vm:\s*kernel\s+(.+)$", s)
        if m:
            meta["kernel"] = m.group(1).strip()
        m = re.search(r"Welcome to (NixOS [^\s!]+)", s)
        if m:
            meta["nixos"] = m.group(1).strip()
        m = re.search(r"nixpilot-vm:\s*(systemd\s+\S+)", s)
        if m:
            meta["systemd"] = m.group(1).strip()
        m = re.search(r"nixpilot-vm:\s*cgroup\s+(\S+)", s)
        if m:
            meta["cgroup"] = m.group(1).strip()
        m = re.search(r"nixpilot-vm:\s*pid1-cpus\s+(\S+)", s)
        if m:
            meta["pid1_cpus"] = m.group(1).strip()
        m = re.search(r"nixpilot-vm:\s*version\s+(.+)$", s)
        if m:
            meta["version"] = m.group(1).strip()
        m = re.search(r"nixpilot-vm:\s*camerad\s+(.+)$", s)
        if m:
            meta["camerad"] = m.group(1).strip()
        if "nixpilot-vm: done" in s:
            done = True

        stage_idx, kind, keep = _classify_vm_line(s)
        if stage_idx >= 0:
            for i in range(stage_idx + 1):
                stage_seen[i] = True
        if keep:
            # Strip kernel dmesg timestamp prefix `[   12.345678] ` when noisy on nixpilot-vm lines, keep on boot lines
            display = s
            if "nixpilot-vm:" in display:
                idx = display.find("nixpilot-vm:")
                display = display[idx:]
            events.append({"stage": max(0, stage_idx), "kind": kind, "text": display})

    # If a log had very few matched lines (e.g. minimal fixture), fall back to non-empty lines
    if len(events) < 4:
        events = [
            {
                "stage": min(3, (i * 4) // max(1, len(raw_lines))),
                "kind": "info",
                "text": ln.strip(),
            }
            for i, ln in enumerate(raw_lines)
            if ln.strip()
        ][:30]
        if events:
            stage_seen = [True, True, True, True]

    # Deduplicate consecutive identical lines and cap to a clean, readable stream (~24 lines max)
    # while always preserving the earliest firmware/kernel/NixOS lines and ALL nixpilot-vm summary lines.
    deduped: list[dict[str, Any]] = []
    for ev in events:
        if deduped and deduped[-1]["text"] == ev["text"]:
            continue
        deduped.append(ev)

    if len(deduped) > 26:
        s0 = [e for e in deduped if e["stage"] == 0][:4]
        s1 = [e for e in deduped if e["stage"] == 1][:4]
        s2_all = [e for e in deduped if e["stage"] == 2]
        # Prefer NixOS banner + comma/mapd/target lines
        s2_prio = [
            e
            for e in s2_all
            if any(
                k in e["text"]
                for k in ("NixOS", "comma", "mapd", "openpilot", "multi-user", "slice")
            )
        ]
        s2 = (s2_prio if len(s2_prio) >= 3 else s2_all)[:5]
        s3_all = [e for e in deduped if e["stage"] == 3]
        # Keep key isolation/kernel lines + final verification lines
        if len(s3_all) > 13:
            s3 = s3_all[:5] + s3_all[-8:]
        else:
            s3 = s3_all
        deduped = s0 + s1 + s2 + s3

    stages = [
        {
            "id": "tfa",
            "title": "TF-A EL3",
            "sub": meta["tfa"][:18],
            "reached": stage_seen[0],
        },
        {
            "id": "kernel",
            "title": "Linux Kernel",
            "sub": meta["kernel"][:18],
            "reached": stage_seen[1],
        },
        {
            "id": "nixos",
            "title": meta["nixos"][:16],
            "sub": (meta["systemd"] or "systemd + cgroup2")[:18],
            "reached": stage_seen[2],
        },
        {
            "id": "checks",
            "title": "VM Isolation",
            "sub": (
                f"cpus={meta['pid1_cpus']}" if meta["pid1_cpus"] else "nixpilot-vm"
            )[:18],
            "reached": stage_seen[3],
        },
    ]

    return {
        "source_path": str(path),
        "title": f"QEMU aarch64 Device VM · {meta['kernel']}",
        "meta": meta,
        "done": done,
        "total_lines": len(raw_lines),
        "stages": stages,
        "events": deduped,
    }


def parse_panda_logs(
    test_log_path: str | Path,
    renode_log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Parse real Renode + tests/panda-renode/test.py outputs into stages, metrics, and real log lines."""
    t_path = Path(test_log_path)
    test_lines = [
        _clean_line(ln)
        for ln in t_path.read_text(encoding="utf-8", errors="replace").splitlines()
    ]

    renode_lines: list[str] = []
    if renode_log_path is not None and Path(renode_log_path).exists():
        renode_lines = [
            _clean_line(ln)
            for ln in Path(renode_log_path)
            .read_text(encoding="utf-8", errors="replace")
            .splitlines()
        ]

    meta: dict[str, Any] = {
        "renode_ver": "Renode STM32H725",
        "hw_type": "CUATRO (0x0a)",
        "fw_version": "",
        "voltage_mv": None,
        "current_ma": None,
        "faults": None,
        "fault_status": None,
        "buses": {0: {"ok": False}, 1: {"ok": False}, 2: {"ok": False}},
        "all_ok": True,
        "checks_passed": 0,
        "checks_failed": 0,
    }

    events: list[dict[str, Any]] = []

    # Extract concise startup milestones from real renode.log if available
    for ln in renode_lines:
        s = ln.strip()
        if not s:
            continue
        m = re.search(r"Renode,\s*version\s+([^\s]+)", s)
        if m:
            meta["renode_ver"] = f"Renode {m.group(1)}"
            events.append({"stage": 0, "kind": "info", "text": s[:76]})
        elif any(
            k in s
            for k in (
                "USB/IP",
                "usbip",
                "Server started",
                "Starting emulation",
                "Loading ",
                "panda_h7",
                "bootstub",
            )
        ):
            events.append({"stage": 0, "kind": "purple", "text": s[:76]})
            if len(events) >= 4:
                break

    for ln in test_lines:
        s = ln.strip()
        if not s:
            continue

        stage = 1
        kind = "info"

        if s.startswith("ok "):
            meta["checks_passed"] += 1
            kind = "ok"
        elif s.startswith("FAIL "):
            meta["checks_failed"] += 1
            meta["all_ok"] = False
            kind = "fail"

        if "hardware type" in s:
            stage = 0
            m = re.search(r"cuatro\s+(.+)$", s)
            if m:
                raw_hw = m.group(1).strip()
                if raw_hw in ("b'\\n'", "10", "0x0a"):
                    meta["hw_type"] = "CUATRO (0x0a)"
                    s = "ok   hardware type cuatro 0x0a"
                else:
                    meta["hw_type"] = f"CUATRO ({raw_hw})"
        elif "firmware version" in s:
            stage = 1
            parts = s.split("firmware version", 1)
            if len(parts) == 2 and parts[1].strip():
                meta["fw_version"] = parts[1].strip()
        elif "firmware signature" in s:
            stage = 1
        elif s.startswith("health "):
            stage = 1
            kind = "cyan"
            mv = re.search(r"'voltage':\s*(\d+)", s)
            ma = re.search(r"'current':\s*(\d+)", s)
            fl = re.search(r"'faults':\s*(\d+)", s)
            fs = re.search(r"'fault_status':\s*(\d+)", s)
            if mv:
                meta["voltage_mv"] = int(mv.group(1))
            if ma:
                meta["current_ma"] = int(ma.group(1))
            if fl:
                meta["faults"] = int(fl.group(1))
            if fs:
                meta["fault_status"] = int(fs.group(1))
            # Compact the huge Python dict to a single real readable summary while preserving real values
            if mv or fl or fs:
                v_str = f"{int(mv.group(1)) / 1000.0:.2f}V" if mv else "?"
                c_str = f"{int(ma.group(1))}mA" if ma else "?"
                f_str = hex(int(fl.group(1))) if fl else "?"
                s = f"health: {v_str} {c_str} fault_status={meta['fault_status']} faults={f_str}"
        elif (
            "no permanent fault" in s
            or "faults only from" in s
            or "heartbeat disabled" in s
        ):
            stage = 1
        elif "CAN frames sent and received" in s:
            stage = 2
            kind = "ok" if s.startswith("ok ") else "fail"
            # Trim long repr of all 9 tuples so it fits cleanly in terminal pane
            if "missing []" in s:
                s = "ok   CAN frames sent and received (9/9 TX+RX ok)"
        elif s.startswith("can_health "):
            stage = 2
            kind = "accent"
            mb = re.match(r"can_health\s+(\d+)\s+(.+)$", s)
            if mb:
                bus_id = int(mb.group(1))
                bo = re.search(r"'bus_off':\s*(True|False|\d+)", s)
                txe = re.search(r"'(?:transmit_error_cnt|tx_error_cnt)':\s*(\d+)", s)
                rxe = re.search(r"'(?:receive_error_cnt|rx_error_cnt)':\s*(\d+)", s)
                bus_off_raw = bo.group(1) if bo else "?"
                bus_off_ok = bus_off_raw in ("False", "0")
                meta["buses"][bus_id] = {
                    "ok": bus_off_ok,
                    "bus_off": bus_off_raw,
                    "tx_err": int(txe.group(1)) if txe else 0,
                    "rx_err": int(rxe.group(1)) if rxe else 0,
                }
                s = f"can_health bus {bus_id}: bus_off={bus_off_raw} tx_err={meta['buses'][bus_id]['tx_err']} rx_err={meta['buses'][bus_id]['rx_err']}"
        elif "not bus-off" in s:
            stage = 2
            m = re.search(r"CAN\s+(\d+)", s)
            if m and s.startswith("ok "):
                meta["buses"][int(m.group(1))]["ok"] = True
        elif "firmware log:" in s:
            # Stop before raw trailing debug_read register dump
            break

        events.append({"stage": stage, "kind": kind, "text": s})

    # Keep all check & summary events cleanly
    events = events[:24]

    return {
        "source_path": str(t_path),
        "renode_log_path": str(renode_log_path) if renode_log_path else None,
        "title": "Renode STM32H725 Cuatro · USB/IP + 3x FDCAN",
        "meta": meta,
        "events": events,
    }
