"""Wait for the driver before a live switch, and for openpilot after it (os/modules/live-switch.nix).

  wait   nixpilot-disengaged.service: exit 0 when the driving stack can stop
  ready  nixpilot-ready.service: exit 0 when the new driving stack works

The UI (pkgs/nixpilot-ui/src/state.rs) shows BANNER. Each banner has an end time, so an old one goes away.
"""

import json
import os
import sys
import time
from pathlib import Path

BANNER = Path("/dev/shm/nixpilot-live-switch-armed")
# openpilot's card.py reads these two one time, if they are less than 120 s old
CAR_PARAMS = Path("/dev/shm/nixpilot-live-switch-car-params")
NAV_DEST = Path("/dev/shm/nixpilot-live-switch-nav-dest")
PROFILE = Path("/run/nixpilot-switch-profile")

WAIT_S = float(os.environ.get("NIXPILOT_DISENGAGE_TIMEOUT", "600"))
READY_S = float(os.environ.get("NIXPILOT_READY_TIMEOUT", "60"))
STABLE_TICKS = 5  # 0.1 s each
OFFROAD_STABLE_S = 5.0  # hardwared reports "not started" for a moment after each start

CONTROL_TOPICS = ("carState", "selfdriveState", "carControl", "pandaStates")


def write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.chmod(0o644)
    tmp.replace(path)


def banner(
    state: str, ttl: float, detail: str, *, nav: bool = False, total: float = WAIT_S
) -> None:
    try:
        profile = PROFILE.read_text().strip()
    except OSError:
        profile = ""
    text = (
        f"state={state}\nprofile={profile}\ndetail={detail}\nnav_saved={int(nav)}\n"
        f"total={int(total)}\nexpires={int(time.time() + ttl)}\n"
    )
    write_atomic(BANNER, text.encode())


def fresh(sm, topic: str) -> bool:
    return bool(sm.seen[topic] and sm.alive[topic])


def blocker(sm) -> str | None:
    """What the driver must do before the stack can stop. None: it can stop."""
    if fresh(sm, "deviceState") and not sm["deviceState"].started:
        return None
    if fresh(sm, "carState") and sm["carState"].gearShifter == "park":
        return None
    # Without these topics the state is not known: wait
    if not all(fresh(sm, t) for t in CONTROL_TOPICS):
        return "Waiting for car state"
    cs, sd, cc = sm["carState"], sm["selfdriveState"], sm["carControl"]
    if cs.cruiseState.enabled:
        return "Turn ACC & Main CC OFF"
    if cs.cruiseState.available:
        return "Turn Main CC OFF"
    if sd.enabled or sd.active or cc.enabled or cc.latActive or cc.longActive:
        return "Disengage openpilot"
    pandas = list(sm["pandaStates"])
    if not pandas or any(p.controlsAllowed for p in pandas):
        return "Disengage openpilot"
    return None


def save_drive_state(sm) -> bool:
    """Keep the car and the destination for the next start of card.py. True: there is a destination."""
    from openpilot.common.params import Params

    try:
        params = Params()
        in_drive = (
            fresh(sm, "carState")
            and sm["deviceState"].started
            and sm["carState"].gearShifter != "park"
        )
        raw = params.get("CarParamsCache") or params.get("CarParamsPersistent")
        if in_drive and raw:
            write_atomic(CAR_PARAMS, raw)
        nav = params.get("NavDestination")
        if isinstance(nav, dict) and nav:
            write_atomic(NAV_DEST, json.dumps(nav).encode())
            return True
    except Exception as e:  # noqa: BLE001 (the switch is possible without this state)
        print(f"cannot save the drive state: {e}", file=sys.stderr)
    return False


def wait() -> int:
    from openpilot.cereal import messaging

    sm = messaging.SubMaster(["deviceState", *CONTROL_TOPICS])
    deadline = time.monotonic() + WAIT_S
    stable = 0
    shown, shown_at = "", 0.0
    while (now := time.monotonic()) < deadline:
        sm.update(100)
        reason = blocker(sm)
        if reason is None:
            stable += 1
            if stable >= STABLE_TICKS:
                nav = save_drive_state(sm)
                banner("switching", 90, "Keep Main CC OFF", nav=nav)
                print("the driving stack can stop")
                return 0
        else:
            stable = 0
            if reason != shown or now - shown_at > 1.0:
                if reason != shown:
                    print(f"waiting: {reason}", flush=True)
                banner("armed", deadline - now + 2, reason)
                shown, shown_at = reason, now
        time.sleep(0.1)
    BANNER.unlink(missing_ok=True)
    print(f"no safe moment in {WAIT_S:.0f} s: {shown}", file=sys.stderr)
    return 1


def ready() -> int:
    from openpilot.cereal import messaging

    topics = ("modelV2", "carState", "selfdriveState")
    sm = messaging.SubMaster(["deviceState", *topics])
    start_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    deadline = time.monotonic() + READY_S
    frames = dict.fromkeys(topics, 0)
    offroad_since = None
    nav = NAV_DEST.exists()
    shown_at = 0.0
    while (now := time.monotonic()) < deadline:
        if now - shown_at > 1.0:
            banner("switching", 10, "Loading driving model...", nav=nav)
            shown_at = now
        sm.update(100)
        for t in topics:
            if sm.updated[t] and sm.logMonoTime[t] > start_ns:
                frames[t] += 1
        if all(n >= 2 for n in frames.values()):
            banner(
                "done", 5, "Nav restored · Ready" if nav else "Ready to engage", nav=nav
            )
            return 0
        if fresh(sm, "deviceState") and not sm["deviceState"].started:
            offroad_since = offroad_since or now
            if now - offroad_since > OFFROAD_STABLE_S:
                banner("done", 5, "Update active")
                return 0
        else:
            offroad_since = None
    banner("failed", 8, "openpilot is not ready")
    print(f"openpilot is not ready after {READY_S:.0f} s: {frames}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit({"wait": wait, "ready": ready}[sys.argv[1]]())
