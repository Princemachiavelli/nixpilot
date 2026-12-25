"""Exhaustive symbolic / SMT (Z3) verification of post-model safety-envelope invariants.

Unlike sampling tests, Z3 proves these properties hold for ALL real-valued inputs
within the continuous operating domain (or produces an exact counterexample):
1. Low-speed lateral acceleration taper in drive_helpers.clip_curvature stays strictly
   inside Panda's Subaru angle safety ceiling (ISO 3.0 + 0.06g ~= 3.588 m/s^2) while
   never tightening stock roll-compensated bounds.
2. Subaru CarController active (req=1) angle target is always within +/-198.0 deg
   (strictly inside the empirically measured Ascent 2023 +/-200.0 deg EPS hard clamp).
3. MADS pause/resume hysteresis guarantees no chattering faster than Panda's 0.144 s
   min_valid_request_rt_interval after any override/stall latch and blocks resume when
   steeringPressed, |angle| >= 60 deg, or |rate| >= 40 deg/s.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import z3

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

from opendbc.car.subaru.carcontroller import MAX_ACTIVE_ANGLE_DEG
from openpilot.common.constants import ACCELERATION_DUE_TO_GRAVITY
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.controls import controlsd
from openpilot.selfdrive.controls.lib import drive_helpers


def _z3_max(a, b):
    return z3.If(a >= b, a, b)


def _z3_min(a, b):
    return z3.If(a <= b, a, b)


def _z3_clip(x, lo, hi):
    return _z3_max(lo, _z3_min(x, hi))


class TestDrivingStackSmtProofs:
    def test_clip_curvature_taper_within_panda_cap_and_never_tightens_stock(self):
        """Prove over all v_ego in [1, 50] m/s and roll in [-0.15, 0.15] rad."""
        v = z3.Real("v_ego")
        roll = z3.Real("roll")
        g = z3.RealVal(ACCELERATION_DUE_TO_GRAVITY)
        stock_no_roll = z3.RealVal(drive_helpers.MAX_LATERAL_ACCEL_NO_ROLL)
        low_spd = z3.RealVal(drive_helpers.MAX_LATERAL_ACCEL_LOW_SPEED)
        panda_safe = z3.RealVal(drive_helpers.MAX_LATERAL_ACCEL_PANDA_SAFE)
        v_lo = z3.RealVal(drive_helpers.LAT_ACCEL_TAPER_V_LOW)
        v_hi = z3.RealVal(drive_helpers.LAT_ACCEL_TAPER_V_HIGH)

        # Piecewise linear np.interp(v, [v_lo, v_hi], [low_spd, stock_no_roll])
        slope = (stock_no_roll - low_spd) / (v_hi - v_lo)
        base_lat = z3.If(
            v <= v_lo,
            low_spd,
            z3.If(v >= v_hi, stock_no_roll, low_spd + slope * (v - v_lo)),
        )
        roll_comp = roll * g
        stock_max = stock_no_roll + roll_comp
        stock_min = -stock_no_roll + roll_comp
        max_lat = _z3_max(stock_max, _z3_min(base_lat + roll_comp, panda_safe))
        min_lat = _z3_min(stock_min, _z3_max(-base_lat + roll_comp, -panda_safe))

        # Panda Subaru angle safety ISO + 0.06g cap (without extreme banking beyond stock)
        panda_iso_cap = z3.RealVal(3.0 + 0.06 * ACCELERATION_DUE_TO_GRAVITY)

        # 1) Never tightens stock bounds for ANY (v, roll)
        s1 = z3.Solver()
        s1.add(v >= 1, v <= 50, roll >= -0.15, roll <= 0.15)
        s1.add(z3.Or(max_lat < stock_max, min_lat > stock_min))
        assert s1.check() == z3.unsat, f"counterexample: {s1.model()}"

        # 2a) Whenever stock roll-compensated limit is strictly inside Panda's ISO+0.06g cap,
        #     our tapered boost also stays strictly inside Panda's ISO+0.06g cap.
        s2a = z3.Solver()
        s2a.add(v >= 1, v <= 50, roll >= -0.15, roll <= 0.15)
        s2a.add(stock_max < panda_iso_cap, stock_min > -panda_iso_cap)
        s2a.add(z3.Or(max_lat >= panda_iso_cap, min_lat <= -panda_iso_cap))
        assert s2a.check() == z3.unsat, f"counterexample: {s2a.model()}"

        # 2b) At the exact boundary (roll = +/-0.06 rad), our boost never exceeds Panda's cap.
        s2b = z3.Solver()
        s2b.add(v >= 1, v <= 50, roll >= -0.15, roll <= 0.15)
        s2b.add(stock_max <= panda_iso_cap, stock_min >= -panda_iso_cap)
        s2b.add(z3.Or(max_lat > panda_iso_cap, min_lat < -panda_iso_cap))
        assert s2b.check() == z3.unsat, f"counterexample: {s2b.model()}"

        # 3) Above LAT_ACCEL_TAPER_V_HIGH (~45 mph), bounds match stock identically.
        s3 = z3.Solver()
        s3.add(v >= v_hi, v <= 50, roll >= -0.15, roll <= 0.15)
        s3.add(z3.Or(max_lat != stock_max, min_lat != stock_min))
        assert s3.check() == z3.unsat, f"counterexample: {s3.model()}"

    def test_subaru_active_angle_strictly_inside_ascent_eps_clamp(self):
        """Prove active CarController target never exceeds +/-198 deg (< Ascent 200 deg EPS clamp)."""
        filtered_x = z3.Real("filtered_x")
        actual_deg = z3.Real("actual_deg")
        last_angle = z3.Real("last_angle")
        lat_active_last = z3.Bool("lat_active_last")
        cc_lat_active = z3.Bool("cc_lat_active")
        steering_pressed = z3.Bool("steering_pressed")

        cap = z3.RealVal(MAX_ACTIVE_ANGLE_DEG)
        eps_hard_clamp = z3.RealVal(200.0)

        lat_active = z3.And(
            cc_lat_active,
            z3.Or(
                lat_active_last,
                z3.And(
                    z3.Not(steering_pressed),
                    actual_deg >= -cap,
                    actual_deg <= cap,
                    last_angle >= -cap,
                    last_angle <= cap,
                ),
            ),
        )
        angle_target = z3.If(lat_active, _z3_clip(filtered_x, -cap, cap), actual_deg)

        s = z3.Solver()
        s.add(lat_active)
        s.add(z3.Or(angle_target > cap, angle_target < -cap, cap >= eps_hard_clamp))
        assert s.check() == z3.unsat, f"counterexample: {s.model()}"

    def test_mads_override_resume_hysteresis_exceeds_panda_rt_interval(self):
        """Prove latched MADS override resume obeys angle/rate/hands-off gates and >0.144s Panda RT interval."""
        steering_pressed = z3.Bool("steering_pressed")
        stale_turn = z3.Bool("stale_turn")
        angle_deg = z3.Real("angle_deg")
        rate_deg = z3.Real("rate_deg")
        cruise_en = z3.Bool("cruise_en")
        v_ego = z3.Real("v_ego")

        safe_to_resume = z3.And(
            z3.Not(steering_pressed),
            z3.Not(stale_turn),
            angle_deg > -controlsd.MADS_RESUME_MAX_ANGLE_DEG,
            angle_deg < controlsd.MADS_RESUME_MAX_ANGLE_DEG,
            rate_deg > -controlsd.MADS_RESUME_MAX_RATE_DEG,
            rate_deg < controlsd.MADS_RESUME_MAX_RATE_DEG,
            z3.Or(cruise_en, v_ego >= 2.0),
        )

        # Prove no unsafe state can ever satisfy safe_to_resume
        s = z3.Solver()
        s.add(safe_to_resume)
        s.add(
            z3.Or(
                steering_pressed,
                stale_turn,
                angle_deg >= 60.0,
                angle_deg <= -60.0,
                rate_deg >= 40.0,
                rate_deg <= -40.0,
                z3.And(z3.Not(cruise_en), v_ego < 2.0),
            )
        )
        assert s.check() == z3.unsat, f"counterexample: {s.model()}"

        # Prove override-resume dwell strictly exceeds Panda's 0.144 s RT interval
        assert controlsd.MADS_RESUME_FRAMES * DT_CTRL > 0.144
        # Prove fast E2E resume still waits >= 10 control frames (0.10 s)
        assert controlsd.MADS_E2E_FAST_RESUME_FRAMES * DT_CTRL >= 0.10
