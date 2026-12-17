# TODO: open questions and risks

Generic nixpilot build, deployment, OS, and fork items. Vehicle-specific checklists live with their patchsets (for example [patchsets/vehicles/ascent-2023/CHECKLIST.md](patchsets/vehicles/ascent-2023/CHECKLIST.md)).

## Build and deployment

- [ ] **Panda firmware.** The Nix build is a compile check only. On the device, `pandad` builds and flashes its own firmware. Confirm that the device build uses `-DALLOW_DEBUG` (no `RELEASE` env) when debug safety modes are needed.
- [ ] **ARM compiler (unknown).** We use `arm-none-eabi-gcc` 16.x built from source (`gcc-arm-embedded` in `overlays/packages.nix`) for the panda firmware, in `panda-fw` and in the openpilot host build. comma uses 13.2.1 (`comma-deps-gcc-arm-none-eabi` in `uv.lock`). No known reason requires 13.2.1, and panda's `tests/test_build.py` passes (it runs in the `panda-fw` check).
  - The device builds its own firmware with comma's compiler. This matters only when we flash Nix-built firmware.
  - Test on the hardware: flash, health packets, CAN TX/RX, safety mode, and the relay.
- [ ] **uv2nix.** The host build uses source builds for native and version-sensitive packages, other packages come from nixpkgs. Evaluate moving to uv2nix for all lock packages at exact versions (runtime and tests).
- [ ] **One host compiler.** The openpilot host build uses clang (`clangStdenv`). The opendbc test checks still use the stdenv gcc, the same as upstream CI, because the coverage gate uses gcov. Decide whether to move them to clang (`llvm-cov gcov`).
- [x] **Submodule URLs.** `nix run .#deploy-<patchset>` points changed submodules to the forks. Verified with a fresh `git clone --recurse-submodules`.
- [ ] **Mutation tests.** `opendbc/safety/tests/misra/test_mutation.py` does not run in `nix flake check`. Add it if we want to match the upstream checks.

## Device build (`openpilot-device-<ps>`)

- [ ] **Run it on the device.** Cross-compiled for `comma_arm64`, not run yet. It needs Nix on AGNOS (the binaries use the Nix glibc and `/nix/store` paths) and `openpilot-device-python` first on `PATH` (the scripts use `#!/usr/bin/env python3`). Not tested under emulation: the UI (raylib needs the Adreno EGL/GLES of AGNOS), sounddevice, camerad, encoderd.
- [ ] **Kernel headers.** From `agnos-kernel-sdm845` 17cbf506, the commit that AGNOS 20.8 (`agnos-builder` 65b6cbf5) pins. Update the pin when `agnos.json` changes. Verify that comma 4 (mici) uses this kernel.
- [ ] **ION buffers.** The AGNOS device build uses `visionbuf_ion.cc` for `comma_arm64`. Upstream decides with `/dev/ion` on the device. Verify that `/dev/ion` exists on the comma 4.
- [ ] **StarPilot device models.** On the device, StarPilot uses its committed QCOM models (`ch3_driving_tinygrad.pkl`, `dmonitoring_model_tinygrad.pkl`, chunked; the build joins the chunks because the tree is read-only). Their sources are known: `ch3` is openpilot's `driving_supercombo.onnx` (commit 8892f177, the LFS oid is StarPilot's `source_sha256`), compiled with tinygrad 9d0446a (`tinygrad_model_runtime/legacy9d`). On the PC, the build compiles both from the ONNX files for `CPU:LLVM`. The device needs the QCOM compile below.
- [ ] **Pre-build device models (QCOM).** The device build has the ONNX files but no pre-built QCOM `.pkl` models yet. `compile_onnx.py` runs the model on the target device to capture the tinygrad JIT, so `DEV=QCOM` needs the comma's GPU (`--retargetable` only removes CPU programs).
  - Current fallback: `nix-branch` (`openpilot/deploy/nix-branch/compile_qcom_models.py`) compiles any missing QCOM `.pkl` models on first boot on the device.
  - Goal: pre-build the QCOM models ahead of time (e.g., use the comma as a Nix remote builder with `aarch64-linux`, system feature `qcom-gpu`, and access to `/dev/kgsl-3d0` for one model-compile derivation, cached in Cachix; the rest stays cross-compiled) so Method (1) and Method (2) ship ready-to-run models with zero first-boot compile wait.
- [x] **Big model.** `big_*_tinygrad.pkl` (729 MB) is compiled for chestnut (`USB+AMD:LLVM`), comma's external USB GPU. modeld uses it only with chestnut hardware, and `chestnut_compiled()` is `False` on master. Not in our builds, like upstream without `INCLUDE_BIG_MODEL`.
- [ ] **Type stubs.** The cross build makes no `.pyi` files (nanobind stubgen imports the aarch64 module). They are for development only.

## Test without the device

- [ ] **Models on an x86 NVIDIA GPU.**
  - Done: the host build compiles the models for `CPU:LLVM`, `model-runner` compiles for `CUDA:PTX` and compares against CPU, and `model-runner replay` runs process replay on the demo route.
  - Next: replay many segments (all 16 of the demo route, then own routes) and compare patchsets with each other, not only devices.
  - Check: the error pattern (powers of two that scale with the value) suggests float16 inside the model. Confirm from the ONNX, and compare `--float16` with the QCOM output on hardware.
  - Nix: the build sandbox has no GPU. Run it as an app (`nix run`), or on NixOS allow GPU checks with `programs.nix-required-mounts` and `requiredSystemFeatures = [ "cuda" ]`.
  - Reference: [Jetlink](https://github.com/zoompilot/jetlink) (MIT) runs openpilot's large driving model on an NVIDIA PC, a Jetson or a Mac, and sends the outputs to the comma over USB 3 while driving.
- [ ] **Panda STM32H7 emulation.** `panda-renode-test-<patchset>` (`tests/panda-renode`) runs the firmware on Renode's STM32H7 with the models that the panda needs, and drives it through the panda library over USB/IP: hardware type (cuatro), version, signature, health, CAN on the three buses.
  - Not emulated: the register check (Renode does not keep all register bits) and the LSI clock check, both allowed faults; the SPI link of the comma 3X/4 (the test uses USB); the harness relay, sound, fan, ignition.

## Forks: StarPilot and others

StarPilot (`github.com/StarPilotHQ/StarPilot`, the FrogPilot line) is the primary downstream fork. Remaining differences from upstream openpilot:

- [ ] **Own AGNOS kernel/builder.** `agnos.json` points to StarPilot's own system image "20.8.3" (`StarPilot-Driving/StarPilot-Resources`), not comma's 20.8. Sources: `StarPilotHQ/agnos-builder` and `StarPilotHQ/agnos-kernel-sdm845`. Package StarPilot's kernel fork and agnos-builder fork as Nix builds.
- [ ] **Models downloaded at runtime.** The model manager (`openpilot/starpilot/models/manager.py`) downloads models from StarPilot's Hugging Face bucket. Package the models that are used as fixed-output fetches, or allow the download.
- [ ] **sunnypilot** (for comparison): normal git submodules (forked panda, msgq, tinygrad, opendbc, plus `neural-network-data`), comma's AGNOS, so it is close to drop-in for this flake.
