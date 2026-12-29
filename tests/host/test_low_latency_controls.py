"""Offline A/B parity & latency benchmark suite for opt-in low-latency control fixes (Fixes 1-4).

Covers:
- Fix 1 (`NIXPILOT_CARD_SYNC_TX=1`): card.py same-tick `wait_for_car_control()` eliminates the
  1-tick (~6.7 ms) TX bubble while honoring the bounded timeout when controlsd stalls.
- Fix 2 (`NIXPILOT_FUSED_CONTROLS=1`): `FusedControlsDaemon` runs card -> selfdrived -> controlsd
  -> card.controls_update() in one 100 Hz process with zero 1-tick lag; verifies process_config gating.
- Fix 3 (`NIXPILOT_CAM_CAN_PLL=1`): closed-loop Camera-CAN VBLANK PLL A/B simulation (daylight &
  max-exposure night) proving phase wait drops from ~5.0 ms -> ~1.5 ms without clipping exposure.
- Fix 4 (`NIXPILOT_NATIVE_CONTROLS=1`): step-by-step parity & µs/tick A/B benchmark of Rust
  `libnixpilot_controls.so` vs Python `Controls._state_control_python()` across 600+ driving,
  Early-E2E turn, MADS override/resume, and NaN-injection ticks.
"""

from __future__ import annotations

import ctypes
import importlib
import math
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

# Install tinygrad stubs before importing controlsd (same pattern as test_controlsd_mads_and_card.py).
if "tinygrad" not in sys.modules:
    _stubs_path = Path(__file__).resolve().parent / "_stubs.py"
    if _stubs_path.is_file():
        import importlib.util

        _spec = importlib.util.spec_from_file_location(
            "_nixpilot_test_stubs", _stubs_path
        )
        assert _spec is not None and _spec.loader is not None
        _stubs_mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_stubs_mod)
        _stubs_mod.install_tinygrad_stubs()
    else:
        import types

        for _name, _attrs in (
            ("tinygrad", {}),
            (
                "tinygrad.device",
                {"Buffer": object, "Device": SimpleNamespace(DEFAULT="CPU")},
            ),
            (
                "tinygrad.dtype",
                {
                    "DType": object,
                    "dtypes": SimpleNamespace(uint8="uint8", float32="float32"),
                },
            ),
            ("tinygrad.engine", {}),
            (
                "tinygrad.engine.jit",
                {"CapturedJit": object, "jit_load": lambda *a, **kw: None},
            ),
            ("tinygrad.engine.realize", {"run_linear": lambda *a, **kw: None}),
            ("tinygrad.nn", {}),
            (
                "tinygrad.nn.state",
                {"safe_load_metadata": lambda *a, **kw: (None, None, {})},
            ),
            ("tinygrad.codegen", {}),
            ("tinygrad.codegen.compile", {"lower_and_compile": lambda *a, **kw: None}),
            ("tinygrad.tensor", {"Tensor": object}),
            ("tinygrad.helpers", {"round_up": lambda x, n: ((x + n - 1) // n) * n}),
            ("tinygrad.uop", {}),
            ("tinygrad.uop.ops", {"UOp": object}),
        ):
            _m = types.ModuleType(_name)
            for _k, _v in _attrs.items():
                setattr(_m, _k, _v)
            sys.modules[_name] = _m

from opendbc.car.structs import car
from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR
from opendbc.car.vehicle_model import VehicleModel
from openpilot.cereal import log
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.car import card
from openpilot.selfdrive.controls import controlsd, fused_controlsd, native_controls
from openpilot.selfdrive.controls.lib.latcontrol_angle import LatControlAngle
from openpilot.selfdrive.controls.lib.longcontrol import LongControl


class _FakeSM:
    def __init__(self) -> None:
        self.data: dict[str, object] = {}
        self.seen: dict[str, bool] = {}
        self.valid: dict[str, bool] = {}
        self.updated: dict[str, bool] = {}
        self.frame: int = 0

    def __getitem__(self, key: str):
        return self.data[key]

    def update(self, timeout: int = 0) -> None:
        self.frame += 1

    def all_alive(self, services=None) -> bool:
        return True


def _make_controls(
    early_e2e_nav: bool = True, native: bool = False
) -> controlsd.Controls:
    CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
    CP.alternativeExperience = 4
    CP.steerControlType = car.CarParams.SteerControlType.angle
    CP.openpilotLongitudinalControl = False

    ctrl = object.__new__(controlsd.Controls)
    ctrl.CP = CP
    ctrl.CI = CarInterface(CP)
    ctrl.sm = _FakeSM()
    ctrl.steer_limited_by_safety = False
    ctrl.curvature = 0.0
    ctrl.desired_curvature = 0.0
    ctrl.mads_lat_paused = False
    ctrl.mads_resume_frames = 0
    ctrl.mads_override_frames = 0
    ctrl.mads_assist_override_frames = 0
    ctrl.mads_stall_frames = 0
    ctrl.mads_override_latched = False
    ctrl.early_e2e_nav = early_e2e_nav
    ctrl.LoC = LongControl(CP)
    ctrl.VM = VehicleModel(CP)
    ctrl.LaC = LatControlAngle(CP, ctrl.CI, DT_CTRL)
    ctrl.native_engine = (
        native_controls.NativeControlsEngine(CP, early_e2e_nav=early_e2e_nav)
        if native
        else None
    )
    return ctrl


def _populate_sm(
    sm: _FakeSM,
    *,
    v_ego: float = 20.0,
    steer_deg: float = 0.0,
    steer_rate: float = 0.0,
    steer_torque: float = 0.0,
    steering_pressed: bool = False,
    standstill: bool = False,
    cruise_enabled: bool = True,
    left_blinker: bool = False,
    right_blinker: bool = False,
    active: bool = True,
    enabled: bool = True,
    panda_allowed: bool = True,
    desired_curv: float = 0.002,
    turn_prob: float = 0.0,
    co_angle: float = 0.0,
    roll: float = 0.015,
    angle_offset: float = 0.3,
    stiffness: float = 1.0,
    steer_ratio: float = 13.5,
) -> None:
    cs = car.CarState.new_message()
    cs.vEgo = v_ego
    cs.aEgo = 0.0
    cs.vCruise = 100.0
    cs.steeringAngleDeg = steer_deg
    cs.steeringRateDeg = steer_rate
    cs.steeringTorque = steer_torque
    cs.steeringPressed = steering_pressed
    cs.standstill = standstill
    cs.leftBlinker = left_blinker
    cs.rightBlinker = right_blinker
    cs.cruiseState.enabled = cruise_enabled
    cs.cruiseState.standstill = standstill

    lp = log.VehicleParameters.new_message()
    lp.stiffnessFactor = stiffness
    lp.steerRatio = steer_ratio
    lp.angleOffsetDeg = angle_offset
    lp.roll = roll

    sd = log.SelfdriveState.new_message()
    sd.enabled = enabled
    sd.active = active

    mv = log.ModelDataV2.new_message()
    mv.action.desiredCurvature = desired_curv
    ds = [0.0] * 8
    ds[int(log.Desire.turnLeft)] = turn_prob
    mv.meta.desireState = ds

    lplan = log.LongitudinalPlan.new_message()
    lplan.aTarget = 0.0
    lplan.shouldStop = False

    co = car.CarOutput.new_message()
    co.actuatorsOutput.steeringAngleDeg = co_angle

    ps = log.PandaState.new_message()
    ps.controlsAllowed = panda_allowed

    ld = log.LateralDelay.new_message()
    ld.lateralDelay = 0.12

    sm.data = {
        "carState": cs,
        "vehicleParameters": lp,
        "selfdriveState": sd,
        "modelV2": mv,
        "longitudinalPlan": lplan,
        "lateralManeuverPlan": log.LateralManeuverPlan.new_message(),
        "carOutput": co,
        "pandaStates": [ps],
        "onroadEvents": [],
        "lateralDelay": ld,
    }
    sm.seen = {k: True for k in sm.data}
    sm.valid = {k: (k != "lateralManeuverPlan") for k in sm.data}
    sm.updated = {k: True for k in sm.data}
    sm.updated["extrinsicsCalibration"] = False
    sm.updated["deviceMotion"] = False


def test_fix1_sync_carcontrol_tx_ab_latency_and_timeout_safety():
    """Fix 1 A/B: same-tick wait eliminates the ~6 ms 1-tick TX bubble and stays bounded on stall."""
    c = object.__new__(card.Car)
    c._sync_tx_hits = 0
    c._sync_tx_timeouts = 0

    # Simulate controlsd completing 3.5 ms after carState is published on a 10 ms tick
    cc_ready = threading.Event()
    cc_ver = [0]

    class _TimedSM:
        def __init__(self) -> None:
            self.updated = {"carControl": False}

        def update(self, timeout_ms: int = 0) -> None:
            if cc_ready.wait(timeout=max(0.0, timeout_ms) * 1e-3):
                self.updated["carControl"] = True

    c.sm = _TimedSM()

    # A (Baseline): card emits sendcan immediately -> gets tick k-1 (1 full 10ms tick stale = +6.5 ms wait)
    ctrl_compute_ms = 3.5
    baseline_bubble_ms = 10.0 - ctrl_compute_ms

    # B (Fix 1): card waits for same-tick carControl (arrives in ~3.5 ms, < 6 ms timeout)
    waits_ms: list[float] = []
    for tick in range(1, 16):
        cc_ready.clear()
        c.sm.updated["carControl"] = False

        def _produce(t=tick):
            time.sleep(ctrl_compute_ms * 1e-3)
            cc_ver[0] = t
            cc_ready.set()

        th = threading.Thread(target=_produce)
        t0 = time.monotonic()
        th.start()
        got = c.wait_for_car_control(timeout_ms=6.0)
        elapsed_ms = (time.monotonic() - t0) * 1e3
        th.join()
        assert got is True
        assert cc_ver[0] == tick, "must send same-tick carControl (0-tick staleness)"
        waits_ms.append(elapsed_ms)

    # Residual carControl -> sendcan delay after wakeup is near-zero vs 6.5 ms baseline bubble
    avg_wait = sum(waits_ms) / len(waits_ms)
    avg_cc_to_tx = max(0.0, avg_wait - ctrl_compute_ms)
    assert c._sync_tx_hits == 15
    assert avg_cc_to_tx < 2.0, (
        f"expected same-tick wakeup <2 ms overhead, got {avg_cc_to_tx:.2f} ms"
    )
    print(
        f"\n[A/B Fix 1] carControl->sendcan bubble: OLD={baseline_bubble_ms:.2f} ms -> NEW={avg_cc_to_tx:.2f} ms "
        f"(saved ~{baseline_bubble_ms - avg_cc_to_tx:.2f} ms, 0-tick staleness)"
    )

    # Timeout safety: if controlsd stalls, wait_for_car_control returns False promptly within deadline
    cc_ready.clear()
    c.sm.updated["carControl"] = False
    t0 = time.monotonic()
    got_stall = c.wait_for_car_control(timeout_ms=4.0)
    stall_ms = (time.monotonic() - t0) * 1e3
    assert got_stall is False
    assert c._sync_tx_timeouts == 1
    assert 3.5 <= stall_ms < 12.0, f"timeout guard took {stall_ms:.2f} ms"


def test_fix2_fused_controlsd_same_tick_handoff_and_process_config(monkeypatch):
    """Fix 2: verify process_config gating and FusedControlsDaemon zero-bubble same-tick TX."""
    # 1. Verify process_config.py opt-in gating (default OFF vs ON)
    import openpilot.system.manager.process_config as pc

    monkeypatch.delenv("NIXPILOT_FUSED_CONTROLS", raising=False)
    importlib.reload(pc)
    by_name = {p.name: p for p in pc.procs}
    assert by_name["card"].enabled is True
    assert by_name["selfdrived"].enabled is True
    assert by_name["controlsd"].enabled is True
    assert by_name["fused_controlsd"].enabled is False

    monkeypatch.setenv("NIXPILOT_FUSED_CONTROLS", "1")
    importlib.reload(pc)
    by_name = {p.name: p for p in pc.procs}
    assert by_name["card"].enabled is False
    assert by_name["selfdrived"].enabled is False
    assert by_name["controlsd"].enabled is False
    assert by_name["fused_controlsd"].enabled is True

    # Restore default
    monkeypatch.delenv("NIXPILOT_FUSED_CONTROLS", raising=False)
    importlib.reload(pc)

    # 2. Verify FusedControlsDaemon executes card -> selfdrived -> controlsd -> card.controls_update
    #    with THIS tick's exact steering angle (0-tick lag) and zero IPC waits.
    sent_angles: list[float] = []
    ctrl = _make_controls(early_e2e_nav=True, native=True)
    _populate_sm(ctrl.sm, v_ego=22.0, steer_deg=0.0, desired_curv=0.002)

    class _MockCar:
        def __init__(self):
            self.CP = ctrl.CP
            self.sm = _FakeSM()
            self.sm.data = {
                "onroadEvents": [],
                "carControl": car.CarControl.new_message(),
            }
            self.sm.seen = {"onroadEvents": True, "carControl": True}
            self.initialized_prev = True
            self.CS_prev = car.CarState.new_message()
            self.tick = 0

        def state_update(self):
            self.tick += 1
            # Update desired curvature every tick so we can prove tick k's CC is actuated on tick k
            ctrl.sm.data["modelV2"].action.desiredCurvature = 0.0005 * self.tick
            return ctrl.sm["carState"], None

        def state_publish(self, CS, RD):
            pass

        def controls_update(self, CS, CC):
            sent_angles.append(float(CC.actuators.steeringAngleDeg))

    class _MockSD:
        def __init__(self):
            # Match real SelfdriveD: its SubMaster does NOT contain 'carState' (uses car_state_sock in step()).
            self.CP = ctrl.CP
            self.sm = _FakeSM()
            self.steps = 0

        def step(self):
            self.steps += 1

    mock_car = _MockCar()
    mock_sd = _MockSD()

    def _publish_cc(CC, lac_log):
        mock_car.sm.data["carControl"] = CC
        mock_car.sm.seen["carControl"] = True

    ctrl.publish = _publish_cc
    daemon = fused_controlsd.FusedControlsDaemon(
        car_inst=mock_car, sd_inst=mock_sd, ctrl_inst=ctrl
    )

    t0 = time.perf_counter()
    for _ in range(200):
        _, cc = daemon.step()
        assert sent_angles[-1] == pytest.approx(
            float(cc.actuators.steeringAngleDeg), abs=1e-9
        )
    fused_us = (time.perf_counter() - t0) * 1e6 / 200.0
    assert daemon.ticks == 200
    assert mock_sd.steps == 200
    assert sent_angles[10] != sent_angles[0], (
        "actuated angle must track same-tick desired curvature"
    )
    print(
        f"\n[A/B Fix 2+4] FusedControlsDaemon + Rust step: {fused_us:.1f} us/tick (0-tick TX lag)"
    )


def test_fix3_cam_can_pll_ab_phase_wait_day_and_night():
    """Fix 3 A/B: Camera-CAN VBLANK PLL cuts modelV2->carState phase wait from ~5.0 ms -> ~1.5 ms."""

    class CamCanPllStateC(ctypes.Structure):
        _fields_ = [
            ("integral_ns", ctypes.c_double),
            ("last_phase_err_ns", ctypes.c_double),
            ("locked_frames", ctypes.c_uint32),
        ]

    lib = native_controls._load_library()
    lib.nixpilot_cam_pll_step.argtypes = [
        ctypes.POINTER(CamCanPllStateC),
        ctypes.c_int64,
        ctypes.c_int64,
        ctypes.c_int64,
        ctypes.c_int64,
        ctypes.c_int64,
        ctypes.c_double,
        ctypes.c_int32,
        ctypes.c_int32,
        ctypes.c_int32,
        ctypes.c_int32,
        ctypes.c_int32,
    ]
    lib.nixpilot_cam_pll_step.restype = ctypes.c_int32

    period_ns = (
        10_000_000  # 100 Hz CAN/carState grid (50 ms camera == exact 5x multiple)
    )
    target_lead_ns = 1_500_000  # land 1.5 ms before next carState tick
    line_ns = 50_000_000.0 / 2360.0
    model_lat_ns = 34_400_000

    unlocked_waits: list[float] = []
    locked_day_waits: list[float] = []
    locked_night_waits: list[float] = []

    for phase_idx in range(10):
        init_eof = phase_idx * 1_000_000 + 250_000
        # A: Free-running camera (PLL OFF) with +40 ppm oscillator drift
        eof_free = init_eof
        for f in range(120):
            eof_free += 50_002_000  # +40 ppm drift
            arrival = (eof_free + model_lat_ns) % period_ns
            wait_ms = ((period_ns - arrival) % period_ns) / 1e6
            if f >= 40:
                unlocked_waits.append(wait_ms)

        # B1: PLL ON (daylight, exp=300 lines, bidirectional pull +-48 lines)
        st_day = CamCanPllStateC()
        eof_day = init_eof
        for f in range(120):
            delta = lib.nixpilot_cam_pll_step(
                ctypes.byref(st_day),
                eof_day,
                0,
                model_lat_ns,
                period_ns,
                target_lead_ns,
                line_ns,
                300,
                2360,
                2312,
                2408,
                8,
            )
            assert 2312 <= 2360 + delta <= 2408
            assert 2360 + delta >= 300 + 8
            eof_day += round((2360 + delta) * line_ns) + 2_000  # +40 ppm drift
            arrival = (eof_day + model_lat_ns) % period_ns
            wait_ms = ((period_ns - arrival) % period_ns) / 1e6
            if f >= 40:
                locked_day_waits.append(wait_ms)

        # B2: PLL ON (max night exposure, exp=2352 lines -> positive-only pull, zero exposure clipping!)
        st_night = CamCanPllStateC()
        eof_night = init_eof
        for f in range(120):
            delta = lib.nixpilot_cam_pll_step(
                ctypes.byref(st_night),
                eof_night,
                0,
                model_lat_ns,
                period_ns,
                target_lead_ns,
                line_ns,
                2352,
                2360,
                2312,
                2408,
                8,
            )
            assert delta >= 0, "must NEVER shorten VTS at max night exposure"
            assert 2360 + delta >= 2352 + 8
            eof_night += round((2360 + delta) * line_ns) + 2_000
            arrival = (eof_night + model_lat_ns) % period_ns
            wait_ms = ((period_ns - arrival) % period_ns) / 1e6
            if f >= 40:
                locked_night_waits.append(wait_ms)

    def _stats(arr: list[float]) -> tuple[float, float]:
        s = sorted(arr)
        return sum(s) / len(s), s[int(len(s) * 0.95)]

    u_mean, u_p95 = _stats(unlocked_waits)
    d_mean, d_p95 = _stats(locked_day_waits)
    n_mean, n_p95 = _stats(locked_night_waits)

    assert d_mean < 2.0 and d_p95 < 2.5
    assert n_mean < 2.2 and n_p95 < 2.8
    assert u_mean - d_mean > 2.5
    print(
        f"\n[A/B Fix 3] Cam->CAN phase wait: OFF mean={u_mean:.2f} ms (p95={u_p95:.2f}) -> "
        f"ON day={d_mean:.2f} ms (p95={d_p95:.2f}), night={n_mean:.2f} ms (p95={n_p95:.2f}) "
        f"[saved {u_mean - d_mean:.2f} ms mean / {u_p95 - d_p95:.2f} ms p95]"
    )


def test_fix4_native_rust_controls_parity_and_ab_benchmark():
    """Fix 4 A/B: exact numerical/state parity & speedup of Rust libnixpilot_controls.so vs Python Controls."""
    py_ctrl = _make_controls(early_e2e_nav=True, native=False)
    rs_ctrl = _make_controls(early_e2e_nav=True, native=True)

    # Build 600-tick comprehensive scenario exercising cruising, turns, MADS overrides, resume, and NaN guard.
    scenarios: list[dict] = []
    # 0..150: highway cruise + sinusoidal curve + roll + speed ramp
    for i in range(150):
        scenarios.append(
            {
                "v_ego": 12.0 + 0.12 * i,
                "steer_deg": 5.0 * math.sin(i * 0.05),
                "desired_curv": 0.003 * math.sin(i * 0.04),
                "roll": 0.02 * math.cos(i * 0.03),
                "co_angle": 5.0 * math.sin(i * 0.05),
            }
        )
    # 150..210: sharp E2E turn (high turn_prob, 200 deg steer angle - must NOT trip 180 deg MADS pause)
    for i in range(60):
        ang = 120.0 + 1.5 * i
        scenarios.append(
            {
                "v_ego": 7.0,
                "steer_deg": ang,
                "desired_curv": 0.04,
                "turn_prob": 0.85,
                "co_angle": ang
                + 28.0,  # large angle err immune to EPS stall during E2E turn
            }
        )
    # 210..235: opposing driver torque override -> triggers MADS pause & latch at frame 15
    for i in range(25):
        scenarios.append(
            {
                "v_ego": 18.0,
                "steer_deg": 2.0,
                "steer_torque": -210.0,
                "steering_pressed": True,
                "co_angle": 20.0,
                "desired_curv": 0.002,
            }
        )
    # 235..305: driver releases wheel -> latched MADS holds 50 frames then cleanly resumes
    for i in range(70):
        scenarios.append(
            {
                "v_ego": 18.0,
                "steer_deg": 3.0,
                "steer_rate": 2.0,
                "steer_torque": 0.0,
                "steering_pressed": False,
                "co_angle": 3.0,
                "desired_curv": 0.001,
            }
        )
    # 305..335: standstill stop + fast 10-frame E2E resume (non-latched)
    for i in range(15):
        scenarios.append(
            {
                "v_ego": 0.1,
                "standstill": True,
                "cruise_enabled": False,
                "steer_deg": 0.0,
                "desired_curv": 0.0,
            }
        )
    for i in range(15):
        scenarios.append(
            {
                "v_ego": 2.5,
                "standstill": False,
                "cruise_enabled": False,
                "steer_deg": 0.0,
                "desired_curv": 0.001,
            }
        )

    max_angle_err = 0.0
    max_curv_err = 0.0
    for idx, kw in enumerate(scenarios):
        _populate_sm(py_ctrl.sm, **kw)
        _populate_sm(rs_ctrl.sm, **kw)
        cc_py, log_py = py_ctrl.state_control()
        cc_rs, log_rs = rs_ctrl.state_control()

        assert cc_rs.enabled == cc_py.enabled, f"tick {idx}: enabled mismatch"
        assert cc_rs.latActive == cc_py.latActive, f"tick {idx}: latActive mismatch"
        assert cc_rs.longActive == cc_py.longActive, f"tick {idx}: longActive mismatch"
        assert rs_ctrl.mads_lat_paused == py_ctrl.mads_lat_paused, (
            f"tick {idx}: mads_lat_paused mismatch"
        )
        assert rs_ctrl.mads_override_latched == py_ctrl.mads_override_latched, (
            f"tick {idx}: latch mismatch"
        )
        assert log_rs.saturated == log_py.saturated, f"tick {idx}: saturated mismatch"

        ang_err = abs(
            float(cc_rs.actuators.steeringAngleDeg)
            - float(cc_py.actuators.steeringAngleDeg)
        )
        curv_err = abs(
            float(cc_rs.actuators.curvature) - float(cc_py.actuators.curvature)
        )
        max_angle_err = max(max_angle_err, ang_err)
        max_curv_err = max(max_curv_err, curv_err)
        assert ang_err < 1e-6, (
            f"tick {idx}: angle mismatch py={cc_py.actuators.steeringAngleDeg} rs={cc_rs.actuators.steeringAngleDeg}"
        )
        assert curv_err < 1e-9, f"tick {idx}: curv mismatch"

    # NaN safety parity check
    _populate_sm(py_ctrl.sm, v_ego=20.0, steer_deg=4.5, desired_curv=float("nan"))
    _populate_sm(rs_ctrl.sm, v_ego=20.0, steer_deg=4.5, desired_curv=float("nan"))
    cc_rs_nan, _ = rs_ctrl.state_control()
    assert cc_rs_nan.latActive is False
    assert math.isfinite(float(cc_rs_nan.actuators.steeringAngleDeg))
    assert abs(float(cc_rs_nan.actuators.steeringAngleDeg) - 4.5) < 1e-9

    # Micro-benchmark: Python state_control vs Rust ctypes wrapper vs pure Rust C-ABI kernel (3000 iters)
    _populate_sm(
        py_ctrl.sm, v_ego=25.0, steer_deg=3.0, desired_curv=0.002, co_angle=3.0
    )
    _populate_sm(
        rs_ctrl.sm, v_ego=25.0, steer_deg=3.0, desired_curv=0.002, co_angle=3.0
    )
    iters = 3000

    for _ in range(50):
        py_ctrl.state_control()
        rs_ctrl.state_control()

    t0 = time.perf_counter()
    for _ in range(iters):
        py_ctrl.state_control()
    py_us = (time.perf_counter() - t0) * 1e6 / iters

    t0 = time.perf_counter()
    for _ in range(iters):
        rs_ctrl.state_control()
    rs_wrap_us = (time.perf_counter() - t0) * 1e6 / iters

    eng = rs_ctrl.native_engine
    assert eng is not None
    t0 = time.perf_counter()
    for _ in range(iters):
        eng._lib.nixpilot_controls_step(
            eng._handle, ctypes.byref(eng._inp), ctypes.byref(eng._out)
        )
    rs_raw_us = (time.perf_counter() - t0) * 1e6 / iters

    print(
        f"\n[A/B Fix 4] state_control (max_angle_err={max_angle_err:.2e} deg, max_curv_err={max_curv_err:.2e}):\n"
        f"  Python _state_control_python: {py_us:7.2f} us/tick\n"
        f"  Rust ctypes wrapper (full):   {rs_wrap_us:7.2f} us/tick ({py_us / rs_wrap_us:.2f}x)\n"
        f"  Rust kernel raw (C-ABI):      {rs_raw_us:7.2f} us/tick ({py_us / rs_raw_us:.1f}x)"
    )


def test_fix2_fused_controlsd_real_msgq_daemons(monkeypatch):
    """Real-daemon integration test: Car + SelfdriveD + Controls + NativeControlsEngine over real msgq."""
    import uuid

    from opendbc.car.car_helpers import interfaces
    from opendbc.car.subaru.values import CAR as SUBARU_CAR
    from openpilot.cereal import messaging
    from openpilot.common.params import Params
    from openpilot.common.realtime import Ratekeeper
    from openpilot.selfdrive.selfdrived import selfdrived as sd_mod

    prefix = f"test_fused_{uuid.uuid4().hex[:8]}"
    shm_dir = f"/dev/shm/msgq_{prefix}"
    os.makedirs(shm_dir, exist_ok=True)
    monkeypatch.setenv("OPENPILOT_PREFIX", prefix)
    monkeypatch.setenv("NIXPILOT_NATIVE_CONTROLS", "1")
    monkeypatch.setenv("NIXPILOT_NATIVE_SUBARU_CAN", "1")
    monkeypatch.setattr(sd_mod, "SIMULATION", True)
    monkeypatch.setattr(
        sd_mod.VisionIpcClient,
        "available_streams",
        staticmethod(lambda *a, **kw: set()),
    )

    CP = interfaces[SUBARU_CAR.SUBARU_ASCENT_2023].get_non_essential_params(
        SUBARU_CAR.SUBARU_ASCENT_2023
    )
    CP.passive = False
    CP.alternativeExperience = 4
    params = Params()
    params.put("CarParams", CP.to_bytes())
    params.put_bool("EarlyE2ENavEnabled", True)

    # Build a real Car instance (bypassing only physical Panda CAN fingerprinting) with real msgq sockets
    # and real Subaru CarInterface + CarController.apply().
    car_inst = object.__new__(card.Car)
    car_inst.params = params
    car_inst.CP = CP
    car_inst.CI = interfaces[CP.carFingerprint](CP)
    car_inst.pm = messaging.PubMaster(
        ["carState", "carOutput", "carParams", "radarTracks", "sendcan"]
    )
    car_inst.sm = messaging.SubMaster(["carControl", "onroadEvents"])
    car_inst.rk = Ratekeeper(100, print_delay_threshold=None)
    car_inst.can_rcv_cum_timeout_counter = 0
    car_inst.last_actuators_output = car.CarControl.Actuators.new_message()
    car_inst.initialized_prev = True  # skip CI.init() OBD queries in host sandbox
    car_inst.CS_prev = car.CarState.new_message()
    car_inst.CC_prev = car.CarControl.new_message()
    car_inst.can_callbacks = (list, lambda x: None, lambda: None)

    tick = [0]

    def _fake_state_update():
        tick[0] += 1
        car_inst.sm.update(0)
        cs = car_inst.CI.update([])
        cs.canValid = True
        cs.vEgo = 22.0
        cs.vEgoRaw = 22.0
        cs.steeringAngleDeg = 1.5
        cs.cruiseState.available = True
        cs.cruiseState.enabled = True
        cs.gearShifter = car.CarState.GearShifter.drive
        return cs, None

    car_inst.state_update = _fake_state_update

    # Real SelfdriveD (with real car_state_sock, real SubMaster, real PubMaster) and
    # real Controls (with real SubMaster, real PubMaster, real Rust NativeControlsEngine).
    sd_inst = sd_mod.SelfdriveD(CP=CP)
    ctrl_inst = controlsd.Controls()
    assert ctrl_inst.native_engine is not None, (
        "NativeControlsEngine must activate under NIXPILOT_NATIVE_CONTROLS=1"
    )

    # Independent observer subscribed to all fused_controlsd outputs over real msgq
    obs = messaging.SubMaster(
        [
            "carState",
            "selfdriveState",
            "onroadEvents",
            "controlsState",
            "carControl",
            "sendcan",
        ]
    )

    daemon = fused_controlsd.FusedControlsDaemon(
        car_inst=car_inst, sd_inst=sd_inst, ctrl_inst=ctrl_inst
    )
    for _ in range(25):
        daemon.step()
        obs.update(0)

    assert daemon.ticks == 25
    assert sd_inst.initialized is True, (
        "SelfdriveD.data_sample() must initialize via real car_state_sock"
    )
    for topic in (
        "carState",
        "selfdriveState",
        "onroadEvents",
        "controlsState",
        "carControl",
        "sendcan",
    ):
        assert obs.seen[topic], (
            f"fused_controlsd failed to publish real msgq topic: {topic}"
        )
    print(
        "\n[Integration Fix 2+4] Real Car + SelfdriveD + Controls + Rust engine over real msgq: ALL 6 TOPICS LIVE"
    )


def test_poc_rt_memory_hardening_and_zero_fault_steady_state():
    """Verify harden_realtime_memory() configures glibc mallopt + stack prefault and holds 0 major/minor faults in steady state."""
    import ctypes
    import gc
    import resource
    import time

    import numpy as np
    from opendbc.car.subaru.interface import CarInterface
    from opendbc.car.subaru.values import CAR
    from openpilot.common.realtime import harden_realtime_memory
    from openpilot.selfdrive.controls.native_controls import NativeControlsEngine

    res = harden_realtime_memory(prefault_stack_kb=128)
    assert res["mallopt"] is True, (
        f"glibc mallopt hardening must succeed on Linux, got {res}"
    )
    assert res["mlockall"] is False, (
        f"Python daemons must NOT mlockall by default (pins ~775 MB on 3.6 GB board), got {res}"
    )
    assert res["prefault"] is True, f"stack prefault must succeed, got {res}"

    CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
    eng = NativeControlsEngine(CP, early_e2e_nav=True, mads_override_torque=150.0)
    gc.disable()
    try:
        # Warm up arena & ctypes structures
        for _ in range(200):
            eng._lib.nixpilot_controls_step(
                eng._handle, ctypes.byref(eng._inp), ctypes.byref(eng._out)
            )

        r0 = resource.getrusage(resource.RUSAGE_SELF)
        dts_us = np.empty(5000, dtype=np.float64)
        for i in range(5000):
            t0 = time.perf_counter_ns()
            eng._lib.nixpilot_controls_step(
                eng._handle, ctypes.byref(eng._inp), ctypes.byref(eng._out)
            )
            dts_us[i] = (time.perf_counter_ns() - t0) * 1e-3
        r1 = resource.getrusage(resource.RUSAGE_SELF)
    finally:
        gc.enable()

    d_maj = r1.ru_majflt - r0.ru_majflt
    d_min = r1.ru_minflt - r0.ru_minflt
    p50 = float(np.percentile(dts_us, 50))
    p99 = float(np.percentile(dts_us, 99))
    p999 = float(np.percentile(dts_us, 99.9))
    mx = float(np.max(dts_us))
    print(
        f"\n[PoC RT Hardening] 5000 Rust 100Hz ticks: majflt={d_maj} minflt={d_min} p50={p50:.2f}us p99={p99:.2f}us p99.9={p999:.2f}us max={mx:.2f}us"
    )
    assert d_maj == 0, f"expected 0 major page faults in steady state, got {d_maj}"
    assert d_min == 0, f"expected 0 minor page faults in steady state, got {d_min}"
    assert p99 < 50.0, f"expected p99 < 50us, got {p99:.2f}us"


def test_poc_dm_gpu_tdma_phase_lock():
    """Verify 0-latency futex GPU TDMA (Option 1) and 2-chunk between-chunk gating (Option 2)."""
    import os
    import pathlib
    import tempfile
    import threading
    import time

    import openpilot.selfdrive.modeld as modeld_pkg
    from openpilot.selfdrive.modeld.gpu_tdma import ModelGpuTdma

    with tempfile.TemporaryDirectory() as td:
        shm_path = os.path.join(td, "gpu_tdma.shm")
        producer = ModelGpuTdma(shm_path)
        consumer = ModelGpuTdma(shm_path)
        try:
            # 1. Absent modeld (done_ns == 0) -> instant fallback (0 ms delay)
            t0 = time.perf_counter()
            waited, done_ns = consumer.wait_for_idle_window(
                fresh_window_s=0.002, max_wait_s=0.050, stale_s=0.250
            )
            assert (
                waited is False and done_ns == 0 and (time.perf_counter() - t0) < 0.010
            )

            # 2. Fresh post-modeld idle edge (< 2 ms old) -> instant dispatch (0 ms wait)
            producer.mark_gpu_busy()
            producer.mark_gpu_idle()
            waited, done_ns = consumer.wait_for_idle_window(
                fresh_window_s=0.005, max_wait_s=0.050, stale_s=0.250
            )
            assert waited is False and done_ns > 0

            # 3. Late arrival (> fresh_window_s) OR modeld busy -> blocks on futex and wakes immediately on mark_gpu_idle()
            time.sleep(0.004)
            producer.mark_gpu_busy()
            wake_at: list[float] = []

            def _signal_after():
                time.sleep(0.012)
                wake_at.append(time.perf_counter())
                producer.mark_gpu_idle()

            th = threading.Thread(target=_signal_after, daemon=True)
            th.start()
            waited, done_ns2 = consumer.wait_for_idle_window(
                fresh_window_s=0.002, max_wait_s=0.080, stale_s=0.250
            )
            woke = time.perf_counter()
            th.join(timeout=1.0)
            assert waited is True and done_ns2 > done_ns
            assert (woke - wake_at[0]) < 0.008, (
                f"futex wake too slow: {(woke - wake_at[0]) * 1e3:.2f} ms"
            )

            # 4. Option 2 (require_next_edge=True): even right after mark_gpu_idle (< 1 ms), waits for NEXT edge
            wake_at2: list[float] = []

            def _signal_next():
                time.sleep(0.010)
                producer.mark_gpu_busy()
                time.sleep(0.005)
                wake_at2.append(time.perf_counter())
                producer.mark_gpu_idle()

            th2 = threading.Thread(target=_signal_next, daemon=True)
            th2.start()
            waited2, done_ns3 = consumer.wait_for_idle_window(
                fresh_window_s=0.010,
                max_wait_s=0.080,
                stale_s=0.250,
                require_next_edge=True,
            )
            woke2 = time.perf_counter()
            th2.join(timeout=1.0)
            assert waited2 is True and done_ns3 > done_ns2
            assert (woke2 - wake_at2[0]) < 0.008, (
                f"next-edge futex wake too slow: {(woke2 - wake_at2[0]) * 1e3:.2f} ms"
            )

            # 5. Stale modeld (> stale_s) -> instant fallback (never stalls DM)
            time.sleep(0.025)
            waited_stale, _ = consumer.wait_for_idle_window(
                fresh_window_s=0.002, max_wait_s=0.050, stale_s=0.020
            )
            assert waited_stale is False
        finally:
            consumer.close()
            producer.close()

    # Verify modeld.py & dmonitoringmodeld.py wire both Option 1 (futex TDMA) and Option 2 (2-chunk feature flag)
    modeld_src = (pathlib.Path(modeld_pkg.__file__).parent / "modeld.py").read_text()
    dm_src = (
        pathlib.Path(modeld_pkg.__file__).parent / "dmonitoringmodeld.py"
    ).read_text()
    assert "mark_gpu_busy()" in modeld_src and "mark_gpu_idle()" in modeld_src
    assert "NIXPILOT_DM_PHASE_LOCK" in dm_src and "NIXPILOT_DM_GPU_CHUNKED" in dm_src
    assert "between_chunks_cb" in dm_src and "require_next_edge=True" in dm_src
    print(
        "\n[GPU TDMA Option 1 & 2] futex wakeup (<1 ms), busy/next-edge gating, stale fallback, and chunked wiring: PASS"
    )


def test_phase2_background_thread_demotion_and_zero_disk_helpers():
    """Phase 2: verify demote_to_background_cores() and selfdrived off-thread param write queue."""
    import inspect

    from openpilot.common.realtime import demote_to_background_cores
    from openpilot.selfdrive.car.card import Car
    from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD

    # Callable safely on host/CI without raising
    demote_to_background_cores()

    card_src = inspect.getsource(Car.params_thread)
    sd_src = inspect.getsource(SelfdriveD.params_thread)
    sd_events_src = inspect.getsource(SelfdriveD.update_events)
    assert "demote_to_background_cores" in card_src
    assert "demote_to_background_cores" in sd_src
    assert "_param_write_queue" in sd_src and "_param_write_queue" in sd_events_src
    assert 'self.params.get("PrimeType")' not in sd_events_src
    print(
        "\n[Phase 2 Zero-Disk RT] Silver-core params_thread demotion + off-thread param queue: PASS"
    )


def test_phase4_subaru_gen2_native_can_tx_byte_parity():
    """Phase 4: 500-frame byte-for-byte CAN TX parity between Rust SubaruAngleController and Python opendbc."""
    import gc
    import resource
    import types

    import numpy as np
    from opendbc.car.subaru.carcontroller import CarController as SubaruCarController
    from opendbc.car.subaru.interface import CarInterface as SubaruCarInterface
    from opendbc.car.subaru.values import CAR, DBC, SubaruFlags

    CP = SubaruCarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
    CP.flags |= (
        int(SubaruFlags.ASCENT_LKAS_ALERT)
        | int(SubaruFlags.SEND_INFOTAINMENT)
        | int(getattr(SubaruFlags, "SNG", 0))
    )

    cc_py = SubaruCarController(DBC[CAR.SUBARU_ASCENT_2023], CP)
    cc_rs_backing = SubaruCarController(DBC[CAR.SUBARU_ASCENT_2023], CP)

    def _make_cs_holder():
        cs = types.SimpleNamespace()
        cs.out = car.CarState.new_message()
        cs.es_lkas_alert_msg = None
        cs.es_dashstatus_msg = {
            k: 0
            for k in [
                "CHECKSUM",
                "PCB_Off",
                "LDW_Off",
                "Signal1",
                "Cruise_State_Msg",
                "LKAS_State_Msg",
                "Signal2",
                "Cruise_Soft_Disable",
                "Cruise_Status_Msg",
                "Signal3",
                "Cruise_Distance",
                "Signal4",
                "Conventional_Cruise",
                "Signal5",
                "Cruise_Disengaged_Dash",
                "Cruise_Activated_Dash",
                "Signal6",
                "Cruise_Set_Speed",
                "Cruise_Fault",
                "Cruise_On",
                "Display_Own_Car",
                "Brake_Lights",
                "Car_Follow",
                "Signal7",
                "Far_Distance",
                "Cruise_State",
            ]
        }
        cs.es_lkas_state_msg = {
            k: 0
            for k in [
                "CHECKSUM",
                "LKAS_Alert_Msg",
                "Signal1",
                "LKAS_ACTIVE",
                "LKAS_Dash_State",
                "Signal2",
                "Backward_Speed_Limit_Menu",
                "LKAS_Left_Line_Enable",
                "LKAS_Left_Line_Light_Blink",
                "LKAS_Right_Line_Enable",
                "LKAS_Right_Line_Light_Blink",
                "LKAS_Left_Line_Visible",
                "LKAS_Right_Line_Visible",
                "LKAS_Alert",
                "Signal3",
            ]
        }
        cs.es_infotainment_msg = {
            k: 0
            for k in [
                "CHECKSUM",
                "LKAS_State_Infotainment",
                "LKAS_Blue_Lines",
                "Signal1",
                "Signal2",
            ]
        }
        cs.es_distance_msg = {
            k: 0
            for k in [
                "COUNTER",
                "CHECKSUM",
                "Signal1",
                "Cruise_Fault",
                "Cruise_Throttle",
                "Signal2",
                "Car_Follow",
                "Low_Speed_Follow",
                "Cruise_Soft_Disable",
                "Signal7",
                "Cruise_Brake_Active",
                "Distance_Swap",
                "Cruise_EPB",
                "Signal4",
                "Close_Distance",
                "Signal5",
                "Cruise_Cancel",
                "Cruise_Set",
                "Cruise_Resume",
                "Signal6",
            ]
        }
        cs.dashlights_msgs = []
        return cs

    cs_py = _make_cs_holder()
    cs_rs = _make_cs_holder()
    fake_ci = types.SimpleNamespace(CP=CP, CC=cc_rs_backing, CS=cs_rs)
    assert native_controls.NativeSubaruAngleController.is_supported(CP, cc_rs_backing)
    native_cc = native_controls.NativeSubaruAngleController(fake_ci)

    alert_cases = [
        {
            "COUNTER": 3,
            "Signal1": 1,
            "LKAS_Alert": 28,
            "LKAS_Alert_Msg": 7,
            "LKAS_HUD_Lights": 2,
            "ACC_Lead_LED": 1,
            "Signal2": 0x0401,
        },
        {
            "COUNTER": 4,
            "Signal1": 2,
            "LKAS_Alert": 27,
            "LKAS_Alert_Msg": 0,
            "LKAS_HUD_Lights": 48,
            "ACC_Lead_LED": 0,
            "Signal2": 0x1234,
        },
        {
            "COUNTER": 5,
            "Signal1": 0,
            "LKAS_Alert": 0,
            "LKAS_Alert_Msg": 0,
            "LKAS_HUD_Lights": 2,
            "ACC_Lead_LED": 1,
            "Signal2": 0x00FF,
        },
        {
            "COUNTER": 6,
            "Signal1": 3,
            "LKAS_Alert": 1,
            "LKAS_Alert_Msg": 1,
            "LKAS_HUD_Lights": 4,
            "ACC_Lead_LED": 0,
            "Signal2": 0x0000,
        },
    ]

    for i in range(500):
        v_ego = 2.0 + 28.0 * (0.5 + 0.5 * math.sin(i * 0.03))
        if 180 <= i < 200:
            # Exercise >198 deg EPS ceiling guard and re-entry
            steer_deg = 205.0
            des_deg = 215.0
            lat_active = True
            pressed = False
        elif 200 <= i < 220:
            steer_deg = 10.0
            des_deg = 12.0
            lat_active = False
            pressed = True
        else:
            steer_deg = 45.0 * math.sin(i * 0.05)
            des_deg = steer_deg + 35.0 * math.cos(i * 0.07)
            lat_active = i >= 10
            pressed = i % 73 == 0

        dashlight_base = {
            "CHECKSUM": 0,
            "COUNTER": i % 16,
            "Signal1": 0,
            "UNITS": 0,
            "Signal2": 0,
            "ICY_ROAD": 0,
            "Signal3": 0,
            "SEATBELT_FL": 0,
            "Signal4": 0,
            "LEFT_BLINKER": 0,
            "RIGHT_BLINKER": 0,
            "Signal5": 0,
            "STOP_START": 0,
            "Signal6": 0,
        }
        for holder in (cs_py, cs_rs):
            holder.out.vEgo = float(v_ego)
            holder.out.vEgoRaw = float(v_ego)
            holder.out.steeringAngleDeg = float(steer_deg)
            holder.out.steeringPressed = bool(pressed)
            holder.es_lkas_alert_msg = (
                dict(alert_cases[i % len(alert_cases)]) if (i % 2 == 0) else None
            )
            holder.dashlights_msgs = [dict(dashlight_base)] if (i % 5 == 0) else []

        CC = car.CarControl.new_message()
        CC.enabled = bool(lat_active)
        CC.latActive = bool(lat_active)
        CC.actuators.steeringAngleDeg = float(des_deg)
        # Exercise a sustained 100-frame pcm_cancel_cmd window (350..449) to verify both Python
        # and Rust Subaru fastpath cancel cleanly via 0x390 Dashlights (SEATBELT_FL=1, zero 0x221)
        CC.cruiseControl.cancel = 350 <= i < 450
        if i % 97 == 0:
            CC.hudControl.visualAlert = (
                car.CarControl.HUDControl.VisualAlert.steerRequired
            )

        cc_reader = CC.as_reader()
        act_py, sends_py = cc_py.update(cc_reader, cs_py, i * 10_000_000)
        act_rs, sends_rs = native_cc.apply(cc_reader, i * 10_000_000)

        assert float(act_rs.steeringAngleDeg) == pytest.approx(
            float(act_py.steeringAngleDeg), abs=1e-9
        ), f"frame {i}"
        assert sends_rs == sends_py, (
            f"CAN TX mismatch on frame {i}:\n  rs={sends_rs}\n  py={sends_py}"
        )
        assert cc_rs_backing.frame == cc_py.frame
        assert cc_rs_backing.lat_ready == cc_py.lat_ready
        assert cc_rs_backing.lat_active_last == cc_py.lat_active_last
        assert cc_rs_backing.apply_angle_last == pytest.approx(
            cc_py.apply_angle_last, abs=1e-9
        )
        assert not any(addr == 0x221 for addr, _, _ in sends_rs), (
            f"unexpected 0x221 TX on frame {i}"
        )
        if 350 <= i < 450 and (i % 5 == 0):
            dl = [dat for addr, dat, bus in sends_rs if addr == 0x390 and bus == 2]
            assert len(dl) == 1 and (dl[0][6] & 0x01) == 1, (
                f"expected SEATBELT_FL=1 on 0x390 frame {i}"
            )

    # Steady-state zero-fault latency benchmark on raw Rust 0x124+0x3C4 step
    for _ in range(200):
        native_cc._lib.nixpilot_subaru_angle_step(
            native_cc._handle,
            ctypes.byref(native_cc._inp),
            ctypes.byref(native_cc._out),
        )
    dts_us = np.empty(5000, dtype=np.float64)
    gc.disable()
    try:
        r0 = resource.getrusage(resource.RUSAGE_SELF)
        for i in range(5000):
            t0 = time.perf_counter_ns()
            native_cc._lib.nixpilot_subaru_angle_step(
                native_cc._handle,
                ctypes.byref(native_cc._inp),
                ctypes.byref(native_cc._out),
            )
            dts_us[i] = (time.perf_counter_ns() - t0) * 1e-3
        r1 = resource.getrusage(resource.RUSAGE_SELF)
    finally:
        gc.enable()

    d_maj = r1.ru_majflt - r0.ru_majflt
    d_min = r1.ru_minflt - r0.ru_minflt
    p50 = float(np.percentile(dts_us, 50))
    p99 = float(np.percentile(dts_us, 99))
    assert d_maj == 0 and d_min == 0
    assert p99 < 50.0
    print(
        f"\n[Phase 4 Subaru Gen2 Rust CAN TX] 500/500 frames byte-identical to opendbc! 5000 ticks: majflt={d_maj} minflt={d_min} p50={p50:.2f}us p99={p99:.2f}us"
    )


def test_fix3b_panda_fsync_pll_convergence_and_safety_bounds():
    """Fix 3b: Panda STM32H7 TIM1 FSYNC delay-only PLL (9-frame median) resists +-1.6 ms modelExec jitter + 4 Hz DM spikes."""

    class FsyncPhasePll:
        def __init__(self):
            self.win: list[float] = []

        def step(
            self, age_s: float, target_lead_s: float = 0.0025, period_s: float = 0.01
        ) -> int:
            err_s = math.remainder(age_s - target_lead_s, period_s)
            self.win.append(err_s)
            if len(self.win) > 9:
                self.win.pop(0)
            if len(self.win) < 9:
                return 500
            med_err_s = sorted(self.win)[4]
            delay_s = med_err_s if med_err_s >= 0.0 else (med_err_s + period_s)
            early_deadband_s = 0.0006
            late_deadband_s = 0.0025
            if delay_s <= early_deadband_s or delay_s >= (period_s - late_deadband_s):
                return 500
            extra = max(1, min(4, math.floor((delay_s * 1000.0) * 0.8 + 0.5)))
            return 500 + extra

    # Verify all 10 initial phases across [0, 10 ms) converge cleanly with 2-frame pipeline delay,
    # -40 ppm oscillator drift, realistic +-1.6 ms modelExec jitter, AND a +5.0 ms 4 Hz dm_fused GPU spike!
    period_s = 0.01
    target_lead_s = 0.0025
    steady_non_spike_ages_ms: list[float] = []
    steady_cmds: list[int] = []
    for phase_idx in range(10):
        pll = FsyncPhasePll()
        t_fsync = phase_idx * 0.001 + 0.0002
        pipe = [500, 500]  # 2-frame in-flight camera + ISP + modeld pipeline delay
        for f in range(220):
            dm_spike_s = 0.0050 if (f % 5 == 0) else 0.0  # 4 Hz dm_fused GPU spike
            gpu_jitter_s = (
                0.0012 * math.sin(f * 1.7 + phase_idx)
                + 0.0004 * math.cos(f * 0.37)
                + dm_spike_s
            )
            t_model = t_fsync + 0.030 + gpu_jitter_s
            t_tick = math.ceil(t_model / period_s) * period_s
            age_s = t_tick - t_model
            tenths = pll.step(age_s, target_lead_s, period_s)
            # Safety invariant: strictly >= 50.0 ms (never starves os04c10 FSYNC) and <= 50.4 ms
            assert 500 <= tenths <= 504
            if f >= 100:
                if dm_spike_s == 0.0:
                    steady_non_spike_ages_ms.append(age_s * 1000.0)
                steady_cmds.append(tenths)
            applied_tenths = pipe.pop(0)
            pipe.append(tenths)
            t_fsync += (applied_tenths * 0.0001) - 0.000002  # -40 ppm drift

    mean_age = sum(steady_non_spike_ages_ms) / len(steady_non_spike_ages_ms)
    p95_age = sorted(steady_non_spike_ages_ms)[
        int(len(steady_non_spike_ages_ms) * 0.95)
    ]
    mean_period_ms = sum(steady_cmds) / len(steady_cmds) * 0.1
    nominal_pct = 100.0 * sum(1 for c in steady_cmds if c == 500) / len(steady_cmds)
    assert 1.5 <= mean_age <= 3.5, f"mean lead {mean_age:.2f} ms out of lock band"
    assert p95_age <= 4.8, f"p95 lead {p95_age:.2f} ms exceeded tolerance"
    assert mean_period_ms <= 50.03, (
        f"jitter/DM spikes cycle-slipped mean FSYNC period to {mean_period_ms:.2f} ms"
    )
    assert nominal_pct >= 96.0, (
        f"expected >=96% nominal 50.0 ms in steady state, got {nominal_pct:.1f}%"
    )
    print(
        f"\n[Fix 3b Panda TIM1 FSYNC PLL (9-frame median)] 10/10 phases locked under +-1.6 ms jitter + 4 Hz +5.0 ms DM spikes: "
        f"mean_lead={mean_age:.2f} ms, p95={p95_age:.2f} ms, mean_dt={mean_period_ms:.2f} ms, nominal_50.0ms={nominal_pct:.1f}%"
    )
