# TODO: open questions and risks

Burn these down when the comma 4 hardware is available. Patchset: `ascent-2023`.

## Before hardware (OBD-II adapter)

- [x] **FW versions.** Read with `scripts/read-subaru-fw` on 2026-12-13. The ABS version `b'\xa5 #\x03\x01'` was new and is added (`local/0005`). The car matches `SUBARU_ASCENT_2023` exactly with `match_fw_to_car`.
  - abs `b'\xa5 #\x03\x01'`, eps `b'%\xc0\xd0\x11'`, fwdCamera `b'\x05!\x08\x1eL\x0e!\x08\x018'`, engine `b'\xe5,\xa0p\x07'`, transmission `b'\x04\xfe\xf6\x00\x00'`
  - Camera alternate version (22 F1 00): `b' \x02\x0e'`
  - Without the camera version there is no exact match. Confirm on the comma that the camera answers.
- [ ] **Head unit version.** `F61WMM203-670` is the infotainment version. It is not a fingerprint. Only record it.

## First drive: dashcam mode, no steering

- [ ] **Fingerprint.** Confirm that the car matches `SUBARU_ASCENT_2023` without a forced fingerprint.
- [ ] **ES_Status (0x222) on bus 1.**
  - The elkoled stack reads the cruise state from `ES_Status` and makes it a 20 Hz RX check in the panda safety.
  - bravochar's Ascent fork uses `ES_Brake`, which is the older approach. elkoled says `ES_Brake->Cruise_Activated` can stay on after the driver brakes at a stop.
  - If the Ascent does not send `ES_Status`, the RX check fails and openpilot does not engage. That failure is safe.
  - Confirm the message and the `Cruise_Activated` bit in cabana, and confirm that it goes off when you brake at a stop.
- [ ] **Steering_2 (0x11A) angle.** Confirm the sign and the scale against the wheel. The panda safety reads the measured angle from this message.
- [ ] **Wheel speeds (0x13A) on bus 1.** Confirm that the vehicle speed in the panda safety agrees with `vEgo`. The angle limits depend on it. The rebase lost this code once; see `local/0004`.
- [ ] **ES_LKAS_ANGLE (0x124).** Record the stock EyeSight 0x124 messages from the camera. Compare the bit layout and the range with the DBC (17 bit, 0.01 deg/bit, `SET_3`).
- [ ] **3-camera EyeSight.** No fork has code for the camera count. Confirm that nothing on the bus is different from the 2-camera Outback 2023 logs.
- [ ] **Hybrid or other variants.** Not applicable to the Ascent, but record the trim and the EyeSight version.

## First engagement

- [ ] **Safety geometry.** The panda and the car controller use Crosstrek geometry (steer ratio 13.0, wheelbase 2.67), the lowest ratio of the angle LKAS cars. On the Ascent (13.5 / 2.89) the angle-rate limits are stricter than necessary.
  - If the car understeers in curves or reaches the steering limit, measure the Ascent values.
  - Change `SUBARU_STEERING_PARAMS` in `subaru.h` and `get_safety_CP()` in `carcontroller.py` together. If they disagree, the panda blocks frames and the EPS faults.
- [ ] **Max angle 450 deg.** This is from fleet data on other cars. bravochar used 650 deg and StarPilot 545 deg on the Ascent. Confirm that the EPS does not fault near the limit.
- [ ] **Engage while the driver steers.** The release-wait commit holds the steering until the driver releases the wheel. Confirm that there is no EPS fault when you engage in a curve.
- [ ] **Low-speed filter.** Confirm that there is no oscillation below 10 m/s.
- [ ] **CVT gear.** sparkcyf reported wrong-gear disengagements on an Outback 2023 from an undefined gear value in the DBC (commaai/opendbc#4128). Check whether the Ascent has the same problem, and cherry-pick the fix if it does.
- [ ] **Brake disengage and resume.** bravochar added "disengage on brake" and "resume only when the driver is not steering". Compare them with upstream behavior and decide whether to add them.
- [ ] **0x3C4 alert.** StarPilot detects 0x3C4 on the camera bus (`ASCENT_LKAS_ALERT`). Check whether the car sends it and what it does.

## Build and deployment

- [ ] **Panda firmware.** The Nix build is a compile check only. On the device, `pandad` builds and flashes its own firmware. Confirm that the device build uses `-DALLOW_DEBUG` (no `RELEASE` env), because the angle LKAS safety needs it.
- [ ] **Compiler.** The `panda-fw-<ps>` package uses nixpkgs `gcc-arm-embedded` (15.x). comma pins 13.2.1 (`comma-deps-gcc-arm-none-eabi`). The openpilot host build already uses comma's wheel; move `panda-fw` to it too.
- [ ] **uv2nix.** The host build uses the lock wheels for native and version-sensitive packages, other packages come from nixpkgs. Move to uv2nix for all 64 lock packages at exact versions (runtime and tests).
- [ ] **One host compiler.** The openpilot host build uses clang (`clangStdenv`). The opendbc test checks still use the stdenv gcc, the same as upstream CI, because the coverage gate uses gcov. Decide whether to move them to clang (`llvm-cov gcov`).
- [x] **Submodule URLs.** `nix run .#deploy-<patchset>` points changed submodules to the forks. Verified with a fresh `git clone --recurse-submodules`.
- [ ] **Mutation tests.** `opendbc/safety/tests/misra/test_mutation.py` does not run in `nix flake check`. Add it if we want to match the upstream checks.
- [ ] **Upstream progress.** Watch commaai/opendbc #3945-#3949. When they merge, remove the fetched commits, the vendored safety commit, and `local/0003`/`0004` where upstream has the same change.
