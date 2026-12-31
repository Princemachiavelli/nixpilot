"""Tests for os/modules/scripts/subaru-auto-lock.py: when it looks at the car, and when it sends a lock command."""

import asyncio
import importlib.util
import os
from pathlib import Path

import pytest

SCRIPT = os.environ.get(
    "NIXPILOT_AUTO_LOCK",
    str(Path(__file__).parents[2] / "os/modules/scripts/subaru-auto-lock.py"),
)
spec = importlib.util.spec_from_file_location("auto_lock", SCRIPT)
al = importlib.util.module_from_spec(spec)
spec.loader.exec_module(al)


MESSAGES: list[str] = []
SENT = [True]  # result of notify


def car(locks="LOCKED", **changes):
    status = {"VEHICLE_STATE_TYPE": "IGNITION_OFF", "TIMESTAMP": 1}
    for d in al.DOORS:
        status[f"DOOR_{d}_POSITION"] = "CLOSED"
        status[f"LOCK_{d}_STATUS"] = locks
    return status | changes


@pytest.fixture(autouse=True)
def paths(tmp_path, monkeypatch):
    monkeypatch.setattr(al, "STATE_DIR", tmp_path)
    monkeypatch.setattr(al, "OFFROAD", tmp_path / "IsOffroad")
    monkeypatch.setattr(al, "CONFIG", tmp_path / "subarulink.cfg")

    async def no_sleep(_):
        pass

    monkeypatch.setattr(al.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(al, "notify", lambda m: MESSAGES.append(m) or SENT[0])
    MESSAGES.clear()
    SENT[0] = True
    al.OFFROAD.write_text("1")
    al.CONFIG.write_text("{}")
    return tmp_path


@pytest.mark.parametrize(
    ("status", "lock_sent", "action"),
    [
        (car(), False, "locked"),
        (car(LOCK_BOOT_STATUS="UNLOCKED"), False, "lock"),
        (car(LOCK_FRONT_LEFT_STATUS="UNLOCKED"), True, "lock"),
        (car("UNKNOWN"), False, "lock"),
        (car("UNKNOWN"), True, "locked"),
        (car(None), False, "lock"),
        (car("UNLOCKED", DOOR_REAR_LEFT_POSITION="OPEN"), False, "wait"),
        (car("UNLOCKED", VEHICLE_STATE_TYPE="IGN-ON"), False, "wait"),
        (car("UNLOCKED", VEHICLE_STATE_TYPE="IGN-ACC"), False, "wait"),
    ],
)
def test_decide(status, lock_sent, action):
    assert al.decide(status, lock_sent)[0] == action


class Controller:
    def __init__(self, status, updated=True, lock=True, on_update=lambda: None):
        self.status, self.updated, self.result = status, updated, lock
        self.on_update = on_update
        self.locks = 0

    async def fetch(self, vin, force):
        return True

    async def get_data(self, vin):
        return {"vehicle_status": dict(self.status)}

    async def update(self, vin, force):
        self.on_update()
        if self.updated:
            self.status["TIMESTAMP"] += 1
        return True

    async def lock(self, vin):
        self.locks += 1
        return self.result


def check(ctrl, **kw):
    return asyncio.run(al.ensure_locked(ctrl, "VIN", **kw))


def test_locks_an_unlocked_car(paths):
    ctrl = Controller(car("UNLOCKED"))
    assert check(ctrl) == al.OK
    assert ctrl.locks == 1
    # Then the car reports UNKNOWN: no second command
    ctrl.status = car("UNKNOWN")
    assert check(ctrl) == al.OK
    assert ctrl.locks == 1


def test_no_command_when_locked():
    ctrl = Controller(car())
    assert check(ctrl) == al.OK
    assert ctrl.locks == 0


def test_no_command_on_old_state():
    ctrl = Controller(car("UNLOCKED"), updated=False)
    assert check(ctrl) == al.RETRY
    assert ctrl.locks == 0


def test_no_command_in_dry_run(paths):
    ctrl = Controller(car("UNLOCKED"))
    assert check(ctrl, dry_run=True) == al.OK
    assert ctrl.locks == 0
    assert not (paths / "lock-sent").exists()


def test_no_command_when_a_drive_starts():
    ctrl = Controller(car("UNLOCKED"), on_update=lambda: al.OFFROAD.write_text("0"))
    check(ctrl)
    assert ctrl.locks == 0


def test_failed_command_is_not_recorded(paths):
    assert check(Controller(car("UNLOCKED"), lock=False)) == al.RETRY
    assert not (paths / "lock-sent").exists()


@pytest.mark.parametrize(
    ("kind", "message", "expected"),
    [
        ("InvalidPIN", "Invalid PIN!", True),
        ("InvalidCredentials", "accountLocked", True),
        ("InvalidCredentials", "2FA authentication required: x", True),
        ("InvalidCredentials", "backendDown", False),
        ("IncompleteCredentials", "Connection requires email", False),
        ("RemoteServiceFailure", "Remote service request failed", False),
    ],
)
def test_is_refusal(kind, message, expected):
    assert al.is_refusal(kind, message) is expected


@pytest.mark.parametrize(
    ("vins", "default", "expected"),
    [
        (["A"], None, "A"),
        (["A", "B"], "B", "B"),
        (["A", "B"], None, None),
        (["A"], "X", "A"),
    ],
)
def test_pick_vin(vins, default, expected):
    assert al.pick_vin(vins, default) == expected


class Clock:
    """Runs the service with simulated time, and records when it looks at the car."""

    def __init__(self, codes=()):
        self.t = 0.0
        self.volts = 12.8
        self.codes = list(codes)
        self.checks = []
        self.service = al.Service(
            self.check, lambda: self.t, lambda: 1e9 + self.t, lambda: self.volts
        )

    def check(self):
        self.checks.append(self.t)
        return self.codes.pop(0) if self.codes else al.OK

    def run(self, seconds, offroad=True):
        al.OFFROAD.write_text("1" if offroad else "0")
        end = self.t + seconds
        while self.t < end:
            self.service.tick()
            self.t += al.TICK_S


def test_schedule_after_a_drive():
    c = Clock()
    c.run(600, offroad=False)
    c.run(3500)
    assert c.checks == [660, 660 + 1800]


def test_short_stop_does_not_lock():
    c = Clock()
    c.run(600, offroad=False)
    c.run(50)
    c.run(600, offroad=False)
    assert c.checks == []
    c.run(100)
    assert c.checks == [1310]


def test_retries_then_normal_interval():
    c = Clock([al.RETRY] * 6)
    c.run(3000)
    assert c.checks == [60, 180, 300, 420, 540, 660, 2460]


def test_crash_of_the_check_is_a_retry():
    c = Clock([1])
    c.run(300)
    assert c.checks == [60, 180]


def test_refusal_blocks_for_a_day_and_over_a_restart():
    c = Clock([al.REFUSED])
    c.run(7200)
    assert c.checks == [60]
    c.service = al.Service(c.check, lambda: c.t, lambda: 1e9 + c.t, lambda: c.volts)
    c.run(7200)
    assert c.checks == [60]
    c.run(86400)
    assert len(c.checks) > 1


def test_new_config_ends_the_block():
    c = Clock([al.REFUSED])
    c.run(600)
    os.utime(al.CONFIG, ns=(1, 1))
    c.run(1800)
    assert len(c.checks) == 2


def test_nothing_without_config():
    al.CONFIG.unlink()
    c = Clock()
    c.run(7200)
    assert c.checks == []


def test_drive_forgets_the_lock_command(paths):
    c = Clock()
    c.run(10)
    (paths / "lock-sent").touch()
    c.run(100)
    assert (paths / "lock-sent").exists()
    c.run(10, offroad=False)
    c.run(10)
    assert not (paths / "lock-sent").exists()


def test_message_when_locked():
    check(
        Controller(car(LOCK_FRONT_LEFT_STATUS="UNLOCKED", LOCK_BOOT_STATUS="UNLOCKED"))
    )
    assert MESSAGES == ["Car: locked. It was unlocked: front left door, tailgate"]


@pytest.mark.parametrize(
    "ctrl",
    [
        Controller(car()),
        Controller(car("UNKNOWN")),
        Controller(car("UNLOCKED"), lock=False),
    ],
)
def test_no_message(ctrl):
    check(ctrl)
    assert MESSAGES == []


def test_open_parts_give_one_message():
    ctrl = Controller(
        car(WINDOW_REAR_LEFT_STATUS="VENTED", WINDOW_REAR_RIGHT_STATUS="UNKNOWN")
    )
    check(ctrl)
    check(ctrl)
    assert MESSAGES == ["Car: open: rear left window"]
    ctrl.status["DOOR_BOOT_POSITION"] = "OPEN"
    check(ctrl)
    assert MESSAGES[1:] == ["Car: open: tailgate, rear left window"]
    ctrl.status |= {"DOOR_BOOT_POSITION": "CLOSED", "WINDOW_REAR_LEFT_STATUS": "CLOSE"}
    check(ctrl)
    ctrl.status["WINDOW_REAR_LEFT_STATUS"] = "OPEN"
    check(ctrl)
    assert len(MESSAGES) == 3


def test_open_window_does_not_stop_the_lock():
    ctrl = Controller(car("UNLOCKED", WINDOW_FRONT_LEFT_STATUS="OPEN"))
    check(ctrl)
    assert ctrl.locks == 1
    assert len(MESSAGES) == 2


def test_unsent_message_is_sent_again():
    ctrl = Controller(car(DOOR_ENGINE_HOOD_POSITION="OPEN"))
    SENT[0] = False
    check(ctrl)
    SENT[0] = True
    check(ctrl)
    check(ctrl)
    assert MESSAGES == ["Car: open: hood"] * 2


def test_no_message_with_ignition_on_or_in_dry_run():
    check(Controller(car(DOOR_BOOT_POSITION="OPEN", VEHICLE_STATE_TYPE="IGN-ON")))
    check(Controller(car(DOOR_BOOT_POSITION="OPEN")), dry_run=True)
    assert MESSAGES == []


def test_low_battery_gives_one_message():
    c = Clock()
    c.run(100)
    assert MESSAGES == []
    for volts, count in (
        (11.95, 1),
        (11.9, 1),
        (12.1, 1),
        (11.9, 1),
        (None, 1),
        (12.5, 1),
        (11.9, 2),
    ):
        c.volts = volts
        c.run(1800)
        assert len(MESSAGES) == count
    assert MESSAGES[0] == "Car: 12 V battery is low: 11.95 V"


def test_battery_message_without_config():
    al.CONFIG.unlink()
    c = Clock()
    c.volts = 11.0
    c.run(100)
    assert len(MESSAGES) == 1
