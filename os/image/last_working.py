#!/usr/bin/env python3
"""Track the last known-working NixOS specialisation as a persistent Nix GC root.

Monitors onroad drives (IsOffroad 0 -> 1) and promotes `/run/current-system` to:
  - GC root symlink: /nix/var/nix/gcroots/nixpilot-last-working
  - Metadata JSON:   /data/nixpilot/last-working.json

Promotion requires a completed drive meeting all safety/health criteria:
  - duration >= 120 s, distance >= 800 m (~0.5 mi), max speed >= 6.7 m/s (~15 mph)
  - lateral control active >= 15 s
  - zero steerFaultPermanent, steerFaultTemporary, accFaulted, safetyRxInvalid,
    panda hardware/redundancy faults, or mid-drive comma.service restarts.
"""

import argparse
import gc
import json
import os
import pwd
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

GCROOT_PATH = Path(
    os.environ.get(
        "NIXPILOT_LAST_WORKING_GCROOT", "/nix/var/nix/gcroots/nixpilot-last-working"
    )
)
META_JSON_PATH = Path(
    os.environ.get("NIXPILOT_LAST_WORKING_META", "/data/nixpilot/last-working.json")
)
PARAMS_DIR = Path(os.environ.get("NIXPILOT_PARAMS_DIR", "/data/params/d"))
CURRENT_SYSTEM = Path(os.environ.get("NIXPILOT_CURRENT_SYSTEM", "/run/current-system"))
SYSTEMCTL_BIN = os.environ.get("NIXPILOT_SYSTEMCTL", "systemctl")

DRIVING_PARAM_KEYS = (
    "OpenpilotEnabledToggle",
    "AlwaysOnLateral",
    "AlwaysOnDM",
    "ExperimentalMode",
    "AlphaLongitudinalEnabled",
    "DisengageOnAccelerator",
    "IsLdwEnabled",
    "IsMetric",
    "LongitudinalPersonality",
    "MapdSettings",
    "RecordFront",
)

MIN_DURATION_S = float(os.environ.get("NIXPILOT_MIN_DRIVE_S", "120"))
MIN_DISTANCE_M = float(os.environ.get("NIXPILOT_MIN_DIST_M", "800"))
MIN_MAX_SPEED_MS = float(os.environ.get("NIXPILOT_MIN_SPEED_MS", "6.7"))
MIN_LAT_ACTIVE_S = float(os.environ.get("NIXPILOT_MIN_LAT_S", "15"))


def log(msg: str) -> None:
    print(f"nixpilot-last-working: {msg}", file=sys.stderr, flush=True)


def read_kv_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for raw in path.read_text().splitlines():
            if "=" in raw:
                k, v = raw.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def read_param(name: str) -> str:
    try:
        return (PARAMS_DIR / name).read_text().strip()
    except OSError:
        return ""


def atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def atomic_symlink(link: Path, target: str) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp = link.with_name(f".{link.name}.tmp.{os.getpid()}")
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    os.symlink(target, tmp)
    os.replace(tmp, link)


def get_comma_pid() -> str:
    try:
        r = subprocess.run(
            [SYSTEMCTL_BIN, "show", "-p", "MainPID", "--value", "comma.service"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def is_comma_active() -> bool:
    try:
        r = subprocess.run(
            [SYSTEMCTL_BIN, "is-active", "--quiet", "comma.service"],
            timeout=3,
            check=False,
        )
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def resolve_spec_meta(target: str) -> dict[str, str]:
    p = Path(target)
    meta = read_kv_file(p / "nixpilot-meta")
    if not meta.get("rev"):
        build = read_kv_file(Path("/BUILD"))
        if os.path.realpath(str(CURRENT_SYSTEM)) == target:
            meta.setdefault("profile", build.get("profile", "base"))
            meta.setdefault("kernel", build.get("kernel", ""))
            meta.setdefault("camera", build.get("camera", ""))
            if build.get("nixpilot_rev"):
                meta["rev"] = build["nixpilot_rev"]
    return meta


def snapshot_driving_params() -> dict[str, str | None]:
    snap: dict[str, str | None] = {}
    for key in DRIVING_PARAM_KEYS:
        p = PARAMS_DIR / key
        try:
            snap[key] = p.read_text() if p.exists() else None
        except OSError:
            snap[key] = None
    return snap


def restore_driving_params(params: dict[str, str | None]) -> int:
    if not params:
        return 0
    PARAMS_DIR.mkdir(parents=True, exist_ok=True)
    uid = gid = -1
    try:
        pw = pwd.getpwnam("comma")
        uid, gid = pw.pw_uid, pw.pw_gid
    except KeyError:
        pass

    restored = 0
    for key in DRIVING_PARAM_KEYS:
        if key not in params:
            continue
        val = params[key]
        dst = PARAMS_DIR / key
        if val is None:
            try:
                dst.unlink()
                restored += 1
            except FileNotFoundError:
                pass
            continue
        tmp = PARAMS_DIR / f".{key}.tmp.{os.getpid()}"
        with open(tmp, "w") as f:
            f.write(str(val))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        if uid >= 0 and os.geteuid() == 0:
            os.chown(tmp, uid, gid)
        os.replace(tmp, dst)
        restored += 1
    return restored


def promote(
    target: str,
    *,
    reason: str = "clean-drive",
    route: str = "",
    duration_s: float = 0.0,
    distance_mi: float = 0.0,
    lat_active_s: float = 0.0,
    max_mph: float = 0.0,
    driving_params: dict[str, str | None] | None = None,
) -> dict:
    real_target = os.path.realpath(target)
    if not os.path.isdir(real_target) or not os.path.exists(
        os.path.join(real_target, "bin", "switch-to-configuration")
    ):
        raise SystemExit(f"error: invalid NixOS system target: {real_target}")

    meta = resolve_spec_meta(real_target)
    params_snap = (
        driving_params if driving_params is not None else snapshot_driving_params()
    )
    record = {
        "target": real_target,
        "profile": meta.get("profile", "base"),
        "kernel": meta.get("kernel", ""),
        "camera": meta.get("camera", ""),
        "rev": meta.get("rev", "unknown"),
        "reason": reason,
        "route": route,
        "duration_s": round(duration_s, 1),
        "distance_mi": round(distance_mi, 2),
        "lat_active_s": round(lat_active_s, 1),
        "max_mph": round(max_mph, 1),
        "driving_params": params_snap,
        "promoted_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    atomic_symlink(GCROOT_PATH, real_target)
    atomic_write_json(META_JSON_PATH, record)
    log(
        f"promoted {real_target} (profile={record['profile']} rev={record['rev']} "
        f"reason={reason} dist={record['distance_mi']}mi dur={record['duration_s']}s)"
    )
    return record


def cmd_status(_args: argparse.Namespace) -> int:
    if not GCROOT_PATH.is_symlink():
        print("last-working: none recorded")
        return 0
    target = os.path.realpath(str(GCROOT_PATH))
    exists = os.path.isdir(target)
    meta = {}
    try:
        meta = json.loads(META_JSON_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        meta = {}
    cur = os.path.realpath(str(CURRENT_SYSTEM)) if CURRENT_SYSTEM.exists() else ""
    active_tag = " [ACTIVE]" if cur == target else ""
    missing_tag = " [MISSING FROM STORE!]" if not exists else ""
    prof = meta.get("profile") or resolve_spec_meta(target).get("profile", "unknown")
    rev = meta.get("rev") or resolve_spec_meta(target).get("rev", "unknown")
    print(f"last-working: {prof} ({rev}){active_tag}{missing_tag}")
    print(f"  target: {target}")
    if meta:
        print(
            f"  promoted: {meta.get('promoted_at', '?')} "
            f"(reason={meta.get('reason', '?')}, dist={meta.get('distance_mi', 0)}mi, "
            f"dur={meta.get('duration_s', 0)}s, lat={meta.get('lat_active_s', 0)}s, route={meta.get('route', '')})"
        )
        dp = meta.get("driving_params") or {}
        if dp:
            summary = ", ".join(
                f"{k}={v.strip() if isinstance(v, str) and len(v) <= 16 else ('set' if v is not None else 'unset')}"
                for k, v in sorted(dp.items())
                if v is not None
            )
            print(f"  settings: {summary}")
    return 0


def cmd_mark(args: argparse.Namespace) -> int:
    target = args.target or os.path.realpath(str(CURRENT_SYSTEM))
    promote(target, reason=args.reason)
    return 0


def cmd_restore_params(_args: argparse.Namespace) -> int:
    try:
        meta = json.loads(META_JSON_PATH.read_text())
    except (OSError, ValueError) as e:
        log(f"no metadata to restore driving params from: {e}")
        return 0
    dp = meta.get("driving_params")
    if not isinstance(dp, dict) or not dp:
        log("no driving_params snapshot in last-working metadata")
        return 0
    n = restore_driving_params(dp)
    log(f"restored {n} driving setting(s) from {META_JSON_PATH}")
    return 0


def watch_drive() -> None:
    """Monitor one onroad session (IsOffroad == '0' until '1') and promote if clean."""
    # Lazy import so status/mark don't require openpilot/cereal
    from openpilot.cereal import messaging

    spec = os.path.realpath(str(CURRENT_SYSTEM))
    drive_params = snapshot_driving_params()
    comma_pid = get_comma_pid()
    start_t = time.monotonic()
    last_car_state_t: float | None = None
    last_car_control_t: float | None = None
    last_pid_check = start_t

    dist_m = 0.0
    max_v = 0.0
    lat_active_s = 0.0
    disqualified: str | None = None
    route = ""

    log(f"onroad session started on {spec} (comma_pid={comma_pid})")
    sm = messaging.SubMaster(["carState", "carControl", "pandaStates"])
    try:
        while read_param("IsOffroad") == "0":
            sm.update(200)
            now = time.monotonic()

            if not route:
                route = read_param("CurrentRoute")

            if sm.updated["carState"]:
                if last_car_state_t is not None:
                    cs_dt = now - last_car_state_t
                    if not (0.0 < cs_dt < 5.0):
                        cs_dt = 0.0
                else:
                    cs_dt = 0.0
                last_car_state_t = now
                cs = sm["carState"]
                v = max(0.0, float(cs.vEgo))
                dist_m += v * cs_dt
                max_v = max(max_v, v)
                if disqualified is None:
                    if cs.steerFaultPermanent:
                        disqualified = "steerFaultPermanent"
                    elif cs.steerFaultTemporary:
                        disqualified = "steerFaultTemporary"
                    elif cs.accFaulted:
                        disqualified = "accFaulted"

            if sm.updated["carControl"]:
                if last_car_control_t is not None:
                    cc_dt = now - last_car_control_t
                    if not (0.0 < cc_dt < 5.0):
                        cc_dt = 0.0
                else:
                    cc_dt = 0.0
                last_car_control_t = now
                if sm["carControl"].latActive:
                    lat_active_s += cc_dt

            if sm.updated["pandaStates"] and disqualified is None:
                for ps in sm["pandaStates"]:
                    if ps.safetyRxInvalid:
                        disqualified = "safetyRxInvalid"
                        break
                    flts = [str(f) for f in ps.faults]
                    if flts:
                        disqualified = f"pandaFaults:{','.join(flts)}"
                        break

            if now - last_pid_check >= 5.0:
                last_pid_check = now
                cur_pid = get_comma_pid()
                if disqualified is None and (
                    (comma_pid and cur_pid and cur_pid != comma_pid)
                    or not is_comma_active()
                ):
                    disqualified = f"commaRestarted({comma_pid}->{cur_pid})"
                if (
                    disqualified is None
                    and os.path.realpath(str(CURRENT_SYSTEM)) != spec
                ):
                    disqualified = "profileSwitchedMidDrive"
    finally:
        # Release all /dev/shm/msgq_* subscriptions cleanly before sleeping offroad
        del sm
        gc.collect()

    duration_s = time.monotonic() - start_t
    dist_mi = dist_m / 1609.344
    max_mph = max_v * 2.236936

    if disqualified is not None:
        log(
            f"drive ended without promotion: disqualified={disqualified} "
            f"(dur={duration_s:.0f}s dist={dist_mi:.2f}mi max={max_mph:.1f}mph lat={lat_active_s:.0f}s)"
        )
        return

    if duration_s < MIN_DURATION_S:
        log(
            f"drive ended without promotion: dur={duration_s:.0f}s < {MIN_DURATION_S:.0f}s"
        )
        return
    if dist_m < MIN_DISTANCE_M:
        log(
            f"drive ended without promotion: dist={dist_m:.0f}m < {MIN_DISTANCE_M:.0f}m"
        )
        return
    if max_v < MIN_MAX_SPEED_MS:
        log(
            f"drive ended without promotion: max_v={max_mph:.1f}mph < {MIN_MAX_SPEED_MS * 2.236936:.1f}mph"
        )
        return
    if lat_active_s < MIN_LAT_ACTIVE_S:
        log(
            f"drive ended without promotion: lat_active={lat_active_s:.0f}s < {MIN_LAT_ACTIVE_S:.0f}s"
        )
        return
    if os.path.realpath(str(CURRENT_SYSTEM)) != spec:
        log("drive ended without promotion: active system changed")
        return

    promote(
        spec,
        reason="clean-drive",
        route=route,
        duration_s=duration_s,
        distance_mi=dist_mi,
        lat_active_s=lat_active_s,
        max_mph=max_mph,
        driving_params=drive_params,
    )


def cmd_watch_once(_args: argparse.Namespace) -> int:
    try:
        if read_param("IsOffroad") == "0":
            watch_drive()
    except Exception as e:  # noqa: BLE001
        log(f"watcher error: {e}")
    return 0


def cmd_watch(_args: argparse.Namespace) -> int:
    log(
        f"watcher started (min dur={MIN_DURATION_S:.0f}s, dist={MIN_DISTANCE_M:.0f}m, "
        f"speed={MIN_MAX_SPEED_MS * 2.236936:.1f}mph, lat={MIN_LAT_ACTIVE_S:.0f}s)"
    )
    while True:
        try:
            if read_param("IsOffroad") == "0":
                watch_drive()
        except Exception as e:  # noqa: BLE001
            log(f"watcher error: {e}")
        time.sleep(2.0)


def main() -> int:
    p = argparse.ArgumentParser(
        description="NixOS last-working specialisation GC root manager"
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Show current last-working GC root and metadata")
    p_mark = sub.add_parser(
        "mark", help="Manually pin a NixOS system path as last-working"
    )
    p_mark.add_argument(
        "--target",
        default="",
        help="NixOS system store path (default: /run/current-system)",
    )
    p_mark.add_argument("--reason", default="manual", help="Promotion reason tag")
    sub.add_parser(
        "restore-params",
        help="Restore driving settings snapshot from last-working metadata",
    )
    sub.add_parser("watch", help="Watch drives and auto-promote clean completed drives")
    sub.add_parser(
        "watch-once",
        help="Watch a single active onroad drive (for systemd.paths event activation)",
    )

    args = p.parse_args()
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "mark":
        return cmd_mark(args)
    if args.cmd == "restore-params":
        return cmd_restore_params(args)
    if args.cmd == "watch":
        return cmd_watch(args)
    if args.cmd == "watch-once":
        return cmd_watch_once(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
