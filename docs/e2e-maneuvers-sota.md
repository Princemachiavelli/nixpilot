# State of the Art: openpilot E2E Maneuvers, EPS Angle Limits, Turn Tuning & Validation

> **Scope:** Comprehensive technical survey of upstream `commaai/openpilot` (1.0 / Springbok / Scarab / Chestnut), major community forks (**CarrotPilot**, **sunnypilot**, **FrogPilot**, **StarPilot**, **Blendful / NNFF**), OEM angle-steering EPS hardware limits in `opendbc`, direct gap analysis against the `nixpilot` Subaru Ascent 2023 stack, and upstream vs. local simulation/VM/HIL validation pipelines.
>
> For the dedicated deep-dive into the Subaru `LKAS_ANGLE` `±200.00°` EPS firmware ceiling, cross-model evidence, 15,000-frame stock `0x124` raw-byte audit, and speed-vs-angle curve, see [`EPS_ANGLE_LIMIT.md`](../patchsets/vehicles/ascent-2023/EPS_ANGLE_LIMIT.md).

---

## 1. Executive Summary

End-to-end (E2E) lateral & longitudinal maneuvers in the openpilot ecosystem sit at an inflection point in late 2026:

1. **Upstream (`commaai/openpilot` 1.0)** unified lateral + longitudinal planning under a single end-to-end action policy (`Springbok` on Chestnut desktop-class GPU; distilled `Scarab` on comma 3X/four), post-trained via Reinforcement Learning inside a learned **World Model** simulator. However, upstream still **does not ship automated 90° intersection turning** on `navInstruction` alone—navigation remains conservative and relies on visual path/policy cues rather than aggressive turn-by-turn desire orchestration.
2. **Community forks** fill the urban-maneuver gap along three distinct axes:
   - **CarrotPilot (ATC — Auto Turn Control):** Most aggressive community turn automation (`nav`/Android `CarrotMan` → `desire_helper` turn injection, automated blinkers, speed profiling, mid-turn hold logic).
   - **sunnypilot & FrogPilot:** Best-in-class speed & human-handoff ergonomics (**MADS / Always-On Lateral**, **M-TSC / V-TSC** turn speed control, **NNLC** neural lateral torque control, **Conditional Experimental Mode**).
   - **The `nixpilot` Early-E2E stack:** Already **ahead of most forks on angle-steering safety and turn curvature execution** (plan-vs-action curvature blending, `±198°` empirical EPS hardware cap, adaptive turn `angle_filter`, `navd` LTE resilience, lane-prep guidance, closed-loop 2D lateral maneuver testing, and full Renode + QEMU + Nix CI), with three key milestones identified and tracked:
     1. **Implemented:** Fixed upstream `LatControlAngle` Subaru saturation alerts by adding `"subaru"` to `use_steer_limited_by_safety` (`patchsets/vehicles/ascent-2023/openpilot/0002-Subaru-LatControlAngle-use-safety-limited-saturation.patch`).
     2. **Implemented:** Added a **closed-loop 2D lateral maneuver simulation suite** (`tests/sim-container/lateral_maneuvers_closed_loop.py`, wired into `flake/checks.nix` as `lateral-maneuvers-test`) against an empirical 2023 Ascent `±200°` EPS plant—something upstream does not ship in open-source CI.
     3. **Remaining:** Bridging **turn speed control (V-TSC / M-TSC)**, which currently requires manual braking under stock EyeSight ACC until `0x22B` brake SecOC is solved for `subaru-gen2-long`.

---

## 2. E2E Maneuvers: Upstream & Fork State of the Art

### 2.1 How the Driving Model Consumes Maneuver Intent

All modern openpilot driving models (0.9.6 "Los Angeles" → 1.0 `Springbok` / `Scarab`) share the same core lateral interface in `modeld.py`:

```mermaid
flowchart LR
  Nav["navd / CarrotMan / Blinker"] --> DH["DesireHelper<br/>(20 Hz state machine)"]
  DH -->|"desire_pulse (8-hot)"| Model["Driving Policy NN<br/>(Springbok / Scarab)"]
  Cam["Wide + Narrow Cameras"] --> Model
  Delay["lat_action_t / long_action_t"] --> Model
  Model -->|"action head (direct κ)"| Blend["Action/Plan Curvature<br/>+ Blendful (opt.)"]
  Model -->|"plan head (33-pt traj)"| Blend
  Blend -->|"desiredCurvature"| Ctrl["LatControlAngle / Torque<br/>+ ISO 11270 clip"]
  Ctrl --> CarCtrl["CarController<br/>(angle_filter + VM limits)"]
  CarCtrl -->|"CAN TX"| Panda["Panda Safety C<br/>(ASIL-style bounds)"]
  Panda --> EPS["OEM EPS Rack"]
```

- **`desire_pulse` (8-class vector):** `none`, `turnLeft`, `turnRight`, `laneChangeLeft`, `laneChangeRight`, `keepLeft`, `keepRight`, `split`. It acts as a **rising-edge / sustained prompt** to bias the recurrent/temporal driving policy.
- **`action` head vs. `plan` head:** Starting in 0.9.6, comma bypassed classical MPC (`lateral_planner`) so the policy predicts `desiredCurvature` directly (`action[0,0] / max(2.5, v_ego)^2`) at lookahead `lat_action_t = lateralDelay + LAT_SMOOTH_SECONDS + 1.5 * DT_MDL`.
  - **Known failure mode (90° turns):** On low-speed 90° turns (`< 25 mph`), `Springbok`'s direct `action` head severely under-steers (`3×–25×` weaker curvature than its own `plan` trajectory head). Upstream has not yet solved this in `modeld.py`; our [`0002-Early-E2E-modeld-turn-plan-curvature-blending-and-wi.patch`](../patchsets/features/early-e2e/openpilot/0002-Early-E2E-modeld-turn-plan-curvature-blending-and-wi.patch) blends `action` → `get_curvature_from_plan()` as `turn_prob` ramps across `0.15..0.50`.
- **Feedback loop stability:** Feeding previous predicted curvature back into the model + `smooth_value(..., LAT_SMOOTH_SECONDS)` eliminates high-speed jitter, but adds phase lag at low-speed corner entry if compounded with a slow `CarController` `angle_filter`.

### 2.2 Ecosystem Feature Comparison Matrix

| Capability | Upstream `openpilot` 1.0 | **CarrotPilot** (ATC) | **sunnypilot** | **FrogPilot** | **`nixpilot` (Ascent 2023)** |
| --- | --- | --- | --- | --- | --- |
| **Nav-driven 90° turns** | No (only highway forks/exits historically via `navmodeld`) | **Yes (ATC)** — full Mapbox/TMAP/Waze turn injection + auto-blinker | Limited / community PRs (`modeld_v2` stale turn desire clear) | Partial (Conditional Experimental + Mapbox/OSM nav) | **Yes** — `navInstruction` → `turnLeft`/`turnRight`/`keepL`/`keepR` with blinker confirm toggle (`0002`–`0008`) |
| **Manual (non-nav) blinker turns** | No (lane change `≥ 20 mph` only) | Yes (blinker + low-speed turn desire) | No (uses Blinker Pause Lateral instead) | Conditional / toggles | **Yes** — symmetric `< 15 mph` turn, `15–20 mph` deadband, `≥ 20 mph` lane change (`0008`) |
| **Action vs. Plan curvature fix on 90° turns** | No (uses `action` head only) | Custom curvature / turn-boost tuning | No (relies on NNLC for torque cars) | Model selector (older plan-based models) | **Yes** — smooth blend `action → plan` (`turn_prob` 0.15–0.50, `≤ 25 mph`) (`0007`) |
| **Always-On Lateral / MADS during turns** | No (brake disengages lateral) | Yes (MADS-style decoupled lateral) | **Yes (MADS)** — industry reference | **Yes (Always On Lateral / AOL)** | **Yes** — custom MADS with opposing/assist/EPS-stall pause guards (`0005`, `subaru-gen2-mads`) |
| **Turn Speed Control (V-TSC / M-TSC)** | E2E "autospeed" (when OP long active) | **Yes** (`TurnSpeedControlMode` + curve speed) | **Yes (V-TSC + M-TSC)** | **Yes (VTCS + MTCS)** | **Offline `mapd` M-TSC wired**, but **inactive under stock EyeSight ACC** (needs `subaru-gen2-long` + `0x22B` brake SecOC) |
| **Lane-prep / multi-lane exit guidance** | None | Map-driven lane guidance + ATC auto lane change | Map speed / alerts only | Speed/curve UI | **Yes** — Mapbox banner `lanes` + vision road-edge advisory (`MOVE L/R` + single chime, `0004`, `0006`) |
| **External Nav Bridge** | comma Connect / Prime | **CarrotMan** (Android WebSocket, TMAP/Naver/Amap/Waze) | OSM / Mapbox UI | Mapbox + OSM | **Yes** — Tailscale/LAN HTTP bridge + companion PWA ([`pkgs/nixpilot-nav-bridge/nav_bridge.py`](../pkgs/nixpilot-nav-bridge/nav_bridge.py)) |
| **Lane-center offset / blending** | Pure E2E (`action` head) | Custom lane-offset params | Dynamic Lane Profile (laneless vs laned) | Custom offsets | **Yes** — `Blendful` lane-center curvature blending, cleanly gated off during turns/LCs |
| **LTE Dropout Nav Resilience** | Poor (`navd.py` calls `clear_route()` on `RequestException`) | Cached local nav via CarrotMan | Same as upstream `navd` | Local OSM + Mapbox | **Fixed in `0008`** — preserves active route on `RequestException` + forward step-snap |

---

## 3. EPS Angle Limits & Steering Hardware Across OEMs

Angle-steering cars bypass torque-PID tuning (the OEM EPS rack closes the inner angle loop), making them far cleaner at highway speeds—but **hard OEM EPS angle/rate firmware ceilings** become the primary bottleneck for 90° urban turns.

### 3.1 Exact `opendbc` Angle/Curvature Limits by OEM

Extracted directly from `opendbc/safety/modes/*.h`, `opendbc/car/*/values.py`, and community Subaru ports (`ISO_LATERAL_ACCEL = 3.0 m/s²`, `MAX_LATERAL_ACCEL = 3.6 m/s²`, `MAX_LATERAL_JERK = 3.6 m/s³`):

| OEM / Platform | Control Interface | Safety `max_angle` / `CURVATURE_MAX` | Max Rate Limit | Known OEM EPS Hardware Quirks & Urban 90° Turn Viability |
| --- | --- | --- | --- | --- |
| **Nissan** (ProPILOT) | Angle (`AngleSteeringLimits`) | **`±600°`** | `5°/frame` @ 0 m/s → `0.15°` @ 15 m/s | Very generous angle ceiling; uses `LKAS_MIN_TORQUE = 0.2` for clean driver override without faulting. |
| **BYD** (Atto 3, etc.) | Angle (`AngleSteeringLimitsVM`) | **`±390°`** | `5°/20ms` (`250°/s`) + VM jerk | Full 90° urban turns feasible within `390°` envelope. |
| **PSA / Stellantis** | Angle (`AngleSteeringLimits`) | **`±390°`** | `2.5°/frame` @ 0 m/s → `0.2°` @ 25 m/s | Moderate low-speed rate limit; `0.5 Nm` driver allowance. |
| **Tesla** (Model 3/Y) | Angle (`AngleSteeringLimitsVM`) | **`±360°`** | `5°/20ms` (`250°/s`, EPS faults at `12°/frame` standstill) | Upstream removed legacy angle-delta limit to prevent high-angle faults; `±360°` covers most urban turns. |
| **Subaru Gen2 `LKAS_ANGLE`** (Ascent 2023, Crosstrek 2025, Legacy 2025, Forester 2022–24) | Angle (`ES_LKAS_ANGLE` `0x124`, 50 Hz) | **Hardware hard-clamp `±200.0°`** (safe active cap **`±198°`**; Crosstrek `jacobwaller` **`±190°`**; Legacy **`±200°`**; upstream `#3946` lists `±450°` — see [`EPS_ANGLE_LIMIT.md`](../patchsets/vehicles/ascent-2023/EPS_ANGLE_LIMIT.md)) | `5°/20ms` (`250°/s`) + VM jerk | **Empirical sweep + cross-model audit proved:** Active LKAS travel hard-clamps at `±200.00°` and latches permanent `Steer_Error_1` past `200°` (`223–232°` moving / `280°` stationary on Ascent 2023; `~200°` on Crosstrek 2025; `210°` cutout on Legacy 2025). Wide arterial lefts (`130–160°`) and ramps (`150–185°`) fit cleanly; tight curb-radius rights (`330–410°`) physically exceed EPS travel. |
| **Ford** (Co-Pilot360 / Mach-E / Bronco Sport) | Curvature (`CurvatureSteeringLimits`) | **`±0.02 m⁻¹`** (`R_min = 50 m`) | Curvature rate `0.009 → 0.002 m⁻¹/s` | Curvature cap `0.02 m⁻¹` corresponds to `~45–60°` wheel angle—**cannot do 90° urban turns**; EPS enforces `CURVATURE_ERROR = 0.002` above 9 m/s. |
| **Toyota** (TSS 2.5 / LTA angle mode) | Angle (`AngleSteeringLimits`) | **`±94.95°`** (`1657` raw) | `0.3° → 0.15°/frame` (very slow) | EPS ignores commands `> 94.95°` and faults PCS; internal torque rate ceiling `~1500 units/s`. **Not viable for 90° turns** (highway curves only). |

> **Key takeaway for Subaru `LKAS_ANGLE`:** At `±200.0°` (`±198°` capped, `R_min ≈ 13.8–14.2 m` / `45–47 ft` on Ascent 2023 with `wb = 2.89 m`, `sr = 16.5`), Subaru sits right in the middle of the OEM spectrum—far more capable than Toyota LTA (`95°`) or Ford (`~55°`), fully capable of **arterial left turns (`130–160°`) and sweeping freeway ramps (`150–185°`)**, but **physically incapable of tight residential/curb-radius right turns (`330–410°`)** without driver assist past `198°`. Our 15,000-frame stock EyeSight raw-byte audit across 5 comma connect / CI routes confirms there is no hidden unlock/mode bit in `0x124`, `0x122`, or `0x121`.

---

## 4. Deep Dive: Turn Tuning & Open Community Problems

### 4.1 Five Active Bottlenecks Across the Ecosystem

1. **Direct `action` Head Understeer on 90° Turns:**
   - Modern comma models train heavily on highway/suburban lane-keeping with RL world-model rewards emphasizing comfort and low jerk. During a sharp `turnLeft`/`turnRight` desire at `< 20 mph`, the `action` head lags and under-predicts curvature relative to the `plan` trajectory head.
   - *Our fix (`0007`):* Blending `action` → `get_curvature_from_plan()` gated by `turn_prob_raw ∈ [0.15, 0.50]` and `v_ego ≤ 25 mph` eliminated the 3×–25× understeer without touching highway driving.
2. **Desire Pulse Timing vs. Early Corner-Cutting (1 Hz `navd` Quantization):**
   - `Springbok` begins bending its trajectory **immediately** upon seeing a `turnLeft`/`turnRight` desire pulse.
   - Because upstream `navd` runs at `1 Hz`, at `24 mph` (`10.7 m/s`) `maneuverDistance` jumps in `11–14 m` cliffs (`30 m → 17 m → 3 m`). Large static windows (`28–55 m`) fire `5` car lengths before the intersection (causing early corner-cutting on arterial turns in route `00000048`).
   - *Our fix (`0008`):* Tightened window (`15–32 m`, `1.6 s`) + 20 Hz velocity dead-reckoning between 1 Hz `navd` ticks (capped at `1.1 s`) + `NAV_TURN_PRELANE_SUPPRESS_DIST = 35 m` guard preventing 1-frame `laneChange` leaks before a turn.
3. **Low-Speed `angle_filter` Lag vs. Crawl-Speed Noise:**
   - Upstream Subaru `carcontroller.py` uses `rc = interp(vEgo, [5, 10, 20], [0.30, 0.10, 0.0])`. At `0.30 s` time constant, 90° turn entry lags by `~300 ms`.
   - Cutting `rc` too aggressively (`0.02 s`, tested in route `00000042`) allowed a single noisy crawl-speed plan dip (`-122° → -60°` at 3.5 mph) to cross actual wheel angle and **dump EPS motor torque** (`-1520 → -50`).
   - *Our fix (`0009` in `ascent-2023/opendbc/local`):* Demand-scaled `base_rc = [0.16, 0.08, 0.0]` × `turn_scale = [1.0, 0.65]` (`~0.104 s` during turns)—cuts lag ~3× while preventing crawl-speed torque dumps.
4. **Spurious `"turn exceeds limit"` Alert in Upstream `LatControlAngle`:**
   - In upstream `openpilot/selfdrive/controls/lib/latcontrol_angle.py`:

     ```python
     STEER_ANGLE_SATURATION_THRESHOLD = 2.5  # Degrees
     self.use_steer_limited_by_safety = CP.brand in ("tesla", "hyundai")
     ```

   - Because `"subaru"` was not in that tuple, `LatControlAngle` flagged saturation whenever `|angle_steers_des - steeringAngleDeg| > 2.5°`—which happens routinely during normal EPS motor tracking on sweeping curves and 90° turns (causing a false `('take control', 'turn exceeds limit')` alert during a smooth `+75°` turn with `err = -6.9°`).
   - *Our fix (`0009` in `early-e2e/openpilot`):* Added `"subaru"` to `use_steer_limited_by_safety`, so `"turn exceeds limit"` fires only when actually limited by safety or the `±198°` EPS ceiling.
5. **Turn Speed Control (Longitudinal Coupling):**
   - Smooth urban turns depend heavily on entering at `10–18 mph`. Forks with full openpilot longitudinal (CarrotPilot, sunnypilot M-TSC/V-TSC, FrogPilot MTCS/VTCS) automatically decelerate into intersections.
   - On our 2023 Ascent, we already have offline OSM `mapd` wired and proved openpilot acceleration works natively via `0x22C` + `DID 0x1530` ([`patchsets/vehicles/ascent-2023/CAN_FINDINGS.md`](../patchsets/vehicles/ascent-2023/CAN_FINDINGS.md)), leaving **only the `0x22B` hydraulic brake SecOC CMAC** as the blocker for automatic turn deceleration without stock EyeSight ACC.

---

## 5. Validation, Simulation & VM Testing: Upstream vs. `nixpilot`

### 5.1 How Upstream `commaai/openpilot` Validates Changes

Inspected directly from upstream `.github/workflows/tests.yaml`, `jenkins-pr-trigger.yaml`, `selfdrive/test/`, `tools/sim/`, and `opendbc/safety/tests/`:

| Validation Layer | Upstream `commaai/openpilot` Mechanism | What It Catches / Limitations |
| --- | --- | --- |
| **1. GitHub Actions SIL CI** (`tests.yaml`) | `unit_tests` (`tools/op.sh test`), `static_analysis` (`lint.sh`), `build_release` (stripped build), `build_mac`, `create_ui_report` (headless raylib UI diff). | Fast PR feedback (~2–15 min). Pure host Python/C++ unit tests; no real hardware or OS image. |
| **2. Deterministic Process Replay** (`selfdrive/test/process_replay/test_processes.py`) | Replays **17 OEM route segments** (Hyundai, Kia, Toyota ×3, Honda ×2, Chrysler, Ram, Subaru Outback, GM, Nissan, VW, Mazda, Ford, Rivian, Tesla) through `controlsd`, `card`, `locationd`, `calibrationd`, `selfdrived`, etc., diffing every cereal message against golden refs in `commaai/ci-artifacts` and posting `diff_report.json` on PRs. | **Gold standard for regression detection** across controls/planner/car layers. Open-loop (recorded `carState` & `modelV2`). |
| **3. `opendbc` Safety & Car Model Suite** (`opendbc/safety/tests`, `test_models.py`) | Compiles C `libsafety` into Python bindings, runs per-OEM safety tests + **mutation testing**, **MISRA-C** checks, and `test_models.py` across real car routes. | Guarantees panda safety invariants mathematically before flashing hardware. |
| **4. 1D Longitudinal Maneuvers** (`selfdrive/test/longitudinal_maneuvers/test_longitudinal.py`) | Closed-loop 1D longitudinal vehicle plant testing cruise, lead following, stop-and-go, cut-in, and emergency braking against `plannerd`/`longcontrol`. | **Longitudinal only** — upstream has **no `lateral_maneuvers` equivalent**. |
| **5. MetaDrive Closed-Loop Sim** (`tools/sim/tests/test_metadrive_bridge.py`) | Panda3D/MetaDrive 3D driving bridge feeding synthetic camera frames to `modeld` over `EGL_PLATFORM=surfaceless` (`llvmpipe`). | **Disabled in upstream CI** (`if: false # FIXME: Started to timeout recently` in `tests.yaml`, `@unittest.skip` in `test_sim_bridge.py`). Heavy, flaky on software GL. |
| **6. Jenkins HITL "Testing Closet"** (`jenkins-pr-trigger.yaml`, `test_onroad.py`, `model_replay.py`, `test_power_draw.py`) | Physical racks of comma 3X / four / Chestnut devices running on-device CPU budget (`MAX_TOTAL_CPU = 350%`), memory (`mem_usage.py`), power draw, and raw-video **`model_replay.py`** on real QCOM/Chestnut GPUs. | Catches real-time scheduling, thermal, GPU/DSP compilation, and model inference regressions. Internal to comma. |
| **7. Learned World Model RL Eval** (Internal Training Cluster) | Video-diffusion transformer **World Model** (`commaVQ` lineage) generating synthetic future camera frames + ego localization in closed loop for RL post-training and policy evaluation (`Springbok` / `Scarab`). | State-of-the-art closed-loop policy evaluation (recovers from off-policy drift), but requires comma's multi-GPU cluster & proprietary weights. |

### 5.2 How the `nixpilot` Validation Stack Compares

| Layer | Upstream OSS CI | `nixpilot` (`tests/` & `flake/checks.nix`) | Assessment |
| --- | --- | --- | --- |
| **Unit tests & `opendbc` safety / MISRA / car tests** | GitHub Actions (`tests.yaml`) | Sandboxed Nix derivations (`opendbc-safety-tests`, `opendbc-misra`, `opendbc-car-tests`, `early-e2e-test`, `blendful-test`, `nav-bridge-test`, `boot-rollback-test`, `gpu-isp-math-test`) | **Parity + reproducible** (bit-identical Nix sandbox, zero host drift). |
| **Panda MCU Firmware Emulation** | None in OSS CI (Python `libsafety` only) | **`tests/panda-renode/`** — boots real compiled STM32H7 `panda_h7.bin.signed` inside Renode over USB/IP + `test-panda-ascent-angle-renode.py` + content-addressed `panda-fw-determinism` check | **Ahead of upstream** — verifies actual compiled ARM firmware & CAN TX/RX safety end-to-end. |
| **Device OS / Kernel / A-B Boot VM** | None in OSS CI | **`tests/device-vm/`** — aarch64 QEMU (TCG + KVM) booting real `system.img` on AGNOS/mainline, 6-LUN UFS A/B rollback (`ab-update.nix`), and `SCHED_FIFO` latency benchmarking (`baseline/`) | **Ahead of upstream** — zero-brick OS & kernel validation. |
| **GPU / Driving Model Execution VM & Sim** | MetaDrive (disabled in CI) + internal Jenkins HITL | **`tests/gpu-vm/`** (KVM VFIO NVIDIA GPU passthrough) + **`tests/sim-container/`** (`springbok.nix` ONNX, `check.py` live-vs-recorded comparison, `longcontrol_closed_loop.py`) | **Strong foundation** — already runs real `Springbok` & openpilot processes in container/VM. |
| **Closed-Loop 2D Lateral Turn Plant (`lateral_maneuvers`)** | None | **`tests/sim-container/lateral_maneuvers_closed_loop.py`** (`lateral-maneuvers-test` in `flake/checks.nix`, 12 scenarios in ~2.4 s against empirical `±200°` Ascent EPS plant + real `DesireHelper`/`LatControlAngle`/`CarController`) | **Ahead of upstream** — already caught a real 1-frame `laneChangeRight` quantization leak at 15.2 m before road deployment. |
| **Deterministic Multi-Route `process_replay`** | **17 OEM routes on every PR** (`diff_report.json`) | Ad-hoc SSH scripts on `comma4` (`examples/ascent-2023/scripts/analyze-route`, staged 5-route backtest) | **Remaining gap** — caching 5 trimmed Ascent routes for automated `process_replay` + `DesireHelper` diffing will close the final open-loop regression gap. |

---

## 6. Roadmap Status

1. **Done:** Fixed upstream `LatControlAngle` Subaru saturation alert (`use_steer_limited_by_safety` in `0009`) + built and wired `early-e2e-test` (30 tests) and `lateral-maneuvers-test` (12 closed-loop scenarios) into `flake/checks.nix`.
2. **Done:** Verified cross-model Subaru `±200.00°` EPS ceiling and audited 15,000 stock EyeSight `0x124`/`0x122`/`0x121` frames across 5 comma connect / CI routes ([`EPS_ANGLE_LIMIT.md`](../patchsets/vehicles/ascent-2023/EPS_ANGLE_LIMIT.md)).
3. **Next (once `comma4` is back online or comma connect JWT is configured):** Run the 5-drive `DesireHelper` backtest on recent Ascent recordings and inspect the latest drive's LTE/nav dropout and manual blinker transitions.
4. **Long-term:** Continue investigating `0x22B` brake SecOC (SSM5 / EyeSight 4 Veoneer SVS350) to unlock `subaru-gen2-long` + offline `mapd` M-TSC + E2E autospeed into intersections.
