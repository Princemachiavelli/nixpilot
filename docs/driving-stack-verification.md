# Post-Model Python Driving Stack: Verification & Mutation Testing Analysis

## 1. Incident Root Cause Case Study (`0000006e` seg 33, `fid=39903`)

On a highway drive (`0000006e--f4304e08fc`, ~70 mph), openpilot remained visibly engaged (`MADS` green) while failing to steer and drifting continuously right for 17+ minutes (segments 33–50):

1. **Trigger (1-in-40,000 Adreno 630 compute race):** On a single frame (`seg 33, fid=39903, t=33777.368`), `driving_fused_1344x760` emitted one corrupted GPU output (`pos_x10=-194.8`, `ll1=-68.6`, `ll2=-108.9`, `acc=+2.96`, `desiredCurvature=NaN`) due to `ops_qcom.py` having stripped per-dispatch `CP_WAIT_FOR_IDLE` and `qcom_cache_flush` (`CACHE_FLUSH_TS`) while `modeld` (`prio=0`) and `dmonitoringmodeld` (`prio=2`) ran concurrently. Both road cameras were normal, and the neural network recovered on the very next frame (`fid=39904`).
2. **Permanent `NaN` latch:** `Blendful.smooth` and `Blendful.curvature` had no finiteness guards. Even across disengages (`fading=True`), `self.smooth + (0.0 - self.smooth) * alpha` remained `NaN` forever, adding `NaN` to every subsequent `modelV2.action.desiredCurvature`.
3. **Unsafe actuator fallback:** `controlsd.py` caught `actuators.steeringAngleDeg not finite` and clamped raw `steeringAngleDeg` to `0.0°`. Because the 2023 Subaru Ascent's straight-ahead `angleOffsetDeg` is `+1.8°` to `+2.1°` left, commanding raw `0.0°` while `CC.latActive=True` steered continuously **~2° right**.

---

## 2. Complete Anatomy of the Post-Model Python Driving Stack

```mermaid
flowchart LR
    M["1. modeld.py\n(ModelState, get_action_from_model,\nturn blend, wide approach)"] --> BF["2. blendful.py\n(Blendful IIR + lane width)"]
    M --> DH["3. desire_helper.py\n(Nav turns, lane changes,\nopposite-curve guard)"]
    M --> PL["4. plannerd / radard\n(LongitudinalPlanner, CurveSpeed,\nAccelBoost, ACADOS MPC)"]
    LOC["5. locationd\n(paramsd, lagd,\ncalibrationd)"] --> CTRL["7. controlsd.py\n(MADS FSM, clip_curvature,\nLatControlAngle, LongControl)"]
    BF --> CTRL
    DH --> M
    PL --> CTRL
    DM["6. dmonitoringd &\nselfdrived / car_events\n(10Hz DM, MADS enable,\ncommIssue / mismatch)"] --> CTRL
    CTRL --> CC["8. card.py & Subaru CarController\n(angle_filter, +/-198 deg cap,\napply_steer_angle_limits_vm)"]
    CC --> PANDA["Compiled C Panda Safety\n(opendbc/safety/modes/subaru.h\n0x124 / 0x3C4 / SNG TX checks)"]
```

### Stage-by-Stage Statefulness & Failure-Mode Audit

| Stage | Modules | Key Stateful Elements & Safety Invariants | Audited Failure Modes |
|---|---|---|---|
| **1. Model Post-Processing** | `selfdrive/modeld/modeld.py`, `parse_model_outputs.py` | Recurrent `state_pairs`, 5-slot `_img_ring`, `prev_action`, plan-vs-action turn blend, wide right-turn approach bias | Non-finite GPU output must never swap into `state_pairs` or reach `modelV2.action`; transient glitches (1–2 frames) hold last valid output, persistent glitches (≥3) reset/raise. |
| **2. Lane-Center Blending (`Blendful`)** | `selfdrive/modeld/blendful.py` | `FirstOrderFilter`s (`lane_width`, `line_gone`, `line_probs`, `line_probs_slow`, `usual_offset`), `smooth` IIR, rate-limited `curvature`, `going_around`, `trust` | Any `NaN`/`Inf` in `model_curvature`, `lane_lines`, `stds`, `probs`, or `plan` previously latched `smooth`/`curvature` permanently. Must reset to `0.0` and recover on the next valid frame. |
| **3. Maneuver FSM (`DesireHelper`)** | `selfdrive/controls/lib/desire_helper.py` | `lane_change_state`, `lane_change_timer`, nav turn/keep classification, opposite-curve `18°`/`25°` guards, turn-executed timers | Wrong sign/boundary or stale nav distance can emit a lane-change desire fighting a sharp curve or re-pulse a completed turn. |
| **4. Longitudinal Planning & Radar** | `selfdrive/controls/plannerd.py`, `longitudinal_planner.py`, `curve_speed.py`, `accel_boost.py`, `radard.py` | `v_desired_filter` (`FirstOrderFilter`), `a_cruise`, `output_a_target`, `CurveSpeed`, `AccelBoost`, `radard` `aLeadTau`/`lead_prob_filters`, MPC | Non-finite `modelV2.action.desiredAcceleration` or `curve_speed` output can poison `min(candidates)`, `output_a_target`, and `v_desired_filter.x` until full disengage. |
| **5. Vehicle & Calibration Estimators** | `selfdrive/locationd/paramsd.py`, `lagd.py`, `calibrationd.py`, `locationd.py` | Online EKF for `angleOffsetDeg`, `steerRatio`, `stiffnessFactor`, `roll`, `lateralDelay`, `extrinsicsCalibration` | Corrupted `roll` or `angleOffsetDeg` feeds directly into `clip_curvature` and `LatControlAngle`. |
| **6. Driver Monitoring & Engagement** | `selfdrive/monitoring/dmonitoringd.py`, `policy.py`, `selfdrive/selfdrived/selfdrived.py`, `car/car_events.py` | 10 Hz `DriverMonitoring`, MADS `pcmEnable`/`pcmDisable`, `commIssue`/`controlsMismatch` counters | Timing/frequency mismatches (`sm.update` timeout vs 10 Hz `driverStateV2`), missing disable blockers, or `mismatch_counter` regressions. |
| **7. Controls Loop (`controlsd`)** | `selfdrive/controls/controlsd.py`, `drive_helpers.py`, `latcontrol_angle.py`, `longcontrol.py`, `common/filter_simple.py` | `self.desired_curvature`, MADS pause/resume/override/EPS-stall FSM, low-speed lat-accel taper (`3.45`/`3.55 m/s²`), `LatControlAngle`, `LongControl` PID | (1) `clip_curvature` latched `NaN` in `self.desired_curvature` across disengages when `prev_curvature`/`roll` was non-finite; (2) `controlsd` zeroed non-finite `steeringAngleDeg` to raw `0.0°` instead of holding `CS.steeringAngleDeg` + dropping `latActive`; (3) `FirstOrderFilter` and `LongControl.pid.i` lacked finiteness guards. |
| **8. Car Controller → Panda C Safety** | `selfdrive/car/card.py`, `opendbc/car/subaru/{carcontroller,carstate,interface,subarucan}.py` → `opendbc/safety/modes/subaru.h` | `angle_filter` (`FirstOrderFilter`), `apply_angle_last`, `±198°` Ascent EPS cap, `apply_steer_angle_limits_vm`, `0x124`/`0x3C4`/SNG packing | Unchecked non-finite input into `angle_filter`/`apply_angle_last` latches `NaN`; any divergence from `subaru.h` causes Panda `safetyTxBlocked` and EPS `Steer_Error_1`. |

---

## 3. Four-Layer Offline Verification & Mutation Architecture

All layers run deterministically inside Nix (`flake/checks.nix`) with zero cloud or vehicle hardware dependencies:

### Layer 1 — Adversarial Fault-Injection & Stateful Property Testing (`hypothesis`)

- **File:** `tests/host/test_driving_stack_properties.py`
- **Nix check:** `nix build .#checks.x86_64-linux.driving-stack-properties-test`
- Uses `hypothesis` property tests and `RuleBasedStateMachine` across `FirstOrderFilter`, `Blendful`, `get_action_from_model`, `clip_curvature`, `DesireHelper`, `LatControlAngle`, `LongControl`, `LongitudinalPlanner`, `Controls` (MADS + finite fallback), and `Subaru CarController`.
- Enforces four universal invariants under injected `NaN`, `±Inf`, extreme spikes (`±1e6`), `vEgo=0`, and random disengage/re-engage sequences:
  1. **No non-finite escape** in any published curvature, acceleration, or steering angle.
  2. **1–2 tick recovery** (zero permanent latches across `FirstOrderFilter`, `Blendful`, `controlsd.desired_curvature`, `LongControl.pid`, `LongitudinalPlanner`, and `CarController.angle_filter`).
  3. **Safe fallback** for angle steering (`CS.steeringAngleDeg` + `latActive=False`, never raw `0.0°`).
  4. **Hard physical & Panda bounds** (`|angle| ≤ 198.0°`, `accel ∈ [ACCEL_MIN, ACCEL_MAX]`, zero `libsafety` TX violations).

### Layer 2 — Targeted Control-Stack AST Mutation Testing

- **File:** `tests/host/mutate_driving_stack.py`
- **Nix check:** `nix build .#checks.x86_64-linux.driving-stack-mutation-test`
- Lightweight, deterministic Python `ast`-based mutator running in parallel against the driving-stack pytest suite with high-signal control-system mutation operators:
  - Arithmetic & sign flips (`+`↔`-`, unary `-x`↔`x`)
  - Comparison boundary flips (`<`↔`<=`, `>`↔`>=`, `==`↔`!=`)
  - Guard & boolean logic mutations (`and`↔`or`, removing `not`, forcing `isfinite` guards off)
  - Numeric safety-threshold perturbations (`198.0`, `3.45`, `3.55`, `18.0`, `25.0`, etc.)
- Enforces minimum per-module mutation kill rates and prints any surviving mutants so untested safety branches are immediately visible.

### Layer 3 — Full-Chain Fault Replay into Real Compiled Panda C Safety (`libsafety`)

- **File:** `tests/host/test_driving_stack_properties.py` (`TestRoute0000006eFid39903Replay`) alongside `tests/host/test_ascent_route_replay.py` and `tests/sim-container/lateral_maneuvers_closed_loop.py`.
- Replays the exact `0000006e` seg 33 `fid=39901..39913` highway trace (including the `fid=39903` single-frame GPU corruption at `+2.05°` `angleOffsetDeg`) through `get_action_from_model` + `Blendful` → `Controls.state_control()` → `Subaru CarController` → real compiled C `libsafety` (`SafetyModel.subaru`, `GEN2 | LKAS_ANGLE | ASCENT_LKAS_ALERT | SNG`), asserting zero `NaN`, zero `0.0°` raw right-yank, and zero Panda TX blocks.

### Layer 4 — Exhaustive Symbolic / SMT Safety-Envelope Proofs (`z3-solver`)

- **File:** `tests/host/test_driving_stack_smt.py`
- **Nix check:** `nix build .#checks.x86_64-linux.driving-stack-smt-test`
- Exhaustively proves universal algebraic & FSM invariants over continuous real domains (rather than sampling):
  1. `drive_helpers.clip_curvature` low-speed lateral accel taper (`3.45` / `3.55 m/s²`) stays strictly inside Panda's `ISO + 0.06g` (`3.59 m/s²`) ceiling for all `v_ego ∈ [1.0, 50.0]` and `roll ∈ [-0.15, 0.15]`, and never tightens stock `3.0 + g*roll` bounds.
  2. `Subaru CarController` active (`req=1`) angle command satisfies `|angle| ≤ 198.0° < 200.0°` for all real steering states.
  3. MADS pause/resume FSM requires ≥ 50 frames (`0.50 s > 0.144 s` Panda `min_valid_request_rt_interval`) after any override/stall latch and cannot resume while `steeringPressed`, `|angle| ≥ 60°`, or `|rate| ≥ 40°/s`.
