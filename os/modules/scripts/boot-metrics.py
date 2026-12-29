#!/usr/bin/env python3
"""Collect and persist comprehensive boot timing & health metrics on comma four.

Started by `nixpilot-boot-metrics.service` (os/modules/boot-health.nix) at each boot:
1. Emits a concise, structured human-readable report + `systemd-analyze critical-chain`
   to stdout (captured automatically by journald under `_BOOT_ID=<boot_id>`).
2. Appends a compact single-line JSON record keyed by `boot_id` to
   `/data/nixpilot/boot-metrics.jsonl` (retaining the last 200 boots).
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
import struct
import subprocess
from typing import Any

METRICS_JSONL = pathlib.Path("/data/nixpilot/boot-metrics.jsonl")
ESP = pathlib.Path("/boot")
MAX_HISTORY = 200


def _run(cmd: list[str], timeout: float = 5.0) -> str:
    try:
        r = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
        return (r.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _read_text(path: str) -> str:
    try:
        return pathlib.Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _read_kv(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in _read_text(path).splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _unit_timestamps(unit: str) -> dict[str, Any]:
    raw = _run(
        [
            "systemctl",
            "show",
            unit,
            "-p",
            "ActiveState",
            "-p",
            "SubState",
            "-p",
            "Result",
            "-p",
            "ExecMainStartTimestampMonotonic",
            "-p",
            "ExecMainExitTimestampMonotonic",
            "-p",
            "ActiveEnterTimestampMonotonic",
        ]
    )
    props: dict[str, str] = {}
    for line in raw.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            props[k] = v

    def _sec(key: str) -> float | None:
        try:
            v = int(props.get(key, "0"))
            return round(v / 1e6, 3) if v > 0 else None
        except ValueError:
            return None

    start_s = _sec("ExecMainStartTimestampMonotonic")
    exit_s = _sec("ExecMainExitTimestampMonotonic")
    active_s = _sec("ActiveEnterTimestampMonotonic")
    dur_s = None
    if start_s is not None and active_s is not None and active_s >= start_s:
        dur_s = round(active_s - start_s, 3)
    elif start_s is not None and exit_s is not None and exit_s >= start_s:
        dur_s = round(exit_s - start_s, 3)

    return {
        "state": props.get("ActiveState", "unknown"),
        "sub": props.get("SubState", ""),
        "start_s": start_s,
        "active_s": active_s,
        "dur_s": dur_s,
    }


def _journal_mono_ts(unit: str, pattern: str) -> tuple[float | None, str | None]:
    """Find the first matching journal line in the current boot and return (mono_s, message)."""
    raw = _run(
        ["journalctl", "-b", "-u", unit, "-o", "json", "--no-pager"], timeout=6.0
    )
    rx = re.compile(pattern)
    for line in raw.splitlines():
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        msg = str(rec.get("MESSAGE", ""))
        if rx.search(msg):
            mono_us = rec.get("__MONOTONIC_TIMESTAMP")
            mono_s = round(int(mono_us) / 1e6, 3) if mono_us is not None else None
            return mono_s, msg
    return None, None


def _dmesg_mono_ts(pattern: str) -> tuple[float | None, str | None]:
    # Prefer raw kernel ring buffer (`dmesg`) so timestamps reflect actual kernel printk time
    # rather than when journald ingested the early-boot kmsg record.
    raw = _run(["dmesg"], timeout=5.0)
    if not raw:
        raw = _run(
            ["journalctl", "-b", "-k", "-o", "short-monotonic", "--no-pager"],
            timeout=6.0,
        )
    rx = re.compile(pattern)
    for line in raw.splitlines():
        if rx.search(line):
            m = re.match(r"^\[\s*([0-9]+\.[0-9]+)\]\s*(.*)$", line)
            if m:
                return round(float(m.group(1)), 3), m.group(2)
            return None, line
    return None, None


def _read_uboot_stamps() -> dict[str, float]:
    """U-Boot stage times in ms on the Arm system counter (pkgs/xbl-uboot/ubstamp.c).

    Empty when the device booted with the fallback XBL, which does not write them.
    """
    out: dict[str, float] = {}
    for stage in ("start", "dm-f", "dm-r", "init", "ufs", "guard", "board", "dtb"):
        path = pathlib.Path(f"/proc/device-tree/chosen/u-boot,stamp-{stage}-us")
        try:
            out[stage] = int.from_bytes(path.read_bytes(), "big") / 1000
        except OSError:
            continue
    return out


def _read_uboot_health() -> dict[str, Any]:
    """Failure counts and raw reset reason registers from U-Boot (pkgs/xbl-uboot/ubdiag.c)."""
    out: dict[str, Any] = {}
    for key in ("early-failures", "hang-count", "wdt-status", "pon-regs"):
        try:
            raw = pathlib.Path(f"/proc/device-tree/chosen/u-boot,{key}").read_bytes()
        except OSError:
            continue
        name = key.replace("-", "_")
        out[name] = raw.hex() if key == "pon-regs" else int.from_bytes(raw, "big")
    return out


def _decode_ubguard_log(raw: bytes) -> list[dict[str, int]]:
    """Start history of U-Boot, oldest start first (format: DDR_HIST in ubdiag.c)."""
    names = ("early", "start_us", "hangs", "tries", "progress", "last_us", "wdt_status")
    if len(raw) < 0x220 or raw[:4] != b"HIST":
        return []
    count = struct.unpack_from("<I", raw, 4)[0]
    return [
        dict(zip(names, struct.unpack_from("<7I", raw, 0x20 + 0x20 * (n % 16))))
        for n in range(max(0, count - 16), count)
    ]


def _decode_ramoops_console(raw: bytes) -> bytes:
    """Text of a ramoops console zone (struct persistent_ram_buffer), oldest line first."""
    if len(raw) < 12 or raw[:4] != b"DBGC":
        return b""
    start, size = struct.unpack_from("<2I", raw, 4)
    data = raw[12 : 12 + size]
    # Until the ring buffer is full, start is equal to size
    return data[start:] + data[:start]


def _read_esp_log(name: str) -> bytes | None:
    """Read a file that U-Boot wrote to the ESP. None: there is no such file."""
    try:
        return (ESP / name).read_bytes()
    except OSError:
        return None


def _keep_esp_log(name: str, dest: str, data: bytes) -> None:
    """Save a U-Boot log in /data, then remove it from the ESP."""
    try:
        METRICS_JSONL.parent.mkdir(parents=True, exist_ok=True)
        METRICS_JSONL.with_name(dest).write_bytes(data)
        (ESP / name).unlink()
    except OSError as e:
        print(f"<4>U-Boot: cannot move {name} from the ESP: {e}")


def _read_ipv4(iface: str) -> str:
    raw = _run(["ip", "-4", "-o", "addr", "show", "dev", iface])
    m = re.search(r"\binet\s+([0-9.]+)", raw)
    return m.group(1) if m else ""


def _parse_duration_s(val_str: str, unit: str) -> float:
    v = float(val_str)
    if unit == "ms":
        return round(v / 1000.0, 3)
    return round(v, 3)


def _parse_systemd_analyze() -> dict[str, Any]:
    summary = _run(["systemd-analyze"])
    first_line = summary.splitlines()[0] if summary else ""
    out: dict[str, Any] = {"summary": first_line}
    for key, rx in [
        ("kernel_plus_stage2_s", r"([0-9.]+)(ms|s)\s+\(kernel\)"),
        ("userspace_s", r"([0-9.]+)(ms|s)\s+\(userspace\)"),
        ("total_s", r"=\s*([0-9.]+)(ms|s)"),
    ]:
        m = re.search(rx, first_line)
        if m:
            out[key] = _parse_duration_s(m.group(1), m.group(2))
    init_s, _ = _dmesg_mono_ts(r"Run /sbin/init as init process")
    if init_s is not None:
        out["linux_kernel_s"] = init_s
        if "kernel_plus_stage2_s" in out:
            out["stage2_init_s"] = round(
                max(0.0, out["kernel_plus_stage2_s"] - init_s), 3
            )
    return out


def _read_chrony() -> dict[str, Any]:
    tracking = _run(["chronyc", "tracking"])
    sources = _run(["chronyc", "-c", "sources"])
    info: dict[str, Any] = {}
    for line in tracking.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            k = k.strip()
            if k in ("Reference ID", "Stratum", "System time", "Leap status"):
                info[k.lower().replace(" ", "_")] = v.strip()
    selected = []
    for line in sources.splitlines():
        cols = line.split(",")
        if len(cols) >= 3:
            mode, state, name = cols[0], cols[1], cols[2]
            if state in ("*", "+", "?"):
                selected.append(f"{mode}{state}{name}")
    info["sources"] = selected
    return info


def main() -> None:
    # Wait briefly for systemd bootup to finish (zero-poll D-Bus wait) so `systemd-analyze`
    # always reports real finished boot durations instead of "Bootup is not yet finished".
    try:
        subprocess.run(
            ["systemctl", "is-system-running", "--wait"],
            capture_output=True,
            timeout=15.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        _wait_failed = True

    boot_id = _read_text("/proc/sys/kernel/random/boot_id")
    build_kv = _read_kv("/BUILD")
    cur_sys = os.path.realpath("/run/current-system")

    # Warm vs cold boot flags (RTC 12V retention + Quectel modem warm boot + ext4 clean mount)
    rtc_boot_raw = _read_text("/run/nixpilot-rtc/boot-type")
    rtc_boot_type = rtc_boot_raw.split()[0] if rtc_boot_raw else "unknown"
    rtc_delta_m = re.search(r"delta=(\d+)", rtc_boot_raw)
    rtc_delta_s = int(rtc_delta_m.group(1)) if rtc_delta_m else None

    lte_warm_ts, _ = _journal_mono_ts("lte.service", r"Modem already online")
    lte_cold_ts, _ = _journal_mono_ts("lte.service", r"Pulsing power button")
    modem_boot_type = (
        "warm"
        if lte_warm_ts is not None
        else ("cold" if lte_cold_ts is not None else "unknown")
    )

    ext4_dirty_ts, ext4_dirty_msg = _dmesg_mono_ts(
        r"EXT4-fs \(sda\d+\): recovery required"
    )
    ext4_root_clean = ext4_dirty_ts is None

    # Core systemd-analyze & critical chain
    sa = _parse_systemd_analyze()
    crit_chain = _run(
        [
            "systemd-analyze",
            "critical-chain",
            "nixpilot-ui.service",
            "comma.service",
            "multi-user.target",
        ]
    )

    # U-Boot stage times before Linux
    uboot = _read_uboot_stamps()
    uboot_health = _read_uboot_health()
    ubguard_log = None
    if (raw := _read_esp_log("UBGUARD.LOG")) is not None:
        ubguard_log = _decode_ubguard_log(raw)
        _keep_esp_log("UBGUARD.LOG", f"ubguard-{boot_id}.log", raw)
    hang_console = None
    if (raw := _read_esp_log("RAMOOPS.LOG")) is not None:
        hang_console = f"hang-console-{boot_id}.log"
        _keep_esp_log("RAMOOPS.LOG", hang_console, _decode_ramoops_console(raw))

    # UI timings
    magic_u = _unit_timestamps("magic.service")
    ui_u = _unit_timestamps("nixpilot-ui.service")
    ui_frame_ts, ui_frame_msg = _journal_mono_ts(
        "nixpilot-ui.service", r"first frame presented in"
    )
    ui_frame_ms = None
    if ui_frame_msg:
        m = re.search(r"first frame presented in\s+([0-9.]+)\s*ms", ui_frame_msg)
        if m:
            ui_frame_ms = float(m.group(1))

    # Wi-Fi timings
    rmtfs_u = _unit_timestamps("rmtfs.service")
    wpa_u = _unit_timestamps("wpa_supplicant-wlan0.service")
    wlan0_drv_ts, _ = _dmesg_mono_ts(r"ath10k_snoc.*htt-ver")
    wifi_conn_ts, _wifi_conn_msg = _journal_mono_ts(
        "wpa_supplicant-wlan0.service", r"CTRL-EVENT-CONNECTED"
    )
    wifi_dhcp_ts, _ = _journal_mono_ts(
        "systemd-networkd.service", r"wlan0:.*DHCPv4 address"
    )
    wifi_ip = _read_ipv4("wlan0")

    # LTE & Modem timings
    lte_u = _unit_timestamps("lte.service")
    modem_u = _unit_timestamps("modem.service")
    modem_conn_ts, _ = _journal_mono_ts("modem.service", r"CONNECTING -> CONNECTED")
    modem_nitz_ts, modem_nitz_msg = _journal_mono_ts(
        "modem.service", r"NITZ timezone ->"
    )
    _modem_time_ts, modem_time_msg = _journal_mono_ts(
        "modem.service", r"(NITZ|QLTS|chrony|time)"
    )
    tz_u = _unit_timestamps("nixpilot-timezone.service")
    modem_shm: dict[str, Any] = {}
    try:
        modem_shm = json.loads(_read_text("/dev/shm/modem"))
    except (OSError, ValueError):
        modem_shm = {}
    lte_ip = _read_ipv4("usb1") or _read_ipv4("usb0")

    # RTC / GNSS / Chrony timings
    rtc_u = _unit_timestamps("nixpilot-rtc-offset.service")
    gnss_u = _unit_timestamps("nixpilot-gnss-timesync.service")
    gnss_lock_ts, gnss_lock_msg = _journal_mono_ts(
        "nixpilot-gnss-timesync.service", r"locked UTC|no GNSS UTC lock"
    )
    chrony = _read_chrony()

    # Services health & Panda readiness
    comma_u = _unit_timestamps("comma.service")
    panda_start_ts, _ = _journal_mono_ts("comma.service", r"pandad\.flash_and_connect")
    panda_ready_ts, panda_ready_msg = _journal_mono_ts(
        "comma.service", r"connected to panda\b|connected to .* over SPI"
    )
    panda_flash_ts, _ = _journal_mono_ts("comma.service", r"flashing panda")
    ts_u = _unit_timestamps("tailscaled.service")
    failed_raw = _run(["systemctl", "--failed", "--no-legend", "--plain"])
    failed_units = [l.split()[0] for l in failed_raw.splitlines() if l.strip()]

    record: dict[str, Any] = {
        "boot_id": boot_id,
        "timestamp_utc": datetime.datetime.now(datetime.UTC).isoformat(
            timespec="seconds"
        ),
        "profile": build_kv.get("profile", ""),
        "kernel": build_kv.get("kernel", ""),
        "rev": build_kv.get("nixpilot_rev", ""),
        "system": cur_sys,
        "boot_flags": {
            "rtc_boot_type": rtc_boot_type,
            "rtc_delta_s": rtc_delta_s,
            "modem_boot_type": modem_boot_type,
            "ext4_root_clean": ext4_root_clean,
            "ext4_dirty_msg": ext4_dirty_msg,
        },
        "uboot_stamps_ms": uboot,
        "uboot_health": uboot_health,
        "ubguard_log": ubguard_log,
        "hang_console": hang_console,
        "systemd_analyze": sa,
        "ui": {
            "magic": magic_u,
            "nixpilot_ui": ui_u,
            "first_frame_s": ui_frame_ts,
            "first_frame_dur_ms": ui_frame_ms,
        },
        "wifi": {
            "rmtfs": rmtfs_u,
            "ath10k_ready_s": wlan0_drv_ts,
            "wpa_supplicant": wpa_u,
            "connected_s": wifi_conn_ts,
            "dhcp_s": wifi_dhcp_ts,
            "ipv4": wifi_ip,
        },
        "lte": {
            "lte_unit": lte_u,
            "modem_unit": modem_u,
            "connected_s": modem_conn_ts,
            "nitz_tz_s": modem_nitz_ts,
            "nitz_tz_msg": modem_nitz_msg,
            "time_msg": modem_time_msg,
            "timezone_unit": tz_u,
            "operator": modem_shm.get("operator", ""),
            "network_type": modem_shm.get("network_type", ""),
            "modem_ip": modem_shm.get("ip_address", ""),
            "ecm_ip": lte_ip,
        },
        "time_sync": {
            "rtc_offset_unit": rtc_u,
            "gnss_timesync_unit": gnss_u,
            "gnss_ts": gnss_lock_ts,
            "gnss_msg": gnss_lock_msg,
            "chrony": chrony,
        },
        "panda": {
            "start_s": panda_start_ts,
            "ready_s": panda_ready_ts,
            "flashed": panda_flash_ts is not None,
            "msg": panda_ready_msg,
        },
        "services": {
            "comma": comma_u,
            "tailscaled": ts_u,
            "failed": failed_units,
        },
    }

    def _fmt_s(v: float | None) -> str:
        return f"{v:.3f}s" if isinstance(v, (int, float)) else "n/a"

    def _fmt_ms(v: float | None) -> str:
        return f"{v:.1f}ms" if isinstance(v, (int, float)) else "n/a"

    # 1. Print structured human-readable report to stdout (stored in journald tagged with _BOOT_ID)
    print("========== nixpilot boot metrics ==========")
    print(
        f"boot_id={boot_id} profile={record['profile']} rev={record['rev']} "
        f"rtc={rtc_boot_type}"
        + (f"(+{rtc_delta_s}s)" if rtc_delta_s is not None else "")
        + f" modem={modem_boot_type} ext4_clean={ext4_root_clean}"
    )
    if uboot:
        print("U-Boot: " + " ".join(f"{k}={v:.1f}ms" for k, v in uboot.items()))
    else:
        print("U-Boot: no stamps (fallback XBL)")
    if uboot_health:
        print("U-Boot health: " + " ".join(f"{k}={v}" for k, v in uboot_health.items()))
    # "<4>": journald stores the line as a warning. A hang count of 1 is a normal start.
    if uboot_health.get("early_failures", 0) or uboot_health.get("hang_count", 1) > 1:
        print("<4>U-Boot: one or more starts before this one did not get to Linux")
    if hang_console:
        print(
            f"<4>U-Boot: a watchdog bite ended an earlier start, kernel console: {METRICS_JSONL.with_name(hang_console)}"
        )
    if ubguard_log is not None:
        print(f"<4>U-Boot: ubguard ran its recovery, last starts: {ubguard_log}")
    print(
        f"systemd-analyze: {sa.get('summary', 'n/a')} "
        f"[linux={_fmt_s(sa.get('linux_kernel_s'))} stage2={_fmt_s(sa.get('stage2_init_s'))}]"
    )
    print(
        f"UI: magic={_fmt_s(magic_u['active_s'])} nixpilot-ui={_fmt_s(ui_u['start_s'])}->{_fmt_s(ui_u['active_s'])} "
        f"first_frame={_fmt_s(ui_frame_ts)} ({_fmt_ms(ui_frame_ms)}) comma={_fmt_s(comma_u['active_s'])} "
        f"panda={_fmt_s(panda_start_ts)}->{_fmt_s(panda_ready_ts)}"
        + (" (flashed)" if panda_flash_ts is not None else "")
    )
    print(
        f"Wi-Fi: ath10k={_fmt_s(wlan0_drv_ts)} wpa={_fmt_s(wpa_u['active_s'])} "
        f"connected={_fmt_s(wifi_conn_ts)} dhcp={_fmt_s(wifi_dhcp_ts)} ip={wifi_ip or 'none'}"
    )
    print(
        f"LTE: lte={_fmt_s(lte_u['start_s'])}->{_fmt_s(lte_u['active_s'])} ({modem_boot_type}) "
        f"modem_conn={_fmt_s(modem_conn_ts)} nitz_tz={_fmt_s(modem_nitz_ts)} "
        f"op={modem_shm.get('operator', '')} ip={modem_shm.get('ip_address', '') or lte_ip or 'none'}"
    )
    print(
        f"Time/RTC: rtc_offset={_fmt_s(rtc_u['active_s'])} gnss={gnss_u['state']}({gnss_lock_msg or 'skipped'}) "
        f"chrony_ref={chrony.get('reference_id', 'n/a')} leap={chrony.get('leap_status', 'n/a')}"
    )
    print(
        f"Health: tailscaled={ts_u['state']} failed={len(failed_units)} ({','.join(failed_units) or 'none'})"
    )
    if crit_chain:
        print("--- critical-chain ---")
        print(crit_chain)
    print("===========================================")

    # 2. Persist compact JSONL history on /data/nixpilot/boot-metrics.jsonl (last 200 boots)
    try:
        METRICS_JSONL.parent.mkdir(parents=True, exist_ok=True)
        lines: list[str] = []
        if METRICS_JSONL.exists():
            lines = [
                l
                for l in METRICS_JSONL.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
                if l.strip()
            ]
        lines.append(json.dumps(record, separators=(",", ":")))
        if len(lines) > MAX_HISTORY:
            lines = lines[-MAX_HISTORY:]
        tmp = METRICS_JSONL.with_suffix(".jsonl.tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp.replace(METRICS_JSONL)
    except OSError as e:
        print(f"nixpilot-boot-metrics: failed to write {METRICS_JSONL}: {e}")


if __name__ == "__main__":
    main()
