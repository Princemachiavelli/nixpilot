# Subaru `LKAS_ANGLE` EPS `±200.00°` Limit: Cross-Model Audit, Stock `0x124` Verification & Speed Curve

> **Question investigated:** On our 2023 Subaru Ascent, active angle steering (`ES_LKAS_ANGLE`, `0x124`) hard-clamps wheel travel at `±200.00°` and latches permanent `Steer_Error_1` past `200°` (`223–232°` moving / `280°` stationary), whereas upstream `commaai/opendbc#3946` (`elkoled`) claims `450 deg, EPS follows up to 450 with no faults in fleet data`. Do other Subaru models genuinely allow `450°`, are we missing a CAN control bit in `0x124`, or is upstream's `450°` overstated?
>
> **Short answer:**
>
> 1. **Other Subaru `LKAS_ANGLE` models have the exact same `~200°` EPS ceiling** (independently hit on **2025 Crosstrek** and **2025 Legacy**).
> 2. **Upstream PR `#3946`'s `450°` is almost certainly a fleet-data artifact** (`ES_LKAS_ANGLE` mirrors wheel angle to full lock while `LKAS_Request=0`, or while the driver manually turns the wheel past `200°`).
> 3. **A 15,000-frame raw-byte audit across 5 public comma connect / CI `rlog.zst` routes** (4 Subaru models, including 281 frames of active stock EyeSight `LKAS_Request=1` on a 2023 Ascent) proves **there are zero hidden mode/gain/unlock bits in `0x124`, `0x122`, or `0x121`**.
> 4. **Higher vehicle speed does not raise the `200°` limit** — moving faults occur *sooner* (`223–232°` vs. `280°` stationary), and above `~16 mph` Panda's own ISO lateral-acceleration ceiling (`3.59 m/s²`) already drops below `198°`.

---

## 1. Cross-Model Evidence: Ascent, Crosstrek, Legacy & Forester All Hit `~200°`

Comparing every independent Subaru `LKAS_ANGLE` port across `commaai/opendbc`, `jacobwaller/opendbc`, and `StarPilotHQ/StarPilot`:

| Vehicle / Model | Source / PR / Test | Active EPS Limit / Observed Fault | Notes |
| --- | --- | --- | --- |
| **2023 Subaru Ascent** (3-cam EyeSight 4) | Empirical 50 Hz CAN sweep (`eps_test_stationary_sweep_20261220_085354`) + moving routes `00000039 seg 41`, `00000042 seg 6` | **Hard wheel clamp at `±200.00°`** (`20,000` raw `0.01°` ticks); permanent `Steer_Error_1` at **`223–232°` moving** / **`280°` stationary** | Safe active command cap set to `±198.0°` (`0008`). Physical rack stops are `±485–490°`. |
| **2025 Subaru Crosstrek** | `commaai/opendbc#2864` (`jacobwaller`), `#3251` (`lukasloetkolben`), `jacobwaller/opendbc@753fdd38`, `StarPilot/jacobw_angle.py` | **`190,  # deg, EPS faults above ~200`** (in both `values.py` and `subaru.h`) | Independently observed the exact same `~200°` fault threshold on a 2025 Crosstrek. |
| **2025 Subaru Legacy** | `StarPilotHQ/StarPilot` (`Frogger900` port, commit `cb3ebdd0`) | **`±200°` active clip / `210°` cutout ceiling** (`angle_target = clip(..., -200., 200.)`) | Also adds an `eps_stall_count` guard yielding before the EPS latches `Steer_Error_1`. |
| **2022–24 Subaru Forester** | `commaai/opendbc#1781` (`fredyshox`) | Noted `- [ ] investigate occasional faults on 90 turns` | Early port prior to adding a `~190–200°` ceiling. |

Stopping at an exact decimal `200.00°` (`20,000` LSBs at `0.01°/LSB`) across multiple models and model years is a textbook hardcoded OEM EPS firmware calibration ceiling (stock EyeSight lane centering is designed for highway curves, never full-lock parking-lot steering).

---

## 2. Why Upstream PRs List `450°`, `545°`, or `650°`

None of the higher limits in upstream PRs or forks represent verified hands-off active steering past `200°`:

1. **Pass-through / inactive tracking (`commaai/opendbc#3454` `bravochar` `650°`, `StarPilot` Ascent/Outback `545°`):**
   - `#3454` explicitly explains in `subaru.h` why it raised `max_angle` to `650°`: not because the EPS actively steers to `650°`, but because a lower `subaru.h` safety cap blocked **inactive (`LKAS_Request = 0`)** frames when the driver turned to full lock (`±485°`), causing Panda TX drops → EPS faults.
   - Our `0008` patch solves this cleanly without allowing `>198°` active commands: `apply_angle` is capped at `±198°` **only while `lat_active = True`**, while inactive (`LKAS_Request = 0`) frames still track `CS.out.steeringAngleDeg` all the way to full lock, and new activation is gated until both actual and last sent angles are inside `±198°`.
2. **Confounded fleet-data query (`commaai/opendbc#3946` `elkoled` `450°`):**
   - `elkoled` forked Jacob Waller's `190°` Crosstrek PR and raised `max_angle` to `450°`, commenting: *"Crosstrek 2025 and Outback 2023 EPS followed commands up to 450+ deg with no faults in fleet data."*
   - **Two confounders explain that observation without the EPS ever actively driving past `200°`:**
     - **Inactive mirroring:** On Subaru `ES_LKAS_ANGLE`, `LKAS_Output` follows `Steering_2` even when `LKAS_Request = 0` (also noted in `commaai/opendbc#4217`), matching `Steering_2` 1:1 all the way to `±485°` with zero faults.
     - **Driver-assisted turns:** Even if `LKAS_Request = 1` briefly during a tight parking-lot turn in fleet logs, if the driver is manually turning the wheel through `>200°` (overpowering/assisting the rack), `Steering_2` tracks the turn without autonomous motor stall.
   - Notably, `elkoled`'s own PR `#3946` validation plot (`subaru_angle_signals.png`) only shows highway driving (`80–145 kph`, `-20°..+4°`), and `subaru_lat_accel_limits.png` shows the VM safety limit only allows `>200°` below `~9 mph` (`4 m/s`).

---

## 3. Stock EyeSight Raw-Byte Audit (`0x124`, `0x122`, `0x121`) Across 5 Public Routes

In `_subaru_global.dbc`, `BO_ 292 ES_LKAS_ANGLE` (`0x124`, 8 bytes, 50 Hz) leaves **27 bits unmapped** (Byte 1 bits `13..15` and Bytes `2..4`, bits `16..39`), which every fork sends as `0`. To definitively rule out any missing mode, gain, torque-limit, or angle-unlock bit sent by factory EyeSight, we downloaded **5 public Subaru `LKAS_ANGLE` `rlog.zst` segments** directly from comma connect (`commadata2`) and comma CI (`openpilotci`) and audited every stock EyeSight (`src = 2`) frame:

| Route Segment | Model (`carFingerprint`) | Stock `src=2` `0x124` Frames | Wheel Angle Range (`0x11A`) | `0x124` Byte 1 bits `13..15` | `0x124` Bytes `2..4` | `0x124` Byte 7 bits `57..63` | Stock `0x122` (no cks/cnt) | Stock `0x121` (no cks/cnt) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `99437cef6d5ff2ee/2023-03-13--21-21-38/7` | **SUBARU ASCENT 2023** | `2,718` (`Req=0`) + **`281` (`Req=1` active stock!)** | `[-17.60°, +6.28°]` | `0` (100%) | **`000000`** (100%) | `0x30` (100% of active; `0x20` on 379 `Req=0`) | `0020000000000000` (100%) | `0080010000000000` (100%) |
| `3d0a2ec61b4035d3/00000660--d97226b96e/3` | **SUBARU_ASCENT_2023** (`bravochar`) | `2,999` (`Req=0`) | `[-29.85°, +201.03°]` | `0` (100%) | **`000000`** (100%) | `0x30` (100%) | `0020000000000000` (100%) | `0080010000000000` (100%) |
| `38b065e31c0a9ed7/0000000b--eab0d07145/3` | **SUBARU_CROSSTREK_2025** (`jacobwaller`) | `3,000` (`Req=0`) | `[-17.54°, +120.00°]` | `0` (100%) | **`000000`** (100%) | `0x20` (100%) | `0020000000000000` (100%) | `0080010000000000` (100%) |
| `f3b34c0d2632aa83/2023-07-23--20-43-25/7` | **SUBARU OUTBACK 7TH GEN** (2023) | `3,000` (`Req=0`) | `[-3.16°, +2.84°]` | `0` (100%) | **`000000`** (100%) | `0x30` (`2,460`), `0x20` (`540`) | `0020000000000000` (100%) | `00800100<brk>0000` (brake mirror) |
| `7fd1e4f3a33c1673/2022-12-04--15-09-53/4` | **SUBARU FORESTER 2022** | `3,000` (`Req=0`) | `[-4.44°, +4.94°]` | `0` (100%) | **`000000`** (100%) | `0x30` (100%) | `0020000000000000` (100%) | *(not present)* |

### Representative Active Stock EyeSight `0x124` Frames (2023 Ascent CI Route, `src = 2`, `LKAS_Req = 1`)

- `-3.36°`: `bf 19 00 00 00 50 01 30`
- `-3.53°`: `d1 1a 00 00 00 61 01 30`
- `-3.72°`: `e5 1b 00 00 00 74 01 30`
- `-3.90°`: `f8 1c 00 00 00 86 01 30`

### Findings

- Across **15,000 / 15,000** stock EyeSight frames on all 4 models—including all **281 active stock steering frames** on a 2023 Ascent—**bits `13..39` are 100.00% zero**, and **Byte 7 top bits are 100.00% `0x30` (`SET_3 = 3`)** whenever `LKAS_Request = 1` (`0x20` / `SET_3 = 2` only appears while `LKAS_Request = 0`, likely standby/unavailable).
- **`0x122` (`ES_LKAS`)** is 100% static neutral (`00 20 00 00 00 00 00 00` minus checksum/counter) even while stock EyeSight is actively steering on `0x124`.
- **`create_steering_control_angle` matches factory EyeSight bit-for-bit.** There is no hidden CAN flag in `0x124`, `0x122`, or `0x121` gating the `200.00°` ceiling.

---

## 4. Speed Dependence & 90° Turn Geometry on Ascent 2023

### 4.1 Moving vs. Stationary EPS Behavior

- **At `0 mph` (stationary sweep):** EPS hard-clamped wheel travel at `±200.00°` and faulted (`Steer_Error_1`) at **`280°`** commanded.
- **While rolling (`00000039 seg 41`, `00000042 seg 6`):** EPS faulted **sooner** — at **`223–232°`** — with the same `~200°` travel ceiling.
- Higher vehicle speed does **not** unlock `>200°`.

### 4.2 Panda ISO Lateral-Acceleration Ceiling vs. Speed (`wb = 2.89 m`, `sr = 16.5`)

Using `get_max_angle_vm(v, VM, CarControllerParams)` (`ISO_LATERAL_ACCEL + 0.06g ≈ 3.59 m/s²`):

| Speed | m/s | Panda ISO Max Angle | Lateral Accel at `198°` | Turn Radius at `198°` | Active Bottleneck |
|---:|---:|---:|---:|---:|---|
| **3 mph** | `1.34` | `5456.9°` | `0.13 m/s²` | `13.8 m` (`45 ft`) | **EPS `±198°` cap** |
| **5 mph** | `2.24` | `1968.1°` | `0.36 m/s²` | `13.8 m` (`45 ft`) | **EPS `±198°` cap** |
| **8 mph** | `3.58` | `772.3°` | `0.92 m/s²` | `13.9 m` (`46 ft`) | **EPS `±198°` cap** |
| **10 mph** | `4.47` | `496.3°` | `1.43 m/s²` | `14.0 m` (`46 ft`) | **EPS `±198°` cap** |
| **12 mph** | `5.36` | `346.4°` | `2.05 m/s²` | `14.0 m` (`46 ft`) | **EPS `±198°` cap** |
| **15 mph** | `6.71` | `223.7°` | `3.18 m/s²` (`0.32 g`) | `14.2 m` (`47 ft`) | **EPS `±198°` cap** |
| **20 mph** | `8.94` | **`128.3°`** | *(exceeds ISO)* | — | **Panda ISO VM limit** |
| **25 mph** | `11.18` | **`84.2°`** | *(exceeds ISO)* | — | **Panda ISO VM limit** |
| **35 mph** | `15.65` | **`45.7°`** | *(exceeds ISO)* | — | **Panda ISO VM limit** |
| **65 mph** | `29.06` | **`17.3°`** | *(exceeds ISO)* | — | **Panda ISO VM limit** |

### 4.3 Practical Urban 90° Turn Envelope

- **Above `~16 mph`:** Panda's ISO lateral-acceleration limit is already below `198°`, so the `±200°` EPS ceiling is never reached.
- **Below `~16 mph`:** `198°` yields a minimum turning radius of **`~13.8–14.2 m` (`45–47 ft`)**:
  - **Fits comfortably inside `198°`:** Multi-lane arterial left turns (`R ≈ 16–22 m`, `~130–160°`), wide right turns with large curb aprons / slip lanes, and sweeping freeway ramps (`~150–185°`).
  - **Physically exceeds `200°`:** Tight curb-radius 90° residential/commercial right turns (`R ≈ 7–9 m`, requiring **`330–410°`** on a `16.5:1` / `2.89 m` wheelbase Ascent) and U-turns (`~450–485°`). Those physically require driver steering assist past `198°`.
- **Optional future verification:** To map whether the Ascent EPS tapers its internal angle/torque cap *below* `200°` between `10–20 mph`, run [`examples/ascent-2023/scripts/test-eps-speed-sweep`](../../../examples/ascent-2023/scripts/test-eps-speed-sweep) in an empty parking lot (road drives to date have recorded zero EPS faults inside Panda's ISO envelope).
