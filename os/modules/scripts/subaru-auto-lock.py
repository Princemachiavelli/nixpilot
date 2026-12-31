"""Keep a parked Subaru locked, with MySubaru remote services (os/modules/subaru-auto-lock.nix).

The service loop uses only the standard library, so it costs little memory onroad. LOCK_DELAY_S after a drive, and
then each CHECK_S while offroad, it starts "check" as a separate process, which:

  asks the car for its state   the state on the Subaru server is only that of the last ignition off
  stops                        when it is locked, when a door is open, or when the ignition is on
  locks                        and only then: a lock command can flash the lights or sound the horn

"check --dry-run" reports what it would do.

With NTFY_URL it also sends a message: when it locked an unlocked car, when a door or window is open, and when the
12 V battery is low. Each open door, window or low battery gives one message, not one for each check.
"""

import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

CONFIG = Path(os.environ.get("AUTO_LOCK_CONFIG", "/data/subarulink/subarulink.cfg"))
OFFROAD = Path(os.environ.get("AUTO_LOCK_OFFROAD_FILE", "/data/params/d/IsOffroad"))
STATE_DIR = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/nixpilot-auto-lock"))
LOCK_DELAY_S = float(os.environ.get("AUTO_LOCK_DELAY_S", "60"))
CHECK_S = float(os.environ.get("AUTO_LOCK_CHECK_S", "1800"))
NTFY_URL = os.environ.get("AUTO_LOCK_NTFY_URL", "")
LOW_BATTERY_V = float(os.environ.get("AUTO_LOCK_LOW_BATTERY_V", "12.0"))
OPENPILOT_PYTHON = os.environ.get(
    "AUTO_LOCK_OPENPILOT_PYTHON", "/run/current-system/sw/bin/nixpilot-python"
)

TICK_S = 5.0
RETRY_S = 120.0  # a door is open, no network, or the server does not answer
MAX_RETRIES = 5
CHECK_TIMEOUT_S = 420.0
BLOCK_S = 86400.0

# Exit codes of "check"
OK = 0
RETRY = 75
REFUSED = 77  # wrong login or PIN: more attempts can lock the Subaru account

DOORS = ("FRONT_LEFT", "FRONT_RIGHT", "REAR_LEFT", "REAR_RIGHT", "BOOT")
# The hood does not stop the lock command, but gives a message
OPENINGS = {
    **{f"DOOR_{d}_POSITION": d for d in DOORS},
    "DOOR_ENGINE_HOOD_POSITION": "HOOD",
    **{f"WINDOW_{w}_STATUS": f"{w}_WINDOW" for w in DOORS[:4]},
    "WINDOW_SUNROOF_STATUS": "SUNROOF",
}
NAMES = {
    "BOOT": "tailgate",
    "FRONT_LEFT": "front left door",
    "FRONT_RIGHT": "front right door",
}
NAMES |= {"REAR_LEFT": "rear left door", "REAR_RIGHT": "rear right door"}
BATTERY_RECOVERY_V = 0.3
# pandad measures the voltage. This needs the Python of openpilot, thus a process of its own.
READ_VOLTAGE = """
import time
import openpilot.cereal.messaging as messaging
sm = messaging.SubMaster(["peripheralState"])
end, values = time.monotonic() + 15, []
while time.monotonic() < end and len(values) < 5:
    sm.update(1000)
    if sm.updated["peripheralState"] and sm["peripheralState"].voltage > 0:
        values.append(sm["peripheralState"].voltage)
if values:
    print("mV", sorted(values)[len(values) // 2])
"""
REFUSALS = (
    "invalidAccount",
    "InvalidCredentials",
    "passwordWarning",
    "accountLocked",
    "tooManyAttempts",
    "2FA",
)


def log(msg: str) -> None:
    print(msg, flush=True)


def is_offroad() -> bool:
    try:
        return OFFROAD.read_text().strip() == "1"
    except OSError:
        return False


# --- messages


def notify(message: str) -> bool:
    """Send one message. True when it was sent, or when there is no address for messages."""
    log(f"message: {message}")
    if not NTFY_URL:
        return True
    try:
        request = urllib.request.Request(NTFY_URL, data=message.encode(), method="POST")
        with urllib.request.urlopen(request, timeout=15):
            return True
    except (OSError, ValueError) as e:
        log(f"message not sent: {type(e).__name__}")
        return False


def name(part: str) -> str:
    return NAMES.get(part, part.lower().replace("_", " "))


def names(parts: list[str]) -> str:
    return ", ".join(name(p) for p in parts)


def find_open(status: dict) -> list[str]:
    # A window can also be VENTED, a sunroof TILT and more. None and UNKNOWN say nothing.
    closed = ("CLOSED", "CLOSE", "UNKNOWN", None)
    return [part for key, part in OPENINGS.items() if status.get(key) not in closed]


def report_open(opened: list[str]) -> None:
    """One message for each set of open parts. A part that closes gives no message."""
    file = STATE_DIR / "reported-open"
    try:
        reported = file.read_text().split()
    except OSError:
        reported = []
    if set(opened) - set(reported) and not notify(f"Car: open: {names(opened)}"):
        return  # try again at the next check
    file.write_text(" ".join(opened))


def read_voltage() -> float | None:
    try:
        out = subprocess.run(
            [OPENPILOT_PYTHON, "-c", READ_VOLTAGE],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            cwd="/",
        ).stdout
        return int(out.split("mV")[1]) / 1000
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None


def report_battery(volts: float | None) -> None:
    file = STATE_DIR / "reported-battery"
    if volts is None:
        log("no battery voltage")
    elif volts < LOW_BATTERY_V:
        if not file.exists() and notify(f"Car: 12 V battery is low: {volts:.2f} V"):
            file.touch()
    elif volts >= LOW_BATTERY_V + BATTERY_RECOVERY_V:
        file.unlink(missing_ok=True)


# --- check: one look at the car


def decide(status: dict, lock_sent: bool) -> tuple[str, str]:
    """Return ("locked" | "wait" | "lock", reason) for the state that the car reports."""
    ignition = status.get("VEHICLE_STATE_TYPE")
    if ignition in ("IGN-ON", "IGN-ACC"):
        return "wait", f"ignition is on ({ignition})"
    opened = [d for d in DOORS if status.get(f"DOOR_{d}_POSITION") == "OPEN"]
    if opened:
        return "wait", f"open: {', '.join(opened)}"
    locks = {d: status.get(f"LOCK_{d}_STATUS") for d in DOORS}
    unlocked = [d for d, s in locks.items() if s == "UNLOCKED"]
    if unlocked:
        return "lock", f"unlocked: {', '.join(unlocked)}"
    unknown = [d for d, s in locks.items() if s != "LOCKED"]
    if not unknown:
        return "locked", "all doors are locked"
    # Some cars report UNKNOWN after a remote command. Do not send the command again each time.
    if lock_sent:
        return "locked", "state unknown after our lock command"
    return "lock", f"state unknown: {', '.join(unknown)}"


def pick_vin(vins: list[str], default: str | None) -> str | None:
    if default in vins:
        return default
    return vins[0] if len(vins) == 1 else None


async def fresh_status(ctrl, vin: str) -> dict | None:
    """Ask the car. None when only the old state of the server is there."""
    await ctrl.fetch(vin, force=True)
    before = (await ctrl.get_data(vin))["vehicle_status"].get("TIMESTAMP")
    if not await ctrl.update(vin, force=True):
        return None
    for _ in range(3):
        await ctrl.fetch(vin, force=True)
        status = (await ctrl.get_data(vin))["vehicle_status"]
        stamp = status.get("TIMESTAMP")
        if stamp and (before is None or stamp > before):
            return status
        await asyncio.sleep(5)
    return None


async def ensure_locked(ctrl, vin: str, dry_run: bool = False) -> int:
    lock_sent = STATE_DIR / "lock-sent"
    status = await fresh_status(ctrl, vin)
    if status is None:
        log("the car did not report its state")
        return RETRY
    action, reason = decide(status, lock_sent.exists())
    log(f"{action}: {reason}")
    ignition_on = status.get("VEHICLE_STATE_TYPE") in ("IGN-ON", "IGN-ACC")
    if not dry_run and is_offroad() and not ignition_on:
        report_open(find_open(status))
    if action == "wait":
        return RETRY
    if action == "locked" or dry_run:
        return OK
    lock_sent.unlink(missing_ok=True)
    if not is_offroad():
        log("onroad, no lock command")
        return OK
    # subarulink sends forceKeyInCar=false with this
    if not await ctrl.lock(vin):
        log("lock command failed")
        return RETRY
    lock_sent.touch()
    log("the car confirmed the lock command")
    unlocked = [d for d in DOORS if status.get(f"LOCK_{d}_STATUS") == "UNLOCKED"]
    if unlocked:
        notify(f"Car: locked. It was unlocked: {names(unlocked)}")
    return OK


def is_refusal(kind: str, message: str) -> bool:
    if kind in ("InvalidPIN", "PINLockoutProtect"):
        return True
    return kind == "InvalidCredentials" and any(r in message for r in REFUSALS)


async def check(dry_run: bool) -> int:
    from aiohttp import ClientError, ClientSession, ClientTimeout
    from subarulink import Controller, SubaruException

    cfg = json.loads(CONFIG.read_text())
    try:
        async with ClientSession(timeout=ClientTimeout(total=60)) as session:
            ctrl = Controller(
                session,
                cfg["username"],
                cfg["password"],
                cfg["device_id"],
                cfg["pin"],
                cfg["device_name"],
                country=cfg["country"],
            )
            if not await ctrl.connect():
                log("no vehicle in the account")
                return RETRY
            if not ctrl.device_registered:
                log("this device is not registered: run subarulink -i")
                return REFUSED
            vin = pick_vin(ctrl.get_vehicles(), cfg.get("default_vin"))
            if vin is None:
                log("more than one vehicle: set the default in subarulink -i")
                return REFUSED
            return await ensure_locked(ctrl, vin, dry_run)
    except (SubaruException, ClientError, TimeoutError) as e:
        kind = type(e).__name__
        # The full text can contain the VIN
        log(f"{kind}: {str(e)[:80]}")
        return REFUSED if is_refusal(kind, str(e)) else RETRY


# --- service: when to look


def run_check() -> int:
    try:
        return subprocess.run(
            [sys.executable, __file__, "check"], timeout=CHECK_TIMEOUT_S, check=False
        ).returncode
    except subprocess.TimeoutExpired:
        log("check timed out")
        return RETRY


class Service:
    def __init__(
        self,
        check=run_check,
        now=time.monotonic,
        wall=time.time,
        voltage=read_voltage,
    ):
        self.check, self.now, self.wall, self.voltage = check, now, wall, voltage
        self.due: float | None = None  # None: onroad
        self.retries = 0
        self.blocked_file = STATE_DIR / "blocked"

    def config_id(self) -> int | None:
        try:
            return CONFIG.stat().st_mtime_ns
        except OSError:
            return None

    def blocked(self) -> bool:
        """After a refused login: wait a day, or until the config file changes."""
        try:
            config, until = json.loads(self.blocked_file.read_text())
        except (OSError, ValueError):
            return False
        return config == self.config_id() and 0 < until - self.wall() <= BLOCK_S

    def tick(self) -> None:
        if not is_offroad():
            self.due = None
            return
        if self.due is None:
            # A drive ended, or the service started while parked
            for file in ("lock-sent", "reported-open"):
                (STATE_DIR / file).unlink(missing_ok=True)
            self.due, self.retries = self.now() + LOCK_DELAY_S, 0
        if self.now() < self.due:
            return
        if self.retries == 0:
            report_battery(self.voltage())
        if self.config_id() is None or self.blocked():
            self.due = self.now() + CHECK_S
            return
        code = self.check()
        if code == REFUSED:
            log(
                "Subaru refused the login, the PIN or this device: no attempts for a day"
            )
            self.blocked_file.write_text(
                json.dumps([self.config_id(), self.wall() + BLOCK_S])
            )
        if code not in (OK, REFUSED) and self.retries < MAX_RETRIES:
            self.retries += 1
            self.due = self.now() + RETRY_S
        else:
            self.retries = 0
            self.due = self.now() + CHECK_S


def main() -> int:
    if sys.argv[1:2] == ["check"]:
        return asyncio.run(check("--dry-run" in sys.argv))
    if not CONFIG.exists():
        log(f"{CONFIG} is missing: run subarulink -i. Nothing is locked until then")
    service = Service()
    while True:
        service.tick()
        time.sleep(TICK_S)


if __name__ == "__main__":
    sys.exit(main())
