# Subaru Ascent 2023 checklist

Vehicle-specific validation checklist for the `ascent-2023` patchset. Burn these down when comma 4 hardware is available.

## Before hardware (OBD-II adapter)

- [x] **FW versions.** Read with `patchsets/vehicles/ascent-2023/scripts/read-subaru-fw` on 2026-12-13. The ABS version `b'\xa5 #\x03\x01'` was new and is added (`local/0005`). The car matches `SUBARU_ASCENT_2023` exactly with `match_fw_to_car`.
  - abs `b'\xa5 #\x03\x01'`, eps `b'%\xc0\xd0\x11'`, fwdCamera `b'\x05!\x08\x1eL\x0e!\x08\x018'`, engine `b'\xe5,\xa0p\x07'`, transmission `b'\x04\xfe\xf6\x00\x00'`
  - Camera alternate version (22 F1 00): `b' \x02\x0e'`
  - Without the camera version there is no exact match. Confirm on the comma that the camera answers.
- [ ] **Head unit version.** `F61WMM203-670` is the infotainment version. It is not a fingerprint. Only record it.

## First drive: dashcam mode, no steering

- [x] **Fingerprint.** Confirmed exact match `SUBARU_ASCENT_2023` (`flags=0xc5`) without forced fingerprint on routes `00000000`–`00000004`.
- [x] **ES_Status (0x222) on bus 1.** Confirmed present on bus 1; openpilot engages/disengages cleanly across 46+ min of engaged driving (`00000002`, `00000004`).
- [x] **Steering_2 (0x11A) angle.** Confirmed matching sign and scale (`max_angle=488.9 deg`, `faultTemp=0`, `faultPerm=0`).
- [x] **Wheel speeds (0x13A) on bus 1.** Confirmed on bus 1; zero `safetyTxBlocked` during engaged driving.
- [x] **ES_LKAS_ANGLE (0x124).** Confirmed working in active steering (`max_des=96.5 deg`, `faultTemp=0`, `faultPerm=0`, assisted lane changes working).
- [x] **3-camera EyeSight.** Confirmed working; difference from 2-camera Outback is `0x3C4` (`ES_LKAS_Alert`, 10.1 Hz on bus 2 → bus 0), handled by `local/0006`.
- [ ] **Hybrid or other variants.** Not applicable to the Ascent, but record the trim and the EyeSight version.

## First engagement

- [x] **Safety geometry.** Updated from Crosstrek/Forester (steer ratio 13.0, wheelbase 2.67) to Ascent 2023 (steer ratio 13.5, wheelbase 2.89, `slip_factor = -0.0005803744645408156`) in both `SUBARU_STEERING_PARAMS` (`subaru.h`) and `get_safety_CP()` (`carcontroller.py`) via `local/0007`.
- [ ] **Max angle 450 deg.** This is from fleet data on other cars. bravochar used 650 deg and StarPilot 545 deg on the Ascent. Confirm that the EPS does not fault near the limit.
- [ ] **Engage while the driver steers.** The release-wait commit holds the steering until the driver releases the wheel. Confirm that there is no EPS fault when you engage in a curve.
- [ ] **Low-speed filter.** Confirm that there is no oscillation below 10 m/s.
- [x] **CVT gear.** Cherry-picked `commaai/opendbc#4128` (`a748b0a4`, maps CVT manual paddle-shift steps 1–8 to `D` in `subaru_global_2017.dbc` so tapping a paddle doesn't raise `wrongGear`). Confirm on hardware if using paddles.
- [ ] **Brake disengage and resume.** bravochar added "disengage on brake" and "resume only when the driver is not steering". Compare them with upstream behavior and decide whether to add them.
- [x] **0x3C4 alert.** Confirmed on engaged drives `00000002`/`00000004`: `(alert=0, msg=1, hud=4)` (90x hands-on + yellow slow flash), `(alert=27, msg=0, hud=2)` (9x LKAS disabled + yellow rapid flash), `(alert=0, msg=0, hud=2)` (7x yellow rapid flash), while `(alert=25, msg=0, hud=0)` (21x lead car change) is preserved. Refined `local/0006` to suppress all three hands-on/LKAS-off payloads and preserve `alert=25`.

## Patchset maintenance

- [ ] **Upstream progress.** Watch commaai/opendbc #3945-#3949. When they merge, remove the fetched commits, the vendored safety commit, and `local/0003`/`0004` where upstream has the same change.
- [ ] **StarPilot comparison.** StarPilot's opendbc already has its own Ascent 2023 angle code (an Ascent start-up sequence in `carcontroller.py`, `LKAS_ANGLE` in `carstate.py`, Ascent FW versions). Compare it with this patchset (elkoled stack + local fixes: vehicle speed in safety, owner's ABS FW) before porting anything.
- [ ] **Safety replay.** After the first drives, run `safety_replay` on the Ascent routes to replay real CAN data through the panda safety code.

## Read the car's FW versions without comma hardware

`scripts/read-subaru-fw` reads the ECU firmware versions through a BLE ELM327 OBD-II adapter (macOS or Linux, needs `uv`).
It sends only the read-only requests that openpilot uses to fingerprint the car, and prints the result in the format of `fingerprints.py`.

```bash
patchsets/vehicles/ascent-2023/scripts/read-subaru-fw --id F2FEC676-160A-7C16-4043-E8AE6F35570E --log elm.log
```
