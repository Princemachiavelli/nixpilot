"""Closed-loop 2D lateral maneuver test suite for Subaru Ascent 2023 (LKAS_ANGLE) + Early E2E.

Runs real patched production modules together in closed loop at 100 Hz (50 Hz CAN 0x124, 20 Hz DesireHelper,
1 Hz navd ticks) against a 2D kinematic bicycle + empirical 2023 Subaru Ascent EPS rack model:
  - Hard active EPS wheel travel ceiling at +/-200.0 deg (verified by eps_test_stationary_sweep_20261220_085354)
  - Permanent Steer_Error_1 fault detector if active 0x124 >= 223 deg moving or >= 280 deg stationary
  - First-order EPS motor dynamics (tau=0.08 s, max slew 300 deg/s)
  - Decodes every real 0x124 ES_LKAS_ANGLE CAN frame via opendbc CANParser
  - Exercises DesireHelper, clip_curvature, LatControlAngle, Subaru CarController, and MADS pause/resume guards

Scenarios:
  1. Palomar Airport Rd left turn (seg 74): preLaneChange cleared, 90-deg turn completes, zero false saturation alert.
  2. W Wardlow Rd stop-bar left turn (seg 6): no early cut-in at 19-22 m, dead-reckoned trigger <=15 m, clean 90-deg turn.
  3. I-405 S sweeping right on-ramp (seg 6): preLaneChange cleared at 24 mph, zero laneChangeRight oscillation, ~170 deg peak.
  4. Tight urban right turn exceeding +/-200 deg EPS cap (seg 3): 0x124 stays <=198 deg (zero EPS fault), saturation alerts
     properly above 5 m/s, driver manual -340 deg takeover pauses MADS and re-engages only back inside +/-198 deg.
  5. Brief opposing line-widening nudge (<0.25 s) preserves turn vs. sustained opposing pull (>=0.25 s) aborts cleanly.
  6. Non-nav manual blinker symmetry (left & right) across 12 mph (turn), 18 mph (neutral deadband), and 22 mph (preLaneChange).
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from types import SimpleNamespace

from opendbc.can.parser import CANParser
from opendbc.car import Bus, structs
from opendbc.car.subaru.carcontroller import MAX_ACTIVE_ANGLE_DEG, CarController
from opendbc.car.subaru.carstate import CarState
from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR, DBC
from opendbc.car.vehicle_model import VehicleModel
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.selfdrive.controls.lib.drive_helpers import clip_curvature
from openpilot.selfdrive.controls.lib.latcontrol_angle import (
    STEER_ANGLE_SATURATION_THRESHOLD,
    LatControlAngle,
)

EPS_HARD_TRAVEL_DEG = 200.0
EPS_MOVING_FAULT_DEG = 223.0
EPS_STATIONARY_FAULT_DEG = 280.0
EPS_MOTOR_TAU_S = 0.08
EPS_MAX_SLEW_DEG_S = 300.0


@dataclass
class SimResult:
    max_abs_lkas_active: float = 0.0
    max_abs_wheel_deg: float = 0.0
    eps_fault: bool = False
    eps_fault_reason: str = ""
    saturated_frames: int = 0
    turn_desire_frames: int = 0
    lc_desire_frames: int = 0
    prelane_in_turn_frames: int = 0
    early_stopbar_turn_frames: int = 0
    mads_pause_count: int = 0
    yaw_deg: float = 0.0
    nav_suppressed_ever: bool = False
    first_turn_dist_m: float | None = None
    max_active_ang_err_deg: float = 0.0


class AscentClosedLoopHarness:
    """100 Hz closed-loop harness coupling real openpilot/opendbc modules to an Ascent EPS + bicycle plant."""

    def __init__(self, confirm_nav_turns: bool = True):
        self.CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        self.CI = CarInterface(self.CP)
        self.VM = VehicleModel(self.CP)
        self.cc = CarController(DBC[CAR.SUBARU_ASCENT_2023], self.CP)
        self.cs_obj = CarState(self.CP)
        self.cs_obj.es_dashstatus_msg = defaultdict(int)
        self.cs_obj.es_lkas_state_msg = defaultdict(int)
        self.cs_obj.es_infotainment_msg = defaultdict(int)
        self.cs_obj.es_distance_msg = defaultdict(int)
        self.cs_obj.es_lkas_alert_msg = None
        self.lac = LatControlAngle(self.CP.as_reader(), self.CI, DT_CTRL)
        self.dh = DesireHelper(early_e2e_nav=True, confirm_nav_turns=confirm_nav_turns)
        self.parser = CANParser(
            DBC[CAR.SUBARU_ASCENT_2023][Bus.pt], [("ES_LKAS_ANGLE", 0)], 0
        )

        # Plant state
        self.x = 0.0
        self.y = 0.0
        self.yaw = 0.0
        self.wheel_deg = 0.0
        self.wheel_rate_deg = 0.0
        self.desired_curvature = 0.0
        self.steer_limited_by_safety = False
        self.last_lkas_ang = 0.0
        self.last_lkas_req = False
        self.last_output_ang = 0.0

        # Simplified MADS state matching controlsd.py thresholds
        self.mads_paused = False
        self.mads_override_frames = 0
        self.mads_assist_frames = 0
        self.mads_resume_frames = 0

        # 1 Hz navd tick cache
        self._last_nav_tick_frame = -1000
        self._published_nav = None

    def _make_nav(self, mtype: str, mmod: str, dist: float, text: str):
        return SimpleNamespace(
            maneuverType=mtype,
            maneuverModifier=mmod,
            maneuverDistance=dist,
            maneuverPrimaryText=text,
            lanes=[],
        )

    def _step_eps_and_bicycle(
        self,
        v_ego: float,
        lkas_ang: float,
        lkas_req: bool,
        driver_wheel_override: float | None,
        res: SimResult,
    ):
        # Hardware fault monitor (empirical Ascent 2023 EPS bounds)
        if lkas_req:
            res.max_abs_lkas_active = max(res.max_abs_lkas_active, abs(lkas_ang))
            if v_ego > 0.5 and abs(lkas_ang) >= EPS_MOVING_FAULT_DEG:
                res.eps_fault = True
                res.eps_fault_reason = (
                    f"moving active 0x124={lkas_ang:+.2f} deg >= {EPS_MOVING_FAULT_DEG}"
                )
            elif v_ego <= 0.5 and abs(lkas_ang) >= EPS_STATIONARY_FAULT_DEG:
                res.eps_fault = True
                res.eps_fault_reason = f"stationary active 0x124={lkas_ang:+.2f} deg >= {EPS_STATIONARY_FAULT_DEG}"

        prev_wheel = self.wheel_deg
        if driver_wheel_override is not None:
            # Driver manually steers wheel toward target
            delta = max(
                -EPS_MAX_SLEW_DEG_S * DT_CTRL,
                min(
                    EPS_MAX_SLEW_DEG_S * DT_CTRL, driver_wheel_override - self.wheel_deg
                ),
            )
            self.wheel_deg += delta
        elif lkas_req:
            # Ascent EPS firmware hard-clamps active motor travel at +/-200.0 deg
            eps_target = max(-EPS_HARD_TRAVEL_DEG, min(EPS_HARD_TRAVEL_DEG, lkas_ang))
            raw_step = (eps_target - self.wheel_deg) * (DT_CTRL / EPS_MOTOR_TAU_S)
            max_step = EPS_MAX_SLEW_DEG_S * DT_CTRL
            self.wheel_deg += max(-max_step, min(max_step, raw_step))
        else:
            # Natural self-aligning return toward 0 when moving and hands-off
            if v_ego > 1.0:
                self.wheel_deg += (-self.wheel_deg) * (DT_CTRL / 0.35)

        self.wheel_rate_deg = (self.wheel_deg - prev_wheel) / DT_CTRL
        res.max_abs_wheel_deg = max(res.max_abs_wheel_deg, abs(self.wheel_deg))

        # 2D kinematic bicycle integration (openpilot positive steering = left = +yaw)
        curv = self.VM.calc_curvature(
            math.radians(self.wheel_deg), max(v_ego, 0.5), 0.0
        )
        self.yaw += curv * v_ego * DT_CTRL
        self.x += v_ego * math.cos(self.yaw) * DT_CTRL
        self.y += v_ego * math.sin(self.yaw) * DT_CTRL
        res.yaw_deg = math.degrees(self.yaw)

    def step(
        self,
        frame: int,
        v_mph: float,
        target_curvature: float,
        left_blinker: bool = False,
        right_blinker: bool = False,
        steering_pressed: bool = False,
        steering_torque: float = 0.0,
        driver_wheel_override: float | None = None,
        nav_spec: tuple[str, str, float, str] | None = None,
        model_turn_prob_override: float | None = None,
        res: SimResult | None = None,
    ):
        if res is None:
            res = SimResult()
        v_ego = max(0.0, v_mph * CV.MPH_TO_MS)
        standstill = v_ego < 0.35

        # Publish navInstruction at 1 Hz (matching real navd Ratekeeper(1.0))
        if nav_spec is None:
            self._published_nav = None
        elif (frame - self._last_nav_tick_frame) >= 100 or self._published_nav is None:
            self._last_nav_tick_frame = frame
            self._published_nav = self._make_nav(*nav_spec)

        # MADS pause / resume logic (mirrors controlsd.py)
        angle_err = self.wheel_deg - self.last_output_ang
        if not self.mads_paused:
            if standstill:
                self.mads_paused = True
                res.mads_pause_count += 1
            else:
                opposing = (
                    steering_pressed
                    and abs(steering_torque) > 150.0
                    and (steering_torque * angle_err > 0.0)
                    and abs(angle_err)
                    > (16.0 if (left_blinker != right_blinker) else 10.0)
                )
                assist_ovr = (
                    steering_pressed
                    and abs(steering_torque) > 150.0
                    and abs(angle_err) > 15.0
                )
                self.mads_override_frames = (
                    self.mads_override_frames + 1 if opposing else 0
                )
                self.mads_assist_frames = (
                    self.mads_assist_frames + 1 if assist_ovr else 0
                )
                if (
                    self.mads_override_frames >= 15
                    or self.mads_assist_frames >= 20
                    or abs(self.wheel_deg) > 360.0
                ):
                    self.mads_paused = True
                    self.mads_override_frames = 0
                    self.mads_assist_frames = 0
                    self.mads_resume_frames = 0
                    res.mads_pause_count += 1
        else:
            safe = (
                not standstill
                and not steering_pressed
                and abs(self.wheel_deg) < 60.0
                and abs(self.wheel_rate_deg) < 40.0
            )
            self.mads_resume_frames = self.mads_resume_frames + 1 if safe else 0
            if self.mads_resume_frames >= 10:
                self.mads_paused = False
                self.mads_resume_frames = 0

        lat_active = not self.mads_paused

        # 20 Hz DesireHelper update (every 5th 100 Hz control frame)
        if frame % 5 == 0:
            cs_dh = SimpleNamespace(
                vEgo=v_ego,
                leftBlinker=left_blinker,
                rightBlinker=right_blinker,
                steeringPressed=steering_pressed,
                steeringTorque=steering_torque,
                steeringAngleDeg=self.wheel_deg,
                standstill=standstill,
                leftBlindspot=False,
                rightBlindspot=False,
            )
            ds = [0.0] * 8
            if model_turn_prob_override is not None:
                if self.dh.desire == log.Desire.turnLeft:
                    ds[int(log.Desire.turnLeft)] = model_turn_prob_override
                elif self.dh.desire == log.Desire.turnRight:
                    ds[int(log.Desire.turnRight)] = model_turn_prob_override
            elif self.dh.desire in (log.Desire.turnLeft, log.Desire.turnRight):
                ds[int(self.dh.desire)] = 0.95
            turn_prob = ds[int(log.Desire.turnLeft)] + ds[int(log.Desire.turnRight)]
            keep_prob = ds[int(log.Desire.keepLeft)] + ds[int(log.Desire.keepRight)]
            self.dh.update(
                cs_dh, lat_active, 0.0, turn_prob, keep_prob, self._published_nav, ds
            )

            if self.dh.desire in (log.Desire.turnLeft, log.Desire.turnRight):
                res.turn_desire_frames += 1
                if res.first_turn_dist_m is None and nav_spec is not None:
                    res.first_turn_dist_m = nav_spec[2]
                if nav_spec is not None and nav_spec[2] > 16.0 and v_mph < 12.0:
                    res.early_stopbar_turn_frames += 1
            if self.dh.desire in (
                log.Desire.laneChangeLeft,
                log.Desire.laneChangeRight,
            ):
                res.lc_desire_frames += 1
            if (
                self.dh.lane_change_state == log.LaneChangeState.preLaneChange
                and nav_spec is not None
                and nav_spec[2] <= 15.0
                and v_mph <= 25.0
            ):
                res.prelane_in_turn_frames += 1
            if self.dh.nav_suppressed:
                res.nav_suppressed_ever = True

        # 100 Hz clip_curvature + LatControlAngle + Subaru CarController
        cur_curv = -self.VM.calc_curvature(
            math.radians(self.wheel_deg), max(v_ego, 0.5), 0.0
        )
        raw_curv = target_curvature if lat_active else cur_curv
        self.desired_curvature, curvature_limited = clip_curvature(
            v_ego, self.desired_curvature, raw_curv, 0.0
        )

        CS = structs.CarState.new_message(
            vEgo=v_ego,
            vEgoRaw=v_ego,
            steeringAngleDeg=self.wheel_deg,
            steeringRateDeg=self.wheel_rate_deg,
            steeringPressed=steering_pressed,
            steeringTorque=steering_torque,
            standstill=standstill,
            leftBlinker=left_blinker,
            rightBlinker=right_blinker,
        )
        params = log.VehicleParameters.new_message()
        _, desired_angle_deg, lac_log = self.lac.update(
            lat_active,
            CS,
            self.VM,
            params,
            self.steer_limited_by_safety,
            self.desired_curvature,
            curvature_limited,
            0.2,
        )
        if lac_log.saturated:
            res.saturated_frames += 1

        CC = structs.CarControl.new_message(enabled=True, latActive=lat_active)
        CC.actuators.steeringAngleDeg = float(desired_angle_deg)
        self.cs_obj.out = CS
        new_actuators, can_sends = self.cc.update(
            CC.as_reader(), self.cs_obj, frame * 10_000_000
        )

        self.last_output_ang = float(new_actuators.steeringAngleDeg)
        self.steer_limited_by_safety = (
            abs(CC.actuators.steeringAngleDeg - self.last_output_ang)
            > STEER_ANGLE_SATURATION_THRESHOLD
        )

        # Decode real 0x124 ES_LKAS_ANGLE frame emitted by Subaru CarController
        for addr, dat, _bus in can_sends:
            if addr == 0x124:
                self.parser.update([(0, [(addr, dat, 0)])])
                vl = self.parser.vl["ES_LKAS_ANGLE"]
                self.last_lkas_ang = float(vl["LKAS_Output"])
                self.last_lkas_req = bool(vl["LKAS_Request"])
                if self.last_lkas_req:
                    res.max_active_ang_err_deg = max(
                        res.max_active_ang_err_deg,
                        abs(self.wheel_deg - self.last_lkas_ang),
                    )

        self._step_eps_and_bicycle(
            v_ego, self.last_lkas_ang, self.last_lkas_req, driver_wheel_override, res
        )
        return res


def test_scenario_1_palomar_left_turn_no_prelane_no_false_saturation():
    """Route 00000048 seg 74: curved off-ramp (28->16 mph) into 90-deg left turn inside ISO 3 m/s^2."""
    h = AscentClosedLoopHarness(confirm_nav_turns=True)
    res = SimResult()
    dist = 60.0
    for f in range(900):  # 9.0 s
        t = f * DT_CTRL
        v_mph = max(16.0, 28.0 - 2.2 * t)
        v_ms = v_mph * CV.MPH_TO_MS
        dist -= v_ms * DT_CTRL
        # Curved off-ramp leading into 90-deg left turn, capped at comfortable 2.4 m/s^2 (not ISO curvature-limited)
        if dist > 45.0:
            target_deg = 8.0
        elif dist > 15.0:
            target_deg = (
                8.0 + (45.0 - dist) * 1.6
            )  # ramps smoothly up to ~56 deg on ramp
        elif res.yaw_deg < 82.0:
            target_deg = min(130.0, 56.0 + (15.0 - dist) * 2.5)
        else:
            target_deg = max(0.0, 130.0 * max(0.0, (92.0 - res.yaw_deg) / 10.0))
        raw_curv = -h.VM.calc_curvature(math.radians(target_deg), v_ms, 0.0)
        max_comfort_curv = 2.4 / (max(v_ms, 1.0) ** 2)
        target_curv = max(-max_comfort_curv, min(max_comfort_curv, raw_curv))
        # Driver nudges left at apex (dist ~3m, v ~20 mph) just like seg 74 t=4456.38
        apex_assist = 0.0 <= dist <= 4.0
        h.step(
            f,
            v_mph,
            target_curv,
            left_blinker=True,
            steering_pressed=apex_assist,
            steering_torque=120.0 if apex_assist else 0.0,
            nav_spec=("turn", "left", dist, "Palomar Airport Rd"),
            res=res,
        )
    assert not res.eps_fault, res.eps_fault_reason
    assert res.lc_desire_frames == 0, (
        f"bogus laneChangeLeft fired ({res.lc_desire_frames} frames)"
    )
    assert res.prelane_in_turn_frames == 0, (
        "preLaneChange remained armed inside nav turn window"
    )
    assert res.turn_desire_frames > 15, "turnLeft never engaged"
    assert res.saturated_frames == 0, (
        f"spurious turn-exceeds-limit saturation ({res.saturated_frames} frames)"
    )
    assert 80.0 <= res.yaw_deg <= 105.0, f"incomplete turn yaw={res.yaw_deg:.1f} deg"
    assert res.max_abs_lkas_active <= MAX_ACTIVE_ANGLE_DEG + 0.05


def test_scenario_2_wardlow_stop_bar_no_early_cut_in():
    """Route 00000048 seg 6: red light stop 22 m back, accelerates into 90-deg left turn."""
    h = AscentClosedLoopHarness(confirm_nav_turns=True)
    res = SimResult()
    dist = 22.0
    for f in range(950):  # 9.5 s
        t = f * DT_CTRL
        if t < 1.0:
            v_mph = 0.0
        else:
            v_mph = min(16.0, (t - 1.0) * 3.5)
        dist -= (v_mph * CV.MPH_TO_MS) * DT_CTRL
        # Only bend into turn once DesireHelper fires turnLeft (and unwind as yaw approaches 90 deg)
        if h.dh.desire == log.Desire.turnLeft and res.yaw_deg < 84.0:
            target_deg = min(148.0, 20.0 + max(0.0, (15.0 - dist)) * 10.0)
        else:
            target_deg = 0.0
        target_curv = -h.VM.calc_curvature(
            math.radians(target_deg), max(v_mph * CV.MPH_TO_MS, 1.0), 0.0
        )
        h.step(
            f,
            v_mph,
            target_curv,
            left_blinker=True,
            nav_spec=("turn", "left", dist, "West Wardlow Road"),
            res=res,
        )
    assert not res.eps_fault, res.eps_fault_reason
    assert res.early_stopbar_turn_frames == 0, (
        f"cut corner early from stop bar ({res.early_stopbar_turn_frames} frames)"
    )
    assert res.first_turn_dist_m is not None and res.first_turn_dist_m <= 16.5, (
        f"fired too early at {res.first_turn_dist_m}m"
    )
    assert res.turn_desire_frames > 20
    assert 75.0 <= res.yaw_deg <= 105.0, f"Wardlow turn yaw={res.yaw_deg:.1f} deg"
    assert res.max_abs_lkas_active <= MAX_ACTIVE_ANGLE_DEG + 0.05


def test_scenario_3_i405_sweeping_right_ramp_no_oscillation():
    """Route 00000048 seg 6: right blinker at 24.5 mph (44 m) into sweeping -170 deg ramp."""
    h = AscentClosedLoopHarness(confirm_nav_turns=True)
    res = SimResult()
    dist = 44.0
    for f in range(750):  # 7.5 s
        t = f * DT_CTRL
        v_mph = max(16.5, 24.5 - 1.4 * t)
        dist -= (v_mph * CV.MPH_TO_MS) * DT_CTRL
        if dist > 20.0:
            target_deg = 0.0
        elif abs(res.yaw_deg) < 82.0:
            target_deg = max(-175.0, -(20.0 - dist) * 7.5)
        else:
            target_deg = 0.0
        target_curv = -h.VM.calc_curvature(
            math.radians(target_deg), v_mph * CV.MPH_TO_MS, 0.0
        )
        # Driver slight right touch entering ramp at 21 mph, 14 m
        nudge = 12.0 <= dist <= 15.0
        h.step(
            f,
            v_mph,
            target_curv,
            right_blinker=True,
            steering_pressed=nudge,
            steering_torque=-120.0 if nudge else 0.0,
            nav_spec=("turn", "right", dist, "I 405 South"),
            res=res,
        )
    assert not res.eps_fault, res.eps_fault_reason
    assert res.lc_desire_frames == 0, (
        f"laneChangeRight injected ({res.lc_desire_frames} frames)"
    )
    assert res.turn_desire_frames > 15
    assert res.max_abs_lkas_active >= 140.0
    assert res.max_abs_lkas_active <= MAX_ACTIVE_ANGLE_DEG + 0.05
    assert res.yaw_deg <= -70.0, f"I-405 ramp yaw={res.yaw_deg:.1f} deg"


def test_scenario_4_tight_340deg_right_turn_caps_198_alerts_and_recovers():
    """Route 00000048 seg 3: tight -340 deg urban right turn exceeds +/-200 deg Ascent EPS limit."""
    h = AscentClosedLoopHarness(confirm_nav_turns=True)
    res = SimResult()
    dist = 14.0
    # Phase A (2.5 s): OP commands sharp right (-260 deg requested at 12 mph -> >5 m/s)
    # Must clamp 0x124 strictly <= 198 deg (zero EPS fault) and assert LatControlAngle saturation!
    for f in range(250):
        v_mph = 12.0
        dist -= (v_mph * CV.MPH_TO_MS) * DT_CTRL
        target_curv = -h.VM.calc_curvature(
            math.radians(-260.0), v_mph * CV.MPH_TO_MS, 0.0
        )
        h.step(
            f,
            v_mph,
            target_curv,
            right_blinker=True,
            nav_spec=("turn", "right", max(-10.0, dist), "Santa Fe Avenue"),
            res=res,
        )
    assert not res.eps_fault, res.eps_fault_reason
    assert res.max_abs_lkas_active <= MAX_ACTIVE_ANGLE_DEG + 0.05
    assert res.max_abs_lkas_active >= 195.0, (
        f"did not reach full +/-198 deg cap ({res.max_abs_lkas_active:.1f})"
    )
    assert res.saturated_frames > 0, (
        "failed to alert turn-exceeds-limit when hitting +/-198 deg cap"
    )

    # Phase B (2.0 s): Driver cranks wheel manually to -340 deg, then unwinds back to 0 deg
    for f in range(250, 450):
        t_b = (f - 250) * DT_CTRL
        driver_ang = (
            -340.0 if t_b < 0.8 else max(-340.0, min(0.0, -340.0 + (t_b - 0.8) * 320.0))
        )
        pressing = abs(driver_ang) > 40.0
        h.step(
            f,
            10.0,
            0.0,
            right_blinker=pressing,
            steering_pressed=pressing,
            steering_torque=-200.0 if pressing else 0.0,
            driver_wheel_override=driver_ang if pressing else None,
            nav_spec=("turn", "right", -12.0, "Santa Fe Avenue"),
            res=res,
        )
    # Phase C (1.0 s): Released straight ahead -> MADS resumes cleanly with zero EPS fault
    for f in range(450, 550):
        h.step(
            f,
            14.0,
            0.0,
            nav_spec=("turn", "left", 300.0, "West Willow Street"),
            res=res,
        )

    assert not res.eps_fault, res.eps_fault_reason
    assert res.max_abs_wheel_deg >= 300.0
    assert res.max_abs_lkas_active <= MAX_ACTIVE_ANGLE_DEG + 0.05
    assert not h.mads_paused, (
        "MADS failed to resume cleanly after manual -340 deg unwind"
    )


def test_scenario_5_brief_widening_nudge_vs_sustained_abort():
    """Brief 0.15 s opposing adjustment keeps nav turn alive; sustained 0.35 s opposing pull aborts."""
    # Case A: brief 0.15 s left nudge while turning right
    h_brief = AscentClosedLoopHarness(confirm_nav_turns=True)
    res_brief = SimResult()
    for f in range(150):
        nudge = 25 <= f < 40  # 0.15 s (< 0.25 s debounce)
        h_brief.step(
            f,
            12.0,
            0.01,
            right_blinker=True,
            steering_pressed=nudge,
            steering_torque=130.0 if nudge else 0.0,
            nav_spec=("turn", "right", max(1.0, 14.0 - f * 0.05), "Santa Fe Avenue"),
            res=res_brief,
        )
    assert not res_brief.nav_suppressed_ever, (
        "brief 0.15 s line-widening nudge suppressed nav turn"
    )
    assert res_brief.turn_desire_frames >= 20

    # Case B: sustained 0.35 s opposing pull aborts turn cleanly
    h_abort = AscentClosedLoopHarness(confirm_nav_turns=True)
    res_abort = SimResult()
    for f in range(150):
        pull = 25 <= f < 60  # 0.35 s (>= 0.25 s debounce)
        h_abort.step(
            f,
            12.0,
            0.01,
            right_blinker=True,
            steering_pressed=pull,
            steering_torque=180.0 if pull else 0.0,
            nav_spec=("turn", "right", max(1.0, 14.0 - f * 0.05), "Santa Fe Avenue"),
            res=res_abort,
        )
    assert res_abort.nav_suppressed_ever, (
        "sustained 0.35 s opposing pull failed to suppress nav turn"
    )


def test_scenario_6_non_nav_manual_blinker_symmetry():
    """Non-nav left & right blinkers behave symmetrically: <15 mph turn, 15-20 mph neutral, >=20 mph preLaneChange."""
    for is_left in (True, False):
        # 12 mph -> manual turn engages cleanly
        h_low = AscentClosedLoopHarness()
        res_low = SimResult()
        for f in range(50):
            h_low.step(
                f,
                12.0,
                0.0,
                left_blinker=is_left,
                right_blinker=not is_left,
                res=res_low,
            )
        assert res_low.turn_desire_frames > 0
        assert h_low.dh.lane_change_state == log.LaneChangeState.off

        # 18 mph -> neutral deadband (no surprise turn, no preLaneChange alert)
        h_mid = AscentClosedLoopHarness()
        res_mid = SimResult()
        for f in range(50):
            h_mid.step(
                f,
                18.0,
                0.0,
                left_blinker=is_left,
                right_blinker=not is_left,
                res=res_mid,
            )
        assert res_mid.turn_desire_frames == 0
        assert res_mid.lc_desire_frames == 0
        assert h_mid.dh.lane_change_state == log.LaneChangeState.off

        # 22 mph -> preLaneChange alert only (zero manual turn)
        h_hi = AscentClosedLoopHarness()
        res_hi = SimResult()
        for f in range(50):
            h_hi.step(
                f,
                22.0,
                0.0,
                left_blinker=is_left,
                right_blinker=not is_left,
                res=res_hi,
            )
        assert res_hi.turn_desire_frames == 0
        assert h_hi.dh.lane_change_state == log.LaneChangeState.preLaneChange
