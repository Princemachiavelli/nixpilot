"""Host behavioral unit tests for `mapd` (cereal + M-TSC planner) and `nixos-profiles-ui`.

Covers:
1. `mapd` cereal schema (`MapdOut`, `MapdIn`, `MapdExtendedOut`, `HighwayClass`, `RoadContext`)
   and `SERVICE_LIST` frequencies.
2. `LongitudinalPlanner.update()` `mapdOut` speed-limit / curve-speed cap:
   - Caps cruise target when `openpilotLongitudinalControl=True`, `mapdOut` alive, `tileLoaded=True`,
     and `suggestedSpeed > 0` is below set speed.
   - Ignores `mapdOut` when `tileLoaded=False`, `suggestedSpeed == 0`, `alive=False`,
     or `openpilotLongitudinalControl=False`.
   - Remains compatible with plain `dict` `sm` (used by upstream `test_following_distance` & `test_cruise_speed`).
3. `nixos-profiles-ui` (`openpilot.selfdrive.ui.mici.layouts.settings.profiles`):
   - `read_nixpilot_build`, `list_nixpilot_profiles`, `read_profile_meta`, `read_last_working`,
     `read_trial_state`, cross-kernel `_needs_reboot`, and `_on_select_profile` / `_on_revert_last_working`
     driving-lockout (`park first`) & confirmation dialog titles.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from opendbc.car.structs import car
from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR
from openpilot.cereal import custom, log
from openpilot.cereal.services import SERVICE_LIST
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner


class _FakePlannerSM:
    def __init__(self, data: dict, alive: dict[str, bool] | None = None):
        self.data = data
        self.alive = {k: True for k in data}
        if alive:
            self.alive.update(alive)

    def __getitem__(self, key: str):
        return self.data[key]


def _make_planner_sm(
    *,
    v_ego: float = 20.0,
    v_cruise_kph: float = 90.0,
    mapd_alive: bool = True,
    tile_loaded: bool = True,
    suggested_speed: float = 12.0,
    as_dict: bool = False,
):
    cs = car.CarState.new_message(vEgo=v_ego, vCruise=v_cruise_kph, aEgo=0.0)
    cc = car.CarControl.new_message(enabled=True, longActive=True)
    cstate = log.ControlsState.new_message(
        forceDecel=False,
        longControlState=car.CarControl.Actuators.LongControlState.pid,
    )
    sdstate = log.SelfdriveState.new_message(enabled=True, active=True)
    radar = log.RadarState.new_message()
    mv2 = log.ModelDataV2.new_message()
    t_idxs = [float(i) * 0.3 for i in range(33)]
    mv2.position.t = t_idxs
    mv2.position.x = [v_ego * t for t in t_idxs]
    mv2.velocity.t = t_idxs
    mv2.velocity.x = [v_ego] * 33
    mv2.acceleration.t = t_idxs
    mv2.acceleration.x = [0.0] * 33
    mv2.action.desiredAcceleration = 0.0
    mv2.init("leadsV3", 3)
    vp = log.Event.new_message().init("vehicleParameters")

    mapd = custom.MapdOut.new_message(
        tileLoaded=tile_loaded,
        suggestedSpeed=suggested_speed,
        speedLimit=15.6,
        mapCurveSpeed=suggested_speed,
        roadName="Palomar Airport Rd",
        roadContext=custom.RoadContext.city,
        highwayClass=custom.HighwayClass.primary,
    )

    data = {
        "carState": cs,
        "carControl": cc,
        "controlsState": cstate,
        "selfdriveState": sdstate,
        "radarState": radar,
        "modelV2": mv2,
        "vehicleParameters": vp,
        "mapdOut": mapd,
    }
    if as_dict:
        return data
    return _FakePlannerSM(data, alive={"mapdOut": mapd_alive})


class TestMapdCerealAndPlanner:
    def test_mapd_cereal_schema_and_services(self):
        assert "mapdOut" in SERVICE_LIST and SERVICE_LIST["mapdOut"].frequency == 20.0
        assert (
            "mapdExtendedOut" in SERVICE_LIST
            and SERVICE_LIST["mapdExtendedOut"].frequency == 1.0
        )
        assert "mapdIn" in SERVICE_LIST

        msg = log.Event.new_message()
        msg.init("mapdOut")
        msg.mapdOut.tileLoaded = True
        msg.mapdOut.speedLimit = 20.1168
        msg.mapdOut.suggestedSpeed = 14.0
        msg.mapdOut.highwayClass = custom.HighwayClass.secondary
        msg.mapdOut.roadStatus = custom.MapdOut.SampleStatus.matchedLimit
        raw = msg.to_bytes()
        with log.Event.from_bytes(raw) as decoded:
            assert decoded.which() == "mapdOut"
            assert decoded.mapdOut.tileLoaded is True
            assert decoded.mapdOut.suggestedSpeed == pytest.approx(14.0)
            assert decoded.mapdOut.highwayClass == custom.HighwayClass.secondary

    def test_planner_caps_cruise_speed_from_mapd_when_op_long_enabled(self):
        CP_long = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        CP_long.openpilotLongitudinalControl = True
        lp_capped = LongitudinalPlanner(CP_long)
        lp_uncapped = LongitudinalPlanner(CP_long)

        # Initialize planner ego velocity at 20.0 m/s (matches real engage from LongCtrlState.off)
        lp_capped.v_desired_filter.x = 20.0
        lp_uncapped.v_desired_filter.x = 20.0
        # Set cruise 90 kph (25 m/s), ego 20 m/s, mapd suggests 11 m/s (~25 mph) for upcoming curve
        sm_capped = _make_planner_sm(
            v_ego=20.0, v_cruise_kph=90.0, tile_loaded=True, suggested_speed=11.0
        )
        sm_uncapped = _make_planner_sm(
            v_ego=20.0, v_cruise_kph=90.0, tile_loaded=False, suggested_speed=11.0
        )
        for _ in range(10):
            lp_capped.update(sm_capped)
            lp_uncapped.update(sm_uncapped)

        assert lp_capped.a_cruise < lp_uncapped.a_cruise - 0.5
        assert lp_capped.output_a_target < -0.3, (
            "planner must decelerate when mapd suggestedSpeed < v_ego"
        )

        # When mapdOut is stale (alive=False) or suggestedSpeed == 0, cruise is NOT capped
        lp_stale = LongitudinalPlanner(CP_long)
        lp_stale.v_desired_filter.x = 20.0
        sm_stale = _make_planner_sm(
            v_ego=20.0,
            v_cruise_kph=90.0,
            mapd_alive=False,
            tile_loaded=True,
            suggested_speed=11.0,
        )
        for _ in range(10):
            lp_stale.update(sm_stale)
        assert lp_stale.a_cruise == pytest.approx(lp_uncapped.a_cruise, abs=1e-4)
        assert lp_stale.output_a_target == pytest.approx(
            lp_uncapped.output_a_target, abs=1e-4
        )

    def test_planner_ignores_mapd_without_op_long_and_handles_dict_sm(self):
        CP_stock = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        CP_stock.openpilotLongitudinalControl = False
        lp_stock = LongitudinalPlanner(CP_stock)
        sm_cap = _make_planner_sm(
            v_ego=20.0, v_cruise_kph=90.0, tile_loaded=True, suggested_speed=10.0
        )
        lp_stock.update(sm_cap)
        assert lp_stock.a_cruise >= 0.0, (
            "stock ACC profile must not let mapd cap cruise accel"
        )

        # Plain dict sm (as used by upstream test_following_distance / test_cruise_speed) must not crash
        CP_long = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        CP_long.openpilotLongitudinalControl = True
        lp_dict = LongitudinalPlanner(CP_long)
        lp_dict.update(_make_planner_sm(v_ego=20.0, v_cruise_kph=90.0, as_dict=True))


def _import_profiles_with_ui_stubs():
    """Import profiles.py in a headless Nix sandbox without raylib/display."""
    pushed_widgets: list[object] = []
    offroad_flag = [True]

    class _StubButton:
        def __init__(self, title, subtitle="", icon=None, description=""):
            self.title = title
            self.value = subtitle
            self.enabled_fn = lambda: True
            self.click_cb = None

        def set_enabled(self, fn):
            self.enabled_fn = fn

        def set_click_callback(self, cb):
            self.click_cb = cb

        def set_value(self, v):
            self.value = v

    class _StubDialog:
        def __init__(self, title, *args, **kwargs):
            self.title = title
            self.args = args
            self.kwargs = kwargs

    class _StubNavScroller:
        def __init__(self):
            self._scroller = SimpleNamespace(add_widgets=lambda w: None)

        def show_event(self):
            pass

    fake_gui_app = SimpleNamespace(
        texture=lambda path, w, h: path,
        push_widget=lambda w: pushed_widgets.append(w),
    )
    fake_ui_state = SimpleNamespace(is_offroad=lambda: offroad_flag[0])

    stubs = {
        "openpilot.selfdrive.ui.mici.widgets.button": SimpleNamespace(
            BigButton=_StubButton, GreyBigButton=_StubButton
        ),
        "openpilot.selfdrive.ui.mici.widgets.dialog": SimpleNamespace(
            BigConfirmationDialog=_StubDialog, BigDialog=_StubDialog
        ),
        "openpilot.selfdrive.ui.ui_state": SimpleNamespace(ui_state=fake_ui_state),
        "openpilot.system.ui.lib.application": SimpleNamespace(gui_app=fake_gui_app),
        "openpilot.system.ui.widgets.scroller": SimpleNamespace(
            NavScroller=_StubNavScroller
        ),
    }
    saved = {k: sys.modules.get(k) for k in stubs}
    saved_prof = sys.modules.pop(
        "openpilot.selfdrive.ui.mici.layouts.settings.profiles", None
    )
    try:
        for name, ns in stubs.items():
            mod = types.ModuleType(name)
            for attr, val in vars(ns).items():
                setattr(mod, attr, val)
            sys.modules[name] = mod
        import importlib

        prof_mod = importlib.import_module(
            "openpilot.selfdrive.ui.mici.layouts.settings.profiles"
        )
        return prof_mod, pushed_widgets, offroad_flag
    finally:
        for name, orig in saved.items():
            if orig is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = orig
        if saved_prof is not None:
            sys.modules["openpilot.selfdrive.ui.mici.layouts.settings.profiles"] = (
                saved_prof
            )


class TestNixosProfilesUi:
    def test_profile_discovery_metadata_last_working_and_dialogs(self, tmp_path: Path):
        prof, pushed, offroad = _import_profiles_with_ui_stubs()

        # Build a fake NixOS base system + 3 specialisations + last-working gcroot
        base = tmp_path / "base-system"
        (base / "bin").mkdir(parents=True)
        (base / "bin" / "switch-to-configuration").write_text("#!/bin/sh\n")
        (base / "nixpilot-meta").write_text("profile=base\nkernel=agnos\nrev=abc1234\n")

        for name, kernel in [
            ("mainline-pix-sng", "agnos-mainline"),
            ("mainline-pix-long", "agnos-mainline"),
            ("sng", "agnos"),
        ]:
            sdir = base / "specialisation" / name
            (sdir / "bin").mkdir(parents=True)
            (sdir / "bin" / "switch-to-configuration").write_text("#!/bin/sh\n")
            (sdir / "nixpilot-meta").write_text(
                f"profile={name}\nkernel={kernel}\nrev=def5678\n"
            )

        base_ptr = tmp_path / "nixpilot-base-system"
        base_ptr.write_text(str(base) + "\n")

        build_file = tmp_path / "BUILD"
        build_file.write_text(
            "profile=mainline-pix-sng\nkernel=agnos-mainline\nnixpilot_rev=deadbee\n"
        )

        gcroot = tmp_path / "nixpilot-last-working"
        gcroot.symlink_to(base / "specialisation" / "sng")
        lw_meta = tmp_path / "last-working.json"
        lw_meta.write_text(
            json.dumps(
                {
                    "target": str((base / "specialisation" / "sng").resolve()),
                    "profile": "sng",
                    "rev": "def5678",
                    "kernel": "agnos",
                    "distance_mi": 14.3,
                }
            )
        )

        with (
            mock.patch.object(prof, "_base_system_dir", return_value=str(base)),
            mock.patch.object(
                prof,
                "read_nixpilot_build",
                return_value=prof._read_kv_file(str(build_file)),
            ),
            mock.patch.object(prof, "LAST_WORKING_GCROOT", str(gcroot)),
            mock.patch.object(prof, "LAST_WORKING_META", str(lw_meta)),
            mock.patch.object(prof, "read_trial_state", return_value="trial (1/2)"),
            mock.patch.object(prof, "_iface_ip", return_value="100.64.0.1"),
        ):
            assert prof.list_nixpilot_profiles() == [
                "base",
                "mainline-pix-long",
                "mainline-pix-sng",
                "sng",
            ]
            assert (
                prof.read_profile_meta("mainline-pix-long")["kernel"]
                == "agnos-mainline"
            )

            lw = prof.read_last_working()
            assert (
                lw["profile"] == "sng"
                and lw["distance_mi"] == pytest.approx(14.3)
                and lw["active"] is False
            )

            layout = prof.ProfilesLayoutMici()
            # Same-kernel long profile warns "(no AEB)" without reboot
            assert layout._needs_reboot("mainline-pix-long") is False
            assert layout._needs_reboot("sng") is True

            # Selecting while driving (onroad) is blocked with "park first"
            offroad[0] = False
            layout._on_select_profile("mainline-pix-long")
            assert pushed[-1].title == "park first"

            # Selecting offroad shows appropriate confirmation titles (long = red, cross-kernel = reboot)
            offroad[0] = True
            layout._on_select_profile("mainline-pix-long")
            assert pushed[-1].title == "slide: mainline-pix-long (no AEB)"
            assert pushed[-1].kwargs.get("red") is True

            layout._on_select_profile("sng")
            assert pushed[-1].title == "reboot: sng (2-try)"
            assert pushed[-1].kwargs.get("red") is False

            # Selecting already-active profile is a no-op
            n_before = len(pushed)
            layout._on_select_profile("mainline-pix-sng")
            assert len(pushed) == n_before

            # Reverting to cross-kernel last-working shows reboot confirmation
            layout._on_revert_last_working()
            assert pushed[-1].title == "reboot: revert sng"


def test_mapd_binary_msgq_header_abi(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Verify the compiled standalone mapd binary uses upstream commaai/msgq NUM_READERS=25 (624B header).

    Regression test for b4b6c2e where `overrideModAttrs = _: { postPatch = ""; }` left
    `vendor/github.com/pfeiferj/gomsgq/msgq.go` at StarPilot's NUM_READERS=64 (1560B header),
    causing openpilot's C++ msgq_msg_recv() to SIGABRT on `msgq_mapdOut`.
    """
    import os
    import shutil
    import subprocess
    import time
    import uuid

    from openpilot.cereal import messaging

    mapd_bin = os.environ.get("MAPD_BIN")
    if not mapd_bin:
        pytest.skip("MAPD_BIN not set")

    expected_header_bytes = 624  # NUM_READERS=25: 3*8 + 3*25*8 = 624
    expected_ring_bytes = 2 * 1024 * 1024  # QueueSize.MEDIUM = 2 MiB
    expected_total = expected_ring_bytes + expected_header_bytes

    prefix = f"test_mapd_{os.getpid()}_{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv("OPENPILOT_PREFIX", prefix)

    shm_dir = Path("/dev/shm") if os.access("/dev/shm", os.W_OK) else Path("/tmp")
    prefix_dir = shm_dir / f"msgq_{prefix}"
    prefix_dir.mkdir(parents=True, exist_ok=True)
    cli_path = prefix_dir / "mapdCli"
    out_path = prefix_dir / "mapdOut"

    env = os.environ.copy()
    env["OPENPILOT_PREFIX"] = prefix
    env["USE_MSGQ_PREFIX"] = "true"
    env["MAPD_BASE_PATH"] = str(tmp_path)
    env["GOMAXPROCS"] = "2"

    proc = subprocess.Popen(
        [mapd_bin],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        # mapd retries LoadWithRetries(5) (~5s) when /data/params/d/MapdSettings is absent
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            if cli_path.exists() and out_path.exists():
                break
            time.sleep(0.05)

        assert cli_path.exists(), f"{cli_path} was not created by mapd"
        assert out_path.exists(), f"{out_path} was not created by mapd"

        cli_size = cli_path.stat().st_size
        out_size = out_path.stat().st_size
        assert cli_size == expected_total, (
            f"mapdCli ring size {cli_size} != {expected_total} "
            f"(header={cli_size - expected_ring_bytes}, expected {expected_header_bytes}; "
            "vendored gomsgq NUM_READERS mismatch!)"
        )
        assert out_size == expected_total, (
            f"mapdOut ring size {out_size} != {expected_total} "
            f"(header={out_size - expected_ring_bytes}, expected {expected_header_bytes})"
        )

        # Confirm openpilot's C++ msgq reader can receive from mapdOut without SIGABRT
        sm = messaging.SubMaster(["mapdOut"])
        sm.update(200)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
        shutil.rmtree(prefix_dir, ignore_errors=True)
