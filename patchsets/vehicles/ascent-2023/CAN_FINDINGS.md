# Subaru Ascent 2023 CAN & Drive Findings

Empirical CAN bus observations from real drives on a 2023 Subaru Ascent (3-camera EyeSight, Global Gen2, angle LKAS, `subaru_d` harness) collected across routes `00000000`–`00000005` (~90 min engaged driving).

## Vehicle Identity & Bus Topology

- **Exact fingerprint:** `SUBARU_ASCENT_2023` (`flags=0x1c5`: `HAS_BSM | LKAS_ANGLE | GLOBAL_GEN2 | SEND_INFOTAINMENT | ASCENT_LKAS_ALERT`, `safetyParam=25`).
- **Geometry & learned vehicle params (`LiveParametersV2` + gyro yaw-rate calibration across routes `00000005`–`00000037`):** `wheelbase = 2.89 m` (113.8"), empirical **`steerRatio = 16.5`** (`16.25–16.70` measured across `15–75 mph` and `2–90°` in `00000037`, `local/0007` updated from `13.5` → `14.8` → `16.5`), `stiffnessFactor ≈ 1.00`, `slip_factor = -0.0005803744645408156`.
- **Comma four compute & thermal baseline (`00000005`, `00000010`, `0000002f`):** peak CPU `70.6–71.6 °C`, `modeld` `31.0–32.5 ms` avg (`31.1–37.4 ms` p95 vs `50 ms` 20 Hz budget).
- **ECU FW versions (read via OBD-II + comma):**
  - `abs`: `b'\xa5 #\x03\x01'` (added in `local/0005`)
  - `eps`: `b'%\xc0\xd0\x11'`
  - `fwdCamera`: `b'\x05!\x08\x1eL\x0e!\x08\x018'` (alternate `22 F1 00`: `b' \x02\x0e'`)
  - `engine`: `b'\xe5,\xa0p\x07'`
  - `transmission`: `b'\x04\xfe\xf6\x00\x00'`
- **Bus routing:**
  - **Bus 0 (`main`):** chassis/powertrain (`0x040` Throttle, `0x048` Transmission, `0x119` Steering_Torque, `0x11A` Steering_2, `0x139` Brake_Pedal, `0x228` BSD_RCTA, `0x390` Dashlights, `0x3AC` BodyInfo, `0x6BB` AVH request).
  - **Bus 1 (`alt`, untapped by `subaru_d`):** Gen2 EyeSight longitudinal + ABS/wheels (`0x040` Throttle, `0x139` Brake_Pedal, `0x13A` Wheel_Speeds, `0x13C` Brake_Status, `0x220` ES_Brake, `0x221` ES_Distance, `0x222` ES_Status, `0x22C` EyeSight distance/status mirror, `0x240` CruiseControl, `0x32B` AVH status, `0x6BB` AVH request).
  - **Bus 2 (`camera`, intercepted ↔ bus 0):** all EyeSight camera → car chassis/dash/LKAS/HBA messages.

## Complete 3-Camera EyeSight Bus-2 Inventory

Observed on bus 2 (`src == 2`) during active driving (needed if implementing `DISABLE_EYESIGHT` for full openpilot longitudinal):

| Address | Rate | Name / Role | Notes |
| --- | --- | --- | --- |
| `0x121` | 50 Hz | `ES_STATIC_2` | Keep-alive spoofed by `create_es_static_2` |
| `0x122` | 50 Hz | `ES_LKAS` | Legacy torque LKAS frame |
| `0x124` | 50 Hz | `ES_LKAS_ANGLE` | Active angle steering (`17-bit`, `0.01 deg/bit`, `SET_3`) |
| `0x22A` | 20 Hz | `ES_HighBeamAssist` | Auto High Beam (see below) |
| `0x321` | 10 Hz | `ES_DashStatus` | Dash cruise/HOLD status (`Cruise_State == 3` in HOLD) |
| `0x322` | 10 Hz | `ES_LKAS_State` | Dash LKAS lane lines & alerts |
| `0x323` | 10 Hz | `ES_Infotainment` | Center display alerts |
| `0x324`–`0x327` | 10 Hz | 3-camera EyeSight extra frames | Present on 2023+ 3-camera EyeSight; audit before `DISABLE_EYESIGHT` |
| `0x3C4` | 10 Hz | `ES_LKAS_Alert` | 3-camera hands-on / HUD LED / chime frame (see below) |
| `0x3C5`–`0x3C6` | 10 Hz | 3-camera EyeSight extra frames | Present on 2023+ 3-camera EyeSight; audit before `DISABLE_EYESIGHT` |
| `0x73F` | sporadic | Diagnostic / telemetry | Occasional non-periodic frames |

## Auto High Beam (`0x22A` `ES_HighBeamAssist`)

- **Bus & rate:** Bus 2 → Bus 0 at **20 Hz** (intercepted by the `subaru_d` harness).
- **Observed payloads (day + night route `00000008--0931016ec8`):**
  - Byte 0: Subaru additive checksum
  - Byte 1 low nibble: rolling 4-bit counter (`0x0`–`0xF`)
  - Byte 1 high nibble (`0x2`): bit 13 (`HBA_Available = 1`)
  - Byte 2: `0x0C` (daylight/low-beam standby), `0x00` (night low-beam idle), `0x1C` (night ADB/target tracking), **`0x3C` / `0x2C` / `0x38`** (bit `0x20` = high-beam request active)
  - Bytes 3–7: `00 80 ff 7f 00` (standby & open-road high-beam request)
- **3-camera EyeSight extra bus-2 idle payloads (route `00000008--0931016ec8`):**
  - `0x324`, `0x326`, `0x327`: `00 00 00 00 00 00 00 00` (2417/2417 frames)
  - `0x325` (`ES_STATIC_1`): `byte1_hi = 0x70`, `byte2 = 0xC0`, `bytes[3..7] = 00 00 00 00 00` (2405/2417 frames)
  - `0x3C5`: `00 00 00 10 40 00 00 00` (2417/2417 frames)
  - `0x3C6`: `00 00 00 00 00 0a 0a 0a` (idle)
- **`0x240` (`CruiseControl`, bus 1):** Byte 5 bit 0 (`Cruise_On`) and bit 1 (`Cruise_Activated`) stay `0` on the 2023 3-camera Ascent even while ACC is engaged (`00000010`: only bit 2 `0x04` flips when engaged, `Cruise_On` never sets). All steering-wheel cruise buttons are wired directly to EyeSight and normally appear on bus 1 `0x221` (`ES_Distance`) & `0x22C` byte 7 (`0x01` = Main/Cancel, `0x02` = Set/-, `0x04` = Res/+), with zero correlation on any other bus 0/1/2 CAN ID (`00000010` 21-press bit scan).
- **Longitudinal / `DISABLE_EYESIGHT` implementation (`ascent-2023-long`):** `create_es_highbeamassist` in `subarucan.py` re-implements Auto High Beam directly on `0x22A` (requesting `0x3C` when engaged `> 22 mph` with no lead vehicle ahead, dipping to `0x0C` when a lead is present or speed drops).

## `0x3C4` (`ES_LKAS_Alert`) Payloads & Suppression (`local/0006`)

All payloads observed on bus 2 during engaged driving (routes `00000002`, `00000004`, `00000005`), formatted as `(LKAS_Alert, LKAS_Alert_Msg, LKAS_HUD_Lights, ACC_Lead_LED)`:

| Payload `(alert, msg, hud, acc)` | Meaning | Handling in `local/0006` |
| --- | --- | --- |
| `(0, 0, 0, 0)` / `(0, 0, 0, 1)` | Normal idle / green lead-tracked LED | Pass through |
| `(0, 1, 4, 0)` | `Keep_Hands_On_Wheel` + `Yellow_2_Slow_Flash` | **Suppressed** while `latActive` |
| `(0, 7, 4, 0)` | `Keep_Hands_On_Wheel_Red_Flash` + `Yellow_2_Slow_Flash` | **Suppressed** while `latActive` |
| `(28, 7, 4, 0)` | `Audio_Ding_Ding` + hands-on nag | **Suppressed** while `latActive` |
| `(27, 0, 2, 0)` | `Audio_LKAS_disabled` + `Yellow_2_Rapid_Flash` | **Suppressed** while `latActive` |
| `(0, 0, 2, 0)` | `Yellow_2_Rapid_Flash` (after LKAS drop-out) | **Suppressed** while `latActive` |
| `(30, 0, 48, 0)` | `Audio_Repeated_Beep` + `Red_4_Flash` (escalated hands-on) | **Suppressed** while `latActive` |
| `(25, 0, 0, 0/1)` | `Audio_Lead_Car_Change` (stock ACC lead chime) | **Preserved** |
| `(14, 0, 0, 0/1)` | `Lead_Vehicle_Start_Alert` (stock ACC lead moved chime) | **Preserved** |
| `(0, 29, 0, 0/1)` | Dash message `29` (observed on ACC `SET/-` while X-MODE active, `00000057`) | **Preserved** |

When `visualAlert == VisualAlert.steerRequired` (e.g., `turn exceeds limit`), `0x3C4` passes through unmodified.

## CVT Paddle Shift (`0x048` `Transmission.Gear`, `#4128`)

- Normal Drive: byte 3 = `121`.
- Manual paddle-shift step 1: byte 3 = `137` (`129 + 8 * 1`, observed 374 frames on route `00000005`).
- Mapped cleanly to `GearShifter.drive` via cherry-picked `commaai/opendbc#4128` with zero `wrongGear` alerts.

## Stop-and-Go (HOLD) & Longitudinal Control

- **Stock EyeSight minimum set speed:** Hard **20 mph (30 km/h)** floor; EyeSight follows a lead car down to 0 mph and holds, but will not engage/set below 20 mph without taking over longitudinal control.
- **HOLD state (`segs 18, 20, 34, 35` of route `00000005`):**
  - `ES_DashStatus` (`0x321`, bus 2): `Cruise_State == 3` (`HOLD`)
  - `ES_Distance` (`0x221`, bus 1): `Cruise_Throttle == 808`, `Cruise_Resume == 0`, `Close_Distance` raw byte 5 = `62–136` (`~1.2–2.7 m` behind stopped lead; rises cleanly to `226–255` when lead departs)
  - `0x22C` (bus 1): byte 5 mirrors `Close_Distance` (`0x3e`–`0x88` → `0xe2`/`0xff`); byte 7 mirrors `Cruise_Resume` (`0x90` → `0x94`, bit 2)
- **Observed resume triggers:**
  - **Gas tap (`0x040` `Throttle_Pedal`):** `ped = 5..15` cleanly flips `0x221` `Cruise_Throttle` `808 → 2208` and clears HOLD. Empirical bytes on route `0000000b--8` (`t=5426.66s`): idle `ad 0c 98 02 00 00 00 c7` (`Off_Accel=0xC`, `Throttle_Cruise=0`, `Throttle_Combo=0`) → gentle tap `c7 0c 1d 03 05 28 28 06` (`Throttle_Pedal=5`, `Throttle_Cruise=40`, `Throttle_Combo=40`, `Off_Accel=0`).
  - **Bus-2 `0x040` SNG test (`0000000b--8/9` and `00000023--3/4`):** Both initial (`Off_Accel=0xC`) and updated (`Off_Accel=0`, `Throttle_Cruise=40`, `Throttle_Combo=40`, `Throttle_Pedal=15`, exact counter/checksum, bus-0 forwarding blocked) `0x040` bursts transmitted cleanly on bus 2 (`src=130`) at HOLD departure (`00000023--3 t=4855.98`, `00000023--4 t=4905.48`) and were completely ignored by EyeSight (`0x221` remained at `Cruise_Throttle=808` / HOLD). Conclusive proof that Gen2 EyeSight reads `0x040` (`Throttle`) from **bus 1 (`alt`)**, not bus 2.
  - **`RES/+` button:** flips `0x221` `Cruise_Resume = 1` (`0x22C` byte 7 `0x90 → 0x94`) and `Cruise_Throttle` `808 → 2208` with `ped = 0`.
- **Empirical `DISABLE_EYESIGHT` / `subaru-gen2-long` tests (`0000000c`, `0000000d`, `00000012`, `00000019`):**
  - **UDS silence works on 3-camera Ascent 2023 ONLY when `RPM == 0`:**
    - `0000000d` & `examples/ascent-2023/scripts/probe-subaru-uds` (`RPM == 0`, IG-ON): `02 10 03` → `06 50 03 00 32 01 c2` and `03 28 03 01` → `02 68 03` on bus 2 (`0x787`/`0x78F`) cleanly silenced EyeSight on bus 0, bus 1 (`0x220`–`0x222`, `0x22C`), and bus 2 (`0x122`, `0x124`, `0x321`–`0x327`, `0x3C4`–`0x3C6`), and EyeSight stayed 100% silent even after the engine started (`1314 RPM`, kept alive by `02 3E 80` TesterPresent).
    - `0000000c` (`RPM = 801`) & `00000012` (`RPM = 877`): `03 28 03 01` returned **`03 7F 28 22` (`NRC 0x22: conditionsNotCorrect`)** because the engine was already idling when fingerprinting completed (~7.7 s).
  - **Fixed & verified in `00000012` (`03d8de9`):**
    1. `CAN Bus Disconnected` — **FIXED** (`canValid=True`, `canTimeout=False`; EyeSight `ES_*` reads guarded behind `not DISABLE_EYESIGHT`).
    2. `Harness Relay Malfunction` — **FIXED** (`txBlocked=0`, `faults=[]`; `.check_relay = false` on bus-1 `0x220`/`0x221`/`0x222`).
    3. `LKAS Fault` (`Steer_Error_1 = 1`) — **FIXED** (`steerFaultPermanent=False`, zero dash errors/warnings; 50 Hz neutral `0x122` + 10 Hz `0x324`/`0x326`/`0x327`/`0x3C5`/`0x3C6` keep-alives satisfied EPS with bus-0 relay open).
  - **Cruise buttons via EyeSight UDS DID `0x1530` (`examples/ascent-2023/scripts/probe-subaru-uds`, verified after `28 03 01`):**
    - `03 28 01 01` (`disableTx`) returned `7F 28 12` (`subFunctionNotSupported`); `03 28 03 01` (`disableRxAndTx`) is the only supported sub-function.
    - Full 256-page DID discovery (`0x0000`–`0xFF00`) found live EyeSight switch DID **`0x1530`** (`03 22 15 30` on `0x787` bus 2 → single-frame `04 62 15 30 XX` on `0x78F`), which stays 100% live after `03 28 03 01` and reports the exact button bitmask: `0x01` = Main/Cancel, `0x02` = Set/-, `0x04` = Res/+.
    - Wired into `subaru-gen2-long` (`carcontroller.py` 20 Hz poll, `carstate.py` `buttonEvents`, `interface.py` `pcmCruise=False`, `subaru_global_2017.dbc` `ES_UDS_Response`, `subaru.h` RX check + falling-edge `SET`/`RES` `enter_controls()` + rising-edge `CANCEL` `exit_controls()`, passing `opendbc-safety-tests`, `opendbc-car-tests`, and `opendbc-misra`).
  - **First road test of `mainline-pix-long` with `DID 0x1530` (`00000020`, `98352be`):**
    - `disable_ecu` (`03 28 03 01` → `02 68 03`) at IG-ON + engine start worked cleanly (`canValid=True`, `steerFaultPerm=False`, `rxChkInv=False`, `faults=[]`, `cruiseAvail=True`).
    - Steering-wheel `DID 0x1530` buttons engaged (`SET/-`, `RES/+`), incremented `vCruise` (`38.4 → 59.2 kph` in 1 mph steps), and cancelled (`MAIN/CANCEL`) reliably; openpilot steered cleanly.
    - **Bus-1 longitudinal frames & `0x22B` SecOC vs `0x22C`/`0x22D` (`00000020` vs `00000010`):**
      - Even when `longActive=True` commanded `accel = +0.68 m/s²` (`00000020--3` `t=188.6s`), the car coasted down and ECM `0x240` stayed in fault/rejected state (`byte3=0x04, byte4=0x2a, byte5=0x08`) instead of stock engaged (`byte3=0xa4, byte4=0x12, byte5=0x04`), with a brief transmission warning flash on startup.
      - Full 8-segment analysis of stock ACC route `00000010` vs disabled-EyeSight route `00000020` reveals:
        - **Two extra 20 Hz EyeSight bus-1 frames** (both stop cleanly when `03 28 03 01` disables EyeSight; `0x22D` continues transmitting from another ECU):
          - **`0x22B` (SecOC-authenticated brake frame — 1:1 mirror of `0x220` `ES_Brake`):**
            - Byte `1` = exact `0x220` `Brake_Pressure` (`0x14=20`, `0x2f=47`, `0x35=53`, `0x3b=59`, `0x42=66`, `0x47=71`).
            - Byte `3` bit 6 (`0x40`) = `Cruise_Brake_Active` (same bit as `0x220` byte 4 bit 6); low nibble = 4-bit counter.
            - Byte `4` top 2 bits = 2-bit freshness counter (`00`/`40`/`80`/`C0`); remaining 30 bits = uniform cryptographic SecOC CMAC (8,646/8,646 unique frames, ~0.50 per-bit entropy, Hamming weight 15.54/32).
            - Across 2,693/2,695 acceleration frames, `0x22B` bytes `0..2` are `00 00 00` — **`0x22B` carries ZERO throttle, RPM, or `Cruise_Activated`**.
          - **`0x22C` (plain Subaru additive checksum — NO SecOC):** 20 Hz redundant mirror of `0x221` (`ES_Distance`, identical `Cruise_Throttle` bytes `2..3`, standard byte-0 Subaru checksum), with `byte1_hi = 0x70`, `byte3 |= 0x20`, `byte4 = 0x80 | (0x10 if brake)`, `byte5 = 0xFF`, and `byte7 = 0x90` when engaged (`0x50` / `0x00` when idle).
        - **Missing `0x221` defaults in `00000020`:** Because `CS.es_distance_msg` was `{}` when EyeSight was disabled, `create_es_distance` sent `Signal1=0` (stock `5`), `Signal2=0` (stock `1`), `Signal4=0` (stock `1`), and `Close_Distance=0` (stock `255`), AND `0x22C` was never sent.
      - **Hardware note:** Public teardowns (TechInsights) identify Subaru EyeSight Gen 4 as the **Veoneer SVS350** (AMD/Xilinx Zynq UltraScale+ `XAZU5EV` MPSoC + NXP `MC33FS8500B7ES` safety PMIC + NXP `TJA1057G` CAN transceivers).
      - **Road test with `0x22C` + stock `0x221` defaults (`0000002c`, `0fcb502`) — BREAKTHROUGH:**
        - Clean IG-ON `03 28 03 01` silenced EyeSight completely (`src=1` stopped at 200 frames; `src=129` sent 5,158 frames of `0x220`/`0x221`/`0x222`/`0x22C`, `0x78F` UDS buttons at 20 Hz, `rxChecksInvalid=False`, `steerFault=(False,False)`).
        - ECM `0x240` stayed healthy (`c6 12 08` IG-ON, `a4 1a 08` driving — no longer `04 2a 08` faulted).
        - **Pure openpilot longitudinal acceleration WORKED from 3 mph with ZERO SecOC key:**
          - `t=7740–7742`: `3.1 → 12.3 mph` at up to **`+1.41 m/s²`** (`gas=False, brk=False`, engine RPM climbing `1564 → 1929`).
          - `t=7772–7780`: `7.3 → 20.4 mph`, tracking `cmdAccel` within **`±0.05 m/s²`** (`cmdA=+1.06 → aEgo=+1.01`, `cmdA=+1.11 → aEgo=+1.19`, `cmdA=+0.83 → aEgo=+0.88`, `cmdA=+0.54 → aEgo=+0.47`).
        - **ABS/VDC hydraulic braking is confirmed strictly gated by `0x22B` SecOC:**
          - At `t=7761–7762` (`cmdA=-0.91`, `0x220 Brake_Pressure=156`) and `t=7783–7788` (`cmdA=-0.50`, `Brake_Pressure=86`), actual `aEgo` was only **`-0.15 m/s²`** (pure natural coasting drag, zero hydraulic braking).
        - **Engine braking, `0x121`, & deadband tuning (`subaru-gen2-long`):** Lowered `THROTTLE_LOOKUP_BP` from `[0, 2]` to `[-1.0, 0, 2]` → `[808, 1818, 3400]` (CVT engine braking on `cmdA < 0`), raised base `Cruise_RPM` to `1200` (matching stock EyeSight's exact `0x04b0` engaged floor from route `00000010` to eliminate the `+0.01..+0.08` coasting deadband), wired `0x222` `Brake_Lights` (bit 30) on `cruise_brake > 0`, and updated `0x121` (`ES_STATIC_2`, 50 Hz bus 2→0, plain Subaru checksum, `byte1 = 0x80 | cnt`, `byte2 = 0x01`) to mirror `Brake_Pressure` in bytes 4..5 (matching stock `00000010` & `00000005` where `0x121` leads `0x220` by ~40 ms). Because hydraulic braking still likely requires `0x22B` SecOC, `mainline-pix-long` remains strictly experimental while `mainline-pix-sng` (stock ACC + AEB + MADS) is the daily driver.
- **Two longitudinal paths (current status):**
  1. **Daily driver (`mainline-pix-sng`, stock ACC + AEB + MADS):** Keeps stock EyeSight hydraulic braking & AEB plus Always-On Lateral down to 0 mph (`subaru-gen2-mads`). Bus-2 `0x040` SNG resume is conclusively unsupported on Gen2 (EyeSight reads `0x040` from bus 1); auto-resume from HOLD + hybrid awake-EyeSight acceleration require an inline Red Panda cutting bus 1 (`P/U1 CAN` pins `14`/`2`) — see [DUAL_BUS_HARNESS.md](DUAL_BUS_HARNESS.md) for the `mpurnell1` CAN-bridged Red Panda architecture and the two empirical non-lead deceleration test tracks (elevated `Cruise_RPM` CVT engine braking and bounded virtual-downhill speed spoofing).
  2. **Experimental openpilot longitudinal (`mainline-pix-long`):** All 4 `DISABLE_EYESIGHT` blockers are fixed and native openpilot acceleration (`0x221` + `0x22C` + `0x222`) + CVT engine braking (`Cruise_Throttle = 808`) work from 3 mph; hydraulic friction braking (`0x220` + `0x22B` SecOC) remains gated by `0x22B` authentication. Note: `0001-Subaru-Gen2-longitudinal-and-AHB.patch` currently clamps `apply_rpm` flat at `1200` for `actuators.accel < 0`, yielding only `~-0.15 m/s²` coasting drag (`0000002c`, matching `mpurnell1`'s `_ASCENT_2023_LONG` `THE_DECEL_V` of `0.0` to `-0.25 m/s²`); higher `Cruise_RPM` under closed throttle (`808`) has not yet been swept.

## Auto Vehicle Hold (`0x6BB` / `0x32B`), Blind Spot (`0x228`), X-MODE / VDC / HDC (`0x393` / `0x328`), & Extra Frames (`0x23B`, `0x3C6`)

- **Head-Unit Chassis Toggles (`0x6BB`, bus 0 & 1, plain Subaru checksum) & Auto Vehicle Hold (`0x32B`):**
  - `0x6BB` byte 2 carries momentary (~170 ms) touchscreen toggle pulses (`rolling counter` in byte 1, Subaru checksum in byte 0):
    - **`0x01`:** Auto Vehicle Hold (AVH) toggle (`00000005 seg 30`, `t=5119.13`: `54 03 01 01 00 80 0e 00`).
    - **`0x04` / `0x08`:** VDC OFF / VDC ON touch pulses (`00000057 seg 0`: `60 0c 04 01 00 80 0e 00` at `+20.80s` → `0x328 byte 4 = 0x01`; `5f 07 08 01 00 80 0e 00` at `+25.69s` → `0x328 byte 4 = 0x00`).
  - AVH Status (`0x32B`, bus 0/1): `1c 01 00 a0 01 00` (driving), `1c 81 00 e2 00 00` (stopped/holding, paired with `0x13C byte 1 hi = 0x40`), `1c 22 08 a0 00 00` (Park/EPB); byte 2 bit `0x04` (`0x1c` vs `0x18` in `0000002f`) reflects EyeSight active vs disabled.
- **X-MODE, Deep Snow/Mud, VDC-OFF & Hill Descent Control (HDC) (`00000057`, 29 segs diffed vs `00000056`):**
  - **Zero new CAN IDs:** All mode selection, status, and HDC activity rides on 6 existing plain-checksum Bus 0/1 IDs (no SecOC). `0x328` (10 Hz, bus 0 & 1) is the **VDC / X-MODE / HDC status** frame (not BSM).
  - **Propagation chain & exact bitmasks** (stationary & moving toggles in `00000057` `s00`, `s01`, `s02`, `s03`, `s23`–`s28`):

| CAN ID | Bus | Rate | Role | Normal | VDC OFF | Snow/Dirt | Deep Snow/Mud | HDC Active Braking |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `0x393` | 0, 1 | 10 Hz | Primary X-MODE selector *(fires first; gateway-bridged `dt_med = 0.000 ms`)* | `b3 = 0x10` | `0x10` | **`0x30`** (`+0x20`) | **`0x70`** (`+0x60`) | `0x30` / `0x70` |
| `0x240` | 1 | 20 Hz | ECM `CruiseControl` ack *(+20 ms)* | `b6 = 0x2a` | `0x2a` | **`0x2c`** | **`0x2d`** | `0x2c` / `0x2d` |
| `0x241` | 1 | 20 Hz | TCM `Cruise_Status` ack *(+20 ms)* | `b6 lo = 0x0` | `0x0` | **`0x4`** | **`0x5`** | `0x4` |
| `0x139` | 0, 1 | 50 Hz | ABS/VDC `Brake_Pedal` *(+70 ms)* | `b4 lo = 0x8` (`0xc` brk) | `0x8` | **`0x9`** (`0xd` brk) | **`0x9`** (`0xd` brk) | **`0xe`** (`Brake_Lights=1` + HDC bit `0x02`, `ped=0`) |
| `0x221` | 1 | 20 Hz | EyeSight `ES_Distance` *(+80 ms)* | `b4 = 0x82` | `0x82` | **`0x86` (`Cruise_Soft_Disable=1`)** | **`0x86` (`Cruise_Soft_Disable=1`)** | `0x86` (ACC blocked) |
| `0x328` | 0, 1 | 10 Hz | VDC / X-MODE / HDC status *(+160 ms)* | `b4 = 0x00` | **`0x01`** (TCS/VDC off) | **`0x08`** (X-MODE) | **`0x09`** (`0x08 \| 0x01`, X-MODE + TCS off) | **`0x10`** (HDC active) |
| `0x13C` | 1 | 50 Hz | ABS/VDC `Brake_Status` | `b1 hi = 0x00`, `b7 = 0x23` | unchanged | unchanged | unchanged | **`b1 hi = 0x40`** (active hydraulic hold/pump; same bit as AVH), `b7 = 0x23` (`ES_Brake=0`) |

- **Speed thresholds (`00000057 s03`):** Enters standby at **`19.6 mph`** (`0x328 b4: 0x08 → 0x00`, `0x393` stays `0x30`), auto-re-engages below **`11.5 mph`** (`0x328 b4 → 0x08`), and fully cancels at **`24.8 mph`** (`0x393: 0x30 → 0x10`, `0x241: 0x14 → 0x10`).
- **HDC braking is 100% internal to ABS/VDC (`0x7B0`) — no non-SecOC CAN brake backdoor:** Across all 5 downhill HDC braking events (`s02` 12.4 s @ 5 mph, `s24` 1.0 s @ 10.6 mph, `s26` 8.4 s @ 12–13 mph, `s27` 7.2 s @ 11–12 mph, `s28` 1.0 s @ 1.5 mph), caliper pressure (`0x138 Brake_1/2`) climbed from `0/0` to `6/4` with feet off both pedals while **`0x220` (`ES_Brake`) and `0x22B` (SecOC brake) remained 100% zero**, `0x040` `Throttle_Cruise` remained `0`, and **no external CAN brake-request message** appeared on Bus 0 or Bus 1 (SecOC frames `0x145`/`0x151`/`0x153`/`0x155`/`0x157` were confirmed to be sensor mirrors, e.g. `0x145 b2` = RPM, `0x155 b2` = `0x139` speed).
- **EyeSight ACC interaction (`00000057 s24`):** EyeSight immediately sets `0x221` `Cruise_Soft_Disable = 1` when X-MODE activates and rejects all `SET/-`/`RES/+` presses (`0x3C4 msg = 29`). Turning X-MODE off at `s24 +1482.2 s` allowed `SET/-` at `7.4 mph` to engage stock ACC (`vSet = 20 mph` floor, `+1.28 m/s²`), and re-enabling X-MODE immediately cancelled ACC.
- **AWD "diff lock" (MPT transfer clutch) & off-pedal CVT drag:** No separate CAN ID exists for center-clutch lockup; the TR690 wet Multi-Plate Transfer clutch is driven directly by the TCM (`0x241`) and brake-LSD by VDC (`0x328`) in response to the single `0x393` mode broadcast. Offline closed-throttle coasting analysis (`4–16 mph`, `gas=0`, `brake=0`, `BL=0`) showed virtually identical engine RPM in Normal (`med 1033 RPM` @ 5–10 mph) vs X-MODE (`med 990 RPM` @ 5–10 mph; `1063–1125 RPM` @ 10–15 mph) because the torque converter stays unlocked near idle — HDC relies on ABS/VDC hydraulic brake pumping rather than elevated CVT ratio drag.
- **Blind Spot Radar (`0x228` `BSD_RCTA`, bus 0 — verified across `00000005`, `0000002d`, `0000002f`):**
  - `0x228` does **not** time out when LH radar DTC `B2328` trips; instead **byte 2 bit 5 (DBC bit `21`, `0x48 → 0x68`)** latches permanently to `1` until key-off and silences `L_ADJACENT` (`0x02`) / `L_APPROACHING` (`0x08`) (`0` frames after dropout across all 3 routes) while `R_ADJACENT` (`0x01`) / `R_APPROACHING` (`0x04`) keep working (`199` frames in `00000005` after dropout).
  - Byte 2 bit 0 (`0x01`, `0x48 → 0x49` / `0x68 → 0x69`) indicates Reverse / RCTA active.
  - EyeSight logs companion DTC `B28BC` (`0x737`/`0x73F` diagnostic frames) at the exact dropout timestamp (`00000005 s7 t=3743.33`).
- **`0x23B` (Bus 1 SecOC):** Byte 1 mirrors `Close_Distance` (`0xFF` clear, `0x40..0x7e..0xee` close lead range) with a 4-byte SecOC CMAC.
- **3-Camera EyeSight extra frames (`00000005`, `00000010`, `0000002f`):**
  - `0x324`, `0x326`, `0x327`: 100% zeros (`00 00 00 00 00 00`) across >10,000 driving frames; `0x3C5`: static `00 10 40 00 00 00`.
  - `0x3C6`: byte 5 varies live (`02`, `03`, `05`, `07`, `0a`) plus `0x80` & byte 2 `0x10` during driving.
- **CVT longitudinal plant (`0000002f`, `N = 14,978` engaged frames):**
  - Best `Cruise_Throttle → aEgo` lag: `0.00–0.15 s` (`r = 0.818`, matching default `longitudinalActuatorDelay = 0.15 s`).
  - Empirical steady-speed (`|aEgo| < 0.05`) rolling-resistance throttle: median `2070` at `5–15 mph`, `2236` at `25–36 mph`. Closed-loop `kiV = [0.8, 0.6, 0.4]` + Ascent piecewise throttle curve tracked `cmdAccel` within `±0.01 m/s²` (`+1.72` vs `+1.72`) and held `map = 35.0 mph` dead-on (`34.8–35.0 mph`).
- **Cold-boot UDS fingerprinting collision (`00000030`/`33`/`34` vs `00000024`/`2c`/`36`):**
  - After a fresh deploy or reboot clears `CarParamsCache` (`CLEAR_ON_MANAGER_START`), starting `elm327` OBD-mux toggles + `0x746`/`0x787` UDS FW queries `< 3.5 s` after cold ignition start (`2.75 s` in `00000034`, `3.10 s` in `00000033`, `3.43 s` in `00000030`) collides with EyeSight/EPS's ~6 s power-on self-test and trips both `0x221 Cruise_Fault` and `0x119 Steer_Error_1` at `dt = 6.2–6.4 s` before openpilot sends a single `0x124` frame.
  - Queries starting `>= 3.88 s` (`00000024`, `0000002c`) or skipped via `CarParamsCache` (`00000036`, 49 min drive, 0 steer faults) boot cleanly. Fixed by waiting `6.5 s` in `card.py` before uncached `get_car()` (`patchsets/vehicles/ascent-2023/openpilot/0001-card-wait-for-cold-boot-POST-before-uncached-FW-query.patch`).

## EPS Angle Limit (`±200.00°`) & Stock `0x124` Raw-Byte Verification

Full cross-model analysis, comma connect raw-byte tables, and speed-vs-angle math live in [`EPS_ANGLE_LIMIT.md`](EPS_ANGLE_LIMIT.md). Summary:

- **Hardwired EPS firmware ceiling (`±200.00°`):** Stationary 50 Hz CAN sweep (`eps_test_stationary_sweep_20261220_085354`) proved active LKAS wheel travel hard-clamps at **exactly `±200.00°`** (`20,000` raw `0.01°` ticks), while commanding past `200°` trips permanent `Steer_Error_1` + EyeSight `Cruise_Fault` at **`223–232°` moving** (`00000039 seg 41`, `00000042 seg 6`) or **`280°` stationary**.
- **Shared across Subaru `LKAS_ANGLE` models:** Independently hit on **2025 Crosstrek** (`commaai/opendbc#2864` / `jacobwaller`: `190, # deg, EPS faults above ~200`) and **2025 Legacy** (`StarPilot` commit `cb3ebdd0`: `200°` active clip / `210°` cutout). Upstream PR `#3946`'s `450°` claim is almost certainly confounded by `ES_LKAS_ANGLE` mirroring wheel angle to full lock while `LKAS_Request=0` or during manual driver steering.
- **No hidden unlock bits in `0x124` / `0x122` / `0x121`:** Audited **15,000 / 15,000** stock EyeSight (`src=2`) frames across 5 public comma connect / CI `rlog.zst` segments (Ascent 2023 ×2 including 281 active `LKAS_Req=1` frames, Crosstrek 2025, Outback 2023, Forester 2022):
  - `0x124` Byte 1 bits `13..15` = `0` and Bytes `2..4` (bits `16..39`) = `00 00 00` in **100.00%** of frames; active Byte 7 top bits = `0x30` (`SET_3=3`, matching `create_steering_control_angle` bit-for-bit; `0x20` only appears while `LKAS_Req=0`).
  - `0x122` (`ES_LKAS`) = static `00 20 00 00 00 00 00 00` (minus checksum/counter) across all 5 routes even during active `0x124` steering.
- **Speed dependence (`wb = 2.89 m`, `sr = 16.5`):** Moving does not raise the `200°` limit (faults occur sooner than stationary), and above `~16 mph` Panda's ISO lateral-acceleration safety limit (`3.59 m/s²`) already drops below `198°` (`128°` @ 20 mph, `84°` @ 25 mph, `46°` @ 35 mph). Below `16 mph`, `198°` gives `R_min ≈ 13.8–14.2 m` (`45–47 ft`).
