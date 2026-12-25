"""Tier 1 stateful (RuleBasedStateMachine) & property-based verification for direct
actuation and engagement authority modules:

1. controlsd.py — MADS pause/override/EPS-stall/resume state machine, VehicleModel
   stiffness/steerRatio NaN guard, stale-turn fail-closed guard, and actuator fallback.
2. latcontrol_angle.py — LatControlAngle kinematics, sign convention, saturation
   modes (safety-limited Subaru vs torque/EPS delta), and inactive hold.
3. longitudinal_planner.py — get_cruise_accel jerk/NaN limits, LongitudinalPlanner
   non-finite resilience, mapd M-TSC speed cap, and forceDecel override.
4. selfdrived/state.py — Master StateMachine stateful verification proving
   IMMEDIATE_DISABLE / USER_DISABLE dominance, NO_ENTRY gate, soft-disable timer,
   and active => enabled + WARNING invariant.
"""

from __future__ import annotations

import importlib.util
import math
import os
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from hypothesis import HealthCheck, Phase, given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule

settings.register_profile(
    "mutation",
    max_examples=10,
    stateful_step_count=10,
    deadline=None,
    phases=(Phase.explicit, Phase.reuse, Phase.generate),
    suppress_health_check=[HealthCheck.too_slow],
)
settings.register_profile(
    "default",
    max_examples=60,
    stateful_step_count=25,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))

if "tinygrad" not in sys.modules and importlib.util.find_spec("tinygrad") is None:
    _stubs_path = Path(__file__).resolve().parent / "_stubs.py"
    if _stubs_path.is_file():
        _spec = importlib.util.spec_from_file_location(
            "_nixpilot_test_stubs", _stubs_path
        )
        assert _spec is not None and _spec.loader is not None
        _stubs_mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_stubs_mod)
        _stubs_mod.install_tinygrad_stubs()
    else:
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

from opendbc.car.interfaces import ACCEL_MAX, ACCEL_MIN
from opendbc.car.structs import car
from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR, SubaruFlags
from opendbc.car.vehicle_model import VehicleModel
from openpilot.cereal import log
from openpilot.common.realtime import DT_CTRL, DT_MDL
from openpilot.selfdrive.controls import controlsd
from openpilot.selfdrive.controls.lib.drive_helpers import CONTROL_N
from openpilot.selfdrive.controls.lib.latcontrol_angle import (
    STEER_ANGLE_SATURATION_THRESHOLD,
    LatControlAngle,
)
from openpilot.selfdrive.controls.lib.longcontrol import LongControl, LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import (
    T_IDXS as T_IDXS_MPC,
)
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import (
    LongitudinalPlanSource,
)
from openpilot.selfdrive.controls.lib.longitudinal_planner import (
    A_CRUISE_MIN,
    A_FORCE_DECEL_MIN,
    LongitudinalPlanner,
    get_cruise_accel,
)
from openpilot.selfdrive.selfdrived.events import ET, EventName, Events
from openpilot.selfdrive.selfdrived.state import (
    ACTIVE_STATES,
    ENABLED_STATES,
    SOFT_DISABLE_TIME,
    State,
    StateMachine,
)

ADVERSARIAL_FLOATS = st.one_of(
    st.floats(min_value=-1e3, max_value=1e3, allow_nan=False, allow_infinity=False),
    st.just(float("nan")),
    st.just(float("inf")),
    st.just(float("-inf")),
)


class _DummySM:
    def __init__(self, data: dict, valid: dict | None = None):
        self.data = data
        self.seen = {k: True for k in data}
        self.alive = {k: True for k in data}
        self.valid = valid if valid is not None else {k: True for k in data}
        self.logMonoTime = {k: 1_000_000_000 for k in data}

    def __getitem__(self, k):
        return self.data[k]

    def all_checks(self, _service_list=None):
        return True


def _make_ascent_controls(early_e2e_nav: bool = True) -> controlsd.Controls:
    CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
    CP.flags = int(CP.flags) | int(SubaruFlags.ASCENT_LKAS_ALERT)
    CP.alternativeExperience = 4
    CI = CarInterface(CP)

    ctrl = object.__new__(controlsd.Controls)
    ctrl.CP = CP
    ctrl.CI = CI
    ctrl.VM = VehicleModel(CP)
    ctrl.LaC = LatControlAngle(CP, CI, DT_CTRL)
    ctrl.LoC = LongControl(CP)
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
    ctrl.calibrated_pose = None
    return ctrl


class MadsControlsStateMachine(RuleBasedStateMachine):
    @initialize()
    def init(self):
        self.ctrl = _make_ascent_controls(early_e2e_nav=True)
        self.last_cc = None
        self.last_cs = None
        self.last_panda_allowed = True

    @rule(
        v_ego=st.floats(min_value=0.0, max_value=40.0),
        steer_deg=st.floats(min_value=-250.0, max_value=250.0),
        steer_rate=st.floats(min_value=-120.0, max_value=120.0),
        steer_torque=st.floats(min_value=-300.0, max_value=300.0),
        steer_pressed=st.booleans(),
        left_blinker=st.booleans(),
        right_blinker=st.booleans(),
        cruise_enabled=st.booleans(),
        panda_allowed=st.booleans(),
        sd_active=st.booleans(),
        steer_fault_temp=st.booleans(),
        steer_fault_perm=st.booleans(),
        desired_curv=ADVERSARIAL_FLOATS,
        stiffness=ADVERSARIAL_FLOATS,
        steer_ratio=ADVERSARIAL_FLOATS,
        angle_offset=ADVERSARIAL_FLOATS,
        car_out_deg=st.floats(min_value=-200.0, max_value=200.0),
    )
    def step(
        self,
        v_ego,
        steer_deg,
        steer_rate,
        steer_torque,
        steer_pressed,
        left_blinker,
        right_blinker,
        cruise_enabled,
        panda_allowed,
        sd_active,
        steer_fault_temp,
        steer_fault_perm,
        desired_curv,
        stiffness,
        steer_ratio,
        angle_offset,
        car_out_deg,
    ):
        cs = car.CarState.new_message(
            vEgo=v_ego,
            steeringAngleDeg=steer_deg,
            steeringRateDeg=steer_rate,
            steeringTorque=steer_torque,
            steeringPressed=steer_pressed,
            leftBlinker=left_blinker,
            rightBlinker=right_blinker,
            steerFaultTemporary=steer_fault_temp,
            steerFaultPermanent=steer_fault_perm,
            standstill=(v_ego < 0.1),
            canValid=True,
        )
        cs.cruiseState.available = True
        cs.cruiseState.enabled = cruise_enabled
        lp = log.VehicleParameters.new_message(
            stiffnessFactor=stiffness,
            steerRatio=steer_ratio,
            angleOffsetDeg=angle_offset,
            roll=0.0,
        )
        m = log.ModelDataV2.new_message()
        m.action.desiredCurvature = desired_curv
        sd = log.SelfdriveState.new_message(enabled=sd_active, active=sd_active)
        ps = log.PandaState.new_message(controlsAllowed=panda_allowed)
        co = car.CarOutput.new_message()
        co.actuatorsOutput.steeringAngleDeg = car_out_deg

        self.ctrl.sm = _DummySM(
            {
                "carState": cs,
                "vehicleParameters": lp,
                "longitudinalPlan": log.LongitudinalPlan.new_message(),
                "modelV2": m,
                "selfdriveState": sd,
                "pandaStates": [ps],
                "onroadEvents": [],
                "lateralDelay": log.LateralDelay.new_message(),
                "lateralManeuverPlan": log.LateralManeuverPlan.new_message(),
                "carOutput": co,
            },
            valid={
                "carState": True,
                "vehicleParameters": True,
                "longitudinalPlan": True,
                "modelV2": True,
                "selfdriveState": True,
                "pandaStates": True,
                "onroadEvents": True,
                "lateralDelay": True,
                "lateralManeuverPlan": False,
                "carOutput": True,
            },
        )
        was_latched = self.ctrl.mads_override_latched
        cc, _ = self.ctrl.state_control()
        self.last_cc = cc
        self.last_cs = cs
        self.last_panda_allowed = panda_allowed

        # Safety invariants on every single step
        assert math.isfinite(cc.actuators.steeringAngleDeg)
        assert math.isfinite(cc.actuators.curvature)
        assert math.isfinite(cc.actuators.torque)
        assert math.isfinite(cc.actuators.accel)
        if cc.latActive:
            assert panda_allowed
            assert sd_active
            assert not steer_fault_temp
            assert not steer_fault_perm
            assert not self.ctrl.mads_lat_paused
        if was_latched and (
            steer_pressed
            or abs(steer_deg) >= controlsd.MADS_RESUME_MAX_ANGLE_DEG
            or abs(steer_rate) >= controlsd.MADS_RESUME_MAX_RATE_DEG
        ):
            assert self.ctrl.mads_lat_paused

    @invariant()
    def controls_internal_state_always_valid(self):
        assert math.isfinite(self.ctrl.curvature)
        assert math.isfinite(self.ctrl.desired_curvature)
        assert math.isfinite(self.ctrl.VM.sR) and self.ctrl.VM.sR >= 0.1
        assert math.isfinite(self.ctrl.VM.cF) and self.ctrl.VM.cF > 0.0


TestMadsControlsStateMachine = MadsControlsStateMachine.TestCase


class TestControlsHardeningAndLatControlAngle:
    def test_controlsd_vm_nan_and_stale_turn_fail_closed(self):
        ctrl = _make_ascent_controls(early_e2e_nav=True)
        ctrl.mads_lat_paused = True
        ctrl.mads_override_latched = True
        ctrl.mads_resume_frames = controlsd.MADS_RESUME_FRAMES - 1

        cs = car.CarState.new_message(
            vEgo=15.0,
            steeringAngleDeg=3.0,
            steeringRateDeg=0.0,
            steeringPressed=False,
            canValid=True,
        )
        cs.cruiseState.enabled = True
        lp = log.VehicleParameters.new_message(
            stiffnessFactor=float("nan"),
            steerRatio=float("nan"),
            angleOffsetDeg=float("nan"),
            roll=0.0,
        )
        m = log.ModelDataV2.new_message()
        ds = [0.0] * 10
        ds[int(log.Desire.turnLeft)] = 0.9
        m.meta.desireState = ds
        m.action.desiredCurvature = 0.01
        sd = log.SelfdriveState.new_message(enabled=True, active=True)
        ps = log.PandaState.new_message(controlsAllowed=True)

        ctrl.sm = _DummySM(
            {
                "carState": cs,
                "vehicleParameters": lp,
                "longitudinalPlan": log.LongitudinalPlan.new_message(),
                "modelV2": m,
                "selfdriveState": sd,
                "pandaStates": [ps],
                "onroadEvents": [],
                "lateralDelay": log.LateralDelay.new_message(),
                "lateralManeuverPlan": log.LateralManeuverPlan.new_message(),
                "carOutput": car.CarOutput.new_message(),
            },
            valid={
                "carState": True,
                "vehicleParameters": True,
                "longitudinalPlan": True,
                "modelV2": True,
                "selfdriveState": True,
                "pandaStates": True,
                "onroadEvents": True,
                "lateralDelay": True,
                "lateralManeuverPlan": False,
                "carOutput": True,
            },
        )
        cc, _ = ctrl.state_control()
        assert math.isfinite(ctrl.VM.cF) and ctrl.VM.cF > 0.0
        assert math.isfinite(ctrl.VM.sR) and ctrl.VM.sR >= 0.1
        # NaN model_angle must keep stale_turn_desire fail-closed (cannot unpause MADS)
        assert ctrl.mads_lat_paused is True
        assert ctrl.mads_resume_frames == 0
        assert cc.latActive is False

    def test_controlsd_nonfinite_curvature_and_accel_drop_active_flags(self):
        ctrl = _make_ascent_controls(early_e2e_nav=False)
        ctrl.CP.openpilotLongitudinalControl = True
        # Force LoC.update to return NaN to exercise the controlsd final actuator guard
        ctrl.LoC.update = lambda *a, **kw: float("nan")
        cs = car.CarState.new_message(vEgo=20.0, steeringAngleDeg=1.5, canValid=True)
        cs.cruiseState.enabled = True
        lp = log.VehicleParameters.new_message(
            stiffnessFactor=1.0, steerRatio=16.5, angleOffsetDeg=2.0, roll=0.0
        )
        ctrl.sm = _DummySM(
            {
                "carState": cs,
                "vehicleParameters": lp,
                "longitudinalPlan": log.LongitudinalPlan.new_message(),
                "modelV2": log.ModelDataV2.new_message(),
                "selfdriveState": log.SelfdriveState.new_message(
                    enabled=True, active=True
                ),
                "pandaStates": [log.PandaState.new_message(controlsAllowed=True)],
                "onroadEvents": [],
                "lateralDelay": log.LateralDelay.new_message(),
                "lateralManeuverPlan": log.LateralManeuverPlan.new_message(),
                "carOutput": car.CarOutput.new_message(),
            },
            valid={
                "carState": True,
                "vehicleParameters": True,
                "longitudinalPlan": True,
                "modelV2": True,
                "selfdriveState": True,
                "pandaStates": True,
                "onroadEvents": True,
                "lateralDelay": True,
                "lateralManeuverPlan": False,
                "carOutput": True,
            },
        )
        cc, _ = ctrl.state_control()
        assert cc.actuators.accel == 0.0
        assert cc.longActive is False

    def test_controlsd_desired_curvature_nan_lane_change_blinkers_and_publish(self):
        ctrl = _make_ascent_controls(early_e2e_nav=False)
        # Poison desired_curvature while steeringAngleDeg != angleOffsetDeg (so self.curvature != 0)
        ctrl.desired_curvature = float("nan")
        cs = car.CarState.new_message(
            vEgo=20.0, steeringAngleDeg=12.0, vCruiseCluster=100.0, canValid=True
        )
        cs.cruiseState.enabled = True
        lp = log.VehicleParameters.new_message(
            stiffnessFactor=1.0, steerRatio=16.5, angleOffsetDeg=2.0, roll=0.0
        )
        m = log.ModelDataV2.new_message()
        m.meta.laneChangeState = log.LaneChangeState.laneChangeStarting
        m.meta.laneChangeDirection = log.LaneChangeDirection.left
        sd = log.SelfdriveState.new_message(enabled=True, active=False)
        co = car.CarOutput.new_message()
        co.actuatorsOutput.steeringAngleDeg = 0.0
        ctrl.sm = _DummySM(
            {
                "carState": cs,
                "vehicleParameters": lp,
                "longitudinalPlan": log.LongitudinalPlan.new_message(),
                "modelV2": m,
                "selfdriveState": sd,
                "pandaStates": [log.PandaState.new_message(controlsAllowed=True)],
                "onroadEvents": [],
                "lateralDelay": log.LateralDelay.new_message(),
                "lateralManeuverPlan": log.LateralManeuverPlan.new_message(),
                "carOutput": co,
                "driverAssistance": log.DriverAssistance.new_message(),
                "driverMonitoringState": log.DriverMonitoringState.new_message(),
            },
            valid={
                "carState": True,
                "vehicleParameters": True,
                "longitudinalPlan": True,
                "modelV2": True,
                "selfdriveState": True,
                "pandaStates": True,
                "onroadEvents": True,
                "lateralDelay": True,
                "lateralManeuverPlan": False,
                "carOutput": True,
                "driverAssistance": False,
                "driverMonitoringState": True,
            },
        )
        cc, lac_log = ctrl.state_control()
        # desired_curvature must snap to non-zero self.curvature, not reset to 0.0
        assert math.isfinite(ctrl.desired_curvature)
        assert abs(ctrl.desired_curvature - ctrl.curvature) < 1e-4
        assert abs(ctrl.desired_curvature) > 1e-4
        # Lane change blinkers set from model_v2.meta
        assert cc.leftBlinker is True
        assert cc.rightBlinker is False

        # Publish populates hudControl, leadDistanceBars, and steer_limited_by_safety
        sent = {}

        class _PM:
            def send(self, topic, dat):
                sent[topic] = dat

        ctrl.pm = _PM()
        ctrl.sm.data["selfdriveState"] = log.SelfdriveState.new_message(
            enabled=True, active=True
        )
        cc.actuators.steeringAngleDeg = 10.0
        ctrl.publish(cc, lac_log)
        assert "controlsState" in sent and "carControl" in sent
        assert sent["carControl"].carControl.hudControl.leadDistanceBars >= 1
        assert ctrl.steer_limited_by_safety is True

    @given(
        active=st.booleans(),
        v_ego=st.floats(min_value=0.0, max_value=45.0),
        curv=st.floats(min_value=-0.05, max_value=0.05),
        roll=st.floats(min_value=-0.1, max_value=0.1),
        ao=st.floats(min_value=-5.0, max_value=5.0),
        actual_deg=st.floats(min_value=-180.0, max_value=180.0),
        safety_lim=st.booleans(),
    )
    def test_latcontrol_angle_kinematics_and_saturation(
        self, active, v_ego, curv, roll, ao, actual_deg, safety_lim
    ):
        CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        CI = CarInterface(CP)
        VM = VehicleModel(CP)
        lac = LatControlAngle(CP, CI, DT_CTRL)
        assert lac.use_steer_limited_by_safety is True

        cs = car.CarState.new_message(vEgo=v_ego, steeringAngleDeg=actual_deg)
        vp = log.VehicleParameters.new_message(
            stiffnessFactor=1.0, steerRatio=16.5, angleOffsetDeg=ao, roll=roll
        )
        torque, des_deg, along = lac.update(
            active, cs, VM, vp, safety_lim, curv, False, 0.2
        )
        assert torque == 0
        assert math.isfinite(des_deg)
        assert along.active == active
        if not active:
            assert math.isclose(des_deg, actual_deg, rel_tol=1e-6, abs_tol=1e-6)
        else:
            expected = (
                math.degrees(VM.get_steer_from_curvature(-curv, v_ego, roll)) + ao
            )
            assert math.isclose(des_deg, expected, rel_tol=1e-6, abs_tol=1e-6)

    def test_latcontrol_angle_non_safety_brand_saturation_threshold(self):
        CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        CI = CarInterface(CP)
        VM = VehicleModel(CP)
        CP_other = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        CP_other.brand = "ford"
        lac = LatControlAngle(CP_other, CI, DT_CTRL)
        assert lac.use_steer_limited_by_safety is False

        cs = car.CarState.new_message(vEgo=15.0, steeringAngleDeg=0.0)
        vp = log.VehicleParameters.new_message(
            stiffnessFactor=1.0,
            steerRatio=16.5,
            angleOffsetDeg=STEER_ANGLE_SATURATION_THRESHOLD + 2.0,
            roll=0.0,
        )
        # Hold saturated past sat_limit so saturation flag latches True
        sat = False
        for _ in range(150):
            _, _, along = lac.update(True, cs, VM, vp, False, 0.0, False, 0.2)
            sat = along.saturated
        assert sat is True

        # Matching actual == desired (5.0 deg) must NOT saturate (distinguishes des - actual vs des + actual)
        lac_match = LatControlAngle(CP_other, CI, DT_CTRL)
        cs_match = car.CarState.new_message(vEgo=15.0, steeringAngleDeg=5.0)
        vp_match = log.VehicleParameters.new_message(
            stiffnessFactor=1.0, steerRatio=16.5, angleOffsetDeg=5.0, roll=0.0
        )
        sat_match = False
        for _ in range(150):
            _, _, along = lac_match.update(
                True, cs_match, VM, vp_match, False, 0.0, False, 0.2
            )
            sat_match = along.saturated
        assert sat_match is False

        # Subaru brand uses steer_limited_by_safety instead of angle error threshold
        lac_sub = LatControlAngle(CP, CI, DT_CTRL)
        sat_sub = False
        for _ in range(150):
            _, _, along = lac_sub.update(True, cs, VM, vp, False, 0.0, False, 0.2)
            sat_sub = along.saturated
        assert sat_sub is False


class _FakeMpc:
    def __init__(self):
        self.v_solution = np.full(len(T_IDXS_MPC), 15.0)
        self.a_solution = np.zeros(len(T_IDXS_MPC))
        self.j_solution = np.zeros(len(T_IDXS_MPC) - 1)
        self.crash_cnt = 0
        self.source = LongitudinalPlanSource.cruise
        self.solve_time = 0.001

    def set_weights(self, *args, **kwargs):
        pass

    def set_cur_state(self, v, a):
        self.last_v = v
        self.last_a = a

    def update(self, *args, **kwargs):
        pass


class TestLongitudinalPlannerProperties:
    @given(
        v_cruise=st.floats(min_value=0.0, max_value=45.0),
        v_ego=st.floats(min_value=0.0, max_value=45.0),
        a_cruise_prev=ADVERSARIAL_FLOATS,
        a_target_prev=ADVERSARIAL_FLOATS,
    )
    def test_get_cruise_accel_finite_and_jerk_limited(
        self, v_cruise, v_ego, a_cruise_prev, a_target_prev
    ):
        a = get_cruise_accel(v_cruise, v_ego, a_cruise_prev, a_target_prev, DT_MDL)
        assert math.isfinite(a)
        if math.isfinite(a_cruise_prev) and math.isfinite(a_target_prev):
            # Jerk limit is <= 1.6 m/s^3 at v=0
            assert a <= a_cruise_prev + 1.6 * DT_MDL + 1e-6
            assert a >= min(a_cruise_prev, a_target_prev) - 1.6 * DT_MDL - 1e-6

    def _make_planner(self) -> LongitudinalPlanner:
        CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        CP.openpilotLongitudinalControl = True
        pl = object.__new__(LongitudinalPlanner)
        pl.CP = CP
        pl.mpc = _FakeMpc()
        pl.fcw = False
        pl.dt = DT_MDL
        from openpilot.common.filter_simple import FirstOrderFilter
        from openpilot.selfdrive.controls.lib.accel_boost import AccelBoost
        from openpilot.selfdrive.controls.lib.curve_speed import CurveSpeed

        pl.accel_boost = AccelBoost()
        pl.curve_speed = CurveSpeed(DT_MDL)
        pl.v_desired_filter = FirstOrderFilter(15.0, 2.0, DT_MDL)
        pl.a_cruise = 0.0
        pl.output_a_target = 0.0
        pl.output_should_stop = False
        pl.v_desired_trajectory = np.zeros(CONTROL_N)
        pl.a_desired_trajectory = np.zeros(CONTROL_N)
        pl.j_desired_trajectory = np.zeros(CONTROL_N)
        pl._vision_slc_enabled = False
        pl._vision_signs_sm = None
        return pl

    def _make_sm(
        self,
        *,
        v_ego=15.0,
        a_ego=0.0,
        v_cruise=100.0,
        e2e_accel=0.2,
        force_decel=False,
        long_state=LongCtrlState.pid,
        mapd_speed=None,
    ):
        cs = car.CarState.new_message(
            vEgo=v_ego, aEgo=a_ego, vCruise=v_cruise, standstill=(v_ego == 0.0)
        )
        ctrl_s = log.ControlsState.new_message(
            forceDecel=force_decel, longControlState=long_state
        )
        sd = log.SelfdriveState.new_message(enabled=True, active=True)
        m = log.ModelDataV2.new_message()
        m.action.desiredAcceleration = e2e_accel
        vp = log.VehicleParameters.new_message(roll=0.0)
        rs = log.RadarState.new_message()
        data = {
            "carState": cs,
            "controlsState": ctrl_s,
            "selfdriveState": sd,
            "modelV2": m,
            "vehicleParameters": vp,
            "radarState": rs,
        }
        if mapd_speed is not None:
            data["mapdOut"] = SimpleNamespace(
                tileLoaded=True, suggestedSpeed=mapd_speed
            )
        return _DummySM(data)

    def test_planner_nan_resilience_mapd_cap_and_force_decel(self):
        pl = self._make_planner()
        # 1) Normal cruise + mapd speed cap slows below set cruise
        sm_cap = self._make_sm(
            v_ego=20.0, v_cruise=100.0, e2e_accel=2.0, mapd_speed=12.0
        )
        pl.v_desired_filter.x = 20.0
        pl.update(sm_cap)
        assert pl.output_a_target < 0.0
        assert math.isfinite(pl.v_desired_filter.x)

        # 2) forceDecel overrides v_cruise to 0 with stronger decel bound
        pl2 = self._make_planner()
        pl2.v_desired_filter.x = 20.0
        pl2.a_cruise = -1.0
        pl2.output_a_target = -1.0
        pl2.update(
            self._make_sm(v_ego=20.0, v_cruise=100.0, e2e_accel=2.0, force_decel=True)
        )
        assert pl2.a_cruise < A_CRUISE_MIN
        assert pl2.a_cruise >= A_FORCE_DECEL_MIN - 1e-6

        # 2b) Deterministic get_cruise_accel NaN & -Inf a_target_prev / a_cruise_prev guards
        assert math.isfinite(get_cruise_accel(20.0, 15.0, 0.5, float("nan"), DT_MDL))
        assert math.isfinite(get_cruise_accel(20.0, 15.0, float("nan"), 0.5, DT_MDL))
        assert get_cruise_accel(10.0, 15.0, 0.5, -float("inf"), DT_MDL) > 0.3

        # 2c) Vision speed limit cap applies when valid & finite, ignores NaN
        class _VisionSM:
            def __init__(self, mps: float):
                self.alive = {"nixpilotVisionSigns": True}
                self._vs = SimpleNamespace(
                    active=True, speedLimitValid=True, speedLimitMps=mps
                )

            def update(self, _timeout):
                pass

            def __getitem__(self, _k):
                return self._vs

        pl_vs = self._make_planner()
        pl_vs.v_desired_filter.x = 25.0
        pl_vs._vision_signs_sm = _VisionSM(12.0)
        pl_vs.update(self._make_sm(v_ego=25.0, v_cruise=110.0, e2e_accel=2.0))
        assert pl_vs.a_cruise < 0.0
        pl_vs._vision_signs_sm = _VisionSM(float("nan"))
        pl_vs.update(self._make_sm(v_ego=10.0, v_cruise=110.0, e2e_accel=2.0))
        assert math.isfinite(pl_vs.a_cruise)

        # 2d) FCW fires only when crash_cnt > 2 AND not standstill
        pl_fcw = self._make_planner()
        pl_fcw.mpc.crash_cnt = 3
        pl_fcw.update(self._make_sm(v_ego=15.0))
        assert pl_fcw.fcw is True
        pl_fcw.update(self._make_sm(v_ego=0.0))
        assert pl_fcw.fcw is False

        # 3) Corrupted NaN e2e accel + NaN curve_speed + NaN vEgo/vCruise/aEgo resets curve_speed & sanitizes e2e
        curve_resets = []
        seen_e2e_inputs = []
        pl.curve_speed.update = lambda *a, **kw: float("nan")
        pl.curve_speed.reset = lambda: curve_resets.append(1)
        orig_ab = pl.accel_boost.update

        def _spy_ab(sm_in, a_e2e, c_off):
            seen_e2e_inputs.append(a_e2e)
            return orig_ab(sm_in, a_e2e, c_off)

        pl.accel_boost.update = _spy_ab
        pl.update(
            self._make_sm(
                v_ego=float("nan"),
                a_ego=float("nan"),
                v_cruise=float("nan"),
                e2e_accel=float("nan"),
                mapd_speed=float("nan"),
            )
        )
        assert len(curve_resets) >= 1
        assert seen_e2e_inputs and math.isfinite(seen_e2e_inputs[-1])
        assert math.isfinite(pl.output_a_target)
        assert ACCEL_MIN <= pl.output_a_target <= ACCEL_MAX
        assert math.isfinite(pl.v_desired_filter.x)
        assert pl.v_desired_filter.x >= 0.0

        # 4) Reset state with NaN aEgo does not poison a_cruise or output_a_target
        pl.update(
            self._make_sm(
                v_ego=float("nan"),
                a_ego=float("nan"),
                v_cruise=80.0,
                long_state=LongCtrlState.off,
            )
        )
        assert math.isfinite(pl.a_cruise)
        assert math.isfinite(pl.output_a_target)
        assert math.isfinite(pl.v_desired_filter.x)

        # 5) All-NaN candidates fall back to safe 0.0 cruise
        pl.mpc.v_solution = np.full(len(T_IDXS_MPC), float("nan"))
        pl.mpc.a_solution = np.full(len(T_IDXS_MPC), float("nan"))
        pl.a_cruise = float("nan")
        pl.output_a_target = float("nan")
        pl.accel_boost.update = lambda *a, **kw: float("nan")
        pl.update(self._make_sm(v_ego=15.0, e2e_accel=float("nan")))
        assert math.isfinite(pl.output_a_target)
        assert math.isfinite(pl.v_desired_filter.x)


EVENT_BY_TYPE = {
    ET.ENABLE: EventName.buttonEnable,
    ET.PRE_ENABLE: EventName.preEnableStandstill,
    ET.NO_ENTRY: EventName.doorOpen,
    ET.SOFT_DISABLE: EventName.steerTempUnavailable,
    ET.USER_DISABLE: EventName.buttonCancel,
    ET.IMMEDIATE_DISABLE: EventName.canError,
    ET.OVERRIDE_LATERAL: EventName.steerOverride,
    ET.OVERRIDE_LONGITUDINAL: EventName.gasPressedOverride,
}


class SelfdriveStateMachineCheck(RuleBasedStateMachine):
    @initialize()
    def init(self):
        self.sm = StateMachine()

    @rule(
        enable=st.booleans(),
        pre_enable=st.booleans(),
        no_entry=st.booleans(),
        soft_disable=st.booleans(),
        user_disable=st.booleans(),
        immediate_disable=st.booleans(),
        override_lat=st.booleans(),
        override_long=st.booleans(),
    )
    def step(
        self,
        enable,
        pre_enable,
        no_entry,
        soft_disable,
        user_disable,
        immediate_disable,
        override_lat,
        override_long,
    ):
        prev_state = self.sm.state
        ev = Events()
        for flag, et in (
            (enable, ET.ENABLE),
            (pre_enable, ET.PRE_ENABLE),
            (no_entry, ET.NO_ENTRY),
            (soft_disable, ET.SOFT_DISABLE),
            (user_disable, ET.USER_DISABLE),
            (immediate_disable, ET.IMMEDIATE_DISABLE),
            (override_lat, ET.OVERRIDE_LATERAL),
            (override_long, ET.OVERRIDE_LONGITUDINAL),
        ):
            if flag:
                ev.add(EVENT_BY_TYPE[et])

        enabled, active = self.sm.update(ev)

        # Invariant 1: IMMEDIATE_DISABLE or USER_DISABLE ALWAYS forces State.disabled
        if prev_state != State.disabled and (immediate_disable or user_disable):
            assert self.sm.state == State.disabled
            assert not enabled and not active

        # Invariant 2: NO_ENTRY blocks enabling from disabled
        if prev_state == State.disabled and enable and no_entry:
            assert self.sm.state == State.disabled
            assert ET.NO_ENTRY in self.sm.current_alert_types

        # Invariant 3: preEnabled + SOFT_DISABLE drops straight to disabled
        if (
            prev_state == State.preEnabled
            and soft_disable
            and not (immediate_disable or user_disable)
        ):
            assert self.sm.state == State.disabled

        # Invariant 4: active implies enabled + WARNING alert type
        assert enabled == (self.sm.state in ENABLED_STATES)
        assert active == (self.sm.state in ACTIVE_STATES)
        if active:
            assert enabled
            assert ET.WARNING in self.sm.current_alert_types

    @invariant()
    def timer_non_negative(self):
        assert self.sm.soft_disable_timer >= 0


TestSelfdriveStateMachine = SelfdriveStateMachineCheck.TestCase


class TestSelfdriveSoftDisableExpiry:
    def test_soft_disable_timer_expires_to_disabled(self):
        sm = StateMachine()
        ev_en = Events()
        ev_en.add(EVENT_BY_TYPE[ET.ENABLE])
        assert sm.update(ev_en) == (True, True)

        ev_sd = Events()
        ev_sd.add(EVENT_BY_TYPE[ET.SOFT_DISABLE])
        sm.update(ev_sd)
        assert sm.state == State.softDisabling
        ticks = int(SOFT_DISABLE_TIME / DT_CTRL)
        for _ in range(ticks):
            assert sm.state == State.softDisabling
            sm.update(ev_sd)
        assert sm.state == State.disabled
