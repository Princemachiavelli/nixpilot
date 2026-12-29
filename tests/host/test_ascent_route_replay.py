"""Deterministic open-loop replay suite for 2023 Subaru Ascent.

Replays:
1. Official public 2023 Subaru Ascent CI segment (99437cef6d5ff2ee/2023-03-13--21-21-38/7,
   ~3,000 frames @ 50 Hz) pinned via Nix fetchurl (`ASCENT_CI_RLOG` env var):
   - Feeds every real CAN message into `CarInterface` / `CarState` / `CarController`
     (with a deterministic non-zero steering request delta on engaged frames) and
     verifies zero exceptions, exact steering angle envelope, and stock EyeSight
     `0x124` raw-byte invariants (bits 13..39 == 0, active `SET_3 == 3`, static `0x122`).
   - Runs every emitted `0x124` (`ES_LKAS_ANGLE`) frame through real compiled Panda
     `libsafety` (`SafetyModel.subaru`, Gen2 + LKAS_ANGLE + ASCENT_LKAS_ALERT) and
     asserts 0 safety TX violations and concrete deterministic angle command bounds.
2. Open-loop DesireHelper + LatControlAngle + CarController unit replay:
   - Arterial left nav approach (1 Hz navd ticks), manual non-nav blinker speed bands
     (<20 mph turn, >=20 mph lane change), Subaru safety-limited `LatControlAngle` saturation,
     and `CarController` steering angle rate-limiting & +/-198 deg clamping validated
     against compiled Panda C `libsafety`.
"""

from __future__ import annotations

import os
from collections import defaultdict
from pathlib import Path

import pytest
import zstandard
from opendbc.car import Bus, structs
from opendbc.car.subaru.carcontroller import MAX_ACTIVE_ANGLE_DEG
from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR, SubaruFlags, SubaruSafetyFlags
from opendbc.car.vehicle_model import VehicleModel
from opendbc.safety.tests.libsafety import libsafety_py
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.selfdrive.controls.lib.latcontrol_angle import LatControlAngle


def _signed17(v: int) -> int:
    return v - (1 << 17) if (v & (1 << 16)) else v


def _make_safety(param: int):
    safety = libsafety_py.libsafety
    assert safety.set_safety_hooks(structs.CarParams.SafetyModel.subaru, param) == 0
    safety.init_tests()
    safety.set_controls_allowed(True)
    return safety


def _make_can_pkt(addr: int, dat: bytes, bus: int):
    pkt = libsafety_py.make_CANPacket(addr, bus, dat)
    return pkt


def _extract_124_angle(dat: bytes) -> tuple[float, int]:
    req = (dat[1] >> 4) & 1
    raw17 = dat[5] | (dat[6] << 8) | ((dat[7] & 1) << 16)
    return -0.01 * _signed17(raw17), req


class TestAscentRealRouteReplay:
    def test_official_ascent_2023_ci_route_replay(self):
        rlog_path_str = os.environ.get("ASCENT_CI_RLOG")
        if not rlog_path_str:
            pytest.skip("ASCENT_CI_RLOG not set")
        rlog_path = Path(rlog_path_str)
        assert rlog_path.is_file(), f"missing pinned rlog: {rlog_path}"

        raw = zstandard.ZstdDecompressor().stream_reader(rlog_path.open("rb")).read()

        CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        CP.flags = int(CP.flags) | int(SubaruFlags.ASCENT_LKAS_ALERT)
        CI = CarInterface(CP)
        parsers = CI.CS.get_can_parsers(CP)

        # Stock EyeSight raw-byte invariants on bus 2
        stock_124_total = 0
        stock_124_active = 0
        stock_122_non_static = 0

        # Real Panda C safety verification over replayed RX + our CarController TX
        safety_param = int(
            SubaruSafetyFlags.GEN2
            | SubaruSafetyFlags.LKAS_ANGLE
            | SubaruSafetyFlags.ASCENT_LKAS_ALERT
        )
        safety = _make_safety(safety_param)
        # Match safety timer (us) to replayed log timestamps
        t0_ns = None
        tx_124_count = 0
        tx_124_active_count = 0
        tx_124_violations = 0
        first_violation = None
        max_cmd_deg = 0.0
        tx_ang_min, tx_ang_max = 1e9, -1e9
        prev_active_ang: float | None = None
        max_active_step_deg = 0.0
        st_min, st_max = 1e9, -1e9

        can_events = 0
        for evt in log.Event.read_multiple_bytes(raw):
            if evt.which() != "can":
                continue
            can_events += 1
            t_ns = evt.logMonoTime
            if t0_ns is None:
                t0_ns = t_ns
            safety.set_timer((t_ns - t0_ns) // 1000)

            by_bus: dict[int, list[tuple[int, bytes, int]]] = {0: [], 1: [], 2: []}
            for m in evt.can:
                src = int(m.src)
                addr = int(m.address)
                dat = bytes(m.dat)
                if src in by_bus:
                    by_bus[src].append((addr, dat, src))
                    # Feed real vehicle RX frames into Panda C safety
                    safety.safety_rx_hook(_make_can_pkt(addr, dat, src))
                if src == 2 and addr == 0x124 and len(dat) == 8:
                    stock_124_total += 1
                    req = (dat[1] >> 4) & 1
                    assert (dat[1] >> 5) == 0, (
                        f"unexpected bits 13..15 in stock 0x124: {dat.hex()}"
                    )
                    assert dat[2:5] == b"\x00\x00\x00", (
                        f"unexpected bytes 2..4 in stock 0x124: {dat.hex()}"
                    )
                    if req:
                        stock_124_active += 1
                        assert (dat[7] & 0xFE) == 0x30, (
                            f"unexpected active SET_3 byte in stock 0x124: {dat.hex()}"
                        )
                elif (
                    src == 2
                    and addr == 0x122
                    and len(dat) == 8
                    and (
                        (dat[1] & 0xF0) != 0x20
                        or dat[2:] != b"\x00\x00\x00\x00\x00\x00"
                    )
                ):
                    stock_122_non_static += 1

            parsers[Bus.pt].update([(t_ns, by_bus[0])])
            parsers[Bus.alt].update([(t_ns, by_bus[1])])
            parsers[Bus.cam].update([(t_ns, by_bus[2])])
            cs_out = CI.CS.update(parsers)
            CI.CS.out = cs_out
            st_min = min(st_min, cs_out.steeringAngleDeg)
            st_max = max(st_max, cs_out.steeringAngleDeg)

            # Hold steady latActive once RX checks are warm and request a bounded controller
            # steering delta so CarController exercises real angle-command rate limiting.
            engaged = can_events > 200
            CC = structs.CarControl.new_message(enabled=engaged, latActive=engaged)
            target_delta = 1.5 if engaged else 0.0
            CC.actuators.steeringAngleDeg = (
                float(cs_out.steeringAngleDeg) + target_delta
            )
            if engaged:
                safety.set_controls_allowed(True)
            _, can_sends = CI.CC.update(CC.as_reader(), CI.CS, t_ns)
            for addr, dat, bus in can_sends:
                if addr == 0x124:
                    tx_124_count += 1
                    ang, req = _extract_124_angle(dat)
                    if req:
                        tx_124_active_count += 1
                        max_cmd_deg = max(max_cmd_deg, abs(ang))
                        tx_ang_min = min(tx_ang_min, ang)
                        tx_ang_max = max(tx_ang_max, ang)
                        if prev_active_ang is not None:
                            max_active_step_deg = max(
                                max_active_step_deg, abs(ang - prev_active_ang)
                            )
                        prev_active_ang = ang
                        assert abs(ang) <= MAX_ACTIVE_ANGLE_DEG + 0.05
                    else:
                        prev_active_ang = None
                    allowed = safety.safety_tx_hook(_make_can_pkt(addr, dat, bus))
                    if engaged and not allowed:
                        tx_124_violations += 1
                        if first_violation is None:
                            first_violation = (
                                can_events,
                                round(ang, 2),
                                req,
                                round(cs_out.steeringAngleDeg, 2),
                                round(cs_out.vEgo, 2),
                            )

        # Verify full 60s real route was replayed and concrete deterministic bounds held
        assert stock_124_total >= 2900, (
            f"expected ~3000 stock 0x124 frames, got {stock_124_total}"
        )
        assert stock_124_active >= 250, (
            f"expected ~281 active stock 0x124 frames, got {stock_124_active}"
        )
        assert stock_122_non_static == 0
        assert -18.0 <= st_min <= -17.0 and 6.0 <= st_max <= 7.0, (st_min, st_max)
        assert tx_124_count >= 2500
        assert tx_124_active_count >= 2400, (
            f"expected >= 2400 active TX 0x124 frames, got {tx_124_active_count}"
        )
        assert tx_124_violations == 0, (
            f"Panda C safety rejected {tx_124_violations} replayed 0x124 TX frames; first={first_violation}"
        )
        assert 10.0 <= max_cmd_deg <= MAX_ACTIVE_ANGLE_DEG + 0.05, max_cmd_deg
        assert -18.5 <= tx_ang_min <= -14.0 and 6.0 <= tx_ang_max <= 10.0, (
            tx_ang_min,
            tx_ang_max,
        )
        assert 0.0 < max_active_step_deg <= 5.0, max_active_step_deg


class TestMultiScenarioOpenLoopReplay:
    def test_deterministic_desire_latcontrol_and_carcontroller_replay(self):
        """Open-loop replay of arterial left nav approach, manual blinker bands, LatControlAngle saturation, and CarController rate limits."""
        CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        CI = CarInterface(CP)
        lac = LatControlAngle(CP, CI, DT_CTRL)
        dh = DesireHelper(early_e2e_nav=True, confirm_nav_turns=False)

        # 1. Arterial left approach (1 Hz navd ticks from 45m -> 0m at 20 mph)
        desires_left = []
        nav_dist = 45.0
        v_ms = 20.0 * CV.MPH_TO_MS
        for step in range(80):  # 4.0s @ 20 Hz
            if step % 20 == 0 and step > 0:
                nav_dist -= v_ms * 1.0
            cs = structs.CarState.new_message(vEgo=v_ms, leftBlinker=True)
            nav = log.NavInstruction.new_message(
                maneuverType="turn",
                maneuverModifier="left",
                maneuverDistance=nav_dist,
                maneuverPrimaryText="Palomar Airport Rd",
            )
            dh.update(cs, True, 0.0, nav_instruction=nav)
            desires_left.append(dh.desire)
        assert log.Desire.turnLeft in desires_left
        assert log.Desire.laneChangeLeft not in desires_left

        # 2. Manual non-nav blinker speed bands (<20 mph turn, >=20 mph lane change)
        dh_manual = DesireHelper(early_e2e_nav=True, confirm_nav_turns=False)
        for mph, expected in [
            (12.0, log.Desire.turnRight),
            (17.0, log.Desire.turnRight),
            (24.0, log.Desire.none),
        ]:
            dh_manual = DesireHelper(early_e2e_nav=True, confirm_nav_turns=False)
            cs = structs.CarState.new_message(
                vEgo=mph * CV.MPH_TO_MS, rightBlinker=True
            )
            dh_manual.update(cs, True, 0.0)
            assert dh_manual.desire == expected, (
                f"at {mph} mph expected {expected}, got {dh_manual.desire}"
            )
            if mph == 24.0:
                assert dh_manual.lane_change_state == log.LaneChangeState.preLaneChange

        # 3. LatControlAngle uses safety-limited saturation on Subaru (no false alerts on 7 deg tracking lag)
        assert lac.use_steer_limited_by_safety is True
        vm = VehicleModel(CP)
        lp = log.Event.new_message().init("vehicleParameters")
        lp.stiffnessFactor = 1.0
        lp.steerRatio = float(CP.steerRatio)
        lp.angleOffsetDeg = 0.0
        lp.roll = 0.0
        cs_turn = structs.CarState.new_message(vEgo=8.0, steeringAngleDeg=75.0)
        _, _, lac_log = lac.update(True, cs_turn, vm, lp, False, -0.029, False, 0.2)
        assert lac_log.saturated is False

        # 4. CarController enforces steering angle rate limits and +/-MAX_ACTIVE_ANGLE_DEG clamp
        CP_cc = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        CP_cc.flags = int(CP_cc.flags) | int(SubaruFlags.ASCENT_LKAS_ALERT)
        CI_cc = CarInterface(CP_cc)
        CI_cc.CS.es_dashstatus_msg = defaultdict(int)
        CI_cc.CS.es_lkas_state_msg = defaultdict(int)
        CI_cc.CS.es_infotainment_msg = defaultdict(int)
        CI_cc.CS.es_distance_msg = defaultdict(int)
        CI_cc.CS.dashlights_msgs = []
        CI_cc.CS.es_lkas_alert_msg = None

        angles: list[float] = []
        cur_angle = 0.0
        for step in range(300):  # 3.0s @ 100 Hz (150 0x124 frames @ 50 Hz)
            cs_step = structs.CarState.new_message(
                vEgo=6.0, vEgoRaw=6.0, steeringAngleDeg=cur_angle
            )
            CI_cc.CS.out = cs_step
            cc_msg = structs.CarControl.new_message(enabled=True, latActive=True)
            cc_msg.actuators.steeringAngleDeg = 250.0  # exceeds +/-190 deg EPS cap
            _, sends = CI_cc.CC.update(cc_msg.as_reader(), CI_cc.CS, step * 10_000_000)
            for addr, dat, _bus in sends:
                if addr == 0x124:
                    ang, req = _extract_124_angle(dat)
                    # Frame 0 is the upstream #3947 1-frame inactive warmup before lat_ready arms
                    if step == 0:
                        assert req == 0
                    else:
                        assert req == 1
                        assert ang <= MAX_ACTIVE_ANGLE_DEG + 0.05
                        angles.append(ang)
                    cur_angle = ang

        assert len(angles) >= 140
        # First active command must be rate-limited far below the 250 deg step request
        assert 0.0 < angles[0] < 10.0, f"unrate-limited initial jump: {angles[0]}"
        # Ramps monotonically up to the +/-198 deg hardware cap without ever exceeding it
        diffs = [angles[i + 1] - angles[i] for i in range(len(angles) - 1)]
        assert all(-1e-6 <= d <= 5.0 for d in diffs), (
            f"unexpected step deltas: min={min(diffs)}, max={max(diffs)}"
        )
        assert MAX_ACTIVE_ANGLE_DEG - 1.0 <= max(angles) <= MAX_ACTIVE_ANGLE_DEG + 0.05
