"""Unit tests for the Subaru Gen2 EyeSight cruise-switch interposer test harness."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
import time
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parent / "cruise-switch-test"


def _load_module():
    loader = importlib.machinery.SourceFileLoader(
        "cruise_switch_test", str(SCRIPT_PATH)
    )
    spec = importlib.util.spec_from_loader("cruise_switch_test", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["cruise_switch_test"] = mod
    loader.exec_module(mod)
    return mod


MOD = _load_module()


def test_decode_cr_plus_mv_fsm_windows():
    # Exact 2022 Subaru FSM Rf21 Pin 19 <-> Pin 7 voltage ranges
    assert MOD.decode_cr_plus_mv(50) == "DIST_DN"
    assert MOD.decode_cr_plus_mv(550) == "SET"
    assert MOD.decode_cr_plus_mv(1150) == "DIST_UP"
    assert MOD.decode_cr_plus_mv(1700) == "RES"
    assert MOD.decode_cr_plus_mv(2300) == "IDLE"
    assert MOD.decode_cr_plus_mv(4900) == "OPEN_CIRCUIT_FAULT"


def test_plan_speed_steps_clamps_to_20mph_floor():
    clamped, steps = MOD.plan_speed_steps(35, 10)
    assert clamped == 20
    assert len(steps) == 3
    assert all(s.button == "SET" and s.expected_delta_mph == -5 for s in steps)


def test_plan_speed_steps_mixed_5mph_and_1mph():
    clamped, steps = MOD.plan_speed_steps(50, 62)
    assert clamped == 62
    assert [s.expected_delta_mph for s in steps] == [5, 5, 1, 1]
    assert [s.button for s in steps] == ["RES", "RES", "RES", "RES"]
    assert steps[0].duration_ms == MOD.DEFAULT_TAP_MS
    assert steps[2].duration_ms == MOD.DEFAULT_HOLD_1MPH_MS


def test_plan_speed_steps_noop_when_equal():
    clamped, steps = MOD.plan_speed_steps(45, 45)
    assert clamped == 45
    assert steps == []


def test_mock_firmware_safety_limits_and_cooldown():
    mock = MOD.MockFirmwareTransport(initial_mv=2310)
    ctrl = MOD.CruiseSwitchController(mock)
    assert ctrl.ping() == "OK PONG v1"

    # Rejects out-of-range duration at both host and firmware layers
    with pytest.raises(ValueError):
        ctrl.pulse("RES", duration_ms=2000)
    assert mock.send_command("PULSE RES 5000") == "ERR BAD_MS"
    assert mock.send_command("PULSE NOPE 100") == "ERR BAD_BTN"

    # Busy rejection while pulse active, then cooldown rejection right after release
    assert mock.send_command("PULSE SET 60") == "OK PULSE SET 60"
    assert mock.send_command("PULSE RES 60") == "ERR BUSY"
    assert mock.send_command("STOP") == "OK STOP"
    assert mock.send_command("PULSE RES 60") == "ERR COOLDOWN"

    time.sleep(0.09)
    assert mock.send_command("PULSE RES 50") == "OK PULSE RES 50"
    ctrl.close()


def test_mock_firmware_human_override_blocks_pulses():
    mock = MOD.MockFirmwareTransport(initial_mv=2310)
    ctrl = MOD.CruiseSwitchController(mock)
    ctrl.configure_sense(True, vref_mv=5000, idle_low_mv=1950)

    # Human presses SET/- (~550 mV)
    mock.sim_mv = 550
    st = ctrl.status()
    assert st.human is True
    with pytest.raises(RuntimeError, match="HUMAN_OVERRIDE"):
        ctrl.pulse("RES", duration_ms=100, wait_complete=False)

    # Even right after release, 1500 ms holdoff still yields to human
    mock.sim_mv = 2310
    with pytest.raises(RuntimeError, match="HUMAN_OVERRIDE"):
        ctrl.pulse("RES", duration_ms=100, wait_complete=False)
    ctrl.close()


def test_execute_steps_always_sends_stop_on_failure():
    mock = MOD.MockFirmwareTransport(initial_mv=550)
    ctrl = MOD.CruiseSwitchController(mock)
    ctrl.configure_sense(True)

    steps = [MOD.PulseStep("SET", 50, 100, -5)]
    with pytest.raises(RuntimeError, match="HUMAN_OVERRIDE"):
        ctrl.execute_steps(steps)
    assert mock.history[-1] == "STOP"


def test_cli_mock_commands(capsys):
    assert MOD.main(["--mock", "ping"]) == 0
    assert "OK PONG v1" in capsys.readouterr().out

    assert MOD.main(["--mock", "status"]) == 0
    assert "active=NONE" in capsys.readouterr().out

    assert (
        MOD.main(["--mock", "step-speed", "--current-mph", "65", "--target-mph", "45"])
        == 0
    )
    out = capsys.readouterr().out
    assert "Dry-run only" in out
    assert "4 pulse(s)" in out

    assert (
        MOD.main(
            ["--mock", "pulse", "SET", "--ms", "50", "--count", "2", "--gap-ms", "100"]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert out.count("OK PULSE SET 50") == 2
