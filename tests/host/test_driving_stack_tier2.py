"""Tier 2 stateful (RuleBasedStateMachine) & property-based verification for upstream
planners, CAN RX decoding, online vehicle parameter estimation, and opendbc filters:

5. desire_helper.py — DesireHelper stateful machine proving lateral_active=False never
   emits desires, blindspot blocks lane change start, timer bounds, and NaN/uturn safety.
6. opendbc/car/subaru/carstate.py — Real CANParser fuzzing of Ascent 2023 CAN signals
   (Wheel_Speeds, Steering_2, Steering_Torque, Brake_Status, ES_Status, ES_DashStatus,
   ES_Distance, BSD_RCTA, ES_LKAS_Alert).
7. openpilot/selfdrive/locationd/paramsd.py — VehicleParamsLearner NaN/covariance
   self-healing & check_valid_with_hysteresis exact threshold bounds.
8. opendbc/car/common/filter_simple.py — opendbc FirstOrderFilter & HighPassFilter
   exact response and NaN self-healing.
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

from opendbc.can import CANPacker
from opendbc.car import Bus
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.common.filter_simple import (
    FirstOrderFilter as OpendbcFirstOrderFilter,
)
from opendbc.car.common.filter_simple import (
    HighPassFilter as OpendbcHighPassFilter,
)
from opendbc.car.structs import car
from opendbc.car.subaru.carstate import CarState
from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR, DBC, CanBus, SubaruFlags
from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.desire_helper import (
    LANE_CHANGE_TIME_MAX,
    DesireHelper,
    LaneChangeState,
    advise_lane_prep,
    classify_nav_maneuver,
    has_active_nav_route,
    right_turn_approach_distance,
)
from openpilot.selfdrive.locationd.paramsd import (
    OFFSET_LOWERED_MAX,
    OFFSET_MAX,
    VehicleParamsLearner,
    check_valid_with_hysteresis,
)

ADVERSARIAL_FLOATS = st.one_of(
    st.floats(min_value=-1e3, max_value=1e3, allow_nan=False, allow_infinity=False),
    st.just(float("nan")),
    st.just(float("inf")),
    st.just(float("-inf")),
)


class DesireHelperStateMachine(RuleBasedStateMachine):
    @initialize()
    def init(self):
        self.dh = DesireHelper(early_e2e_nav=True)

    @rule(
        v_ego=st.floats(min_value=0.0, max_value=35.0),
        left_blinker=st.booleans(),
        right_blinker=st.booleans(),
        left_bsm=st.booleans(),
        right_bsm=st.booleans(),
        steer_pressed=st.booleans(),
        steer_torque=st.floats(min_value=-200.0, max_value=200.0),
        steer_deg=st.floats(min_value=-120.0, max_value=120.0),
        lat_active=st.booleans(),
        lc_prob=st.floats(min_value=0.0, max_value=1.0),
        turn_prob=st.floats(min_value=0.0, max_value=1.0),
        nav_kind=st.sampled_from(
            ["none", "left", "right", "fork_right", "uturn", "nan_dist"]
        ),
        nav_dist=st.floats(min_value=-20.0, max_value=200.0),
    )
    def step(
        self,
        v_ego,
        left_blinker,
        right_blinker,
        left_bsm,
        right_bsm,
        steer_pressed,
        steer_torque,
        steer_deg,
        lat_active,
        lc_prob,
        turn_prob,
        nav_kind,
        nav_dist,
    ):
        prev_state = self.dh.lane_change_state
        cs = car.CarState.new_message(
            vEgo=v_ego,
            leftBlinker=left_blinker,
            rightBlinker=right_blinker,
            leftBlindspot=left_bsm,
            rightBlindspot=right_bsm,
            steeringPressed=steer_pressed,
            steeringTorque=steer_torque,
            steeringAngleDeg=steer_deg,
        )
        nav = None
        if nav_kind == "left":
            nav = SimpleNamespace(
                maneuverType="turn", maneuverModifier="left", maneuverDistance=nav_dist
            )
        elif nav_kind == "right":
            nav = SimpleNamespace(
                maneuverType="turn", maneuverModifier="right", maneuverDistance=nav_dist
            )
        elif nav_kind == "fork_right":
            nav = SimpleNamespace(
                maneuverType="off ramp",
                maneuverModifier="slight right",
                maneuverDistance=nav_dist,
            )
        elif nav_kind == "uturn":
            nav = SimpleNamespace(
                maneuverType="turn", maneuverModifier="uturn", maneuverDistance=nav_dist
            )
        elif nav_kind == "nan_dist":
            nav = SimpleNamespace(
                maneuverType="turn",
                maneuverModifier="right",
                maneuverDistance=float("nan"),
            )

        self.dh.update(
            cs, lat_active, lc_prob, turn_prob=turn_prob, nav_instruction=nav
        )

        # Safety invariant 1: inactive lateral NEVER emits a lane change or turn desire
        if not lat_active:
            assert self.dh.lane_change_state == LaneChangeState.off
            assert self.dh.desire == log.Desire.none

        # Safety invariant 2: blindspot on target side blocks preLaneChange -> laneChangeStarting
        bsm_blocks = (left_blinker and not right_blinker and left_bsm) or (
            right_blinker and not left_blinker and right_bsm
        )
        if prev_state == LaneChangeState.preLaneChange and bsm_blocks:
            assert self.dh.lane_change_state != LaneChangeState.laneChangeStarting

        # Safety invariant 3: uturn nav instruction never produces a nav desire
        if nav_kind == "uturn":
            assert classify_nav_maneuver("turn", "uturn", nav_dist, v_ego) == (
                log.Desire.none,
                False,
            )

    @invariant()
    def lane_change_timer_bounded(self):
        assert 0.0 <= self.dh.lane_change_timer <= LANE_CHANGE_TIME_MAX + DT_MDL + 1e-6


TestDesireHelperStateMachine = DesireHelperStateMachine.TestCase


class TestDesireHelperHelpers:
    def test_nav_classification_approach_and_lane_prep_edge_cases(self):
        assert has_active_nav_route(None) is False
        assert (
            has_active_nav_route(
                SimpleNamespace(maneuverType="", maneuverDistance=10.0)
            )
            is False
        )
        assert (
            has_active_nav_route(
                SimpleNamespace(maneuverType="turn", maneuverDistance=float("nan"))
            )
            is False
        )
        assert (
            has_active_nav_route(
                SimpleNamespace(maneuverType="turn", maneuverDistance=20.0)
            )
            is True
        )

        assert classify_nav_maneuver("turn", "left", float("nan"), 8.0) == (
            log.Desire.none,
            False,
        )
        assert classify_nav_maneuver("turn", "left", -25.0, 8.0) == (
            log.Desire.none,
            False,
        )
        assert classify_nav_maneuver("turn", "left", 15.0, 8.0) == (
            log.Desire.turnLeft,
            True,
        )
        assert classify_nav_maneuver(
            "turn", "right", 15.0, 8.0, right_blinker=True
        ) == (log.Desire.turnRight, True)
        assert classify_nav_maneuver("off ramp", "slight right", 50.0, 25.0) == (
            log.Desire.keepRight,
            False,
        )

        cs = car.CarState.new_message(
            vEgo=6.0,
            rightBlinker=True,
            leftBlinker=False,
            leftBlindspot=False,
            steeringPressed=False,
        )
        nav = SimpleNamespace(
            maneuverType="turn", maneuverModifier="right", maneuverDistance=30.0
        )
        assert (
            right_turn_approach_distance(
                nav, cs, log.Desire.none, LaneChangeState.off, True, True
            )
            == 30.0
        )
        # Out-of-window distances must return None
        nav_too_close = SimpleNamespace(
            maneuverType="turn", maneuverModifier="right", maneuverDistance=5.0
        )
        nav_too_far = SimpleNamespace(
            maneuverType="turn", maneuverModifier="right", maneuverDistance=80.0
        )
        assert (
            right_turn_approach_distance(
                nav_too_close, cs, log.Desire.none, LaneChangeState.off, True, True
            )
            is None
        )
        assert (
            right_turn_approach_distance(
                nav_too_far, cs, log.Desire.none, LaneChangeState.off, True, True
            )
            is None
        )
        # Blindspot on left cancels right-turn left pre-positioning bias
        cs_bsm = car.CarState.new_message(
            vEgo=6.0,
            rightBlinker=True,
            leftBlinker=False,
            leftBlindspot=True,
            steeringPressed=False,
        )
        assert (
            right_turn_approach_distance(
                nav, cs_bsm, log.Desire.none, LaneChangeState.off, True, True
            )
            is None
        )
        assert advise_lane_prep(None, None, None) == ("", 0.0)

        # advise_lane_prep: rejects dist <= 0 and uturn, recommends right prep when road edge >= 5.2 m
        cs_hwy = car.CarState.new_message(
            vEgo=25.0, leftBlinker=False, rightBlinker=False
        )
        m_prep = SimpleNamespace(
            roadEdges=[SimpleNamespace(y=[-4.0]), SimpleNamespace(y=[6.0])],
            roadEdgeStds=[0.5, 0.5],
            laneLineProbs=[0.9, 0.9, 0.9, 0.9],
        )
        nav_exit = SimpleNamespace(
            maneuverType="off ramp",
            maneuverModifier="slight right",
            maneuverDistance=300.0,
            lanes=[],
        )
        assert advise_lane_prep(nav_exit, m_prep, cs_hwy) == ("R", 300.0)
        m_high_std = SimpleNamespace(
            roadEdges=[SimpleNamespace(y=[-4.0]), SimpleNamespace(y=[6.0])],
            roadEdgeStds=[0.5, 4.0],
            laneLineProbs=[0.9, 0.9, 0.9, 0.9],
        )
        assert advise_lane_prep(nav_exit, m_high_std, cs_hwy) == ("", 0.0)
        nav_past = SimpleNamespace(
            maneuverType="off ramp",
            maneuverModifier="slight right",
            maneuverDistance=-30.0,
            lanes=[],
        )
        assert advise_lane_prep(nav_past, m_prep, cs_hwy) == ("", 0.0)
        nav_uturn = SimpleNamespace(
            maneuverType="turn",
            maneuverModifier="uturn",
            maneuverDistance=200.0,
            lanes=[],
        )
        assert advise_lane_prep(nav_uturn, m_prep, cs_hwy) == ("", 0.0)


class TestSubaruCarStateCanFuzzing:
    @classmethod
    def setup_class(cls):
        cls.CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        cls.CP.flags = (
            int(cls.CP.flags)
            | int(SubaruFlags.ASCENT_LKAS_ALERT)
            | int(SubaruFlags.HAS_BSM)
        )
        cls.cs = CarState(cls.CP)
        cls.parsers = CarState.get_can_parsers(cls.CP)
        cls.packer = CANPacker(DBC[CAR.SUBARU_ASCENT_2023][Bus.pt])
        cls.ts = 0
        cls.cnt = 0
        # Warm-up call registers all lazy CANParser signal subscriptions before the first draw
        cls.cs.update(cls.parsers)

    @given(
        speed_kph=st.floats(min_value=0.0, max_value=180.0),
        steer_deg=st.floats(min_value=-300.0, max_value=300.0),
        steer_torque=st.integers(min_value=-400, max_value=400),
        brake=st.booleans(),
        gas=st.floats(min_value=0.0, max_value=100.0),
        cruise_on=st.booleans(),
        cruise_act=st.booleans(),
        cruise_state=st.sampled_from([0, 1, 2, 3]),
        steer_err=st.booleans(),
        steer_warn=st.booleans(),
        cruise_fault=st.booleans(),
        bsm_l=st.booleans(),
        bsm_r=st.booleans(),
        units_mph=st.booleans(),
        set_speed=st.integers(min_value=30, max_value=120),
    )
    def test_ascent_2023_can_decoding_invariants(
        self,
        speed_kph,
        steer_deg,
        steer_torque,
        brake,
        gas,
        cruise_on,
        cruise_act,
        cruise_state,
        steer_err,
        steer_warn,
        cruise_fault,
        bsm_l,
        bsm_r,
        units_mph,
        set_speed,
    ):
        packer = self.packer
        parsers = self.parsers
        # Feed 2 ticks with incrementing Subaru 4-bit COUNTER so checksum & counter checks pass
        for _ in range(2):
            self.cnt = (self.cnt + 1) % 16
            self.ts += 20_000_000
            c = self.cnt
            pt_msgs = [
                packer.make_can_msg(
                    "Throttle", CanBus.main, {"Throttle_Pedal": gas, "COUNTER": c}
                ),
                packer.make_can_msg(
                    "Steering_2",
                    CanBus.main,
                    {"Steering_Angle": steer_deg, "COUNTER": c},
                ),
                packer.make_can_msg(
                    "Steering_Torque",
                    CanBus.main,
                    {
                        "Steer_Torque_Sensor": steer_torque,
                        "Steer_Torque_Output": 0,
                        "Steer_Error_1": int(steer_err),
                        "Steer_Warning": int(steer_warn),
                        "COUNTER": c,
                    },
                ),
                packer.make_can_msg(
                    "Dashlights",
                    CanBus.main,
                    {
                        "UNITS": int(units_mph),
                        "SEATBELT_FL": 0,
                        "LEFT_BLINKER": 0,
                        "RIGHT_BLINKER": 0,
                        "COUNTER": c,
                    },
                ),
                packer.make_can_msg(
                    "BSD_RCTA",
                    CanBus.main,
                    {"L_ADJACENT": int(bsm_l), "R_ADJACENT": int(bsm_r)},
                ),
                packer.make_can_msg(
                    "Transmission", CanBus.main, {"Gear": 1, "COUNTER": c}
                ),
                packer.make_can_msg("BodyInfo", CanBus.main, {}),
            ]
            alt_msgs = [
                packer.make_can_msg(
                    "Brake_Status", CanBus.alt, {"Brake": int(brake), "COUNTER": c}
                ),
                packer.make_can_msg(
                    "Wheel_Speeds",
                    CanBus.alt,
                    {
                        "FL": speed_kph,
                        "FR": speed_kph,
                        "RL": speed_kph,
                        "RR": speed_kph,
                        "COUNTER": c,
                    },
                ),
                packer.make_can_msg(
                    "ES_Status",
                    CanBus.alt,
                    {"Cruise_Activated": int(cruise_act), "COUNTER": c},
                ),
                packer.make_can_msg(
                    "ES_Distance",
                    CanBus.alt,
                    {"Cruise_Fault": int(cruise_fault), "COUNTER": c},
                ),
                packer.make_can_msg(
                    "ES_Brake",
                    CanBus.alt,
                    {"AEB_Status": 0, "Brake_Pressure": 0, "COUNTER": c},
                ),
                packer.make_can_msg("CruiseControl", CanBus.alt, {"COUNTER": c}),
            ]
            cam_msgs = [
                packer.make_can_msg(
                    "ES_DashStatus",
                    CanBus.camera,
                    {
                        "Cruise_On": int(cruise_on),
                        "Cruise_State": cruise_state,
                        "Cruise_Set_Speed": set_speed,
                        "COUNTER": c,
                    },
                ),
                packer.make_can_msg(
                    "ES_LKAS_State", CanBus.camera, {"LKAS_Alert": 0, "COUNTER": c}
                ),
                packer.make_can_msg("ES_LKAS_Alert", CanBus.camera, {"COUNTER": c}),
            ]

            parsers[Bus.pt].update([(self.ts, [(a, d, b) for a, d, b in pt_msgs])])
            parsers[Bus.alt].update([(self.ts, [(a, d, b) for a, d, b in alt_msgs])])
            parsers[Bus.cam].update([(self.ts, [(a, d, b) for a, d, b in cam_msgs])])

        ret = self.cs.update(parsers)
        assert ret.brakePressed == brake
        if gas >= 1.0:
            assert ret.gasPressed is True
        elif gas == 0.0:
            assert ret.gasPressed is False
        assert ret.steerFaultPermanent == steer_err
        assert ret.steerFaultTemporary == steer_warn
        assert ret.accFaulted == cruise_fault
        assert ret.cruiseState.enabled == cruise_act
        assert ret.cruiseState.available == cruise_on
        assert ret.cruiseState.standstill == (cruise_state == 3)
        assert ret.leftBlindspot == bsm_l
        assert ret.rightBlindspot == bsm_r
        assert abs(ret.steeringAngleDeg - steer_deg) < 0.25
        assert ret.steeringPressed == (abs(ret.steeringTorque) > 80)
        assert self.cs.es_lkas_alert_msg is not None
        expected_v = set_speed * CV.KPH_TO_MS * (CV.MPH_TO_KPH if units_mph else 1.0)
        assert math.isclose(ret.cruiseState.speed, expected_v, rel_tol=1e-2)


class TestParamsdLearnerAndHysteresis:
    def test_check_valid_with_hysteresis_exact_boundaries(self):
        assert (
            check_valid_with_hysteresis(
                True, OFFSET_MAX - 0.1, OFFSET_MAX, OFFSET_LOWERED_MAX
            )
            is True
        )
        assert (
            check_valid_with_hysteresis(
                True, OFFSET_MAX + 0.1, OFFSET_MAX, OFFSET_LOWERED_MAX
            )
            is False
        )
        assert (
            check_valid_with_hysteresis(
                False, OFFSET_LOWERED_MAX + 0.1, OFFSET_MAX, OFFSET_LOWERED_MAX
            )
            is False
        )
        assert (
            check_valid_with_hysteresis(
                False, OFFSET_LOWERED_MAX - 0.1, OFFSET_MAX, OFFSET_LOWERED_MAX
            )
            is True
        )

    def test_vehicle_params_learner_nan_and_covariance_self_heal(self):
        CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        learner = VehicleParamsLearner(CP, CP.steerRatio, 1.0, math.radians(2.0))

        # Feed valid carState + deviceMotion (valid and invalid sensorsOK)
        cs_ok = car.CarState.new_message(vEgo=20.0, steeringAngleDeg=2.0)
        learner.handle_log(1.0, "carState", cs_ok)
        assert learner.active is True

        dm_ok = log.DeviceMotion.new_message(
            timestamp=1_050_000_000, sensorsOK=True, posenetOK=True, inputsOK=True
        )
        dm_ok.angularVelocityDevice.z = 0.01
        dm_ok.angularVelocityDevice.xStd = 0.01
        dm_ok.angularVelocityDevice.yStd = 0.01
        dm_ok.angularVelocityDevice.zStd = 0.01
        dm_ok.angularVelocityDevice.valid = True
        dm_ok.orientationNED.x = 0.02
        dm_ok.orientationNED.xStd = 0.005
        dm_ok.orientationNED.yStd = 0.005
        dm_ok.orientationNED.zStd = 0.005
        dm_ok.orientationNED.valid = True
        learner.handle_log(1.05, "deviceMotion", dm_ok)
        assert learner.observed_roll > 0.0

        dm_bad = log.DeviceMotion.new_message(
            timestamp=1_100_000_000, sensorsOK=False, posenetOK=True, inputsOK=True
        )
        dm_bad.angularVelocityDevice.xStd = 0.01
        dm_bad.angularVelocityDevice.yStd = 0.01
        dm_bad.angularVelocityDevice.zStd = 0.01
        dm_bad.angularVelocityDevice.valid = True
        dm_bad.orientationNED.x = 0.05
        dm_bad.orientationNED.xStd = 0.005
        dm_bad.orientationNED.yStd = 0.005
        dm_bad.orientationNED.zStd = 0.005
        dm_bad.orientationNED.valid = True
        learner.handle_log(1.10, "deviceMotion", dm_bad)
        # Invalid sensorsOK decays observed_roll toward 0
        assert learner.observed_roll < 0.02

        # High lateral accel discrepancy flags sensorValid=False only above LOW_ACTIVE_SPEED
        learner.observed_speed = 20.0
        learner.observed_yaw_rate = 0.5
        msg_high = learner.get_msg(True)
        assert msg_high.vehicleParameters.sensorValid is False
        learner.observed_speed = 5.0
        msg_low = learner.get_msg(True)
        assert msg_low.vehicleParameters.sensorValid is True

        # Angle offset delta rate limiting (both avg_angle_offset and angle_offset)
        from openpilot.selfdrive.locationd.models.car_kf import States

        x_big = learner.kf.x.copy()
        x_big[States.ANGLE_OFFSET] = math.radians(8.0)
        x_big[States.ANGLE_OFFSET_FAST] = math.radians(1.0)
        learner.kf.init_state(x_big, covs=learner.P_initial, filter_time=1.15)
        prev_avg = learner.avg_angle_offset
        prev_tot = learner.angle_offset
        learner.get_msg(True)
        assert learner.avg_angle_offset > prev_avg
        assert learner.avg_angle_offset <= prev_avg + 1.05
        assert learner.angle_offset > prev_tot
        assert learner.angle_offset <= prev_tot + 1.05

        cs_nan = car.CarState.new_message(
            vEgo=float("nan"), steeringAngleDeg=float("nan")
        )
        learner.handle_log(1.20, "carState", cs_nan)
        assert learner.active is False

        # Poison real Kalman state via init_state -> get_msg() must reset and return finite values
        nan_x = learner.kf.x.copy()
        nan_x[0] = float("nan")
        learner.kf.init_state(nan_x, covs=learner.P_initial, filter_time=1.25)
        msg = learner.get_msg(True, debug=True)
        vp = msg.vehicleParameters
        assert math.isfinite(vp.steerRatio)
        assert math.isfinite(vp.stiffnessFactor)
        assert math.isfinite(vp.roll)
        assert math.isfinite(vp.angleOffsetDeg)
        assert math.isfinite(vp.angleOffsetAverageDeg)

        # Negative diagonal covariance also triggers safe reset
        bad_P = learner.P_initial.copy()
        bad_P[0, 0] = -1.0
        learner.kf.init_state(learner.x_initial, covs=bad_P, filter_time=1.30)
        msg2 = learner.get_msg(True)
        assert math.isfinite(msg2.vehicleParameters.steerRatio)
        assert msg2.vehicleParameters.steerRatioStd >= 0.0


class TestOpendbcFilterSimpleProperties:
    @given(
        seq=st.lists(ADVERSARIAL_FLOATS, min_size=1, max_size=30),
        rc=st.floats(min_value=0.0, max_value=5.0),
    )
    def test_opendbc_filter_never_latches_nonfinite(self, seq, rc):
        f = OpendbcFirstOrderFilter(0.0, rc, 0.01)
        for v in seq:
            assert math.isfinite(f.update(v))

    def test_opendbc_filter_exact_response_and_highpass(self):
        f = OpendbcFirstOrderFilter(0.0, 0.1, 0.01)
        alpha = 0.01 / (0.1 + 0.01)
        assert math.isclose(f.update(1.0), alpha, rel_tol=1e-9)
        f.update_dt(0.02)
        assert math.isclose(f._alpha, 0.02 / (0.1 + 0.02), rel_tol=1e-9)

        # Poisoned internal state + non-finite input self-heals to 0.0
        f.x = float("nan")
        assert f.update(float("nan")) == 0.0
        assert f.initialized is False
        assert math.isclose(f.update(4.0), 4.0, rel_tol=1e-9)

        # Poisoned internal state + finite input snaps to finite value
        f.x = float("inf")
        f.initialized = True
        assert math.isclose(f.update(-2.0), -2.0, rel_tol=1e-9)

        # Array non-finite protection
        fa = OpendbcFirstOrderFilter(np.zeros(2), 0.2, 0.05)
        fa.update(np.array([1.0, 2.0]))
        assert np.all(np.isfinite(fa.update(np.array([float("nan"), 1.0]))))

        # HighPassFilter passes step then decays toward 0
        hp = OpendbcHighPassFilter(0.0, 0.05, 0.5, 0.01)
        hp.update_dt(0.01)
        hp.update_alpha(0.05, 0.5)
        y1 = hp.update(1.0)
        assert y1 > 0.0
        for _ in range(500):
            y_end = hp.update(1.0)
        assert abs(y_end) < 0.05
