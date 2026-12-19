# Plan: Early E2E Navigation Mode (`ascent-2023-mainline-pix-sng-e2e`)

This plan defines an early end-to-end (E2E) navigation mode built as a composable feature and NixOS specialisation on top of `ascent-2023-mainline-pix-sng` (Linux 7.3 mainline CAMSS PIX + Ascent 2023 angle LKAS + Always-On Lateral / MADS + stock EyeSight ACC/AEB/RAB).

The driving split is intentional: **openpilot handles route-conditioned E2E lateral steering (including lane choices, exits, and 90° city turns via MADS), while stock EyeSight ACC + Gen2 SNG handles highway/traffic speed (≥ 20 mph) and the driver handles < 20 mph acceleration, braking, red lights, stop signs, and gap selection with their foot.**

---

## 1. Upstream Verification (`VISION_STREAM_MAP` & openpilot 1.0)

Verified on **2026-12-18** against `blog.comma.ai/1.0release-model-card/` (published Dec 15, 2026), `blog.comma.ai/1.0release/`, `blog.comma.ai/openpilot1.0/`, and `commaai/openpilot` GitHub (`master`, branches, and open PRs):

1. **Upstream navigation plumbing IS merged (`nav alpha`, `commaai/openpilot#39066`, merged 2026-10-12 as `4c362ca3`):**
   - PR description: *"just enough to make testing nav models ez pz"*.
   - Gated behind Developer → **Navigation (alpha)** (`NavigationEnabled`, cleared on release branches by `#39419`).
   - `system/manager/process_config.py` launches `selfdrive/navigation/navd.py` and `selfdrive/navigation/mapsd.py` onroad when `NavigationEnabled=1`.
   - `navd.py` reads `NavDestination` (pushed via comma connect / Athena `setNavDestination` or written directly to `Params`), routes via comma's `/v1/nav` Mapbox proxy (or local `MAPBOX_TOKEN`), and publishes `navRoute` + `navInstruction`.
   - `mapsd.py` + `renderer.py` fetch Protomaps PMTiles vector tiles and CPU-rasterize a `256×256` top-down grayscale map (`1 m/px`, white roads, grey route, white ego arrow, snapped and heading-aligned to the route—*"Styled after the training map renderer"*) onto VisionIPC **`VISION_STREAM_MAP`** at 20 Hz.
   - `selfdrive/ui/mici/onroad/navigation.py` renders that exact map stream + turn banner on the comma four (`mici`) HUD.

2. **No upstream model consumes `VISION_STREAM_MAP` yet (no merged commit, no open PR, no branch):**
   - In pinned openpilot (`5df3948e`, openpilot 1.0) and current `master` head (`7b463c9ba4`, Impala model `#39613`, Dec 17, 2026 — modifies only `big_driving_tinygrad.pkl`), `selfdrive/modeld/modeld.py` **only connects to `camerad` (`VISION_STREAM_WIDE_ROAD` / `VISION_STREAM_NARROW_ROAD`)** and never subscribes to `VISION_STREAM_MAP`.
   - GitHub API search confirms **0 open PRs** mentioning `VISION_STREAM_MAP` or `nav`/`mapsd` in `modeld`, and **0 nav-model branches** (`behavior-cond-big-model` is stop-conditioning, not map-conditioning).
   - `blog.comma.ai/openpilot1.0/` teases the next major milestone as **"Next stop. 2027"**.

3. **Crucial confirmation from the openpilot 1.0 Model Card (`blog.comma.ai/1.0release-model-card/`):**
   - Both **Springbok** (ConvNeXt-XL, 349M encoder, 32 tokens/frame, Chestnut) and **Scarab** (FastViT-T12, 7.1M encoder, 1 token/frame, distilled on-device) take:
     - Two `512×256` YUV frames from narrow + wide road cameras
     - Left-/right-hand traffic (`traffic_convention`)
     - **Desire requests (`lane changes, turns, exits`)** — explicitly confirming that Scarab and Springbok **are trained on `turnLeft`, `turnRight`, `keepLeft`, `keepRight`, `laneChangeLeft`, and `laneChangeRight` desires**
     - Separate steering and acceleration lookahead times (`action_t`)
   - **Closed-loop simulation metrics in the Model Card (pass rate ↑, mean abs lateral error ↓, avg resets/seg ↓):**
     - **Straights:** Scarab `(91.11%, 0.214, 0.042)` · Springbok `(90.95%, 0.210, 0.037)`
     - **Turns:** Scarab `(53.85%, 0.311, 0.231)` · Springbok `(50.98%, 0.318, 0.216)`
     - **Low speed:** Scarab `(47.13%, 0.337, 0.594)` · Springbok `(47.13%, 0.327, 0.529)`
   - **Implication:** Desire-conditioned turns work in the shipped 1.0 model weights today, **and** the ~50% closed-loop turn/low-speed pass rate quantitatively validates why pairing E2E lateral turns with **human speed/brake control + instant `opposing_override` takeover** (instead of unguarded E2E longitudinal) is the right early-access setup.

---

## 2. Why `mainline-pix-sng` + Early E2E Pairs Well on the 2023 Ascent

1. **Physical steering authority for 90° city turns:**
   - Unlike torque-limited EPS platforms that saturate well short of intersection turns, Ascent 2023 `ES_LKAS_ANGLE` (`0x124`) permits up to **±450°** steering wheel angle at **250°/s** (`MAX_ANGLE_RATE = 5 deg/frame` @ 50 Hz) with `minSteerSpeed = 0` (`latActive` down to `0.3 m/s`).
   - With empirical Ascent geometry (`wheelbase = 2.89 m`, `steerRatio = 16.5`), a typical 90° city right turn (`R ≈ 8–10 m`) requires `atan(2.89 / R) * 16.5 ≈ 270°–350°` of wheel angle—comfortably inside the `±450°` EPS & panda safety envelope.
2. **Safety-preserving division of labor:**
   - Keeps **stock EyeSight AEB/RAB and hydraulic braking** untouched (unlike `mainline-pix-long`, where `0x22B` SecOC gates ABS friction braking).
   - Above 20 mph, stock EyeSight ACC (+ future dual-bus Gen2 SNG) handles cruising and traffic.
   - Below 20 mph and at intersections, the driver's foot handles red lights, stop signs, crosswalks, unprotected left gaps, and turn entry speed—eliminating the highest-risk E2E longitudinal failure modes while getting hands-free route-following steering.

---

## 3. NixOS Specialisation & Closure Architecture (`mainline-pix-sng-e2e`)

### Zero-Bloat / Zero-Reflash Design (Recommended)

In `openpilot/stack.nix`, `baseDevicePatchset` only shares the compiled ~371 MB `openpilot-device` tree when `openpilot.patches` matches the base patchset. Meanwhile, switching between profiles with identical `opendbc` + `panda` avoids flashing the STM32H7 panda entirely.

Therefore, the cleanest architecture in `openpilot-nix` is:

1. **Feature patchset:** `patchsets/features/early-e2e/openpilot/`
   - Pure Python/UI/params changes (zero `opendbc` or `panda` safety changes → **100% MISRA, safety-test, and `panda_h7.bin.signed` invariant**).
   - Gated completely at runtime behind two params:
     - `NavigationEnabled` (upstream param; starts `navd` + `mapsd`)
     - `EarlyE2ENavEnabled` (new persistent bool param, default `"0"`; activates turn-ready MADS + desire injection + E2E HUD indicators)
   - Included in the shared `ascent-2023-mainline-pix` (and `ascent-2023-mainline-pix-sng`) `openpilot.patches`, with **strictly zero behavior change** when `EarlyE2ENavEnabled == 0`.
2. **NixOS module options in `os/modules/comma-system.nix`:**
   - Mirror the existing `nixpilot.experimentalLongitudinal` pattern:
     - `nixpilot.navigationEnabled` (`nullOr bool`, default `null`): when non-null, syncs `/data/params/d/NavigationEnabled` on launch.
     - `nixpilot.earlyE2e` (`nullOr bool`, default `null`): when non-null, syncs `/data/params/d/EarlyE2ENavEnabled` on launch.
   - Add an optional `nixpilot.navBridge.enable` systemd service (see Section 5) for local Tailscale destination push.
3. **New NixOS specialisation in `flake/pkgs.nix`:**
   - Name: **`mainline-pix-sng-e2e`** (matching `ascent-2023-mainline-pix-sng` + `-e2e` suffix):

     ```nix
     mainline-pix-sng-e2e.configuration = {
       nixpilot = {
         kernel = lib.mkForce "agnos-mainline";
         camera = lib.mkForce "camss-pix";
         openpilot = lib.mkForce (opOf stacks.ascent-2023-mainline-pix-sng);
         profile = lib.mkForce "mainline-pix-sng-e2e";
         isSpecialisation = lib.mkForce true;
         experimentalLongitudinal = lib.mkForce false;
         navigationEnabled = lib.mkForce true;
         earlyE2e = lib.mkForce true;
         navBridge.enable = lib.mkForce true;
       };
     };
     ```

   - Set `earlyE2e = lib.mkForce false` on `mainline-pix-sng` (and `base`/`sng`/`mainline-pix`) so switching back immediately restores conservative highway MADS behavior.
4. **Profile switcher UI (`patchsets/features/nixos-profiles-ui/openpilot/0001-mici-nixos-profiles-switcher.patch`):**
   - Add `"mainline-pix-sng-e2e": "7.3.7 · SNG + Early E2E Nav"` to `PROFILE_DESCRIPTIONS`.
5. **Operational benefits:**
   - **~0 MB extra `/nix/store` closure** (reuses `ascent-2023-mainline-pix-sng` device build verbatim).
   - **~7 s same-kernel live-switch** between `mainline-pix-sng` and `mainline-pix-sng-e2e` right from the comma four UI.
   - **Zero STM32H7 panda reflash** when toggling in or out of `-e2e`.
   - Protected by existing `last-working` GC root and 2-try boot rollback.

*(Note: If strict patch-level isolation from `mainline-pix-sng` is ever needed—for example when experimenting with invasive `modeld.py` changes—extend `mkDeviceOverlay` in `openpilot/stack.nix` to overlay modified Python files onto `ascent-2023-mainline-pix-sng` without duplicating the 371 MB C++/models build.)*

---

## 4. Technical Specifics of Early E2E Mode (`patchsets/features/early-e2e/`)

### 4.1 Removing the 4 Current MADS Turn Blockers (`controlsd.py`)

In `patchsets/features/subaru-gen2-mads/openpilot/0001-Always-on-lateral-MADS.patch`, four current safeguards intentionally drop lateral control during city turns. When `EarlyE2ENavEnabled` is true, update only the turn-blocking thresholds while keeping `opposing_override` intact:

| Current MADS rule (`mainline-pix-sng`) | Why it blocks city turns | `-e2e` behavior (`EarlyE2ENavEnabled=1`) |
| --- | --- | --- |
| `low_speed_blinker`: pauses whenever blinker is on `< 20 mph` | Openpilot cannot actuate Subaru's turn-signal stalk, so the driver flicks the blinker for every turn—which kills steering | **Do not pause** on low-speed blinker (blinker instead arms/confirms turn desire; driver takes over via `opposing_override`) |
| `MADS_MAX_ANGLE_PAUSE_DEG = 180.0` | Ascent 90° turns require ~270°–350° wheel angle; pausing at 180° drops steering mid-turn | Raise to **`420.0°`** (inside `450°` safety max) while `latActive` and no opposing torque; keep `opposing_override` (`150` torque + `10°`/`16°` opposing error for `0.15 s`) as instant takeover |
| `not CS.cruiseState.enabled and CS.vEgo < 1.5` pauses MADS, plus `vEgo >= 2.0` & `\|angle\| < 60°` for `50 frames` (0.5 s) to resume | Making a turn from a stop sign / red light with ACC off leaves steering paused during the first 1–2 s of turn-in | Lower ACC-off pause floor to **standstill** (`vEgo < 0.35` or `CS.standstill`); allow fast resume (`10 frames` = 0.1 s, `vEgo >= 0.4 m/s`, `not CS.steeringPressed`) when no opposing override occurred (keep full `50-frame` / `< 60°` cooldown **only after an `opposing_override`**!) |
| `modeld.py:71` low-speed curvature floor `max(2.5, v_ego)**2` | Below `2.5 m/s` (~5.6 mph), model curvature is damped | **Observe first without modifying `modeld.py`** (normal turn roll-through is 7–15 mph, above the 5.6 mph floor); log `desiredCurvature` vs `actualCurvature` in `analyze-route` and only adjust if turns from a stop consistently under-steer |

**Safety invariant check:**

- `subaru.h` `steer_angle_cmd_checks_vm` (450° cap, lateral-accel & rate limits) and `elkoled`'s low-speed angle filter (`68c83ccc`) remain 100% active.
- Test sharp 90° turn-in and unwind in Phase 1 to verify panda never clips or faults on rapid low-speed angle changes.

---

### 4.2 Staged Desire Injection (`desire_helper.py` + `modeld.py`)

Upstream `DesireHelper` (`selfdrive/controls/lib/desire_helper.py`) only emits `Desire.laneChangeLeft` / `laneChangeRight` above `20 mph` and never emits `turnLeft`, `turnRight`, `keepLeft`, or `keepRight`.

#### Stage A — Low-Speed Blinker Turns (Zero-Nav Baseline)

Works even with no destination set, and isolates Scarab's turn-desire behavior before adding GPS/route timing:

- **Trigger:** `EarlyE2ENavEnabled`, `latActive`, `v_ego < 20 mph`, single blinker on (`leftBlinker != rightBlinker`), not in `opposing_override`.
- **Action:**
  - Emit a `Desire.turnLeft` or `Desire.turnRight` rising-edge pulse into `modeld` (remember `modeld.py:210` only passes rising edges `inputs['desire_pulse'] - self.prev_desire > 0.99`, and the model's recurrent/causal transformer tracks completion).
  - Track turn progress via `modelV2.meta.desireState[turnLeft/turnRight]` and steering angle return + blinker cancel; if the blinker stays on while approaching the intersection from a stop (or `desireState` decays before turn-in begins), allow controlled re-pulse once per turn approach with a debounce timer (e.g. ≥ 2.5 s) rather than spamming pulses every frame.
  - Cancel immediately if blinker turns off before turn-in, speed exceeds turn threshold, or driver triggers `opposing_override`.

#### Stage B — `navInstruction` → `Desire` Controller

Bridges `navInstruction` (from upstream `navd` **or** a CarPlay TBT source, Section 5) into `DesireHelper`:

- `modeld.py` adds `'navInstruction'` to its `SubMaster` (non-blocking, `ignore_alive`/optional so missing nav never stalls `modeld`).
- **Maneuver mapping table** (from Mapbox `maneuverType` + `maneuverModifier`, or normalized CarPlay TBT):

| Maneuver (`type` / `modifier`) | Speed band | Trigger window (`maneuverDistance`) | Desire emitted | Confirmation policy |
| --- | --- | --- | --- | --- |
| `turn`, `end of road`, `continue` + `left` / `sharp left` | `< 25 mph` (urban/intersection) | `<= clamp(v_ego * 3.5, 25 m, 80 m)` | `Desire.turnLeft` | Auto (or optional blinker-confirm toggle) |
| `turn`, `end of road`, `continue` + `right` / `sharp right` | `< 25 mph` | `<= clamp(v_ego * 3.5, 25 m, 80 m)` | `Desire.turnRight` | Auto (or optional blinker-confirm toggle) |
| `off ramp`, `fork`, `on ramp`, `slight left`, `merge` + `left` | Any (`< 75 mph`) | `<= clamp(v_ego * 5.0, 60 m, 220 m)` | `Desire.keepLeft` | Auto |
| `off ramp`, `fork`, `on ramp`, `slight right`, `merge` + `right` | Any (`< 75 mph`) | `<= clamp(v_ego * 5.0, 60 m, 220 m)` | `Desire.keepRight` | Auto |
| Highway pre-exit lane change (optional Phase 2b) | `>= 20 mph` | `300–600 m` before ramp | `laneChangeLeft` / `laneChangeRight` | **Driver blinker + torque nudge only** (never unconfirmed auto lane change initially) |

- **Guardrails against false triggers:**
  1. Require `sm.valid['navInstruction'] and sm.alive['navInstruction']` and fresh GPS.
  2. Latch one maneuver token per step (`maneuverDistance` monotonic countdown + step change detection) so passing an intersection doesn't re-fire `turnLeft`/`turnRight` onto the new road.
  3. **Speed cap on 90° turn desires:** never fire `turnLeft`/`turnRight` above `25 mph` (downgrade to `keepLeft`/`keepRight` until driver slows down for the intersection).
  4. **Driver blinker overrides nav:** if the driver signals opposite to `navInstruction`, honor the driver's blinker or cancel nav desire.
  5. **`opposing_override` suppresses the current maneuver step** until `maneuverDistance` resets for the next step (prevents fighting the driver if they intentionally skip a turn and wait for reroute).

#### Stage C — `mici` HUD & Telemetry

- In `hud_renderer.py`, show a compact E2E status pill beside the `MADS` badge:
  - `E2E READY` (muted) · `ARMED R 55m` (amber) · `TURN R` / `KEEP R` (green) · `OVERRIDE` (grey)
- Existing upstream `NavigationPanel` (`selfdrive/ui/mici/onroad/navigation.py`) stays active whenever `NavigationEnabled=1`, showing the live Protomaps route tile + turn banner + ETA.
- Record active desire source (`none` / `blinker` / `navd` / `carplay_can`) and `maneuverDistance` in existing `modelV2` / `navInstruction` logs so `scripts/analyze-route` can audit every turn post-drive.

---

## 5. Tapping Apple CarPlay Navigation (Odometer/MID Display) & Destination Sources

### 5.1 Engineering Analysis: Can We Tap the Odometer/MID CarPlay Nav?

On the 2023 Subaru Ascent (11.6" Harman Starlink CP1.5 Center Information Display + Combination Meter MID), Apple CarPlay pushes turn-by-turn guidance to the instrument cluster via **Apple iAP2 `RouteGuidanceUpdate` / `RouteGuidanceManeuverUpdate`**, which the head unit translates into proprietary Subaru CAN frames for the Combination Meter.

Two critical technical facts govern how useful this tap is:

1. **What data exists on that CAN link (and what does NOT):**
   - **Present:** Next maneuver icon/type (left, right, slight left/right, keep left/right, merge, exit, roundabout, straight, arrived), quantized distance to next maneuver (e.g., `500 ft`, `200 ft`, `0.2 mi` at ~1 Hz), street name string (typically multi-frame ISO-TP), and sometimes ETA / remaining distance.
   - **NOT present:** Apple CarPlay's iAP2 cluster profile **never sends destination `(latitude, longitude)` or the full route polyline** to the car.
   - **Consequence:**
     - For **early-E2E Desire Injection (TODAY)**, CarPlay MID TBT **IS sufficient**! `DesireHelper` only needs `{maneuverType, maneuverModifier, maneuverDistance}` to trigger `turnLeft`/`turnRight`/`keepLeft`/`keepRight`—zero Mapbox token, zero comma internet, zero extra phone steps!
     - For **future upstream `VISION_STREAM_MAP` (2027 map-conditioned model)**, CarPlay MID TBT **is NOT sufficient**, because `mapsd` needs a full `(lon, lat)` route polyline (`navRoute`) to draw the 256×256 grey route overlay on Protomaps.

2. **CAN bus topology on the 2023 Ascent (`CAN_FINDINGS.md`):**
   - Currently, the comma four's `subaru_d` harness only sees:
     - **Bus 0 / Bus 2:** Chassis CAN (pins 13/1)
     - **Bus 1:** P/U1 Powertrain/ACC CAN (pins 14/2)
   - On Subaru Global Gen2, the Harman 11.6" CID ↔ Combination Meter TBT traffic typically lives on **Infotainment / Body CAN** behind the Central Gateway. It *may* or *may not* be selectively bridged onto Bus 0 (Chassis CAN).

### 5.2 Empirical Result from Existing Drive Logs (Completed 2026-12-18)

Scanned the full Bus 0 (`Chassis CAN`), Bus 1 (`P/U1 CAN`), and Bus 2 (`EyeSight CAN`) inventory across 6 recent multi-segment routes (`0000002f`–`00000037`, including the 43-seg `00000037` and 49-seg `00000036` drives) on `comma@192.168.4.26`:

- **No sporadic / route-only CAN IDs exist** on Bus 0 or Bus 1 (all non-UDS IDs appear in 6/6 routes).
- **Every persistent 1–2 Hz `0x3fb` / `0x5xx` / `0x6xx` frame is accounted for:**
  - `bus 0 0x6bc` — Vehicle GPS coordinates (bytes `2..4` longitude, bytes `5..7` latitude, zero until lock)
  - `bus 0 0x6b1` — Vehicle RTC clock (hours/minutes/seconds)
  - `bus 0 0x660` — Ignition-on elapsed timer (`100 ms` ticks)
  - `bus 0 0x672` — Slowly drifting vehicle telemetry (static/slow bytes across 20 min)
  - `bus 0 0x68d` — `Dash_State` (odometer / cluster state)
  - `bus 0 0x651`, `0x3fb`, `0x6cf`, `0x6bb` — Static body/AVH status + rolling counter
  - `bus 0 0x546`, `0x551` & `bus 1 0x500`–`0x502`, `0x54f`, `0x55a`, `0x6de` — 100% static zeros / counter
- **Conclusion:** The Central Gateway forwards vehicle GPS (`0x6bc`) and RTC (`0x6b1`) onto Chassis CAN, **not** Harman 11.6" CID ↔ Combination Meter Apple CarPlay TBT traffic—which remains isolated on Infotainment/Body CAN behind the gateway.
- **Decision:** Skip tapping Body/Infotainment CAN for now and use the **zero-wiring Tailscale HTTP + iPhone Shortcut Destination Bridge** below (which feeds `navd` + `mapsd` today **and** automatically feeds upstream's future `VISION_STREAM_MAP` model). Tapping Body CAN (e.g., behind the 11.6" CID into a USB-CAN adapter) remains an optional future convenience if zero-tap CarPlay TBT is ever wanted.

### 5.3 Primary Destination Bridge: Local Tailscale HTTP Endpoint + iPhone Shortcut

Your comma four already runs **Tailscale** (`os/modules/tailscale.nix`), and `navd.py` already routes from `Params().get("NavDestination")`:

1. **`nixpilot-nav-bridge` (tiny NixOS systemd service, Python stdlib `http.server`, ~60 lines):**
   - Listens on Tailscale interface (`:8082`, no public exposure).
   - `POST /nav` with JSON `{"latitude": 33.68, "longitude": -117.82, "name": "..."}` → writes `/data/params/d/NavDestination` (using openpilot `Params` or atomic JSON write) and returns `200 OK`.
   - `DELETE /nav` → removes `NavDestination`.
   - `GET /status` → returns current destination, GPS fix status, active `navInstruction` maneuver/distance, and `mapsd` frame health.
   - Supports **either** comma's `/v1/nav` proxy (comma prime / registered dongle) **or** a local `MAPBOX_TOKEN` secret file (e.g. `/data/nixpilot/mapbox-token` loaded via `EnvironmentFile=-/data/nixpilot/mapbox-token` in `comma.service`) so routing works reliably even without prime.
2. **iPhone Shortcut ("Drive with comma" + Apple Maps Share Sheet):**
   - **Share Sheet workflow:** Look up place in Apple Maps → Share → *"Drive with comma"* → extracts lat/lon → `POST http://comma:8082/nav` over Tailscale → immediately opens Apple Maps directions on CarPlay!
   - **Siri voice workflow:** *"Hey Siri, drive to Trader Joe's with comma"* → geocodes via Apple Maps action → `POST`s coordinates to comma → starts CarPlay Apple Maps navigation in one step.
   - Bonus: Because this populates real `NavDestination`, upstream `navd` + `mapsd` compute the full route, render the 256×256 Protomaps preview on the comma four HUD today, **and will automatically feed comma's `VISION_STREAM_MAP` model the day it ships in 2027**.

### 5.4 Unified Nav Source Priority Stack

| Priority | Source | Provides | Works today? | Works with 2027 `VISION_STREAM_MAP`? |
| --- | --- | --- | --- | --- |
| 1 | `navd` (`NavDestination` via iOS Shortcut/Tailscale or comma connect) | Full `navRoute` + `navInstruction` + `VISION_STREAM_MAP` HUD | Yes (`navd` + `mapsd` already in upstream) | **Yes (native)** |
| 2 | CarPlay MID CAN TBT parser *(if discovered on Bus 0/1 in Phase 0)* | `navInstruction` (maneuver + distance) | Yes (zero phone interaction) | No (no polyline; desire-only) |
| 3 | Manual low-speed blinker (`< 20 mph`) | `Desire.turnLeft` / `Desire.turnRight` | Yes (always works, zero nav) | N/A (manual override) |

---

## 6. Phased Implementation & Validation Plan

### Phase 0 — Baseline & Discovery (No code risk)

1. Enable `NavigationEnabled` manually on `ascent-2023-mainline-pix-sng`, push a test `NavDestination`, and verify on-device:
   - `navd` routes cleanly (check whether comma `/v1/nav` succeeds or if local `MAPBOX_TOKEN` is needed).
   - `mapsd` renders `VISION_STREAM_MAP` on `NavigationPanel` without pushing `modeld` past its 50 ms frame budget or raising peak CPU temp (`71 °C` baseline in `CAN_FINDINGS.md`)—watch `mapsd` CPU usage since `mapsd` runs at 20 Hz on CPU.
2. ~~Run the 5-minute CarPlay MID CAN Bus 0/1 sniff~~ — **DONE (2026-12-18):** confirmed from existing logs (`0000002f`–`00000037`) that CarPlay MID TBT does not appear on Bus 0 or Bus 1 (gateway-isolated on Infotainment/Body CAN; only vehicle GPS `0x6bc` and RTC `0x6b1` are bridged onto Bus 0).

### Phase 1 — Specialisation + Turn-Ready MADS + Blinker Turns

1. Add `nixpilot.navigationEnabled` and `nixpilot.earlyE2e` options to `os/modules/comma-system.nix`.
2. Create `patchsets/features/early-e2e/openpilot/`:
   - `EarlyE2ENavEnabled` param + toggle visibility
   - MADS turn-ready relaxation in `controlsd.py` (Section 4.1)
   - Stage A low-speed blinker → `Desire.turnLeft` / `turnRight` in `desire_helper.py`
   - Compact E2E desire HUD badge in `hud_renderer.py`
3. Wire `mainline-pix-sng-e2e` specialisation in `flake/pkgs.nix` + `nixos-profiles-ui`.
4. Verify all checks pass (`opendbc-safety-tests`, `opendbc-car-tests`, `opendbc-misra`, host unit tests for `DesireHelper` & MADS transitions, `nix flake check`).
5. **Road test (quiet residential / empty lot first):**
   - Confirm ~7 s live-switch from `mainline-pix-sng` → `mainline-pix-sng-e2e` with zero panda reflash.
   - Test 90° left and right turns at 8–15 mph and from a stop using blinker trigger while modulating speed with foot.
   - Audit logs with `scripts/analyze-route`: verify peak `steeringAngleDeg`, angle rate, zero panda safety faults, clean `opposing_override` takeover, and whether `modeld`'s `max(2.5, v_ego)` curvature floor needs tuning.

### Phase 2 — `navInstruction` → `Desire` + Tailscale Nav Bridge

1. Add `nixpilot-nav-bridge` NixOS module (`os/modules/nav-bridge.nix`) + iOS Shortcut template.
2. Wire Stage B `navInstruction` subscriber + speed-scaled maneuver distance trigger + guardrails in `desire_helper.py` / `modeld.py`.
3. Add unit tests simulating full Mapbox `navInstruction` countdowns (right turn, left turn, highway off-ramp, missed turn / reroute, `opposing_override` suppression, high-speed turn cap).
4. **Road test on familiar suburban route:** verify highway forks (`keepLeft`/`keepRight`), off-ramps, and residential 90° turns with driver foot controlling speed/stops.

### Phase 3 — CarPlay CAN TBT Bridge (Conditional on Phase 0) & Upstream 2027 Handoff

1. If Phase 0 finds CarPlay TBT frames on Bus 0/1 (or if Body CAN is later tapped), add an optional `carplay_navd` reader publishing fallback `navInstruction` when `NavDestination` is empty.
2. When comma publishes a `VISION_STREAM_MAP`-consuming driving model upstream, `mainline-pix-sng-e2e` simply drops the Stage B desire-injection trigger while keeping the **turn-ready MADS tuning**, **`NavigationEnabled`**, and **`nixpilot-nav-bridge` / iOS Shortcut** intact.
