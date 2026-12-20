# Subaru Ascent 2023 Angle LKAS Audit: `ascent-2023` (elkoled) vs `StarPilot`

This audit compares the two Subaru Gen2 Angle-LKAS implementations in this repo for a **2023 Subaru Ascent** (3-camera EyeSight), grounded in live OBD-II ECU scans of the target vehicle and STM32H725 (Cuatro / comma 4) Panda firmware emulation in Renode.

---

## 1. Empirical Vehicle Facts (2023 Subaru Ascent — OBD-II Verified)

Measured via [`scripts/probe-subaru-obd`](scripts/probe-subaru-obd) (logs stored locally outside git):

| Item | Verified Value | Implication |
|---|---|---|
| **ABS (`0x7B0`) FW** | `b'\xa5 #\x03\x01'` | Present in `ascent-2023` (`local/0005`); **missing** in upstream `StarPilotHQ/StarPilot` `stable` (added in `Princemachiavelli/StarPilot` `bsm-unavailable` commit `3d78edd`). |
| **EPS (`0x746`) FW** | `b'%\xc0\xd0\x11'` | Present in both `ascent-2023` and `StarPilot`. (Note: non-essential on Gen2 non-OBD queries.) |
| **EyeSight (`0x787`) FW** | `b'\x05!\x08\x1eL\x0e!\x08\x018'` (alt `22 F1 00`: `b' \x02\x0e'`) | Present in `ascent-2023`; **missing** in `StarPilotHQ/StarPilot` `stable` (added in `3d78edd`). Without `fwdCamera`, `match_fw_to_car` fails to produce an exact match. |
| **Engine (`0x7A2`) FW** | `b'\xe5,\xa0p\x07'` | Present in `ascent-2023`; **missing** in `StarPilotHQ/StarPilot` `stable` (added in `3d78edd`). |
| **Transmission (`0x7A3`) FW** | `b'\x04\xfe\xf6\x00\x00'` | Present in `ascent-2023`; **missing** in `StarPilotHQ/StarPilot` `stable` (added in `3d78edd`). |
| **3rd EyeSight Camera (`0x785`)** | `Monocular Camera` (`XCS30`, `GSP3-XCS30-M0000`) | Present as a separate UDS ECU; check in Cabana whether it adds or modifies bus 2 frames vs 2-camera Outback 2023. |
| **SRVD Blindspot Radars** | `0x742` `RADAR ASSY B&S LH` (Master) & `0x743` `RADAR ASSY B&S RH` (Slave), `sw='040100'` | LH radar trips `B2328-00` misalignment under motion (EyeSight logs `B28BC-00`); see [`BSD_RADAR_DEBUG.md`](BSD_RADAR_DEBUG.md) and [`BSM_UNAVAILABLE_NEXT_STEPS.md`](BSM_UNAVAILABLE_NEXT_STEPS.md). |
| **Head Unit (`0x7D0`)** | `Cockpit Control`, `sw='1WMM203670'` (`F61WMM203-670`) | Infotainment version only (not used for fingerprinting). |
| **Central Gateway (`0x763`)** | Blocks all passive broadcast CAN frames at OBD-II | Requires comma 4 + Subaru D harness (inline at EyeSight) to observe `0x11A`, `0x124`, `0x222`, `0x228`, `0x3C4`. |
| **Physical Steering Lock** | Symmetric **`~±485°–490°`** (`~2.7` turns): ABS `0x1029` = `481°–483°`, EPS `0x1041` = `493.4°` on both left & right stops | **Directly validates `450°` max angle** in `ascent-2023`. Both StarPilot (`545°`) and bravochar (`650°`) exceed the physical rack stops. |

---

## 2. Architecture Comparison: `ascent-2023` vs `StarPilot`

### Where Both Agree (High Confidence)

- **Angle command message & bus:** `ES_LKAS_ANGLE` (`0x124`) on **bus 0 (`SUBARU_MAIN_BUS`)**, 50 Hz (`STEER_STEP = 2`), 17-bit signed angle at `0.01 deg/bit` (inverted sign), `LKAS_Request` at bit 12, `SET_3 = 3`, standard Subaru additive checksum + 4-bit counter.
- **Measured steering angle:** `Steering_2` (`0x11A`) on **bus 0**, 17-bit signed `0.01 deg/bit`.
- **Cruise engagement source:** `ES_Status` (`0x222`) bit 29 (`Cruise_Activated`) on **bus 1 (`SUBARU_ALT_BUS`)** (20 Hz RX check in Panda safety). Both avoid `ES_Brake` (`0x220`) which can latch high when braking at a stop.
- **Gen2 bus topology:** `Throttle` (`0x40`), `Steering_Torque` (`0x119`), `Steering_2` (`0x11A`) on bus 0; `Wheel_Speeds` (`0x13A`), `Brake_Status` (`0x13C`), `ES_Status` (`0x222`), `ES_Distance` (`0x221`) on bus 1; `ES_DashStatus` (`0x321`), `ES_LKAS_State` (`0x322`), `ES_Infotainment` (`0x323`) from EyeSight on bus 2.
- **Longitudinal:** Stock EyeSight ACC only (`alphaLongitudinalAvailable = False`); `ES_Distance` (`0x221` bus 1) TX permitted solely for `Cruise_Cancel=1` with `Cruise_Throttle=1818`.

### Where They Differ

| Dimension | `ascent-2023` (elkoled PRs #3945–#3949 + `local/0001–0005`) | `StarPilot` (`stable` + `Princemachiavelli/StarPilot` `bsm-unavailable`) | Risk / Recommendation |
|---|---|---|---|
| **Max Steering Angle** | **`450°`** (`AngleSteeringLimitsVM`) | **`545°`** (`FIXED_ANGLE_LIMITS`) | **`ascent-2023` is safer.** Measured physical stops on this Ascent are `~±485°–490°`. Commanding `>490°` risks pushing against the mechanical rack stop and latching an EPS fault (`Steer_Error_1`). If running StarPilot, consider capping Ascent 2023 to `450°` (or testing EPS behavior near full lock carefully). |
| **Angle Rate / Lateral Accel Limiting** | **Vehicle-Model (`VM`) physics limits** (`apply_steer_angle_limits_vm` / `steer_angle_cmd_checks_vm`) using Crosstrek geometry (`steerRatio=13.0`, `wheelbase=2.67`) | **Speed-lookup fixed rate limits** (`apply_std_steer_angle_limits` / `steer_angle_cmd_checks`): `([0, 5, 35] m/s -> [5.0, 0.8, 0.15] deg/frame)` | **`ascent-2023` is stricter** on Ascent (`13.5 / 2.89`) because Crosstrek `13.0 / 2.67` yields lower allowed angles/rates at speed. StarPilot's fixed table is simpler and closer to highway-tuned comfort, but does not enforce ISO lateral acceleration/jerk directly in safety. |
| **Panda Safety Param & `ALLOW_DEBUG`** | `safetyParam = GEN2 \| LKAS_ANGLE` (`9`). Gated behind `#ifdef ALLOW_DEBUG` in `subaru.h` (requires non-`RELEASE` build; Nix `panda-fw` builds with `-DEBUG`). | `safetyParam = GEN2 \| LKAS_ANGLE \| ANGLE_MAIN_BUS \| FIXED_ANGLE_LIMITS` (`177`), plus `ASCENT_LKAS_ALERT` (`2225`) if `0x3C4` is seen on bus 2. **Not** gated by `ALLOW_DEBUG` (works on release builds too). | Note for `ascent-2023`: confirm device build uses `-DALLOW_DEBUG` (see `TODO.md`). StarPilot also enforces `violation \|= lkas_request && !acc_main_on` (requiring `ES_DashStatus` `0x321` on bus 2). |
| **Low-Speed Angle Filtering** | **`FirstOrderFilter`** (`tau` interpolated `[5, 10, 20] m/s -> [0.3, 0.1, 0.0]`, commit `68c83ccc`) applied to all `LKAS_ANGLE` cars. | **None on Ascent 2023** (`angle_filter` is only enabled for Crosstrek/Impreza/Legacy 2025). | Watch for low-speed (<10 m/s) steering oscillation on StarPilot; `ascent-2023` already dampens it. |
| **Driver Override / Engage-in-Curve Handoff** | **Release-wait** (`a23b3deb`): if `steeringPressed` (`\|torque\| > 80`) at engagement, holds `lat_active = False` until driver releases wheel. | **Hysteresis override + rate handoff (`angle_active`)**: overrides at `\|torque\| > 200` for 2 frames, clears below `150`, then waits for `\|steeringRateDeg\| <= 2.0 deg/s` before re-engaging. Also initializes `apply_angle_last` on first frame (`ascent_angle_initialized`). | StarPilot's `angle_active` + `ascent_angle_initialized` is more complete against mid-turn EPS faults; test both in curves on first engagement. |
| **CVT Gear Parsing (`commaai/opendbc#4128`)** | Upstream DBC only (no `SUBARU_CVT_MANUAL_GEARS` / `gear == 0 -> neutral` fix). | Includes `SUBARU_CVT_MANUAL_GEARS` (`gearShifter` manumatic + `gear == 0` handling) and `DRIVABLE_GEARS = (manumatic,)`. Note: `carcontroller.py:215` currently requires `gearShifter == drive` for Ascent 2023 (`manumatic` only allowed for `FROGGER_ANGLE_SIBLINGS \| LEGACY_2025`). | On first drive in `ascent-2023`, check Cabana for undefined `Transmission->Gear` values during shifts; cherry-pick `commaai/opendbc#4128` if seen. |
| **Dash Alert Filtering (`0x3C4`)** | Does not touch `0x3C4`. | Detects `0x3C4` (len 8) on bus 2 (`ASCENT_LKAS_ALERT`), strips duplicate EyeSight hands-on alert payload (`dat[2:] == 00 01 04 00 00 00`) while lateral is active, and recomputes checksum. | Very useful quality-of-life feature on Ascent 2023; verify in Cabana on first dashcam drive whether `0x3C4` appears on bus 2. |
| **Always-On Lateral (Stock AOL / MADS)** | Not supported (upstream openpilot). | Supported (`alternative_experience == 32` allowed for Ascent params `177` and `2225` in `subaru.h:509`). | Available out of the box in StarPilot once verified. |
| **Owner's 2023 Ascent FW Versions** | All 5 ECUs (`abs`, `eps`, `fwdCamera`, `engine`, `transmission`) included. | **Upstream `StarPilotHQ/StarPilot` `stable` was missing 4 of 5 ECUs** (`abs`, `fwdCamera`, `engine`, `transmission`). **Fixed in `Princemachiavelli/StarPilot` `bsm-unavailable` (`3d78edd`).** | Must use `Princemachiavelli/StarPilot` `bsm-unavailable` (or cherry-pick `3d78edd`) so the car fingerprints without forcing. |
| **Degraded/Disabled BSM Handling** | Added in `Princemachiavelli/opendbc` + `Princemachiavelli/openpilot` `bsm-unavailable` (`CarState.bsmUnavailable` + `EventName.bsmUnavailable` alert). | Added in `Princemachiavelli/StarPilot` `bsm-unavailable` (same alert + inhibits nudgeless Auto Lane Change in `DesireHelper`). | Ready for bus-level `0x228` fault bit confirmation on comma 4 (see [`BSM_UNAVAILABLE_NEXT_STEPS.md`](BSM_UNAVAILABLE_NEXT_STEPS.md)). |

---

## 3. Recommended Pre-Drive Action Items

1. **First dashcam drive (no steering):** Record a route with comma 4 + Subaru D harness and check in Cabana:
   - `ES_Status (0x222)` on bus 1 (`Cruise_Activated` bit 29 drops on brake at standstill)
   - `Steering_2 (0x11A)` on bus 0 (sign and scale vs steering wheel)
   - `ES_LKAS_ANGLE (0x124)` from stock EyeSight on bus 2 (confirm 17-bit `0.01 deg/bit` + `SET_3`)
   - `0x3C4` on bus 2 (confirm presence and payload when EyeSight shows hands-on warning)
   - `BSD_RCTA (0x228)` on bus 0 before and after LH radar `B2328` disables itself (to fill in the `TODO(subaru-bsm)` fault-bit check in `carstate.py`)
   - `Transmission->Gear` values during shifts (to confirm whether `commaai/opendbc#4128` is needed on `ascent-2023`).
2. **StarPilot `545°` max angle:** Before testing tight low-speed turns on StarPilot, verify whether the Ascent EPS faults above `450°` or hits the `~485°–490°` mechanical stop; if needed, add an Ascent-specific `450°` ceiling matching `ascent-2023`.
3. **First engagement:** Start with `ascent-2023` (stricter VM limits, `450°` cap, low-speed filter) or `Princemachiavelli/StarPilot` (`bsm-unavailable` with all 5 FW versions + `bsmUnavailable` ALC guard) on straight roads first, then verify curve engagement and driver override handoff.
