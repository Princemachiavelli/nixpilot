# Subaru Ascent 2023 checklist

Vehicle-specific validation checklist for the `ascent-2023` patchset. Burn these down when comma 4 hardware is available. Empirical CAN/drive findings (3-camera bus-2 inventory, `0x22A` Auto High Beam, `0x3C4` payload table, Gen2 HOLD/SNG, and `0x6BB` AVH) are recorded in [CAN_FINDINGS.md](CAN_FINDINGS.md).

## Before hardware (OBD-II adapter)

- [x] **FW versions.** Read with `patchsets/vehicles/ascent-2023/scripts/read-subaru-fw` on 2026-12-13. The ABS version `b'\xa5 #\x03\x01'` was new and is added (`local/0005`). The car matches `SUBARU_ASCENT_2023` exactly with `match_fw_to_car`.
  - abs `b'\xa5 #\x03\x01'`, eps `b'%\xc0\xd0\x11'`, fwdCamera `b'\x05!\x08\x1eL\x0e!\x08\x018'`, engine `b'\xe5,\xa0p\x07'`, transmission `b'\x04\xfe\xf6\x00\x00'`
  - Camera alternate version (22 F1 00): `b' \x02\x0e'`
  - Without the camera version there is no exact match. Confirm on the comma that the camera answers.
- [x] **Head unit version.** Verified via UDS on `0x7D0/0x7D8` (`Cockpit Control`): `sw='1WMM203670'` (`F61WMM203-670`). Infotainment version only, not used for fingerprinting.
- [x] **Physical steering lock angle.** Measured symmetric lock-to-lock via `scripts/probe-subaru-obd`: **`~±485°–490°`** (`~2.7` turns; ABS `0x7B0` DID `0x1029` = `481°–483°`, EPS `0x746` DID `0x1041` = `493.4°` on both left and right stops). Validates the `450°` limit in `ascent-2023`.
- [x] **Additional ECUs & OBD-II gateway behavior.** Full UDS scan (`scripts/probe-subaru-obd`) identified:
  - `0x763/0x76B` (`Central gateway`) blocks all passive broadcast CAN frames (`0x11A`, `0x124`, `0x222`, `0x228`, `ATMA`) at the OBD-II port — inline Subaru D harness at EyeSight is required for passive bus capture.
  - `0x785/0x78D` (`Monocular Camera`, `XCS30` / `GSP3-XCS30-M0000`) confirmed as the 3rd EyeSight camera ECU.
  - `0x742/0x74A` (`RADAR ASSY B&S LH`, Master) and `0x743/0x74B` (`RADAR ASSY B&S RH`, Slave), `sw='040100'`.
  - `0x7B3/0x7BB` (`SteeringAngleSensor`).
- [x] **LH blindspot radar fault & `bsmUnavailable` handling.** Isolated intermittent BSM disablement to LH radar `0x742` tripping `B2328-00` misalignment (`0x103B` offset `+77` vs RH `0x103C` `+8`; EyeSight companion `B28BC-00`; see `BSD_RADAR_DEBUG.md`). Implemented `CarState.bsmUnavailable` + `EventName.bsmUnavailable` warning (and StarPilot ALC inhibit) in `Princemachiavelli/{opendbc,openpilot,StarPilot}` (`bsm-unavailable`); see `BSM_UNAVAILABLE_NEXT_STEPS.md`.

## First drive: dashcam mode, no steering

- [x] **Fingerprint.** Confirmed exact match `SUBARU_ASCENT_2023` (`flags=0xc5`) without forced fingerprint on routes `00000000`–`00000004`.
- [x] **ES_Status (0x222) on bus 1.** Confirmed present on bus 1; openpilot engages/disengages cleanly across 46+ min of engaged driving (`00000002`, `00000004`).
- [x] **Steering_2 (0x11A) angle.** Confirmed matching sign and scale (`max_angle=488.9 deg`, `faultTemp=0`, `faultPerm=0`).
- [x] **Wheel speeds (0x13A) on bus 1.** Confirmed on bus 1; zero `safetyTxBlocked` during engaged driving.
- [x] **ES_LKAS_ANGLE (0x124).** Confirmed working in active steering (`max_des=96.5 deg`, `faultTemp=0`, `faultPerm=0`, assisted lane changes working).
- [x] **3-camera EyeSight.** Confirmed working; difference from 2-camera Outback is `0x3C4` (`ES_LKAS_Alert`, 10.1 Hz on bus 2 → bus 0), handled by `local/0006`.
- [ ] **Hybrid or other variants.** Not applicable to the Ascent, but record the trim and the EyeSight version.

## First engagement

- [x] **Safety geometry.** Updated from Crosstrek/Forester (steer ratio 13.0, wheelbase 2.67) to Ascent 2023 (steer ratio 13.5, wheelbase 2.89, `slip_factor = -0.0005803744645408156`) in both `SUBARU_STEERING_PARAMS` (`subaru.h`) and `get_safety_CP()` (`carcontroller.py`) via `local/0007`. Validated on route `00000005` (44 min, 0–60.6 mph, `max_des=158.3 deg`, 0 EPS faults).
- [ ] **Max angle 450 deg.** OBD-II lock-to-lock measurements confirmed physical stops at **`~±485°–490°`** symmetric, so `450°` sits safely inside physical lock while bravochar (`650°`) and StarPilot (`545°`) exceed the mechanical stops. Confirm that the EPS does not fault near `450°` (verified up to 158.3 deg desired / 490 deg manual with 0 faults).
- [x] **Engage while the driver steers.** Validated on route `00000005` with zero EPS faults.
- [x] **Low-speed filter.** Validated on route `00000005` with zero EPS faults or oscillation.
- [x] **CVT gear.** Cherry-picked `commaai/opendbc#4128` (`a748b0a4`, maps CVT manual paddle-shift steps 1–8 to `D` in `subaru_global_2017.dbc`). Confirmed on route `00000005` (`Transmission.Gear == 137`, manual step 1, 374 frames, zero `wrongGear`).
- [x] **Brake disengage and resume.** Confirmed clean brake disengage both while moving and at standstill on route `00000005` (0 EPS faults; all `safetyTxBlocked` were single edge frames on `controlsAllowed=False`).
- [x] **0x3C4 alert.** Validated on route `00000005`: suppressed 1,155 hands-on/LKAS-off frames while preserving `alert=25` (151x) and `alert=14` (43x); added `48` (`Red_4_Flash`) to `LKAS_Alert in (27, 30)` to clear the remaining 66 escalated `(30, 0, 48)` red HUD flashes.

## Patchset maintenance

- [ ] **Upstream progress.** Watch commaai/opendbc #3945-#3949. When they merge, remove the fetched commits, the vendored safety commit, and `local/0003`/`0004` where upstream has the same change.
- [x] **StarPilot comparison.** Audited StarPilot vs `ascent-2023` (elkoled) in `SUBARU_ASCENT_2023_AUDIT.md`. Found StarPilot `stable` was missing 4 of 5 owner Ascent 2023 FW versions (`abs`, `fwdCamera`, `engine`, `transmission`) and uses a `545°` angle cap (above physical `~±485°–490°` stops). Added all 4 missing FW versions + `bsmUnavailable` handling in `Princemachiavelli/StarPilot` `bsm-unavailable` (`3d78edd`).
- [ ] **Safety replay.** After the first drives, run `safety_replay` on the Ascent routes to replay real CAN data through the panda safety code.

## Read the car's FW versions without comma hardware

`scripts/read-subaru-fw` reads the ECU firmware versions through a BLE ELM327 OBD-II adapter (macOS or Linux, needs `uv`).
It sends only the read-only requests that openpilot uses to fingerprint the car, and prints the result in the format of `fingerprints.py`.

```bash
patchsets/vehicles/ascent-2023/scripts/read-subaru-fw --id F2FEC676-160A-7C16-4043-E8AE6F35570E --log elm.log
```
