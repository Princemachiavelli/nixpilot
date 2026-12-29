"""Closed-loop longitudinal & CAN protocol tests for 2023 Subaru Ascent (`subaru-gen2-long`).

Covers:
1. Closed-loop `LongControl` stability against an empirical 2023 Ascent CVT plant
   (0.15s lag + tau in 0.15/0.3/0.6s): low-speed accel (3->20 mph), steady 35 mph hold,
   and deceleration (35->15 mph).
2. Ascent 2023 `CarController` longitudinal CAN outputs (`0x220` ES_Brake, `0x221` ES_Distance,
   `0x222` ES_Status with 1200 RPM engaged floor & brake lights, `0x22C` throttle mirror with
   standard Subaru additive checksum, `0x121` brake-pressure mirror, `0x22A` AHB, `0x787`
   DID 0x1530 poll, and 3-camera keep-alives).
3. Ascent 2023 `CarState` UDS `DID 0x1530` (`0x78F`) steering-wheel button edge decoding
   (`0x01=cancel`, `0x02=decelCruise`, `0x04=accelCruise`).
"""

from __future__ import annotations

import struct
from collections import defaultdict
from types import SimpleNamespace

import numpy as np
import pytest
from opendbc.can import CANParser
from opendbc.car import Bus, structs
from opendbc.car.subaru import subarucan
from opendbc.car.subaru.carcontroller import CarController
from opendbc.car.subaru.carstate import CarState
from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import (
    CAR,
    DBC,
    GLOBAL_ES_ADDR,
    CanBus,
    CarControllerParams,
    SubaruFlags,
)
from openpilot.common.constants import CV
from openpilot.selfdrive.controls.lib.longcontrol import LongControl

ButtonType = structs.CarState.ButtonEvent.Type


def _make_ascent_long_cp() -> structs.CarParams:
    CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
    CP.flags = int(CP.flags) | int(
        SubaruFlags.ASCENT_LKAS_ALERT | SubaruFlags.DISABLE_EYESIGHT
    )
    CP.alphaLongitudinalAvailable = True
    CP.openpilotLongitudinalControl = True
    return CP


def _make_cs(CP, v_ego: float = 10.0) -> CarState:
    cs = CarState(CP)
    cs.out = structs.CarState.new_message(
        vEgo=v_ego,
        vEgoRaw=v_ego,
        steeringAngleDeg=0.0,
        steeringPressed=False,
        gasPressed=False,
        brakePressed=False,
    )
    cs.es_dashstatus_msg = defaultdict(int)
    cs.es_lkas_state_msg = defaultdict(int)
    cs.es_infotainment_msg = defaultdict(int)
    cs.es_status_msg = defaultdict(int)
    cs.es_brake_msg = defaultdict(int)
    cs.es_distance_msg = defaultdict(int)
    cs.dashlights_msgs = []
    cs.es_lkas_alert_msg = None
    return cs


def _parse_tx(
    dbc_name: str, msg_name: str, frame: tuple[int, bytes, int]
) -> dict[str, float]:
    addr, dat, bus = frame
    parser = CANParser(dbc_name, [(msg_name, 0)], bus)
    parser.update([(0, [(addr, dat, bus)])])
    return dict(parser.vl[msg_name])


class TestAscentLongControlClosedLoop:
    @pytest.mark.parametrize("tau", [0.15, 0.30, 0.60])
    def test_closed_loop_accel_hold_and_decel(self, tau: float):
        """Closed-loop LongControl with first-order CVT lag (modeled on longcontrol_closed_loop.py)."""
        CP = _make_ascent_long_cp()
        lc = LongControl(CP)

        v_ego = 3.0 * CV.MPH_TO_MS
        a_ego = 0.0
        dt = 0.01

        # Phase 1: Accelerate smoothly at +1.1 m/s^2 for 4s (3 -> ~13 mph)
        acc_cmds = []
        for _ in range(400):
            CS = SimpleNamespace(
                aEgo=a_ego,
                vEgo=v_ego,
                brakePressed=False,
                cruiseState=SimpleNamespace(standstill=False),
            )
            cmd = lc.update(True, CS, 1.1, False, (-3.5, 2.0))
            a_ego += (cmd - a_ego) * dt / tau
            v_ego = max(0.0, v_ego + a_ego * dt)
            acc_cmds.append(cmd)
        assert abs(a_ego - 1.1) < 0.15, (
            f"tau={tau}: failed to track +1.1 m/s^2 (a_ego={a_ego:.2f})"
        )
        assert v_ego > 5.0

        # Phase 2: Hold steady speed (a_target = 0.0) for 3s -> zero steady-state oscillation
        for _ in range(300):
            CS = SimpleNamespace(
                aEgo=a_ego,
                vEgo=v_ego,
                brakePressed=False,
                cruiseState=SimpleNamespace(standstill=False),
            )
            cmd = lc.update(True, CS, 0.0, False, (-3.5, 2.0))
            a_ego += (cmd - a_ego) * dt / tau
            v_ego = max(0.0, v_ego + a_ego * dt)
        assert abs(a_ego) < 0.08, f"tau={tau}: steady hold drifted (a_ego={a_ego:.3f})"

        # Phase 3: Decelerate at -0.8 m/s^2 for 2.5s
        for _ in range(250):
            CS = SimpleNamespace(
                aEgo=a_ego,
                vEgo=v_ego,
                brakePressed=False,
                cruiseState=SimpleNamespace(standstill=False),
            )
            cmd = lc.update(True, CS, -0.8, False, (-3.5, 2.0))
            a_ego += (cmd - a_ego) * dt / tau
            v_ego = max(0.0, v_ego + a_ego * dt)
        assert abs(a_ego - (-0.8)) < 0.15, (
            f"tau={tau}: failed to track -0.8 m/s^2 (a_ego={a_ego:.2f})"
        )
        assert np.isfinite(lc.pid.i)


class TestAscentGen2LongCanProtocol:
    def test_piecewise_throttle_engine_brake_rpm_and_22c_checksum(self):
        CP = _make_ascent_long_cp()
        dbc = DBC[CAR.SUBARU_ASCENT_2023][Bus.pt]

        expected_cases = [
            # (v_ego, accel, expected_throttle, expected_rpm, expect_brake_gt0)
            (10.0, -1.0, CarControllerParams.THROTTLE_ENGINE_BRAKE, 1200, True),
            (10.0, 0.0, CarControllerParams.THROTTLE_INACTIVE, 1200, False),
            (10.0, 0.15, 2150, 1380, False),
            (10.0, 0.50, 2550, 1800, False),
            (10.0, 1.00, 2950, 2400, False),
            # Speed-dependent safety clip caps throttle at 2800 at 35 m/s
            (35.0, 2.00, 2800, CarControllerParams.RPM_MAX, False),
        ]
        for v_ego, accel, exp_the, exp_rpm, exp_brk in expected_cases:
            cc = CarController(dbc, CP)
            cs = _make_cs(CP, v_ego=v_ego)
            CC = structs.CarControl.new_message(
                enabled=True, latActive=True, longActive=True
            )
            CC.actuators.accel = accel
            cc.frame = 0  # hits % 5 == 0 and % 2 == 0 and % 10 == 0
            _, sends = cc.update(CC.as_reader(), cs, 0)
            by_addr = {addr: (addr, dat, bus) for addr, dat, bus in sends}

            # 0x221 ES_Distance on bus 1 (alt)
            assert 0x221 in by_addr and by_addr[0x221][2] == CanBus.alt
            es_dist = _parse_tx(dbc, "ES_Distance", by_addr[0x221])
            assert int(es_dist["Cruise_Throttle"]) == exp_the, (
                v_ego,
                accel,
                es_dist["Cruise_Throttle"],
            )

            # 0x222 ES_Status on bus 1 (alt) with 1200 RPM floor and brake lights flag
            assert 0x222 in by_addr and by_addr[0x222][2] == CanBus.alt
            es_stat = _parse_tx(dbc, "ES_Status", by_addr[0x222])
            assert int(es_stat["Cruise_RPM"]) == exp_rpm, (
                v_ego,
                accel,
                es_stat["Cruise_RPM"],
            )
            assert bool(es_stat["Brake_Lights"]) == exp_brk

            # 0x22C redundant throttle mirror on bus 1 with valid Subaru additive checksum
            assert 0x22C in by_addr and by_addr[0x22C][2] == CanBus.alt
            _, dat_22c, _ = by_addr[0x22C]
            assert len(dat_22c) == 8
            assert dat_22c[0] == subarucan.subaru_checksum(
                0x22C, None, bytearray(dat_22c)
            )
            the_22c = dat_22c[2] | ((dat_22c[3] & 0x1F) << 8)
            assert the_22c == exp_the, (
                f"0x22C throttle {the_22c} != 0x221 throttle {exp_the}"
            )

            # 0x220 ES_Brake & 0x121 ES_STATIC_2 brake-pressure mirror
            assert 0x220 in by_addr and 0x121 in by_addr
            es_brk = _parse_tx(dbc, "ES_Brake", by_addr[0x220])
            brk_val = int(es_brk["Brake_Pressure"])
            assert (brk_val > 0) == exp_brk
            _, dat_121, _ = by_addr[0x121]
            assert dat_121[0] == subarucan.subaru_checksum(
                0x121, None, bytearray(dat_121)
            )
            assert struct.unpack_from("<H", dat_121, 4)[0] == brk_val

            # Neutral 0x122 keepalive + 3-camera bus-2 keepalives present when DISABLE_EYESIGHT
            assert 0x122 in by_addr
            assert {0x324, 0x326, 0x327, 0x3C5, 0x3C6}.issubset(by_addr.keys())

    def test_ahb_and_uds_did_1530_polling_and_button_decoding(self):
        CP = _make_ascent_long_cp()
        dbc = DBC[CAR.SUBARU_ASCENT_2023][Bus.pt]
        cc = CarController(dbc, CP)
        cs = _make_cs(CP, v_ego=15.0)

        # Frame 0: AHB high-beam request active at >10 m/s with no lead
        CC = structs.CarControl.new_message(
            enabled=True, latActive=True, longActive=True
        )
        CC.hudControl.leadVisible = False
        cc.frame = 0
        _, sends0 = cc.update(CC.as_reader(), cs, 0)
        ahb_on = next(dat for addr, dat, _ in sends0 if addr == 0x22A)
        assert (ahb_on[2] & 0x20) != 0, (
            f"expected AHB high-beam bit set, got {ahb_on.hex()}"
        )

        # Frame 5 with lead visible: AHB dips low beam
        CC.hudControl.leadVisible = True
        cc.frame = 5
        _, sends5 = cc.update(CC.as_reader(), cs, 0)
        ahb_dip = next(dat for addr, dat, _ in sends5 if addr == 0x22A)
        assert (ahb_dip[2] & 0x20) == 0, (
            f"expected AHB dipped with lead, got {ahb_dip.hex()}"
        )

        # Frame 2 (frame % 5 == 2): UDS DID 0x1530 poll on 0x787 bus 2
        cc.frame = 2
        _, sends2 = cc.update(CC.as_reader(), cs, 0)
        uds_polls = [
            (addr, dat, bus) for addr, dat, bus in sends2 if addr == GLOBAL_ES_ADDR
        ]
        assert uds_polls == [
            (GLOBAL_ES_ADDR, b"\x03\x22\x15\x30\x00\x00\x00\x00", CanBus.camera)
        ]

        # CarState UDS DID 0x1530 (0x78F) button edge decoding
        parsers = CarState.get_can_parsers(CP)

        def feed_uds(mask: int, t_ns: int):
            # Single-frame ISO-TP positive response: 04 62 15 30 <mask> 00 00 00
            frame_78f = bytes([0x04, 0x62, 0x15, 0x30, mask, 0x00, 0x00, 0x00])
            parsers[Bus.cam].update([(t_ns, [(0x78F, frame_78f, CanBus.camera)])])
            return cs.update(parsers)

        # Idle -> press SET/- (0x02) -> release -> press RES/+ (0x04) -> press CANCEL (0x01)
        r0 = feed_uds(0x00, 1_000_000)
        assert len(r0.buttonEvents) == 0 and r0.cruiseState.available is True

        r1 = feed_uds(0x02, 2_000_000)
        assert [(b.type, b.pressed) for b in r1.buttonEvents] == [
            (ButtonType.decelCruise, True)
        ]

        r2 = feed_uds(0x00, 3_000_000)
        assert [(b.type, b.pressed) for b in r2.buttonEvents] == [
            (ButtonType.decelCruise, False)
        ]

        r3 = feed_uds(0x04, 4_000_000)
        assert [(b.type, b.pressed) for b in r3.buttonEvents] == [
            (ButtonType.accelCruise, True)
        ]

        r4 = feed_uds(0x01, 5_000_000)
        evts = {(str(b.type), b.pressed) for b in r4.buttonEvents}
        assert evts == {("accelCruise", False), ("cancel", True)}
