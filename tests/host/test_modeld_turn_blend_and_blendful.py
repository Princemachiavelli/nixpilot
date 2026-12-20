"""Host unit tests for Early E2E 0007 modeld turn plan-vs-action curvature blending & Blendful interaction.

Covers:
- get_action_from_model(..., turn_plan_weight=...) in openpilot/selfdrive/modeld/modeld.py:
  * Straight / non-E2E driving (turn_plan_weight=0) preserves pure action-head curvature.
  * Low-speed 90-deg turns (v_ego <= NAV_TURN_MAX_SPEED, turn_prob_raw >= 0.50 -> weight=1.0)
    use full get_curvature_from_plan() curvature, fixing Springbok's 3x-25x action-head understeer.
  * Mid-ramp (turn_prob_raw in [0.15, 0.50]) blends linearly between action and plan curvature.
  * Highway speed (v_ego > NAV_TURN_MAX_SPEED) keeps turn_plan_weight = 0.0.
- Stacked 0007 + Blendful interaction:
  * Straight highway driving with Blendful enabled pulls cleanly toward lane center.
  * Active turn or lane change (desire != none or turn_or_lc_prob >= 0.25) gates blendful_active=False
    so Blendful decays/yields to zero and never fights the 90-deg turn plan curvature.
"""
from __future__ import annotations

from functools import partial
import sys
import types
from types import SimpleNamespace
import numpy as np
import pytest

# modeld.py imports tinygrad at module import time; stub it for CPU-only host tests.
if "tinygrad" not in sys.modules:
  for mod_name, attrs in [
    ("tinygrad", {}),
    ("tinygrad.device", {"Buffer": object, "Device": SimpleNamespace(DEFAULT="CPU")}),
    ("tinygrad.dtype", {"DType": object, "dtypes": SimpleNamespace(uint8="uint8", float32="float32")}),
    ("tinygrad.engine", {}),
    ("tinygrad.engine.jit", {"CapturedJit": object}),
    ("tinygrad.codegen", {}),
    ("tinygrad.codegen.compile", {"lower_and_compile": lambda *a, **kw: None}),
    ("tinygrad.tensor", {"Tensor": object}),
    ("tinygrad.helpers", {"round_up": lambda x, n: ((x + n - 1) // n) * n}),
    ("tinygrad.uop", {}),
    ("tinygrad.uop.ops", {"UOp": object}),
  ]:
    m = types.ModuleType(mod_name)
    for k, v in attrs.items():
      setattr(m, k, v)
    sys.modules[mod_name] = m

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.desire_helper import NAV_TURN_MAX_SPEED
from openpilot.selfdrive.controls.lib.drive_helpers import get_curvature_from_plan
from openpilot.selfdrive.modeld.blendful import Blendful, BlendfulConfig
from openpilot.selfdrive.modeld.constants import ModelConstants, Plan
from openpilot.selfdrive.modeld.modeld import get_action_from_model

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
) -> dict[str, np.ndarray]:
  # Build a 33-point plan trajectory matching constant curvature `plan_curv`
  plan = np.zeros((1, ModelConstants.IDX_N, Plan.ORIENTATION_RATE.stop), dtype=np.float32)
  # Position x = v * t, y = 0.5 * plan_curv * x^2
  x = v_ego * T
  plan[0, :, Plan.POSITION.start] = x
  plan[0, :, Plan.POSITION.start + 1] = 0.5 * plan_curv * (x ** 2)
  plan[0, :, Plan.VELOCITY.start] = v_ego
  # Yaw rate = plan_curv * v_ego, yaw = yaw_rate * t
  yaw_rate = plan_curv * v_ego
  plan[0, :, Plan.T_FROM_CURRENT_EULER.start + 2] = yaw_rate * T
  plan[0, :, Plan.ORIENTATION_RATE.start + 2] = yaw_rate

  # Action head encodes [desired_curvature * max(2.5, v_ego)^2, desired_accel]
  action = np.array([[action_curv * (max(2.5, v_ego) ** 2), 0.0]], dtype=np.float32)

  # Lane lines centered at `lane_offset` with width 3.5m for Blendful
  lane_lines = np.zeros((1, 4, ModelConstants.IDX_N, 2), dtype=np.float32)
  lane_lines[0, 1, :, 0] = lane_offset - 1.75 + 0.5 * action_curv * (X ** 2)
  lane_lines[0, 2, :, 0] = lane_offset + 1.75 + 0.5 * action_curv * (X ** 2)
  lane_lines_stds = np.full((1, 4, ModelConstants.IDX_N, 2), 0.1, dtype=np.float32)
  lane_lines_prob = np.zeros((1, 8), dtype=np.float32)
  lane_lines_prob[0, 3] = 0.95  # left lane line prob
  lane_lines_prob[0, 5] = 0.95  # right lane line prob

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
) -> tuple[float, bool]:
  """Exact gating logic from modeld.py (Early E2E 0007 + Blendful 0001)."""
  raw_desire_state = model_output["desire_state"][0].reshape(-1)
  turn_prob_raw = float(
    raw_desire_state[log.Desire.turnLeft]
    + raw_desire_state[log.Desire.turnRight]
  )
  turn_plan_weight = 0.0
  if early_e2e_nav and v_ego <= NAV_TURN_MAX_SPEED:
    turn_plan_weight = float(np.clip((turn_prob_raw - 0.15) / 0.35, 0.0, 1.0))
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
  )
  return turn_plan_weight, blendful_active


class TestModeldTurnPlanBlend:
  def test_straight_driving_uses_pure_action_head(self):
    v_ego = 8.0
    out = _make_model_output(v_ego=v_ego, action_curv=0.002, plan_curv=0.050, turn_left_prob=0.05)
    weight, _ = _compute_modeld_gates(
      out, early_e2e_nav=True, v_ego=v_ego, lat_active=True,
      desire=log.Desire.none, lc_state=log.LaneChangeState.off,
    )
    assert weight == 0.0
    prev = log.ModelDataV2.Action.new_message(desiredCurvature=0.002)
    act = get_action_from_model(out, prev, lat_action_t=0.3, long_action_t=0.3, v_ego=v_ego, turn_plan_weight=weight)
    assert act.desiredCurvature == pytest.approx(0.002, abs=1e-5)

  def test_low_speed_turn_blends_to_full_plan_curvature(self):
    """Springbok 90-deg turn understeer: action=0.005 vs plan=0.055 at 5 m/s."""
    v_ego = 5.0
    action_k = 0.005
    plan_k = 0.055
    out = _make_model_output(v_ego=v_ego, action_curv=action_k, plan_curv=plan_k, turn_left_prob=0.65)
    weight, _ = _compute_modeld_gates(
      out, early_e2e_nav=True, v_ego=v_ego, lat_active=True,
      desire=log.Desire.turnLeft, lc_state=log.LaneChangeState.off,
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
      prev = get_action_from_model(out, prev, lat_action_t=0.3, long_action_t=0.3, v_ego=v_ego, turn_plan_weight=weight)
    assert prev.desiredCurvature == pytest.approx(expected_plan_k, rel=0.02)
    assert prev.desiredCurvature > action_k * 8.0

  def test_mid_ramp_linear_blend_and_speed_gate(self):
    # At turn_prob_raw = 0.325 -> exact 0.5 weight
    v_low = 6.0
    out_mid = _make_model_output(v_ego=v_low, action_curv=0.01, plan_curv=0.05, turn_right_prob=0.325)
    w_mid, _ = _compute_modeld_gates(
      out_mid, early_e2e_nav=True, v_ego=v_low, lat_active=True,
      desire=log.Desire.turnRight, lc_state=log.LaneChangeState.off,
    )
    assert w_mid == pytest.approx(0.5, abs=1e-6)

    prev = log.ModelDataV2.Action.new_message(desiredCurvature=0.03)
    act = get_action_from_model(out_mid, prev, lat_action_t=0.3, long_action_t=0.3, v_ego=v_low, turn_plan_weight=w_mid)
    assert act.desiredCurvature == pytest.approx(0.03, abs=0.002)

    # Above NAV_TURN_MAX_SPEED (25 mph) -> weight MUST be 0.0 even if turn_prob_raw is high
    v_high = 35.0 * CV.MPH_TO_MS
    out_hi = _make_model_output(v_ego=v_high, action_curv=0.001, plan_curv=0.03, turn_left_prob=0.80)
    w_hi, _ = _compute_modeld_gates(
      out_hi, early_e2e_nav=True, v_ego=v_high, lat_active=True,
      desire=log.Desire.turnLeft, lc_state=log.LaneChangeState.off,
    )
    assert w_hi == 0.0

    # With early_e2e_nav disabled -> weight MUST be 0.0
    w_off, _ = _compute_modeld_gates(
      out_mid, early_e2e_nav=False, v_ego=v_low, lat_active=True,
      desire=log.Desire.turnRight, lc_state=log.LaneChangeState.off,
    )
    assert w_off == 0.0


class TestModeldTurnAndBlendfulInteraction:
  def test_blendful_centers_on_highway_then_yields_during_turn_and_lane_change(self):
    bf = Blendful(BlendfulConfig())
    v_hwy = 20.0
    # 1. Straight highway with car offset 0.35m from lane center -> Blendful applies centering pull
    out_hwy = _make_model_output(v_ego=v_hwy, action_curv=0.0, plan_curv=0.0, lane_offset=0.35)
    prev = log.ModelDataV2.Action.new_message(desiredCurvature=0.0)
    for _ in range(int(3.0 / DT_MDL)):
      w, bf_active = _compute_modeld_gates(
        out_hwy, early_e2e_nav=True, v_ego=v_hwy, lat_active=True,
        desire=log.Desire.none, lc_state=log.LaneChangeState.off,
      )
      assert w == 0.0 and bf_active is True
      prev = get_action_from_model(
        out_hwy, prev, 0.3, 0.3, v_hwy,
        partial(bf.update, out_hwy, v_hwy, bf_active, enabled=True),
        turn_plan_weight=w,
      )
    assert abs(prev.desiredCurvature) > 1e-4, "Blendful should pull toward lane center on straight highway"

    # 2. Enter a 90-deg left turn (v=6 m/s, turn_prob=0.6, lane lines offset opposite way):
    #    blendful_active MUST drop False so Blendful decays to 0 and never fights plan curvature!
    v_turn = 6.0
    plan_k = 0.06
    out_turn = _make_model_output(
      v_ego=v_turn, action_curv=0.005, plan_curv=plan_k, lane_offset=-0.45, turn_left_prob=0.60,
    )
    last_bf_delta = None
    for _ in range(int(2.5 / DT_MDL)):
      w, bf_active = _compute_modeld_gates(
        out_turn, early_e2e_nav=True, v_ego=v_turn, lat_active=True,
        desire=log.Desire.turnLeft, lc_state=log.LaneChangeState.off,
      )
      assert w == pytest.approx(1.0)
      assert bf_active is False

      def _wrapped_bf(k: float) -> float:
        nonlocal last_bf_delta
        last_bf_delta = bf.update(out_turn, v_turn, bf_active, k, enabled=True)
        return last_bf_delta

      prev = get_action_from_model(out_turn, prev, 0.3, 0.3, v_turn, _wrapped_bf, turn_plan_weight=w)

    assert last_bf_delta == pytest.approx(0.0, abs=1e-6), f"Blendful leaked {last_bf_delta} during 90-deg turn"
    assert prev.desiredCurvature == pytest.approx(plan_k, rel=0.05)

    # 3. Lane change active (lane_change_state != off or lc_prob >= 0.25) also gates Blendful off
    out_lc = _make_model_output(v_ego=v_hwy, action_curv=0.0, plan_curv=0.0, lane_offset=0.4, lc_right_prob=0.35)
    w_lc, bf_lc = _compute_modeld_gates(
      out_lc, early_e2e_nav=True, v_ego=v_hwy, lat_active=True,
      desire=log.Desire.laneChangeRight, lc_state=log.LaneChangeState.laneChangeStarting,
    )
    assert w_lc == 0.0 and bf_lc is False
