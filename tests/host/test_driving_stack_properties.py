"""Property-based (Hypothesis), stateful, and full-chain fault-injection tests for the
entire post-model Python driving stack.

Covers:
1. FirstOrderFilter non-finite rejection & self-healing (scalar + numpy array).
2. Blendful RuleBasedStateMachine under random speeds, lane offsets, disengages, and NaN/Inf faults.
3. get_action_from_model + Blendful property tests under arbitrary finite/non-finite actions.
4. drive_helpers.clip_curvature finiteness, rate-limit, and lat-accel envelope properties.
5. Controls (MADS + angle fallback) non-finite steeringAngleDeg holds CS.steeringAngleDeg & drops latActive.
6. LongControl & LongitudinalPlanner non-finite rejection & recovery without PID/filter latch.
7. Subaru CarController angle cap (|angle| <= 198 deg) & non-finite angle immunity.
8. Full-chain replay of route 0000006e seg 33 fid=39901..39913 (single-frame GPU corruption)
   from get_action_from_model + Blendful -> Controls -> Subaru CarController -> compiled C libsafety.
"""

from __future__ import annotations

import importlib.util
import math
import os
import sys
import types
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from hypothesis import HealthCheck, Phase, given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule

settings.register_profile(
    "mutation",
    max_examples=12,
    stateful_step_count=10,
    deadline=None,
    phases=(Phase.explicit, Phase.reuse, Phase.generate),
    suppress_health_check=[HealthCheck.too_slow],
)
settings.register_profile(
    "default",
    max_examples=80,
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

from opendbc.can import CANParser
from opendbc.car import Bus, structs
from opendbc.car.interfaces import ACCEL_MAX, ACCEL_MIN
from opendbc.car.structs import car
from opendbc.car.subaru.carcontroller import MAX_ACTIVE_ANGLE_DEG, CarController
from opendbc.car.subaru.carstate import CarState
from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR, DBC, SubaruFlags, SubaruSafetyFlags
from opendbc.car.vehicle_model import VehicleModel
from opendbc.safety.tests.libsafety import libsafety_py
from openpilot.cereal import log
from openpilot.common.filter_simple import BounceFilter, FirstOrderFilter
from openpilot.common.realtime import DT_CTRL, DT_MDL
from openpilot.selfdrive.controls import controlsd
from openpilot.selfdrive.controls.lib.drive_helpers import (
    MAX_CURVATURE,
    MAX_LATERAL_ACCEL_LOW_SPEED,
    MAX_LATERAL_ACCEL_NO_ROLL,
    MAX_LATERAL_JERK,
    MIN_STABLE_DELAY,
    clamp,
    clip_curvature,
    curv_from_psis,
    get_accel_from_plan,
    get_curvature_from_plan,
    should_stop,
    smooth_value,
)
from openpilot.selfdrive.controls.lib.latcontrol_angle import LatControlAngle
from openpilot.selfdrive.controls.lib.longcontrol import (
    LongControl,
    LongCtrlState,
    long_control_state_trans,
)
from openpilot.selfdrive.modeld.blendful import (
    Blendful,
    BlendfulConfig,
    apply_camera_offset,
    get_v_horizon,
)
from openpilot.selfdrive.modeld.constants import ModelConstants, Plan
from openpilot.selfdrive.modeld.modeld import get_action_from_model

X = np.array(ModelConstants.X_IDXS)
T = np.array(ModelConstants.T_IDXS)

ADVERSARIAL_FLOATS = st.one_of(
    st.floats(min_value=-1e4, max_value=1e4, allow_nan=False, allow_infinity=False),
    st.just(float("nan")),
    st.just(float("inf")),
    st.just(float("-inf")),
)


def _blendful_frame(
    center: float = 0.0,
    plan: float = 0.0,
    k: float = 0.0,
    probs: tuple[float, float] = (0.9, 0.9),
    stds: tuple[float, float] = (0.1, 0.1),
    width: float = 3.5,
) -> dict[str, np.ndarray]:
    road = k * X**2 / 2
    lines = np.zeros((1, 4, 33, 2))
    lane_stds = np.ones((1, 4, 33, 2))
    for i, off in enumerate((-1.5 * width, -width / 2, width / 2, 1.5 * width)):
        lines[0, i, :, 0] = road + center + off
    lane_stds[0, 1, :, 0], lane_stds[0, 2, :, 0] = stds
    lane_probs = np.zeros((1, 8))
    lane_probs[0, 3], lane_probs[0, 5] = probs
    path = np.zeros((1, 33, 3))
    path[0, :, 0] = X
    path[0, :, 1] = road + plan * np.clip(X / 10, 0, 1)
    return {
        "lane_lines": lines,
        "lane_lines_stds": lane_stds,
        "lane_lines_prob": lane_probs,
        "plan": path,
    }


def _model_output(
    *,
    v_ego: float,
    action_curv: float,
    action_accel: float = 0.0,
    lane_offset: float = 0.0,
) -> dict[str, np.ndarray]:
    plan = np.zeros(
        (1, ModelConstants.IDX_N, Plan.ORIENTATION_RATE.stop), dtype=np.float32
    )
    x = max(0.0, v_ego) * T
    plan[0, :, Plan.POSITION.start] = x
    plan[0, :, Plan.POSITION.start + 1] = (
        0.5 * (action_curv if math.isfinite(action_curv) else 0.0) * (x**2)
    )
    plan[0, :, Plan.VELOCITY.start] = max(0.0, v_ego)
    action = np.array(
        [[action_curv * (max(2.5, v_ego) ** 2), action_accel]], dtype=np.float32
    )
    bf = _blendful_frame(
        center=lane_offset,
        k=action_curv if math.isfinite(action_curv) else 0.0,
    )
    bf["plan"] = plan
    bf["action"] = action
    return bf


class TestFirstOrderFilterProperties:
    @given(
        seq=st.lists(ADVERSARIAL_FLOATS, min_size=1, max_size=40),
        rc=st.floats(min_value=0.0, max_value=10.0),
    )
    def test_scalar_never_latches_nonfinite(self, seq: list[float], rc: float):
        f = FirstOrderFilter(0.0, rc, DT_CTRL)
        for val in seq:
            out = f.update(val)
            assert math.isfinite(out)
        # Must track a subsequent finite sample cleanly
        for _ in range(5):
            assert math.isfinite(f.update(1.5))

    def test_array_never_latches_nonfinite(self):
        f = FirstOrderFilter(np.zeros(2), 0.5, DT_MDL)
        f.update(np.array([0.8, 0.9]))
        assert np.all(np.isfinite(f.update(np.array([float("nan"), 0.5]))))
        assert np.all(np.isfinite(f.update(np.array([float("inf"), -float("inf")]))))
        out = f.update(np.array([0.7, 0.7]))
        assert np.all(np.isfinite(out))

    def test_exact_lowpass_response_and_poisoned_state_self_heal(self):
        # Exact first-order step response
        f = FirstOrderFilter(0.0, 0.1, 0.01)
        alpha = 0.01 / (0.1 + 0.01)
        y1 = f.update(1.0)
        assert math.isclose(y1, alpha, rel_tol=1e-9)
        y2 = f.update(1.0)
        assert math.isclose(y2, (1.0 - alpha) * y1 + alpha * 1.0, rel_tol=1e-9)

        # Uninitialized filter snaps to first finite sample
        f_uninit = FirstOrderFilter(0.0, 0.5, 0.05, initialized=False)
        assert math.isclose(f_uninit.update(3.25), 3.25, rel_tol=1e-9)

        # Poisoned internal state + non-finite input self-heals to 0.0 and clears initialized
        f.x = float("nan")
        assert f.update(float("nan")) == 0.0
        assert f.initialized is False
        assert math.isclose(f.update(2.5), 2.5, rel_tol=1e-9)

        # Poisoned internal state + finite input snaps directly to finite sample
        f.x = float("inf")
        f.initialized = True
        assert math.isclose(f.update(-1.25), -1.25, rel_tol=1e-9)

        # BounceFilter converges smoothly and clamps tiny velocities to zero
        bf = BounceFilter(0.0, 0.1, 1.0 / 60.0)
        v1 = bf.update(1.0)
        assert 0.0 < v1 < 1.5
        bf.velocity.x = 1e-4
        bf.update(bf.x)
        assert bf.velocity.x == 0.0


class BlendfulStateMachine(RuleBasedStateMachine):
    @initialize()
    def init(self):
        self.bf = Blendful(BlendfulConfig())

    @rule(
        v_ego=st.floats(min_value=0.0, max_value=45.0),
        center=st.floats(min_value=-1.5, max_value=1.5),
        plan=st.floats(min_value=-1.5, max_value=1.5),
        k=st.floats(min_value=-0.05, max_value=0.05),
        active=st.booleans(),
        enabled=st.booleans(),
    )
    def step_valid(self, v_ego, center, plan, k, active, enabled):
        out = self.bf.update(
            _blendful_frame(center=center, plan=plan, k=k),
            v_ego,
            active,
            k,
            enabled=enabled,
        )
        assert math.isfinite(out)

    @rule(
        bad_curv=st.sampled_from([float("nan"), float("inf"), float("-inf")]),
        active=st.booleans(),
    )
    def inject_bad_curvature(self, bad_curv, active):
        out = self.bf.update(_blendful_frame(center=0.4), 25.0, active, bad_curv)
        assert out == 0.0

    @rule(
        bad_field=st.sampled_from(
            ["lane_lines", "lane_lines_stds", "lane_lines_prob", "plan"]
        ),
        bad_val=st.sampled_from([float("nan"), float("inf"), float("-inf")]),
    )
    def inject_bad_perception(self, bad_field, bad_val):
        f = _blendful_frame(center=0.4)
        f[bad_field].reshape(-1)[0] = bad_val
        if bad_field in ("lane_lines", "lane_lines_stds"):
            f[bad_field][0, 1, 5, 0] = bad_val
        elif bad_field == "lane_lines_prob":
            f[bad_field][0, 3] = bad_val
        out = self.bf.update(f, 25.0, True, 0.0)
        assert math.isfinite(out)

    @invariant()
    def internal_state_always_finite(self):
        assert math.isfinite(self.bf.smooth)
        assert math.isfinite(self.bf.curvature)
        assert math.isfinite(self.bf.trust)
        assert math.isfinite(self.bf.dk)
        assert np.all(np.isfinite(self.bf.line_probs.x))
        assert np.all(np.isfinite(self.bf.lane_width.x))


TestBlendfulStateMachine = BlendfulStateMachine.TestCase


class TestBlendfulGuardsAndCameraHelpers:
    def test_v_horizon_and_camera_offset_nonfinite_guards(self):
        intr = np.array([[910.0, 0.0, 582.0], [0.0, 910.0, 437.0], [0.0, 0.0, 1.0]])
        vh_ok = get_v_horizon(intr, [0.0, 0.05, 0.0])
        assert vh_ok < 437.0
        assert get_v_horizon(intr, [0.0, float("nan"), 0.0]) == 437.0
        assert get_v_horizon(intr, [0.0, float("inf"), 0.0]) == 437.0

        m = np.eye(3, dtype=np.float32)
        shifted = apply_camera_offset(m, 1.2, 0.06, 437.0)
        assert not np.allclose(shifted, m)
        assert np.allclose(apply_camera_offset(m, 1.2, float("nan"), 437.0), m)
        assert np.allclose(apply_camera_offset(m, float("nan"), 0.06, 437.0), m)
        assert np.allclose(apply_camera_offset(m, 0.05, 0.06, 437.0), m)

    def test_blendful_self_heals_poisoned_state_and_bad_v_ego(self):
        bf = Blendful(BlendfulConfig())
        bf.smooth = float("nan")
        assert (
            bf.update(_blendful_frame(center=0.3), 20.0, True, 0.0, enabled=False)
            == 0.0
        )
        assert bf.smooth == 0.0
        assert (
            bf.update(
                _blendful_frame(center=0.3), float("nan"), True, 0.0, enabled=True
            )
            == 0.0
        )
        assert bf.curvature == 0.0
        # Bad perception while enabled resets to 0.0 and recovers on next frame
        for _ in range(15):
            bf.update(_blendful_frame(center=0.4), 25.0, True, 0.0, enabled=True)
        assert abs(bf.curvature) > 1e-5
        bad = _blendful_frame(center=0.4)
        bad["lane_lines"][0, 1, 5, 0] = float("nan")
        assert bf.update(bad, 25.0, True, 0.0, enabled=True) == 0.0
        assert bf.curvature == 0.0 and bf.smooth == 0.0


class TestClipCurvatureAndActionProperties:
    @given(
        v_ego=ADVERSARIAL_FLOATS,
        prev_curv=ADVERSARIAL_FLOATS,
        new_curv=ADVERSARIAL_FLOATS,
        roll=ADVERSARIAL_FLOATS,
    )
    def test_clip_curvature_always_finite_and_bounded(
        self, v_ego, prev_curv, new_curv, roll
    ):
        curv, limited = clip_curvature(v_ego, prev_curv, new_curv, roll)
        assert math.isfinite(curv)
        assert abs(curv) <= MAX_CURVATURE + 1e-12
        assert isinstance(limited, (bool, np.bool_))

    def test_drive_helpers_exact_control_math(self):
        # should_stop
        assert should_stop(0.1, 0.0) is True
        assert should_stop(0.5, 0.0) is False
        assert should_stop(0.1, 0.5) is False

        # clamp
        assert clamp(5.0, -1.0, 2.0) == (2.0, True)
        assert clamp(-5.0, -1.0, 2.0) == (-1.0, True)
        assert clamp(0.5, -1.0, 2.0) == (0.5, False)

        # smooth_value (non-zero prev_val so + vs - is distinguishable)
        sv = smooth_value(1.0, 0.4, 0.2, dt=0.05)
        expected_alpha = 1.0 - math.exp(-0.05 / 0.2)
        assert math.isclose(
            sv, expected_alpha * 1.0 + (1.0 - expected_alpha) * 0.4, rel_tol=1e-9
        )
        assert smooth_value(2.0, 0.4, 0.0, dt=0.05) == 2.0

        # clip_curvature rate limit, low-speed taper, highway cap, and roll sign (both + and -)
        c_rate, _ = clip_curvature(20.0, 0.0, 0.05, 0.0)
        assert math.isclose(
            c_rate, MAX_LATERAL_JERK / (20.0**2) * DT_CTRL, rel_tol=1e-6
        )
        c_neg_rate, _ = clip_curvature(20.0, 0.0, -0.05, 0.0)
        assert math.isclose(
            c_neg_rate, -MAX_LATERAL_JERK / (20.0**2) * DT_CTRL, rel_tol=1e-6
        )

        # Low-speed taper exceeds stock 3.0 m/s^2 cap at 10 m/s (both + and -)
        c_low, lim_low = clip_curvature(10.0, 0.035, 0.05, 0.0)
        assert bool(lim_low) is True
        assert math.isclose(c_low, MAX_LATERAL_ACCEL_LOW_SPEED / 100.0, rel_tol=1e-6)
        c_low_neg, lim_low_neg = clip_curvature(10.0, -0.035, -0.05, 0.0)
        assert bool(lim_low_neg) is True
        assert math.isclose(
            c_low_neg, -MAX_LATERAL_ACCEL_LOW_SPEED / 100.0, rel_tol=1e-6
        )

        # Highway cap equals stock 3.0 m/s^2 and shifts positively with +roll on both min and max bounds
        c_hwy, lim_hwy = clip_curvature(30.0, 0.004, 0.01, 0.0)
        assert bool(lim_hwy) is True
        assert math.isclose(c_hwy, MAX_LATERAL_ACCEL_NO_ROLL / 900.0, rel_tol=1e-6)
        c_bank, _ = clip_curvature(30.0, 0.004, 0.01, 0.05)
        assert c_bank > c_hwy
        c_hwy_neg, _ = clip_curvature(30.0, -0.004, -0.01, 0.0)
        c_bank_neg, _ = clip_curvature(30.0, -0.004, -0.01, 0.05)
        assert c_bank_neg > c_hwy_neg

        # Deterministic NaN handling for every parameter
        assert clip_curvature(float("nan"), 0.0, 0.0, 0.0)[0] == 0.0
        assert math.isfinite(clip_curvature(20.0, float("nan"), 0.001, 0.0)[0])
        assert math.isclose(
            clip_curvature(20.0, 0.002, float("nan"), 0.0)[0], 0.002, rel_tol=1e-6
        )
        assert math.isfinite(clip_curvature(20.0, 0.0, 0.001, float("nan"))[0])

        # Plan kinematics helpers (non-linear speeds distinguish < vs >= MIN_STABLE_DELAY)
        t_idxs = np.array(ModelConstants.T_IDXS[:17])
        speeds = 10.0 + 2.0 * t_idxs + 3.0 * (t_idxs**2)
        accels = 2.0 + 6.0 * t_idxs
        a_short = get_accel_from_plan(speeds, accels, t_idxs, action_t=0.1)
        expected_v_short = 10.0 + (0.1 / MIN_STABLE_DELAY) * (
            float(np.interp(MIN_STABLE_DELAY, t_idxs, speeds)) - 10.0
        )
        assert math.isclose(
            a_short, 2.0 * (expected_v_short - 10.0) / 0.1 - 2.0, rel_tol=1e-5
        )
        assert math.isclose(
            get_accel_from_plan(
                10.0 + 2.0 * t_idxs,
                np.full_like(t_idxs, 2.0),
                t_idxs,
                action_t=MIN_STABLE_DELAY + 0.1,
            ),
            2.0,
            rel_tol=1e-5,
        )
        assert get_accel_from_plan(speeds[:3], accels[:3], t_idxs) == 0.0

        assert math.isclose(curv_from_psis(0.02, 0.1, 10.0, 0.2), 0.01, rel_tol=1e-6)
        yaws = 0.01 * 10.0 * t_idxs
        yaw_rates = np.full_like(t_idxs, 0.1)
        assert math.isclose(
            get_curvature_from_plan(yaws, yaw_rates, t_idxs, 10.0, 0.1),
            0.01,
            rel_tol=1e-5,
        )
        assert math.isclose(
            get_curvature_from_plan(
                yaws, yaw_rates, t_idxs, 10.0, MIN_STABLE_DELAY + 0.1
            ),
            0.01,
            rel_tol=1e-5,
        )

    @given(
        v_ego=st.floats(min_value=0.0, max_value=45.0),
        curv=ADVERSARIAL_FLOATS,
        accel=ADVERSARIAL_FLOATS,
    )
    def test_get_action_from_model_always_finite(self, v_ego, curv, accel):
        bf = Blendful(BlendfulConfig())
        prev = log.ModelDataV2.Action(
            desiredCurvature=-0.0004, desiredAcceleration=-0.1
        )
        out = _model_output(v_ego=v_ego, action_curv=curv, action_accel=accel)
        act = get_action_from_model(
            out,
            prev,
            0.3,
            0.3,
            v_ego,
            partial(bf.update, out, v_ego, True, enabled=True),
        )
        assert math.isfinite(act.desiredCurvature)
        assert math.isfinite(act.desiredAcceleration)


class TestControlsAndLongitudinalProperties:
    @given(
        a_target=ADVERSARIAL_FLOATS,
        a_ego=ADVERSARIAL_FLOATS,
        v_ego=st.floats(min_value=0.0, max_value=45.0),
        active=st.booleans(),
        should_stop=st.booleans(),
    )
    def test_long_control_always_finite_and_bounded(
        self, a_target, a_ego, v_ego, active, should_stop
    ):
        CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        lc = LongControl(CP)
        CS = car.CarState.new_message(vEgo=v_ego, aEgo=a_ego)
        out = lc.update(active, CS, a_target, should_stop, [ACCEL_MIN, ACCEL_MAX])
        assert math.isfinite(out)
        assert ACCEL_MIN - 1e-9 <= out <= ACCEL_MAX + 1e-9
        # Subsequent clean step recovers immediately
        CS_ok = car.CarState.new_message(vEgo=15.0, aEgo=0.0)
        out2 = lc.update(True, CS_ok, 0.5, False, [ACCEL_MIN, ACCEL_MAX])
        assert math.isfinite(out2)

    def test_long_control_state_machine_and_deterministic_nan_guards(self):
        CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        lc = LongControl(CP)
        CS = car.CarState.new_message(vEgo=15.0, aEgo=0.0)

        # State transitions
        assert (
            long_control_state_trans(False, LongCtrlState.pid, False, False, False)
            == LongCtrlState.off
        )
        assert (
            long_control_state_trans(True, LongCtrlState.off, False, False, False)
            == LongCtrlState.pid
        )
        assert (
            long_control_state_trans(True, LongCtrlState.off, True, False, False)
            == LongCtrlState.stopping
        )
        assert (
            long_control_state_trans(True, LongCtrlState.off, False, True, False)
            == LongCtrlState.stopping
        )
        assert (
            long_control_state_trans(True, LongCtrlState.off, False, False, True)
            == LongCtrlState.stopping
        )
        assert (
            long_control_state_trans(True, LongCtrlState.stopping, False, False, False)
            == LongCtrlState.pid
        )
        assert (
            long_control_state_trans(True, LongCtrlState.pid, True, False, False)
            == LongCtrlState.stopping
        )

        # Guard 1 (line 54): non-finite inputs abort BEFORE advancing state machine
        assert lc.update(True, CS, float("nan"), False, [ACCEL_MIN, ACCEL_MAX]) == 0.0
        assert lc.long_control_state == LongCtrlState.off
        CS_bad_a = car.CarState.new_message(vEgo=15.0, aEgo=float("nan"))
        assert lc.update(True, CS_bad_a, 0.5, False, [ACCEL_MIN, ACCEL_MAX]) == 0.0
        assert lc.long_control_state == LongCtrlState.off

        # Normal PID tracking: matching aEgo == a_target yields zero integrator drift
        CS_match = car.CarState.new_message(vEgo=15.0, aEgo=1.0)
        out_pid = lc.update(True, CS_match, 1.0, False, [ACCEL_MIN, ACCEL_MAX])
        assert lc.long_control_state == LongCtrlState.pid
        assert math.isclose(out_pid, 1.0, abs_tol=1e-3)
        assert abs(lc.pid.i) < 1e-6

        # Guard 3 (line 79): poisoned PID integrator self-heals to 0.0 and resets PID
        lc.pid.i = float("nan")
        assert lc.update(True, CS, 0.5, False, [ACCEL_MIN, ACCEL_MAX]) == 0.0
        assert math.isfinite(lc.pid.i)

        # Guard 2 (line 58): poisoned last_output_accel in stopping state resets to 0.0 then ramps down by -DT_CTRL
        lc.last_output_accel = float("nan")
        out_stop = lc.update(True, CS, 0.0, True, [ACCEL_MIN, ACCEL_MAX])
        assert lc.long_control_state == LongCtrlState.stopping
        assert math.isclose(out_stop, -1.0 * DT_CTRL, rel_tol=1e-6)

        # Inactive resets output to 0.0
        assert lc.update(False, CS, 1.0, False, [ACCEL_MIN, ACCEL_MAX]) == 0.0
        assert lc.long_control_state == LongCtrlState.off

    def test_controlsd_nonfinite_angle_holds_actual_angle_not_zero(self):
        """If LatControlAngle ever yields NaN, controlsd must hold CS.steeringAngleDeg & drop latActive."""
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
        ctrl.early_e2e_nav = True

        cs = car.CarState.new_message(vEgo=31.0, steeringAngleDeg=2.1, canValid=True)
        cs.cruiseState.available = True
        cs.cruiseState.enabled = True
        lp = log.VehicleParameters.new_message(
            stiffnessFactor=1.0, steerRatio=16.5, angleOffsetDeg=float("nan"), roll=0.0
        )
        m = log.ModelDataV2.new_message()
        m.action.desiredCurvature = -0.0003
        sd = log.SelfdriveState.new_message(enabled=True, active=True)
        ps = log.PandaState.new_message(controlsAllowed=True)

        class _SM:
            def __init__(self):
                self.data = {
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
                }
                self.seen = {k: True for k in self.data}
                self.valid = {k: (k != "lateralManeuverPlan") for k in self.data}

            def __getitem__(self, k):
                return self.data[k]

        ctrl.sm = _SM()
        CC, _ = ctrl.state_control()
        assert math.isfinite(CC.actuators.steeringAngleDeg)
        assert abs(CC.actuators.steeringAngleDeg - 2.1) < 1e-3, (
            f"must hold actual steeringAngleDeg (2.1), not yank to 0.0: got {CC.actuators.steeringAngleDeg}"
        )
        assert CC.latActive is False

        # Next valid frame with finite angleOffsetDeg recovers immediately
        lp_ok = log.VehicleParameters.new_message(
            stiffnessFactor=1.0, steerRatio=16.5, angleOffsetDeg=2.0, roll=0.0
        )
        ctrl.sm.data["vehicleParameters"] = lp_ok
        CC2, _ = ctrl.state_control()
        assert math.isfinite(CC2.actuators.steeringAngleDeg)
        assert math.isfinite(ctrl.desired_curvature)


class TestSubaruCarControllerProperties:
    @given(
        cmd_deg=ADVERSARIAL_FLOATS,
        actual_deg=st.floats(min_value=-400.0, max_value=400.0),
        v_ego=st.floats(min_value=0.0, max_value=45.0),
        lat_active=st.booleans(),
    )
    def test_angle_command_always_finite_and_inside_eps_cap(
        self, cmd_deg, actual_deg, v_ego, lat_active
    ):
        CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        cc = CarController(DBC[CAR.SUBARU_ASCENT_2023], CP)
        cs = CarState(CP)
        CC = structs.CarControl.new_message(latActive=lat_active)
        CC.actuators.steeringAngleDeg = cmd_deg
        cs.out = structs.CarState.new_message(
            vEgo=v_ego,
            vEgoRaw=v_ego,
            steeringAngleDeg=actual_deg,
            steeringPressed=False,
        )
        cc.frame = 0
        sends = cc.update_angle_steering(CC, cs)
        assert len(sends) == 1
        parser = CANParser(
            DBC[CAR.SUBARU_ASCENT_2023][Bus.pt], [("ES_LKAS_ANGLE", 0)], 0
        )
        parser.update([(0, [(sends[0][0], sends[0][1], 0)])])
        vl = parser.vl["ES_LKAS_ANGLE"]
        out_ang = float(vl["LKAS_Output"])
        out_req = bool(vl["LKAS_Request"])
        assert math.isfinite(out_ang)
        if out_req:
            assert abs(out_ang) <= MAX_ACTIVE_ANGLE_DEG + 0.05
        if not math.isfinite(cmd_deg):
            assert out_req is False


class TestRoute0000006eFid39903Replay:
    def test_full_chain_gpu_glitch_into_compiled_libpanda_safety(self):
        """Replay route 0000006e seg 33 fid=39901..39913 through modeld->Blendful->Controls->CarController->libsafety."""
        CP = CarInterface.get_non_essential_params(CAR.SUBARU_ASCENT_2023)
        CP.flags = int(CP.flags) | int(SubaruFlags.ASCENT_LKAS_ALERT)
        CP.alternativeExperience = 4
        CI = CarInterface(CP)
        cc_ctrl = CarController(DBC[CAR.SUBARU_ASCENT_2023], CP)
        cs_obj = CarState(CP)
        bf = Blendful(BlendfulConfig())
        VM = VehicleModel(CP)
        LaC = LatControlAngle(CP, CI, DT_CTRL)

        safety_param = int(
            SubaruSafetyFlags.GEN2
            | SubaruSafetyFlags.LKAS_ANGLE
            | SubaruSafetyFlags.ASCENT_LKAS_ALERT
        )
        safety = libsafety_py.libsafety
        assert (
            safety.set_safety_hooks(structs.CarParams.SafetyModel.subaru, safety_param)
            == 0
        )
        safety.init_tests()
        safety.set_controls_allowed(True)

        v_ego = 31.5  # ~70.5 mph (route 0000006e seg 33)
        ao = 2.05  # Ascent straight-ahead steering angle offset (+2.05 deg left)
        actual_deg = 3.7
        prev_action = log.ModelDataV2.Action(
            desiredCurvature=-0.00038, desiredAcceleration=-0.08
        )
        desired_curv = -0.00038

        # Seed Panda RX speed & steering angle (alt_bus=1 for Gen2 wheel speeds, bus=0 for Steering_2)
        packer = cc_ctrl.packer

        def _feed_panda_rx(angle_deg: float):
            ws = packer.make_can_msg(
                "Wheel_Speeds",
                1,
                {
                    "FL": v_ego * 3.6,
                    "FR": v_ego * 3.6,
                    "RL": v_ego * 3.6,
                    "RR": v_ego * 3.6,
                },
            )
            st2 = packer.make_can_msg("Steering_2", 0, {"Steering_Angle": angle_deg})
            safety.safety_rx_hook(libsafety_py.make_CANPacket(ws[0], 1, ws[1]))
            safety.safety_rx_hook(libsafety_py.make_CANPacket(st2[0], 0, st2[1]))

        # Seed Panda's rolling speed/angle sample buffers and CarController active state
        for _ in range(6):
            _feed_panda_rx(actual_deg)
        cc_ctrl.apply_angle_last = actual_deg
        cc_ctrl.angle_filter.x = actual_deg
        cc_ctrl.lat_ready = True
        cc_ctrl.lat_active_last = True
        safety.set_desired_angle_last(round(actual_deg * 100))
        tx_blocked = 0
        tx_count = 0

        # 20 frames: 0..4 normal, 5 = exact fid=39903 GPU glitch (NaN curv, +2.96 accel, corrupted lanes), 6..19 normal
        for fid in range(20):
            if fid == 5:
                m_out = _model_output(
                    v_ego=v_ego,
                    action_curv=float("nan"),
                    action_accel=2.96,
                    lane_offset=0.0,
                )
                m_out["lane_lines"][0, 1, :, 0] = -68.6
                m_out["lane_lines"][0, 2, :, 0] = -108.9
                m_out["lane_lines_stds"][0, 1:3, :, 0] = 0.0
            else:
                m_out = _model_output(
                    v_ego=v_ego,
                    action_curv=-0.00038,
                    action_accel=-0.08,
                    lane_offset=0.15,
                )

            action = get_action_from_model(
                m_out,
                prev_action,
                0.3,
                0.3,
                v_ego,
                partial(bf.update, m_out, v_ego, True, enabled=True),
            )
            prev_action = action
            assert math.isfinite(action.desiredCurvature), (
                f"fid={fid}: NaN curvature escaped"
            )

            # 5 control ticks (100 Hz) per 20 Hz model frame
            for step in range(5):
                desired_curv, curv_lim = clip_curvature(
                    v_ego, desired_curv, action.desiredCurvature, 0.002
                )
                cs_msg = structs.CarState.new_message(
                    vEgo=v_ego,
                    vEgoRaw=v_ego,
                    steeringAngleDeg=actual_deg,
                    steeringPressed=False,
                )
                vp = log.VehicleParameters.new_message(
                    stiffnessFactor=1.0, steerRatio=16.5, angleOffsetDeg=ao, roll=0.002
                )
                _, angle_des, _ = LaC.update(
                    True, cs_msg, VM, vp, False, desired_curv, curv_lim, 0.2
                )
                assert math.isfinite(angle_des)
                # Never yanks to 0.0 deg raw (which steered -2 deg right on Ascent!)
                assert angle_des > 2.5, (
                    f"fid={fid} step={step}: angle_des={angle_des:.2f} dropped toward 0 deg raw!"
                )

                CC = structs.CarControl.new_message(latActive=True, enabled=True)
                CC.actuators.steeringAngleDeg = angle_des
                cs_obj.out = cs_msg
                cc_ctrl.frame = fid * 5 + step
                sends = cc_ctrl.update_angle_steering(CC, cs_obj)
                if sends:
                    _feed_panda_rx(actual_deg)
                    safety.set_timer(1_000_000 + tx_count * 20_000)
                    addr, dat, bus = sends[0]
                    ok = safety.safety_tx_hook(
                        libsafety_py.make_CANPacket(addr, bus, dat)
                    )
                    tx_count += 1
                    if not ok:
                        tx_blocked += 1
                    # Track wheel smoothly toward commanded angle
                    actual_deg += 0.25 * (angle_des - actual_deg)

        assert tx_count > 30
        assert tx_blocked == 0, (
            f"Panda C libsafety blocked {tx_blocked}/{tx_count} 0x124 frames"
        )
