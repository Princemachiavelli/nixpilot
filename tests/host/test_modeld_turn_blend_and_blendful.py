"""Host unit tests for Early E2E 0007/0010 modeld turn plan-vs-action curvature blending & Blendful interaction.

Covers:
- compute_turn_plan_weight() & get_action_from_model(..., turn_plan_weight=...) in modeld.py:
  * Straight / non-E2E driving (desire=none) preserves pure action-head curvature.
  * Stale recurrent desire_state=1.00 after DesireHelper cancels/finishes (route 0000004c seg 77 R5)
    gets weight=0.0 so Springbock never amplifies stale plan curvature into a curb dive.
  * Crawl-speed stop-bar creep (<1.2 m/s, route 0000004c seg 1 R1) suppresses plan boost to 0.0.
  * Low-speed 90-deg left turns (v_ego in [3.0 m/s, NAV_TURN_MAX_SPEED], desire=turnLeft)
    use full 1.0 plan curvature, fixing Springbok's 3x-25x action-head understeer.
  * Right turns (desire=turnRight) cap plan weight at 0.65 and attenuate down to 0.15x while
    the right road edge at x=5m indicates a tight unopened curb (<4.8 m).
  * Highway speed (v_ego > NAV_TURN_MAX_SPEED) keeps turn_plan_weight = 0.0.
- Stacked Early E2E + Blendful interaction:
  * Straight highway driving with Blendful enabled pulls cleanly toward lane center.
  * Active turn or lane change (desire != none or turn_or_lc_prob >= 0.25) gates blendful_active=False
    so Blendful decays/yields to zero and never fights the 90-deg turn plan curvature.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

# modeld.py imports tinygrad at module import time; delegate to tests/host/_stubs.py
# when run in-tree (with a compact fallback for isolated single-file Nix sandbox runs).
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

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.drive_helpers import get_curvature_from_plan
from openpilot.selfdrive.modeld.blendful import Blendful, BlendfulConfig
from openpilot.selfdrive.modeld.constants import ModelConstants, Plan
from openpilot.selfdrive.modeld.modeld import (
    RIGHT_APPROACH_MAX_CURV,
    RIGHT_TURN_CURB_FLOOR,
    RIGHT_TURN_PLAN_WEIGHT_MAX,
    compute_right_turn_approach_curvature,
    compute_turn_plan_weight,
    get_action_from_model,
)

X = np.array(ModelConstants.X_IDXS)
T = np.array(ModelConstants.T_IDXS)


def _make_model_output(
    *,
    v_ego: float,
    action_curv: float,
    plan_curv: float,
    lane_offset: float = 0.0,
    turn_left_prob: float = 0.0,
    turn_right_prob: float = 0.0,
    lc_left_prob: float = 0.0,
    lc_right_prob: float = 0.0,
    right_road_edge_y: float = 5.5,
) -> dict[str, np.ndarray]:
    # Build a 33-point plan trajectory matching constant curvature `plan_curv`
    plan = np.zeros(
        (1, ModelConstants.IDX_N, Plan.ORIENTATION_RATE.stop), dtype=np.float32
    )
    # Position x = v * t, y = 0.5 * plan_curv * x^2
    x = v_ego * T
    plan[0, :, Plan.POSITION.start] = x
    plan[0, :, Plan.POSITION.start + 1] = 0.5 * plan_curv * (x**2)
    plan[0, :, Plan.VELOCITY.start] = v_ego
    # Yaw rate = plan_curv * v_ego, yaw = yaw_rate * t
    yaw_rate = plan_curv * v_ego
    plan[0, :, Plan.T_FROM_CURRENT_EULER.start + 2] = yaw_rate * T
    plan[0, :, Plan.ORIENTATION_RATE.start + 2] = yaw_rate

    # Action head encodes [desired_curvature * max(2.5, v_ego)^2, desired_accel]
    action = np.array([[action_curv * (max(2.5, v_ego) ** 2), 0.0]], dtype=np.float32)

    # Lane lines centered at `lane_offset` with width 3.5m for Blendful
    lane_lines = np.zeros((1, 4, ModelConstants.IDX_N, 2), dtype=np.float32)
    lane_lines[0, 1, :, 0] = lane_offset - 1.75 + 0.5 * action_curv * (X**2)
    lane_lines[0, 2, :, 0] = lane_offset + 1.75 + 0.5 * action_curv * (X**2)
    lane_lines_stds = np.full((1, 4, ModelConstants.IDX_N, 2), 0.1, dtype=np.float32)
    lane_lines_prob = np.zeros((1, 8), dtype=np.float32)
    lane_lines_prob[0, 3] = 0.95  # left lane line prob
    lane_lines_prob[0, 5] = 0.95  # right lane line prob

    road_edges = np.zeros((1, 2, ModelConstants.IDX_N, 2), dtype=np.float32)
    road_edges[0, 0, :, 0] = -6.0
    road_edges[0, 1, :, 0] = right_road_edge_y

    desire_state = np.zeros((1, 8), dtype=np.float32)
    desire_state[0, int(log.Desire.turnLeft)] = turn_left_prob
    desire_state[0, int(log.Desire.turnRight)] = turn_right_prob
    desire_state[0, int(log.Desire.laneChangeLeft)] = lc_left_prob
    desire_state[0, int(log.Desire.laneChangeRight)] = lc_right_prob

    return {
        "plan": plan,
        "action": action,
        "lane_lines": lane_lines,
        "lane_lines_stds": lane_lines_stds,
        "lane_lines_prob": lane_lines_prob,
        "road_edges": road_edges,
        "desire_state": desire_state,
    }


def _compute_modeld_gates(
    model_output: dict[str, np.ndarray],
    *,
    early_e2e_nav: bool,
    v_ego: float,
    lat_active: bool,
    desire: int,
    lc_state: int,
    approach_curvature_bias: float = 0.0,
) -> tuple[float, bool]:
    """Exact gating logic from modeld.py (Early E2E 0007/0010/0011 + Blendful 0001)."""
    raw_desire_state = model_output["desire_state"][0].reshape(-1)
    turn_prob_raw = float(
        raw_desire_state[log.Desire.turnLeft] + raw_desire_state[log.Desire.turnRight]
    )
    turn_plan_weight = compute_turn_plan_weight(
        model_output, desire, v_ego, early_e2e_nav
    )
    turn_or_lc_prob = float(
        turn_prob_raw
        + raw_desire_state[log.Desire.laneChangeLeft]
        + raw_desire_state[log.Desire.laneChangeRight]
    )
    blendful_active = (
        lat_active
        and desire == log.Desire.none
        and lc_state == log.LaneChangeState.off
        and turn_or_lc_prob < 0.25
        and abs(approach_curvature_bias) < 1e-6
    )
    return turn_plan_weight, blendful_active


class TestModeldTurnPlanBlend:
    def test_straight_driving_uses_pure_action_head(self):
        v_ego = 8.0
        out = _make_model_output(
            v_ego=v_ego, action_curv=0.002, plan_curv=0.050, turn_left_prob=0.05
        )
        weight, _ = _compute_modeld_gates(
            out,
            early_e2e_nav=True,
            v_ego=v_ego,
            lat_active=True,
            desire=log.Desire.none,
            lc_state=log.LaneChangeState.off,
        )
        assert weight == 0.0
        prev = log.ModelDataV2.Action.new_message(desiredCurvature=0.002)
        act = get_action_from_model(
            out,
            prev,
            lat_action_t=0.3,
            long_action_t=0.3,
            v_ego=v_ego,
            turn_plan_weight=weight,
        )
        assert act.desiredCurvature == pytest.approx(0.002, abs=1e-5)

    def test_low_speed_left_turn_blends_to_full_plan_curvature(self):
        """Springbok 90-deg left turn understeer: action=-0.005 vs plan=-0.055 at 5 m/s gets full 1.0 weight."""
        v_ego = 5.0
        action_k = -0.005
        plan_k = -0.055
        out = _make_model_output(
            v_ego=v_ego, action_curv=action_k, plan_curv=plan_k, turn_left_prob=0.65
        )
        weight, _ = _compute_modeld_gates(
            out,
            early_e2e_nav=True,
            v_ego=v_ego,
            lat_active=True,
            desire=log.Desire.turnLeft,
            lc_state=log.LaneChangeState.off,
        )
        assert weight == pytest.approx(1.0)

        expected_plan_k = get_curvature_from_plan(
            out["plan"][0][:, Plan.T_FROM_CURRENT_EULER][:, 2],
            out["plan"][0][:, Plan.ORIENTATION_RATE][:, 2],
            ModelConstants.T_IDXS,
            v_ego,
            0.3,
        )
        assert expected_plan_k == pytest.approx(plan_k, rel=0.05)

        # Run several frames so LAT_SMOOTH_SECONDS converges to steady target
        prev = log.ModelDataV2.Action.new_message(desiredCurvature=0.0)
        for _ in range(40):
            prev = get_action_from_model(
                out,
                prev,
                lat_action_t=0.3,
                long_action_t=0.3,
                v_ego=v_ego,
                turn_plan_weight=weight,
            )
        assert prev.desiredCurvature == pytest.approx(expected_plan_k, rel=0.02)
        assert abs(prev.desiredCurvature) > abs(action_k) * 8.0

    def test_mid_ramp_linear_blend_and_speed_gate(self):
        v_low = 6.0
        # Left turn at prob=0.325 -> exact 0.5 weight
        out_left_mid = _make_model_output(
            v_ego=v_low, action_curv=-0.01, plan_curv=-0.05, turn_left_prob=0.325
        )
        w_left_mid, _ = _compute_modeld_gates(
            out_left_mid,
            early_e2e_nav=True,
            v_ego=v_low,
            lat_active=True,
            desire=log.Desire.turnLeft,
            lc_state=log.LaneChangeState.off,
        )
        assert w_left_mid == pytest.approx(0.5, abs=1e-6)

        # Open right turn at prob=0.325 -> 0.5 * RIGHT_TURN_PLAN_WEIGHT_MAX (0.325)
        out_right_mid = _make_model_output(
            v_ego=v_low,
            action_curv=0.01,
            plan_curv=0.05,
            turn_right_prob=0.325,
            right_road_edge_y=5.5,
        )
        w_right_mid, _ = _compute_modeld_gates(
            out_right_mid,
            early_e2e_nav=True,
            v_ego=v_low,
            lat_active=True,
            desire=log.Desire.turnRight,
            lc_state=log.LaneChangeState.off,
        )
        assert w_right_mid == pytest.approx(0.5 * RIGHT_TURN_PLAN_WEIGHT_MAX, abs=1e-6)

        prev = log.ModelDataV2.Action.new_message(desiredCurvature=0.023)
        act = get_action_from_model(
            out_right_mid,
            prev,
            lat_action_t=0.3,
            long_action_t=0.3,
            v_ego=v_low,
            turn_plan_weight=w_right_mid,
        )
        assert act.desiredCurvature == pytest.approx(
            0.01 + w_right_mid * (0.05 - 0.01), abs=0.002
        )

        # Above NAV_TURN_MAX_SPEED (25 mph) -> weight MUST be 0.0 even if turn_prob_raw is high
        v_high = 35.0 * CV.MPH_TO_MS
        out_hi = _make_model_output(
            v_ego=v_high, action_curv=-0.001, plan_curv=-0.03, turn_left_prob=0.80
        )
        w_hi, _ = _compute_modeld_gates(
            out_hi,
            early_e2e_nav=True,
            v_ego=v_high,
            lat_active=True,
            desire=log.Desire.turnLeft,
            lc_state=log.LaneChangeState.off,
        )
        assert w_hi == 0.0

        # With early_e2e_nav disabled -> weight MUST be 0.0
        w_off, _ = _compute_modeld_gates(
            out_right_mid,
            early_e2e_nav=False,
            v_ego=v_low,
            lat_active=True,
            desire=log.Desire.turnRight,
            lc_state=log.LaneChangeState.off,
        )
        assert w_off == 0.0

    def test_stale_recurrent_turn_state_after_desire_clears_gets_zero_weight(self):
        """Route 0000004c seg 77 (R5 Walnut): stale tr=1.00 after DesireHelper clears must NOT boost plan."""
        v_ego = 5.0
        out_stale = _make_model_output(
            v_ego=v_ego,
            action_curv=0.004,
            plan_curv=0.062,
            turn_right_prob=1.0,
            right_road_edge_y=3.4,
        )
        # DesireHelper finished (desire=none), yet Springbock recurrent tr=1.00 persists
        w_stale, _ = _compute_modeld_gates(
            out_stale,
            early_e2e_nav=True,
            v_ego=v_ego,
            lat_active=True,
            desire=log.Desire.none,
            lc_state=log.LaneChangeState.off,
        )
        assert w_stale == 0.0

        # Opposite desire (turnLeft) with stale tr=1.00 also gets 0.0 (direction-matched!)
        w_opp, _ = _compute_modeld_gates(
            out_stale,
            early_e2e_nav=True,
            v_ego=v_ego,
            lat_active=True,
            desire=log.Desire.turnLeft,
            lc_state=log.LaneChangeState.off,
        )
        assert w_opp == 0.0

    def test_stop_bar_crawl_speed_and_tight_right_curb_guard(self):
        """Route 0000004c seg 1 (R1 Richmond) & seg 77 (R5): crawl speed and unopened right curb attenuate plan boost."""
        # Stop-bar creep at 1.8 mph (0.8 m/s < 1.2 m/s) -> strictly 0.0 plan boost
        out_creep = _make_model_output(
            v_ego=0.8,
            action_curv=0.002,
            plan_curv=0.025,
            turn_right_prob=1.0,
            right_road_edge_y=3.2,
        )
        assert (
            compute_turn_plan_weight(out_creep, log.Desire.turnRight, 0.8, True) == 0.0
        )

        # Rolling 10 mph (4.5 m/s) with unopened right curb (re_right_5m = 3.2m) -> attenuated to floor
        out_tight_curb = _make_model_output(
            v_ego=4.5,
            action_curv=0.005,
            plan_curv=0.055,
            turn_right_prob=1.0,
            right_road_edge_y=3.2,
        )
        w_tight = compute_turn_plan_weight(
            out_tight_curb, log.Desire.turnRight, 4.5, True
        )
        assert w_tight == pytest.approx(
            RIGHT_TURN_PLAN_WEIGHT_MAX * RIGHT_TURN_CURB_FLOOR, abs=1e-6
        )

        # Once corner opens (re_right_5m = 5.2m) -> smoothly rises to RIGHT_TURN_PLAN_WEIGHT_MAX (0.65)
        out_open_right = _make_model_output(
            v_ego=4.5,
            action_curv=0.005,
            plan_curv=0.055,
            turn_right_prob=1.0,
            right_road_edge_y=5.2,
        )
        w_open = compute_turn_plan_weight(
            out_open_right, log.Desire.turnRight, 4.5, True
        )
        assert w_open == pytest.approx(RIGHT_TURN_PLAN_WEIGHT_MAX, abs=1e-6)

        # Equivalent left turn stays at full 1.0 even with tight right edge
        out_left = _make_model_output(
            v_ego=4.5,
            action_curv=-0.005,
            plan_curv=-0.055,
            turn_left_prob=1.0,
            right_road_edge_y=3.2,
        )
        assert compute_turn_plan_weight(
            out_left, log.Desire.turnLeft, 4.5, True
        ) == pytest.approx(1.0)


class TestModeldTurnAndBlendfulInteraction:
    def test_blendful_centers_on_highway_then_yields_during_turn_and_lane_change(self):
        bf = Blendful(BlendfulConfig())
        v_hwy = 20.0
        # 1. Straight highway with car offset 0.35m from lane center -> Blendful applies centering pull
        out_hwy = _make_model_output(
            v_ego=v_hwy, action_curv=0.0, plan_curv=0.0, lane_offset=0.35
        )
        prev = log.ModelDataV2.Action.new_message(desiredCurvature=0.0)
        for _ in range(int(3.0 / DT_MDL)):
            w, bf_active = _compute_modeld_gates(
                out_hwy,
                early_e2e_nav=True,
                v_ego=v_hwy,
                lat_active=True,
                desire=log.Desire.none,
                lc_state=log.LaneChangeState.off,
            )
            assert w == 0.0 and bf_active is True
            prev = get_action_from_model(
                out_hwy,
                prev,
                0.3,
                0.3,
                v_hwy,
                partial(bf.update, out_hwy, v_hwy, bf_active, enabled=True),
                turn_plan_weight=w,
            )
        assert abs(prev.desiredCurvature) > 1e-4, (
            "Blendful should pull toward lane center on straight highway"
        )

        # 2. Enter a 90-deg left turn (v=6 m/s, turn_prob=0.6, lane lines offset opposite way):
        #    blendful_active MUST drop False so Blendful decays to 0 and never fights plan curvature!
        v_turn = 6.0
        plan_k = -0.06
        out_turn = _make_model_output(
            v_ego=v_turn,
            action_curv=-0.005,
            plan_curv=plan_k,
            lane_offset=0.45,
            turn_left_prob=0.60,
        )
        last_bf_delta = None
        for _ in range(int(2.5 / DT_MDL)):
            w, bf_active = _compute_modeld_gates(
                out_turn,
                early_e2e_nav=True,
                v_ego=v_turn,
                lat_active=True,
                desire=log.Desire.turnLeft,
                lc_state=log.LaneChangeState.off,
            )
            assert w == pytest.approx(1.0)
            assert bf_active is False

            def _wrapped_bf(k: float, active: bool = bf_active) -> float:
                nonlocal last_bf_delta
                last_bf_delta = bf.update(out_turn, v_turn, active, k, enabled=True)
                return last_bf_delta

            prev = get_action_from_model(
                out_turn, prev, 0.3, 0.3, v_turn, _wrapped_bf, turn_plan_weight=w
            )

        assert last_bf_delta == pytest.approx(0.0, abs=1e-6), (
            f"Blendful leaked {last_bf_delta} during 90-deg turn"
        )
        assert prev.desiredCurvature == pytest.approx(plan_k, rel=0.05)

        # 3. Lane change active (lane_change_state != off or lc_prob >= 0.25) also gates Blendful off
        out_lc = _make_model_output(
            v_ego=v_hwy,
            action_curv=0.0,
            plan_curv=0.0,
            lane_offset=0.4,
            lc_right_prob=0.35,
        )
        w_lc, bf_lc = _compute_modeld_gates(
            out_lc,
            early_e2e_nav=True,
            v_ego=v_hwy,
            lat_active=True,
            desire=log.Desire.laneChangeRight,
            lc_state=log.LaneChangeState.laneChangeStarting,
        )
        assert w_lc == 0.0 and bf_lc is False

    def test_approach_curvature_bias_disables_blendful(self):
        """Non-zero right-turn approach_curvature_bias must gate blendful_active=False so Blendful never fights wide approach."""
        v_app = 8.0
        out_app = _make_model_output(
            v_ego=v_app,
            action_curv=0.0,
            plan_curv=0.0,
            lane_offset=0.25,
            right_road_edge_y=2.3,
        )
        # First warm up Blendful with zero approach bias so it has non-zero centering curvature
        bf = Blendful(BlendfulConfig())
        prev = log.ModelDataV2.Action.new_message(desiredCurvature=0.0)
        for _ in range(int(2.0 / DT_MDL)):
            w0, bf0 = _compute_modeld_gates(
                out_app,
                early_e2e_nav=True,
                v_ego=v_app,
                lat_active=True,
                desire=log.Desire.none,
                lc_state=log.LaneChangeState.off,
                approach_curvature_bias=0.0,
            )
            assert w0 == 0.0 and bf0 is True
            prev = get_action_from_model(
                out_app,
                prev,
                0.3,
                0.3,
                v_app,
                partial(bf.update, out_app, v_app, bf0, enabled=True),
                turn_plan_weight=w0,
                approach_curvature_bias=0.0,
            )
        assert abs(bf.curvature) > 1e-4

        # Now enter confirmed right-turn approach (30m out): real bias is non-zero negative (left shift)
        bias = compute_right_turn_approach_curvature(
            out_app, nav_dist=30.0, v_ego=v_app
        )
        assert -RIGHT_APPROACH_MAX_CURV <= bias < -1e-4

        last_bf_delta = None
        for _ in range(int(5.0 / DT_MDL)):
            w_app, bf_app = _compute_modeld_gates(
                out_app,
                early_e2e_nav=True,
                v_ego=v_app,
                lat_active=True,
                desire=log.Desire.none,
                lc_state=log.LaneChangeState.off,
                approach_curvature_bias=bias,
            )
            assert w_app == 0.0
            assert bf_app is False, (
                "approach_curvature_bias != 0 must disable blendful_active"
            )

            def _wrapped_bf(k: float, active: bool = bf_app) -> float:
                nonlocal last_bf_delta
                last_bf_delta = bf.update(out_app, v_app, active, k, enabled=True)
                return last_bf_delta

            prev = get_action_from_model(
                out_app,
                prev,
                0.3,
                0.3,
                v_app,
                _wrapped_bf,
                turn_plan_weight=w_app,
                approach_curvature_bias=bias,
            )

        assert last_bf_delta == pytest.approx(0.0, abs=1e-6)
        assert prev.desiredCurvature == pytest.approx(bias, rel=0.05)


class TestRightTurnWideApproachAndLookahead:
    def test_9m_lookahead_ramps_weight_when_corner_opens_ahead_of_crosswalk(self):
        """Corner still narrow at x=5m (3.0m) but opening at x=9m (4.6m) ramps turn_plan_weight smoothly."""
        out = _make_model_output(
            v_ego=4.0,
            action_curv=0.01,
            plan_curv=0.08,
            turn_right_prob=0.80,
            right_road_edge_y=3.0,
        )
        # Solid curb everywhere -> floor
        w_closed = compute_turn_plan_weight(out, log.Desire.turnRight, 4.0, True)
        assert w_closed == pytest.approx(
            RIGHT_TURN_PLAN_WEIGHT_MAX * RIGHT_TURN_CURB_FLOOR, rel=0.05
        )
        # Open past x >= 8m -> 9m lookahead ramps significantly above floor
        out["road_edges"][0, 1, X >= 8.0, 0] = 4.6
        w_opening = compute_turn_plan_weight(out, log.Desire.turnRight, 4.0, True)
        assert w_opening > w_closed * 3.0

    def test_right_turn_approach_bias_nudges_left_within_lane_and_respects_bounds(self):
        out = _make_model_output(
            v_ego=6.0,
            action_curv=0.0,
            plan_curv=0.0,
            lane_offset=0.0,
            right_road_edge_y=2.3,
        )
        # Confirmed approach at 30m -> gentle negative curvature (left bias), strictly bounded
        dk = compute_right_turn_approach_curvature(out, nav_dist=30.0, v_ego=6.0)
        assert -RIGHT_APPROACH_MAX_CURV <= dk < -1e-4

        # Too close to left road edge -> disabled (0.0)
        out_tight = _make_model_output(
            v_ego=6.0, action_curv=0.0, plan_curv=0.0, right_road_edge_y=2.3
        )
        out_tight["road_edges"][0, 0, :, 0] = -1.8
        assert compute_right_turn_approach_curvature(out_tight, 30.0, 6.0) == 0.0

        # Already shifted left inside the lane -> holds neutrally (0.0)
        out_already_left = _make_model_output(
            v_ego=6.0,
            action_curv=0.0,
            plan_curv=0.0,
            lane_offset=0.5,
            right_road_edge_y=2.8,
        )
        assert compute_right_turn_approach_curvature(out_already_left, 30.0, 6.0) == 0.0


class TestNonFiniteModelRecovery:
    def test_single_nan_frame_does_not_latch_blendful_or_desired_curvature(self):
        """Regression for route 0000006e seg 33 fid=39903: one NaN frame must never poison Blendful."""
        bf = Blendful(BlendfulConfig())
        prev = log.ModelDataV2.Action()
        v = 31.0  # ~70 mph

        # Warm up Blendful on steady highway lane centering
        for _ in range(40):
            out = _make_model_output(
                v_ego=v, action_curv=-0.0003, plan_curv=-0.0003, lane_offset=0.35
            )
            prev = get_action_from_model(
                out,
                prev,
                0.3,
                0.3,
                v,
                partial(bf.update, out, v, True, enabled=True),
            )
        assert np.isfinite(prev.desiredCurvature)
        assert bf.curvature > 0.0
        good_curv = prev.desiredCurvature

        # Inject single corrupted frame (action curvature = NaN, accel = 2.96, corrupted lane lines)
        bad_out = _make_model_output(
            v_ego=v, action_curv=float("nan"), plan_curv=0.0, lane_offset=0.0
        )
        bad_out["action"][0, 1] = 2.96
        bad_out["lane_lines"][0, 1, :, 0] = float("nan")
        prev = get_action_from_model(
            bad_out,
            prev,
            0.3,
            0.3,
            v,
            partial(bf.update, bad_out, v, True, enabled=True),
        )
        assert np.isfinite(prev.desiredCurvature)
        assert prev.desiredCurvature == pytest.approx(good_curv, abs=1e-9)

        # Next valid frame immediately returns finite steering and Blendful keeps working
        for _ in range(40):
            out = _make_model_output(
                v_ego=v, action_curv=-0.0003, plan_curv=-0.0003, lane_offset=0.35
            )
            prev = get_action_from_model(
                out,
                prev,
                0.3,
                0.3,
                v,
                partial(bf.update, out, v, True, enabled=True),
            )
            assert np.isfinite(prev.desiredCurvature)
        assert bf.curvature > 0.0
