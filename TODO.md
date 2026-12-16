# TODO: open questions and risks

Burn these down when the comma 4 hardware is available. Patchset: `ascent-2023`.

## Before hardware (OBD-II adapter)

- [x] **FW versions.** Read with `scripts/read-subaru-fw` on 2026-12-13. The ABS version `b'\xa5 #\x03\x01'` was new and is added (`local/0005`). The car matches `SUBARU_ASCENT_2023` exactly with `match_fw_to_car`.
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

- [ ] **Fingerprint.** Confirm that the car matches `SUBARU_ASCENT_2023` without a forced fingerprint.
- [ ] **ES_Status (0x222) on bus 1.**
  - The elkoled stack reads the cruise state from `ES_Status` and makes it a 20 Hz RX check in the panda safety.
  - bravochar's Ascent fork uses `ES_Brake`, which is the older approach. elkoled says `ES_Brake->Cruise_Activated` can stay on after the driver brakes at a stop.
  - If the Ascent does not send `ES_Status`, the RX check fails and openpilot does not engage. That failure is safe.
  - Confirm the message and the `Cruise_Activated` bit in cabana, and confirm that it goes off when you brake at a stop.
- [ ] **Steering_2 (0x11A) angle.** Confirm the sign and the scale against the wheel. The panda safety reads the measured angle from this message.
- [ ] **Wheel speeds (0x13A) on bus 1.** Confirm that the vehicle speed in the panda safety agrees with `vEgo`. The angle limits depend on it. The rebase lost this code once; see `local/0004`.
- [ ] **ES_LKAS_ANGLE (0x124).** Record the stock EyeSight 0x124 messages from the camera. Compare the bit layout and the range with the DBC (17 bit, 0.01 deg/bit, `SET_3`).
- [ ] **3-camera EyeSight.** Confirmed via OBD-II that the 3rd camera is a separate ECU (`0x785` `Monocular Camera`, `XCS30`). No fork has code for the camera count. Confirm on the comma that nothing on bus 2 differs from the 2-camera Outback 2023 logs.
- [ ] **Hybrid or other variants.** Not applicable to the Ascent, but record the trim and the EyeSight version.

## First engagement

- [ ] **Safety geometry.** The panda and the car controller use Crosstrek geometry (steer ratio 13.0, wheelbase 2.67), the lowest ratio of the angle LKAS cars. On the Ascent (13.5 / 2.89) the angle-rate limits are stricter than necessary.
  - If the car understeers in curves or reaches the steering limit, measure the Ascent values.
  - Change `SUBARU_STEERING_PARAMS` in `subaru.h` and `get_safety_CP()` in `carcontroller.py` together. If they disagree, the panda blocks frames and the EPS faults.
- [ ] **Max angle 450 deg.** OBD-II lock-to-lock measurements confirmed physical stops at **`~±485°–490°`** symmetric, so `450°` sits safely inside physical lock while bravochar (`650°`) and StarPilot (`545°`) exceed the mechanical stops. Confirm on hardware that the EPS does not fault near `450°` (and cap StarPilot if needed).
- [ ] **Engage while the driver steers.** The release-wait commit holds the steering until the driver releases the wheel. Confirm that there is no EPS fault when you engage in a curve.
- [ ] **Low-speed filter.** Confirm that there is no oscillation below 10 m/s.
- [ ] **CVT gear.** sparkcyf reported wrong-gear disengagements on an Outback 2023 from an undefined gear value in the DBC (commaai/opendbc#4128). Check whether the Ascent has the same problem, and cherry-pick the fix if it does.
- [ ] **Brake disengage and resume.** bravochar added "disengage on brake" and "resume only when the driver is not steering". Compare them with upstream behavior and decide whether to add them.
- [ ] **0x3C4 alert.** StarPilot detects 0x3C4 on the camera bus (`ASCENT_LKAS_ALERT`). Check whether the car sends it and what it does.

## Build and deployment

- [ ] **Panda firmware.** The Nix build is a compile check only. On the device, `pandad` builds and flashes its own firmware. Confirm that the device build uses `-DALLOW_DEBUG` (no `RELEASE` env), because the angle LKAS safety needs it.
- [ ] **ARM compiler (unknown).** We use `arm-none-eabi-gcc` 16.x built from source (`gcc-arm-embedded` in `overlays/default.nix`) for the panda firmware, in `panda-fw` and in the openpilot host build. comma uses 13.2.1 (`comma-deps-gcc-arm-none-eabi` in `uv.lock`). No known reason requires 13.2.1, and panda's `tests/test_build.py` passes (it runs in the `panda-fw` check).
  - The device builds its own firmware with comma's compiler. This matters only when we flash Nix-built firmware (step 3 and later).
  - Test on the hardware: flash, health packets, CAN TX/RX, safety mode, and the relay.
- [ ] **uv2nix.** The host build uses the lock wheels for native and version-sensitive packages, other packages come from nixpkgs. Move to uv2nix for all 64 lock packages at exact versions (runtime and tests).
- [ ] **One host compiler.** The openpilot host build uses clang (`clangStdenv`). The opendbc test checks still use the stdenv gcc, the same as upstream CI, because the coverage gate uses gcov. Decide whether to move them to clang (`llvm-cov gcov`).
- [x] **Submodule URLs.** `nix run .#deploy-<patchset>` points changed submodules to the forks. Verified with a fresh `git clone --recurse-submodules`.
- [ ] **Mutation tests.** `opendbc/safety/tests/misra/test_mutation.py` verified passing offline on `ascent-2023` with Nix's `cppcheck` (catching injected MISRA violations in `subaru.h` and `psa.h`), but is not yet wired into `nix flake check`. Add it if we want to match the upstream checks.
- [ ] **FFmpeg 9 `-vsync 0` in `model-runner replay`.** nixpkgs updated `ffmpeg-headless` to 9.0.2, which removed `-vsync 0` still passed by openpilot's `tools/lib/framereader.py`. Pin `ffmpeg_7-headless`/`ffmpeg_6-headless` for `comma-deps-ffmpeg` or patch `-fps_mode passthrough` so `model-runner replay` works without overriding `PATH`.
- [ ] **Upstream progress.** Watch commaai/opendbc #3945-#3949. When they merge, remove the fetched commits, the vendored safety commit, and `local/0003`/`0004` where upstream has the same change.

## Device build (openpilot-device-<ps>)

- [ ] **Run it on the device.** Cross-compiled for comma_arm64, not run yet. It needs Nix on AGNOS (the binaries use the Nix glibc and `/nix/store` paths) and `openpilot-device-python` first on PATH (the scripts use `#!/usr/bin/env python3`). Not tested under emulation: the UI (raylib needs the Adreno EGL/GLES of AGNOS), sounddevice, camerad, encoderd.
- [ ] **Kernel headers.** From `agnos-kernel-sdm845` 17cbf506, the commit that AGNOS 20.8 (agnos-builder 65b6cbf5) pins. Update the pin when `agnos.json` changes. Verify that comma 4 (mici) uses this kernel.
- [ ] **ION buffers.** The build uses `visionbuf_ion.cc` for comma_arm64. Upstream decides with `/dev/ion` on the device. Verify that `/dev/ion` exists on the comma 4.
- [ ] **StarPilot device models.** On the device, StarPilot uses its committed QCOM models (`ch3_driving_tinygrad.pkl`, `dmonitoring_model_tinygrad.pkl`, chunked; the build joins the chunks because the tree is read-only). Their sources are known: `ch3` is openpilot's `driving_supercombo.onnx` (commit 8892f177, the LFS oid is StarPilot's `source_sha256`), compiled with tinygrad 9d0446a (`tinygrad_model_runtime/legacy9d`). On the PC, the build compiles both from the ONNX files for `CPU:LLVM` (`ch3` with StarPilot's `starpilot/models/compile.py` and the tinygrad of the tree, as StarPilot's modeld loads it on the PC; StarPilot loads only artifacts of its compiler). The device needs the QCOM compile below.
- [ ] **Device models (QCOM).** The device build has the ONNX files but no compiled models. `compile_onnx.py` runs the model on the target device to capture the tinygrad JIT, so `DEV=QCOM` needs the comma's GPU (`--retargetable` only removes CPU programs). Options:
  - Use the comma as a Nix remote builder (aarch64-linux, system feature `qcom-gpu`, with access to `/dev/kgsl-3d0`) for one derivation that compiles the models. The rest stays cross-compiled.
  - Or let the device compile at first start, like upstream without `prebuilt`.
- [x] **Big model.** `big_*_tinygrad.pkl` (729 MB) is compiled for chestnut (`USB+AMD:LLVM`), comma's external USB GPU. modeld uses it only with chestnut hardware, and `chestnut_compiled()` is `False` on master. Not in our builds, like upstream without `INCLUDE_BIG_MODEL`.
- [ ] **Type stubs.** The cross build makes no `.pyi` files (nanobind stubgen imports the aarch64 module). They are for development only.

## Test without the device

- [ ] **Models on an x86 NVIDIA GPU.** tinygrad has CUDA/NV backends. Compile the ONNX models with `DEV=CUDA` and run modeld on the PC.
  - Done: the host build compiles the models for `CPU:LLVM` and they run (driving model: 396 ms per frame on the CPU, real time needs 50 ms).
  - This PC has an RTX 3070 Ti (driver 595), it meets the Jetlink requirements too.
  - Done: `nix run .#model-runner-<ps>` compiles the models for `CUDA:PTX` (driver only, no CUDA toolkit) and compares them with the CPU models: driving model 8.9 ms per frame, outputs agree to a few float16 steps.
  - Done: `model-runner replay` runs modeld and dmonitoringmodeld (process replay) on a route segment with the CPU and the GPU models and compares the plans. Demo route: curvature 1e-5, velocity/lead 0.09 m.
  - Done: `model-runner replay --segments all --frames 60 --no-cpu` across all 16 demo route segments on RTX 3070 Ti (`CUDA:PTX`) for both `upstream` and `ascent-2023` (~14 ms driving, ~10 ms dmonitoring); `model-runner compare upstream ascent-2023` confirmed **bit-identical plans** (`0.00e+00` max diff on all 7 metrics across all 16 segments).
  - Done: `model-runner process-test --whitelist-cars SUBARU` passed on `upstream`, `ascent-2023`, and `starpilot` (`0` diffs).
  - Done: `sim-test-ascent-2023` (`modelExecutionTime=15.1 ms`, `dmExecutionTime=5.4 ms`) and `sim-test-starpilot` (`ch3` model `10.1 ms`, `dmExecutionTime=5.0 ms`) both passed in the NixOS `systemd-nspawn` container on RTX 3070 Ti (`engaged_fraction=1.0`, `latActive_fraction=1.0`, `0` NaN outputs, `mici` raylib UI screenshots verified).
  - Note: StarPilot's `model-runner replay` hits `process_replay.py:756` (`Automatic CarParamsCache seeding from logs is unqualified`); StarPilot's `sim-test-starpilot` and `process-test` work cleanly.
  - Next: replay own Ascent routes after the first drive in dashcam mode.
  - Check: the error pattern (powers of two that scale with the value) suggests float16 inside the model. Confirm from the ONNX, and compare `--float16` with the QCOM output when the device is here.
  - Use: batch process replay over recorded routes (model → planner → controls → CAN commands) to compare patchsets.
  - Limit: the device runs float16 on the Adreno GPU (`DEV=QCOM`). The PC outputs are close, not bit-exact. Compare with tolerances.
  - Nix: the build sandbox has no GPU. Run it as an app (`nix run`), or on NixOS allow GPU checks with `programs.nix-required-mounts` and `requiredSystemFeatures = [ "cuda" ]`.
  - The models are LFS files. Fetch them as fixed-output derivations from comma's Hugging Face bucket (oid from the pointer file).
  - Reference: [Jetlink](https://github.com/zoompilot/jetlink) (MIT) runs openpilot's large driving model on an NVIDIA PC, a Jetson or a Mac, and sends the outputs to the comma over USB 3 while driving. The comma must run a fork with Jetlink support (zoompilot, StarPilot). Use its model runner (`jetlink/openpilot`, `onnx_meta.py`) as a reference for CUDA batch tests. Running it in the car is a separate decision.
- [x] **Panda STM32H7 emulation.** Solved with Renode 1.17.1 (`nix/panda-renode`, Cuatro STM32H725 + USB/IP + 3× FDCAN).
  - Done: baseline `panda-renode-test-ascent-2023` and `panda-renode-test-starpilot` pass on real compiled `bootstub.panda_h7.bin` + `panda_h7.bin.signed`.
  - Done: `scripts/test-panda-ascent-angle-renode.py` verified **25/25** Subaru Ascent 2023 Angle-LKAS safety checks directly on the compiled ARM firmware for both `panda-fw-ascent-2023` (`param=9`, `450°` limit, `ALLOW_DEBUG`) and `panda-fw-starpilot` (`param=2225`, `545°` limit + `0x3C4` alert), injecting checksummed/countered frames onto isolated FDCAN1/2/3 buses.
  - Next (after first drives): run `safety_replay` on real Ascent routes.

## Forks: StarPilot first

StarPilot (github.com/StarPilotHQ/StarPilot, the FrogPilot line) will likely be the primary fork: it has the
largest set of improvements. It is the first fork to add as a patchset. It is not a drop-in source swap.
Differences from upstream openpilot (checked on `stable`, 2026-12-12):

- [ ] **Own AGNOS.** `agnos.json` points to StarPilot's own system image "20.8.3" in its Hugging Face bucket
  (`StarPilot-Driving/StarPilot-Resources`), not comma's 20.8. Sources: StarPilotHQ/agnos-builder (65 commits
  on comma's: raylib renderer for C4, cellular, C3 support, setup changes) and StarPilotHQ/agnos-kernel-sdm845
  (23 commits: Bluetooth PAN/BNEP, LE 2M PHY, panel init, SO_BINDTODEVICE for non-root). Our kernel header pin
  and `agnosKernelHeaders` must follow the fork's kernel.
- [ ] **No submodules.** All submodules are vendored in the tree (no `.gitmodules`), plus extra ones:
  `mapd_repo` (Go map data service), `jetlink_repo`, `sentry_sdk_repo`, `tinygrad_model_runtime/legacy9d`
  (an older tinygrad for older models). `nix/components.nix` assumes upstream's submodules: a StarPilot patchset
  needs one source with the vendored dirs, and derivations for mapd (Go) and the extra runtimes.
- [ ] **Prebuilt branch.** `stable` has a `prebuilt` marker and 37 committed `.so` files and binaries. Build from
  a source branch (or the fork's build workflow) instead, so Nix builds every binary.
- [ ] **Python from the OS image.** `launch_env.sh` puts `/usr/local/venv/bin` (from StarPilot's AGNOS) first on
  PATH. Our `openpilot-device-python` takes that role; its package list must follow the fork's `uv.lock`.
- [ ] **Models downloaded at runtime.** The model manager (`openpilot/starpilot/models/manager.py`) downloads
  models from StarPilot's Hugging Face bucket. Package the models that are used as fixed-output fetches, or
  allow the download.
- [x] **Ascent 2023 angle LKAS.** Audited StarPilot vs `ascent-2023` (elkoled) in `SUBARU_ASCENT_2023_AUDIT.md`. Found StarPilot `stable` was missing 4 of 5 owner Ascent 2023 FW versions (`abs`, `fwdCamera`, `engine`, `transmission`) and uses a `545°` angle cap (above physical `~±485°–490°` stops). Added all 4 missing FW versions + `bsmUnavailable` handling in `Princemachiavelli/StarPilot` `bsm-unavailable` (`3d78edd`; verified exact `match_fw_to_car`, MISRA C:2012, and `732/732` car interface tests). Note: `patchsets/starpilot/opendbc/0001-safety-tests-100-percent-line-coverage.patch` needs a rebase on `test_subaru_main_aol.py` when bumping the `starpilot` flake input past `3a144892`.
- sunnypilot (for comparison, branch `subaru-gen2angle-staging` of a contributor fork): normal git submodules
  (forked panda, msgq, tinygrad, opendbc, plus `neural-network-data`), comma's AGNOS, so it is close to
  drop-in for this flake.
