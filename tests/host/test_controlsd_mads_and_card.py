"""Host unit tests for Subaru Gen2 MADS state machine (controlsd.py) and cold-boot POST wait (card.py).

Covers:
- controlsd.py MADS state machine (subaru-gen2-mads + Early E2E 0005):
  * Normal active MADS engagement & pause on !panda_controls_allowed
  * Opposing driver torque override (10 deg non-blinker vs 16 deg blinker, 15 frames)
  * Same-direction heavy driver assist pause (15 deg, 20 frames)
  * Non-turn EPS tracking-stall pause (25 deg, 40 frames) vs E2E turn immunity
  * Dynamic max angle pause ceiling (180 deg normal vs 360 deg during E2E turn)
  * Fast standstill resume (10 frames) vs latched override hysteresis (50 frames,
    |angle| < 60 deg, |rate| < 40 deg/s, and stale turn desire gate)
- card.py cold-boot 6.5s POST wait before uncached FW queries (ascent-2023/openpilot/0001).
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

# controlsd.py imports LAT_SMOOTH_SECONDS from modeld.py, which imports tinygrad at top level.
# Delegate to tests/host/_stubs.py when run in-tree (conftest.py also installs it for pytest
# sessions), with a compact fallback for isolated single-file Nix sandbox runs.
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

from opendbc.car.structs import car
from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR
from opendbc.car.vehicle_model import VehicleModel
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.controls import controlsd
from openpilot.selfdrive.controls.lib.latcontrol_angle import LatControlAngle
from openpilot.selfdrive.controls.lib.longcontrol import LongControl


class _FakeSM:
    def __init__(self) -> None:
        self.data: dict[str, object] = {}
        self.seen: dict[str, bool] = {}
        self.valid: dict[str, bool] = {}
        self.updated: dict[str, bool] = {}

    def __getitem__(self, key: str):
        return self.data[key]


def _make_controls(early_e2e_nav: bool = True) -> controlsd.Controls:
    CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
    CP.alternativeExperience = 4  # MADS / AOL enabled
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
    return ctrl


def _step(
    ctrl: controlsd.Controls,
    *,
    v_ego: float = 10.0,
    standstill: bool = False,
    angle_deg: float = 0.0,
    rate_deg: float = 0.0,
    torque: float = 0.0,
    pressed: bool = False,
    left_blinker: bool = False,
    right_blinker: bool = False,
    cruise_enabled: bool = False,
    selfdrive_active: bool = True,
    panda_allowed: bool = True,
    cmd_angle_deg: float | None = None,
    model_curvature: float = 0.0,
    turn_left_prob: float = 0.0,
    turn_right_prob: float = 0.0,
) -> car.CarControl:
    sm = ctrl.sm
    cs = car.CarState.new_message(
        vEgo=v_ego,
        standstill=standstill,
        steeringAngleDeg=angle_deg,
        steeringRateDeg=rate_deg,
        steeringTorque=torque,
        steeringPressed=pressed,
        leftBlinker=left_blinker,
        rightBlinker=right_blinker,
    )
    cs.cruiseState.enabled = cruise_enabled
    cs.cruiseState.available = True
    cs.cruiseState.speed = 15.0

    lp = log.Event.new_message().init("vehicleParameters")
    lp.stiffnessFactor = 1.0
    lp.steerRatio = float(ctrl.CP.steerRatio)
    lp.angleOffsetDeg = 0.0
    lp.roll = 0.0

    desire_state = [0.0] * 8
    desire_state[int(log.Desire.turnLeft)] = turn_left_prob
    desire_state[int(log.Desire.turnRight)] = turn_right_prob
    mv2 = log.ModelDataV2.new_message()
    mv2.action.desiredCurvature = model_curvature
    mv2.meta.desireState = desire_state

    car_out = car.CarOutput.new_message()
    car_out.actuatorsOutput.steeringAngleDeg = (
        angle_deg if cmd_angle_deg is None else cmd_angle_deg
    )

    lat_delay = log.Event.new_message().init("lateralDelay")
    lat_delay.lateralDelay = 0.1
    lat_maneuver = log.Event.new_message().init("lateralManeuverPlan")

    sm.data = {
        "carState": cs,
        "vehicleParameters": lp,
        "longitudinalPlan": log.LongitudinalPlan.new_message(),
        "modelV2": mv2,
        "selfdriveState": log.SelfdriveState.new_message(
            enabled=cruise_enabled, active=selfdrive_active
        ),
        "pandaStates": [log.PandaState.new_message(controlsAllowed=panda_allowed)],
        "carOutput": car_out,
        "onroadEvents": [],
        "lateralDelay": lat_delay,
        "lateralManeuverPlan": lat_maneuver,
    }
    sm.seen = {
        "modelV2": True,
        "carOutput": True,
    }
    sm.valid = {
        "lateralManeuverPlan": False,
    }
    CC, _ = ctrl.state_control()
    return CC


class TestControlsdMads:
    def test_normal_mads_active_and_panda_gate(self):
        ctrl = _make_controls(early_e2e_nav=True)
        cc = _step(ctrl, v_ego=10.0, panda_allowed=True)
        assert cc.latActive is True
        assert ctrl.mads_lat_paused is False

        # Losing panda controlsAllowed immediately pauses MADS without latching driver override
        cc = _step(ctrl, v_ego=10.0, panda_allowed=False)
        assert cc.latActive is False
        assert ctrl.mads_lat_paused is True
        assert ctrl.mads_override_latched is False

    def test_opposing_torque_override_and_blinker_margin(self):
        ctrl = _make_controls(early_e2e_nav=True)
        # With blinker ON at 25 mph: 13 deg error is inside 16 deg blinker margin -> must NOT pause
        for _ in range(30):
            cc = _step(
                ctrl,
                v_ego=25.0 * CV.MPH_TO_MS,
                angle_deg=0.0,
                cmd_angle_deg=13.0,  # angle_err = +13
                torque=-200.0,  # opposing (torque * err < 0)
                pressed=False,
                right_blinker=True,
            )
            assert cc.latActive is True
        assert ctrl.mads_lat_paused is False

        # Without blinker: 12 deg opposing error > 10 deg -> pauses on frame 15 and latches override
        for i in range(controlsd.MADS_OVERRIDE_FRAMES - 1):
            cc = _step(
                ctrl, v_ego=12.0, angle_deg=0.0, cmd_angle_deg=12.0, torque=-200.0
            )
            assert cc.latActive is True, f"paused too early at frame {i}"
        cc = _step(ctrl, v_ego=12.0, angle_deg=0.0, cmd_angle_deg=12.0, torque=-200.0)
        assert cc.latActive is False
        assert ctrl.mads_lat_paused is True
        assert ctrl.mads_override_latched is True

    def test_same_direction_heavy_driver_assist_pauses(self):
        ctrl = _make_controls(early_e2e_nav=True)
        # Same-direction torque (>150) + pressed + |err| > 15 deg for 20 frames -> pauses & latches
        for _ in range(controlsd.MADS_ASSIST_OVERRIDE_FRAMES - 1):
            cc = _step(
                ctrl,
                v_ego=8.0,
                angle_deg=0.0,
                cmd_angle_deg=20.0,
                torque=200.0,
                pressed=True,
            )
            assert cc.latActive is True
        cc = _step(
            ctrl,
            v_ego=8.0,
            angle_deg=0.0,
            cmd_angle_deg=20.0,
            torque=200.0,
            pressed=True,
        )
        assert cc.latActive is False
        assert ctrl.mads_lat_paused is True
        assert ctrl.mads_override_latched is True

    def test_non_turn_eps_stall_pauses_but_e2e_turn_does_not(self):
        # 1. Active E2E turn (turn_prob >= 0.25): 35 deg tracking lag must NOT trigger non-turn EPS stall pause
        ctrl_turn = _make_controls(early_e2e_nav=True)
        for _ in range(controlsd.MADS_EPS_STALL_FRAMES + 10):
            cc = _step(
                ctrl_turn,
                v_ego=5.0,
                angle_deg=40.0,
                cmd_angle_deg=80.0,  # err = +40 deg > 25 deg
                turn_left_prob=0.60,
            )
            assert cc.latActive is True
        assert ctrl_turn.mads_lat_paused is False

        # 2. Non-turn driving (turn_prob == 0): 35 deg tracking lag for 40 frames MUST pause & latch
        ctrl_straight = _make_controls(early_e2e_nav=True)
        for _ in range(controlsd.MADS_EPS_STALL_FRAMES - 1):
            cc = _step(
                ctrl_straight,
                v_ego=5.0,
                angle_deg=40.0,
                cmd_angle_deg=80.0,
                turn_left_prob=0.0,
            )
            assert cc.latActive is True
        cc = _step(
            ctrl_straight,
            v_ego=5.0,
            angle_deg=40.0,
            cmd_angle_deg=80.0,
            turn_left_prob=0.0,
        )
        assert cc.latActive is False
        assert ctrl_straight.mads_lat_paused is True
        assert ctrl_straight.mads_override_latched is True

    def test_max_angle_pause_ceiling_depends_on_e2e_turn_active(self):
        ctrl = _make_controls(early_e2e_nav=True)
        # 190 deg during an active E2E turn stays active (ceiling = 360 deg)
        cc = _step(
            ctrl, v_ego=4.0, angle_deg=190.0, cmd_angle_deg=190.0, turn_left_prob=0.5
        )
        assert cc.latActive is True

        # 190 deg outside an E2E turn exceeds normal 180 deg ceiling -> pauses & latches
        cc = _step(
            ctrl, v_ego=4.0, angle_deg=190.0, cmd_angle_deg=190.0, turn_left_prob=0.0
        )
        assert cc.latActive is False
        assert ctrl.mads_lat_paused is True
        assert ctrl.mads_override_latched is True

    def test_fast_standstill_resume_vs_latched_override_hysteresis(self):
        # A) Standstill pause (unlatched) resumes in MADS_E2E_FAST_RESUME_FRAMES (10 frames) once v >= 0.4 m/s
        ctrl = _make_controls(early_e2e_nav=True)
        cc = _step(ctrl, v_ego=0.0, standstill=True)
        assert (
            cc.latActive is False
            and ctrl.mads_lat_paused is True
            and ctrl.mads_override_latched is False
        )

        for _ in range(controlsd.MADS_E2E_FAST_RESUME_FRAMES - 1):
            cc = _step(ctrl, v_ego=0.5, standstill=False)
            assert cc.latActive is False
        cc = _step(ctrl, v_ego=0.5, standstill=False)
        assert cc.latActive is True
        assert ctrl.mads_lat_paused is False

        # B) Latched override must wait for |angle| < 60, |rate| < 40, v >= 2.0, no stale turn desire, for 50 frames
        _step(ctrl, v_ego=5.0, angle_deg=195.0, cmd_angle_deg=195.0, turn_left_prob=0.0)
        assert ctrl.mads_lat_paused is True and ctrl.mads_override_latched is True

        # Angle still > 60 deg -> cannot accumulate resume frames
        for _ in range(60):
            cc = _step(ctrl, v_ego=5.0, angle_deg=70.0, rate_deg=0.0)
            assert cc.latActive is False
        assert ctrl.mads_resume_frames == 0

        # Stale turn desire whose model angle diverges > 15 deg from wheel blocks resume
        # curvature = -0.025 -> large positive left steering angle (~70 deg) while wheel is at 0 deg
        for _ in range(60):
            cc = _step(
                ctrl,
                v_ego=5.0,
                angle_deg=0.0,
                rate_deg=0.0,
                turn_left_prob=0.6,
                model_curvature=-0.025,
            )
            assert cc.latActive is False
        assert ctrl.mads_resume_frames == 0

        # Once clean & unwound, resumes cleanly on frame 50 and clears override latch
        for _ in range(controlsd.MADS_RESUME_FRAMES - 1):
            cc = _step(ctrl, v_ego=5.0, angle_deg=5.0, rate_deg=2.0, turn_left_prob=0.0)
            assert cc.latActive is False
        cc = _step(ctrl, v_ego=5.0, angle_deg=5.0, rate_deg=2.0, turn_left_prob=0.0)
        assert cc.latActive is True
        assert ctrl.mads_lat_paused is False
        assert ctrl.mads_override_latched is False


class TestCardColdBootPostWait:
    def _run_card_init(
        self, *, has_cached_cp: bool, replay: bool, complete_cache: bool = True
    ):
        from openpilot.selfdrive.car import card

        fake_now = [100.0]
        drained = [0]
        get_car_time = [None]

        def fake_monotonic():
            return fake_now[0]

        def fake_sleep(dt: float):
            fake_now[0] += dt

        def fake_drain(_sock):
            drained[0] += 1

        fake_cp = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        cached_cp = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        if complete_cache:
            cached_cp.carVin = "4S4WMAMD0P3400001"
            cached_cp.init("carFw", 1)
        fake_ci = SimpleNamespace(CP=fake_cp, CC=object())

        def fake_get_car(*args, **kwargs):
            get_car_time[0] = fake_now[0]
            return fake_ci

        class _FakeParams:
            def __init__(self):
                self._store = {
                    "CarParamsCache": cached_cp.to_bytes() if has_cached_cp else None,
                    "AlphaLongitudinalEnabled": False,
                    "IsReleaseBranch": False,
                    "AlwaysOnLateral": True,
                    "OpenpilotEnabledToggle": True,
                }

            def get(self, k, *args, **kwargs):
                return self._store.get(k)

            def get_bool(self, k):
                return bool(self._store.get(k, False))

            def put(self, k, v, *args, **kwargs):
                self._store[k] = v

            def put_bool(self, k, v, *args, **kwargs):
                self._store[k] = bool(v)

            def put_nonblocking(self, k, v):
                self._store[k] = v

        class _FakeSubMaster:
            def __init__(self, *args, **kwargs):
                self.updated = {}
                self.data = {}

        class _FakePubMaster:
            def __init__(self, *args, **kwargs):
                self.sock = {"sendcan": object()}

            def send(self, *args, **kwargs):
                pass

        fake_radar_iface = mock.MagicMock()
        fake_iface_cls = SimpleNamespace(RadarInterface=fake_radar_iface)

        with (
            mock.patch.object(card, "REPLAY", replay),
            mock.patch.object(card, "Params", _FakeParams),
            mock.patch.object(card.messaging, "sub_sock", return_value=object()),
            mock.patch.object(card.messaging, "pub_sock", return_value=object()),
            mock.patch.object(card.messaging, "SubMaster", _FakeSubMaster),
            mock.patch.object(card.messaging, "PubMaster", _FakePubMaster),
            mock.patch.object(
                card.messaging,
                "recv_one_retry",
                return_value=SimpleNamespace(can=[object()]),
            ),
            mock.patch.object(card.messaging, "drain_sock_raw", side_effect=fake_drain),
            mock.patch.object(card, "can_comm_callbacks", return_value=(None, None)),
            mock.patch.object(card, "obd_callback", return_value=None),
            mock.patch.object(card, "get_car", side_effect=fake_get_car),
            mock.patch.object(
                card, "interfaces", {fake_cp.carFingerprint: fake_iface_cls}
            ),
            mock.patch.object(card.time, "monotonic", side_effect=fake_monotonic),
            mock.patch.object(card.time, "sleep", side_effect=fake_sleep),
        ):
            card.Car()

        return get_car_time[0] - 100.0, drained[0]

    def test_uncached_cold_boot_waits_6_5s_and_drains_can(self):
        waited_s, drains = self._run_card_init(has_cached_cp=False, replay=False)
        assert waited_s >= 6.5, (
            f"expected >= 6.5s POST wait before get_car(), got {waited_s:.2f}s"
        )
        assert drains >= 100, (
            f"expected CAN socket to be drained during POST wait, got {drains}"
        )

    def test_cached_carparams_skips_post_wait(self):
        waited_s, drains = self._run_card_init(has_cached_cp=True, replay=False)
        assert waited_s == pytest.approx(0.0)
        assert drains == 0

    def test_incomplete_cached_carparams_still_waits(self):
        waited_s, drains = self._run_card_init(
            has_cached_cp=True, replay=False, complete_cache=False
        )
        assert waited_s >= 6.5
        assert drains >= 100

    def test_replay_mode_skips_post_wait(self):
        waited_s, drains = self._run_card_init(has_cached_cp=False, replay=True)
        assert waited_s == pytest.approx(0.0)
        assert drains == 0

    def test_live_switch_cache_skips_post_wait_and_allows_unknown_vin(self):
        import os

        from opendbc.car import car_helpers
        from opendbc.car.subaru.interface import CarInterface
        from opendbc.car.subaru.values import CAR
        from opendbc.car.vin import VIN_UNKNOWN
        from openpilot.selfdrive.car import card

        ls_path = "/dev/shm/nixpilot-live-switch-car-params"
        ls_nav_path = "/dev/shm/nixpilot-live-switch-nav-dest"
        cached_cp = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        cached_cp.carVin = VIN_UNKNOWN
        fw = cached_cp.init("carFw", 1)
        fw[0].ecu = "eps"
        fw[0].fwVersion = b"test"
        saved_nav = {"latitude": 37.3349, "longitude": -122.0090, "place_name": "Work"}

        # 1. Verify card.Car() consumes and unlinks both one-shot files, skips the 6.5s
        #    cold-boot wait, restores NavDestination, and sets NIXPILOT_LIVE_SWITCH_CACHE=1
        #    ONLY during get_car().
        seen_env = []
        created_params = []
        try:
            with open(ls_path, "wb") as f:
                f.write(cached_cp.to_bytes())
            with open(ls_nav_path, "w", encoding="utf-8") as f:
                import json

                json.dump(saved_nav, f)

            fake_now = [100.0]
            drained = [0]
            fake_ci = SimpleNamespace(CP=cached_cp, CC=object())

            def fake_get_car(*args, **kwargs):
                seen_env.append(os.environ.get("NIXPILOT_LIVE_SWITCH_CACHE"))
                return fake_ci

            class _FakeParams:
                def __init__(self):
                    self._store = {
                        "CarParamsCache": None,
                        "NavDestination": None,
                        "AlphaLongitudinalEnabled": False,
                        "IsReleaseBranch": False,
                        "AlwaysOnLateral": True,
                        "OpenpilotEnabledToggle": True,
                    }
                    created_params.append(self)

                def get(self, k, *args, **kwargs):
                    return self._store.get(k)

                def get_bool(self, k):
                    return bool(self._store.get(k, False))

                def put(self, k, v, *args, **kwargs):
                    self._store[k] = v

                def put_bool(self, k, v, *args, **kwargs):
                    self._store[k] = bool(v)

                def put_nonblocking(self, k, v):
                    self._store[k] = v

            class _FakeSubMaster:
                def __init__(self, *args, **kwargs):
                    self.updated = {}
                    self.data = {}

            class _FakePubMaster:
                def __init__(self, *args, **kwargs):
                    self.sock = {"sendcan": object()}

                def send(self, *args, **kwargs):
                    pass

            fake_iface_cls = SimpleNamespace(RadarInterface=mock.MagicMock())
            with (
                mock.patch.object(card, "REPLAY", False),
                mock.patch.object(card, "Params", _FakeParams),
                mock.patch.object(card.messaging, "sub_sock", return_value=object()),
                mock.patch.object(card.messaging, "pub_sock", return_value=object()),
                mock.patch.object(card.messaging, "SubMaster", _FakeSubMaster),
                mock.patch.object(card.messaging, "PubMaster", _FakePubMaster),
                mock.patch.object(
                    card.messaging,
                    "recv_one_retry",
                    return_value=SimpleNamespace(can=[object()]),
                ),
                mock.patch.object(
                    card.messaging,
                    "drain_sock_raw",
                    side_effect=lambda _: drained.__setitem__(0, drained[0] + 1),
                ),
                mock.patch.object(
                    card, "can_comm_callbacks", return_value=(None, None)
                ),
                mock.patch.object(card, "obd_callback", return_value=None),
                mock.patch.object(card, "get_car", side_effect=fake_get_car),
                mock.patch.object(
                    card, "interfaces", {cached_cp.carFingerprint: fake_iface_cls}
                ),
                mock.patch.object(
                    card.time, "monotonic", side_effect=lambda: fake_now[0]
                ),
                mock.patch.object(
                    card.time,
                    "sleep",
                    side_effect=lambda dt: fake_now.__setitem__(0, fake_now[0] + dt),
                ),
            ):
                card.Car()

            assert fake_now[0] == pytest.approx(100.0), (
                "live switch cache must skip 6.5s POST wait"
            )
            assert drained[0] == 0
            assert seen_env == ["1"], (
                "NIXPILOT_LIVE_SWITCH_CACHE=1 must be set during get_car()"
            )
            assert "NIXPILOT_LIVE_SWITCH_CACHE" not in os.environ, (
                "env var must be cleared after get_car()"
            )
            assert not os.path.exists(ls_path), (
                "live switch cache file must be unlinked after one-shot read"
            )
            assert not os.path.exists(ls_nav_path), (
                "live switch nav file must be unlinked after one-shot read"
            )
            assert created_params[0]._store["NavDestination"] == saved_nav, (
                "NavDestination must be restored after live switch"
            )
        finally:
            for p in (ls_path, ls_nav_path):
                if os.path.exists(p):
                    os.unlink(p)

        # 2. Verify opendbc car_helpers.fingerprint() honors NIXPILOT_LIVE_SWITCH_CACHE=1
        #    with VIN_UNKNOWN and NEVER calls set_obd_multiplexing().
        obd_calls = []
        with (
            mock.patch.dict(
                os.environ, {"NIXPILOT_LIVE_SWITCH_CACHE": "1"}, clear=False
            ),
            mock.patch.object(
                car_helpers,
                "match_fw_to_car",
                return_value=(True, {CAR.SUBARU_ASCENT_2023}),
            ),
            mock.patch.object(
                car_helpers,
                "can_fingerprint",
                return_value=(None, {0: {}, 1: {}, 2: {}}),
            ),
        ):
            fp, _, vin, car_fw, _, _ = car_helpers.fingerprint(
                lambda _wait=False: [],
                lambda _msgs: None,
                lambda en: obd_calls.append(en),
                cached_cp,
            )
            assert fp == CAR.SUBARU_ASCENT_2023
            assert vin == VIN_UNKNOWN
            assert len(car_fw) == 1
            assert True not in obd_calls, (
                f"must never enable OBD multiplexing on live switch, got {obd_calls}"
            )


class TestDriveHelpersLatAccelTaper:
    """Verify low-speed lateral acceleration taper in drive_helpers.clip_curvature."""

    def test_low_speed_ramp_allows_up_to_3_45_flat_and_3_55_with_roll(self):
        from openpilot.selfdrive.controls.lib.drive_helpers import (
            MAX_LATERAL_ACCEL_LOW_SPEED,
            MAX_LATERAL_ACCEL_PANDA_SAFE,
            clip_curvature,
        )

        # Willow ramp speed (~28 mph = 12.6 m/s), flat: allows 3.45 m/s^2 (vs stock 3.0)
        v = 12.6
        req = -0.0254  # 4.03 m/s^2
        curv, limited = clip_curvature(v, req, req, roll=0.0)
        assert bool(limited) is True
        assert abs(curv) * (v**2) == pytest.approx(
            MAX_LATERAL_ACCEL_LOW_SPEED, abs=1e-4
        )

        # Banked left ramp (roll=-0.02 -> -0.196 m/s^2): capped at 3.55 m/s^2 (< 3.59 Panda limit)
        curv_roll, limited_roll = clip_curvature(v, req, req, roll=-0.02)
        assert bool(limited_roll) is True
        assert abs(curv_roll) * (v**2) == pytest.approx(
            MAX_LATERAL_ACCEL_PANDA_SAFE, abs=1e-4
        )

    def test_highway_speed_preserves_exact_iso_3_0_limit(self):
        from openpilot.selfdrive.controls.lib.drive_helpers import (
            MAX_LATERAL_ACCEL_NO_ROLL,
            clip_curvature,
        )

        # >= 45 mph (25 m/s): exact stock ISO 3.0 m/s^2
        v = 25.0
        req = 0.01  # 6.25 m/s^2
        curv, limited = clip_curvature(v, req, req, roll=0.0)
        assert bool(limited) is True
        assert curv * (v**2) == pytest.approx(MAX_LATERAL_ACCEL_NO_ROLL, abs=1e-4)

    def test_taper_midpoint_at_40_mph(self):
        from openpilot.selfdrive.controls.lib.drive_helpers import (
            LAT_ACCEL_TAPER_V_HIGH,
            LAT_ACCEL_TAPER_V_LOW,
            MAX_LATERAL_ACCEL_LOW_SPEED,
            MAX_LATERAL_ACCEL_NO_ROLL,
            clip_curvature,
        )

        v_mid = 0.5 * (LAT_ACCEL_TAPER_V_LOW + LAT_ACCEL_TAPER_V_HIGH)
        req = 0.02
        curv, limited = clip_curvature(v_mid, req, req, roll=0.0)
        assert bool(limited) is True
        expected = 0.5 * (MAX_LATERAL_ACCEL_LOW_SPEED + MAX_LATERAL_ACCEL_NO_ROLL)
        assert curv * (v_mid**2) == pytest.approx(expected, abs=1e-4)

    def test_steep_bank_never_tighter_than_stock(self):
        from openpilot.common.constants import ACCELERATION_DUE_TO_GRAVITY
        from openpilot.selfdrive.controls.lib.drive_helpers import (
            MAX_LATERAL_ACCEL_NO_ROLL,
            clip_curvature,
        )

        v = 12.6
        roll = 0.08  # +0.785 m/s^2 -> stock allows 3.785 m/s^2
        req = 0.03
        curv, limited = clip_curvature(v, req, req, roll=roll)
        assert bool(limited) is True
        assert curv * (v**2) == pytest.approx(
            MAX_LATERAL_ACCEL_NO_ROLL + roll * ACCELERATION_DUE_TO_GRAVITY, abs=1e-4
        )


class TestMadsSoftDisableAndPigeond:
    """Verify MADS stock-long softDisable never spams pcm_cancel and holds re-enable cooldown,
    and verify pigeond gracefully disables unsupported live almanac backup."""

    def test_mads_stock_long_does_not_cancel_pcm_when_disabled(self):
        from opendbc.car.structs import car
        from openpilot.cereal import log
        from openpilot.selfdrive.controls.controlsd import Controls

        ctrl = object.__new__(Controls)
        cp = car.CarParams.new_message()
        cp.pcmCruise = True
        cp.openpilotLongitudinalControl = False
        cp.steerControlType = car.CarParams.SteerControlType.angle
        cp.alternativeExperience = 4  # MADS always-on lateral
        ctrl.CP = cp.as_reader()
        ctrl.curvature = 0.0
        ctrl.desired_curvature = 0.0
        ctrl.calibrated_pose = None
        ctrl.steer_limited_by_safety = False
        ctrl.LoC = SimpleNamespace(
            long_control_state=car.CarControl.Actuators.LongControlState.off,
            pid=SimpleNamespace(p=0.0, i=0.0, f=0.0),
        )

        cs = car.CarState.new_message()
        cs.cruiseState.enabled = True
        cs.cruiseState.available = True
        cs.vCruiseCluster = 100.0
        ss = log.SelfdriveState.new_message()
        ss.active = False
        lp = log.LongitudinalPlan.new_message()
        co = car.CarOutput.new_message()
        dm = log.DriverMonitoringState.new_message()

        class _FakeSM:
            def __init__(self):
                self._d = {
                    "carState": cs.as_reader(),
                    "selfdriveState": ss.as_reader(),
                    "longitudinalPlan": lp.as_reader(),
                    "carOutput": co.as_reader(),
                    "driverMonitoringState": dm.as_reader(),
                }
                self.valid = {"driverAssistance": False}
                self.logMonoTime = {
                    "longitudinalPlan": 0,
                    "lateralManeuverPlan": 0,
                    "modelV2": 0,
                }

            def __getitem__(self, k):
                return self._d[k]

        sent = {}

        class _FakePM:
            def send(self, k, msg):
                sent[k] = msg

        ctrl.sm = _FakeSM()
        ctrl.pm = _FakePM()

        cc_msg = car.CarControl.new_message()
        cc_msg.enabled = False
        lac_log = log.ControlsState.LateralAngleState.new_message()
        ctrl.publish(cc_msg, lac_log)
        assert sent["carControl"].carControl.cruiseControl.cancel is False

        # Non-MADS stock-longitudinal mode still sets cruiseControl.cancel = True
        cp2 = car.CarParams.new_message()
        cp2.pcmCruise = True
        cp2.openpilotLongitudinalControl = False
        cp2.steerControlType = car.CarParams.SteerControlType.angle
        cp2.alternativeExperience = 0
        ctrl.CP = cp2.as_reader()
        cc_msg2 = car.CarControl.new_message()
        cc_msg2.enabled = False
        ctrl.publish(cc_msg2, lac_log)
        assert sent["carControl"].carControl.cruiseControl.cancel is True

    def test_pigeond_save_almanac_returns_false_on_sos_nack(self):
        from openpilot.system.ubloxd import pigeond

        class _FakePigeon:
            def __init__(self, resp):
                self.resp = resp
                self.sent = []
                self.log_nack_args = []

            def send(self, dat):
                self.sent.append(dat)

            def wait_for_ack(self, ack=None, nack=None, timeout=0.5, log_nack=True):
                self.log_nack_args.append(log_nack)
                return self.resp

        p_nack = _FakePigeon(False)
        assert pigeond.save_almanac(p_nack) is False
        assert p_nack.log_nack_args == [False]

        p_ack = _FakePigeon(True)
        assert pigeond.save_almanac(p_ack) is True
        assert p_ack.log_nack_args == [False]
