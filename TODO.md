# TODO: open questions and risks

Generic nixpilot build, deployment, OS, and fork items. Vehicle-specific checklists live with their patchsets (for example [patchsets/vehicles/ascent-2023/CHECKLIST.md](patchsets/vehicles/ascent-2023/CHECKLIST.md)).

## Build and deployment

- [x] **Panda firmware on Native NixOS.** Native NixOS bundles content-addressed Nix-built `panda_h7.bin.signed` directly (`openpilot/panda_version.py`, verified by `panda-fw-determinism` and on-hardware comma four flashing). Stock AGNOS Method (0) builds still run on-device `scons`.
- [ ] **ARM compiler (unknown).** We use `arm-none-eabi-gcc` built from source (`gcc-arm-embedded` in `overlays/packages.nix`) for the panda firmware, in `panda-fw` and in the openpilot host build. comma uses 13.2.1 (`comma-deps-gcc-arm-none-eabi` in `uv.lock`). `panda`'s `tests/test_build.py` passes in `panda-fw` and Renode emulation passes.
- [ ] **uv2nix.** The host build uses source builds for native and version-sensitive packages, other packages come from nixpkgs. Evaluate moving to uv2nix for all lock packages at exact versions (runtime and tests).
- [ ] **One host compiler.** The openpilot host build uses clang (`clangStdenv`). The opendbc test checks still use the stdenv gcc, the same as upstream CI, because the coverage gate uses gcov. Decide whether to move them to clang (`llvm-cov gcov`).
- [x] **Submodule URLs.** `nix run .#deploy-<patchset>` points changed submodules to the forks. Verified with a fresh `git clone --recurse-submodules`.
- [ ] **Mutation tests.** `opendbc/safety/tests/misra/test_mutation.py` does not run in `nix flake check`. Add it if we want to match the upstream checks.

## Device build (`openpilot-device-<ps>`)

- [x] **Run it on the device.** Verified on comma four (`mici`) under both Method (1) (`AGNOS + Nix`) and Method (2) (Native NixOS 27.05 on Slot `_a`, 9.2s cold boot, Wi-Fi, SSH, Tailscale, openpilot 1.0 + pre-compiled Adreno QCOM GPU models, Spectra `camerad`, Venus `encoderd`, ADSP `soundd`, and `pandad`).
- [ ] **Kernel headers.** From `agnos-kernel-sdm845` 17cbf506, the commit that AGNOS 20.8 (`agnos-builder` 65b6cbf5) pins. Update the pin when `agnos.json` changes. Verify that comma 4 (mici) uses this kernel.
- [x] **ION buffers.** Verified `/dev/ion` and `visionbuf_ion.cc` working on comma four (`mici`) under Native NixOS (`camerad` + `encoderd` recording 37 MB HEVC segments).
- [ ] **On-screen NixOS & network status UX.** Surface network status (Wi-Fi SSID/IP, Tailscale status) and NixOS generation / live `switch-to-configuration` progress & alerts directly on the comma four home/settings screen (next to the Wi-Fi icon / settings).
- [ ] **Move live-switch gating into `switch-to-configuration` / NixOS systemd restart hooks.** Instead of orchestrating the entire moving-vehicle disengage wait and service stop/restart externally in `scripts/deploy-device`, make `switch-to-configuration` itself switch the system generation/non-critical units immediately while gating the stop/restart/reload of critical driving-path services (`comma.service`, etc.) through NixOS systemd restart/reload logic (e.g., `X-RestartIfChanged=false` + a gated restart hook/unit that waits for Main CC off / controls disengaged, snapshots `CarParamsCache` & `NavDestination`, performs the safe `SAFETY_NOOUTPUT` restart, and keeps the live-switch UI banner active until `modelV2` + controls are live).
- [ ] **StarPilot device models.** On the device, StarPilot uses its committed QCOM models (`ch3_driving_tinygrad.pkl`, `dmonitoring_model_tinygrad.pkl`, chunked; the build joins the chunks because the tree is read-only). Their sources are known: `ch3` is openpilot's `driving_supercombo.onnx` (commit 8892f177, the LFS oid is StarPilot's `source_sha256`), compiled with tinygrad 9d0446a (`tinygrad_model_runtime/legacy9d`). On the PC, the build compiles both from the ONNX files for `CPU:LLVM`. The device needs the QCOM compile below.
- [x] **Pre-build device models (QCOM).** Implemented in `openpilot/qcom-models.nix` (`packages.aarch64-linux.qcom-models-<ps>`, `requiredSystemFeatures = [ "qcom-gpu" ]`, `allowedReferences = [ ]`), keyed strictly on the two ONNX LFS files, `tinygrad_repo`, and the three camera/NV12 metadata files so all patchsets sharing the same ONNX + tinygrad pin share one cached Nix store path. Verified end-to-end on the comma four over Tailscale (`driving_tinygrad.pkl` @ 30.21 ms, `dmonitoring_model_tinygrad.pkl` @ 12.60 ms, plus all 4 warps = 92 MB). Bundled into `openpilot-device-with-models-<ps>` and `nix-branch-with-models-<ps>` while `compile_qcom_models.py` stays as a first-boot fallback for model-free builds.
- [x] **Big model.** `big_*_tinygrad.pkl` (729 MB) is compiled for chestnut (`USB+AMD:LLVM`), comma's external USB GPU. modeld uses it only with chestnut hardware, and `chestnut_compiled()` is `False` on master. Not in our builds, like upstream without `INCLUDE_BIG_MODEL`.
- [ ] **Type stubs.** The cross build makes no `.pyi` files (nanobind stubgen imports the aarch64 module). They are for development only.
- [ ] **`agnos-mainline` comma 3X (`tizi`) support.** `commaai/agnos-builder#779` ships only `sdm845-comma-mici.dts` (no `tizi` device tree); `os/modules/compat.nix` and `nixpilot.device` reject `tizi` on `agnos-mainline`.
- [ ] **Mainline camera hardware benchmark (`vamos` / `mainline-camss` vs `agnos-mainline` / `mainline-pix`).** `mainline-pix` (`agnos-mainline` + `camss-pix` GPU ISP) is verified on comma four (`mici`); benchmark `vamos` (`mainline`, `mainline-camss`) with `scripts/device-camera-bench comma@<ip>` to populate the comparison table in `docs/architecture.md`.
- [ ] **Remove `sudo` privilege escalation from services and scripts.** Audit and eliminate `sudo` calls inside systemd services and helper scripts (e.g., `/usr/comma/modem.py` running `sudo pppd`/`ip`/`resolvectl`/`systemctl`, `nixpilot-boot-watchdog`, `comma-system.nix` hooks, UI profile switcher) in favor of proper systemd service privileges, capabilities (`CAP_NET_ADMIN`), polkit/D-Bus policies, or dedicated privileged helper units.
- [ ] **Separate SSH admin user from `comma` service user.** Currently both SSH login sessions and `comma.service` run as UID 1000 (`comma`), sharing IPC namespace / `/dev/shm/msgq_*` (mitigated for now via `RemoveIPC = false`). Consider running openpilot under a dedicated system user (`DynamicUser` or system UID < 1000) isolated from interactive SSH sessions.

## Performance

- [x] **`mapsd` filled one CPU core.** It rendered the map (about 40 ms) at 20 Hz, also without movement. `features/early-e2e/openpilot/0006-mapsd-render-only-on-movement.patch` renders only after 1 m of movement and at most 5 times per second. Measured on the comma4 with a synthetic route and GPS (2026-12-28), before and after: parked 99% and 5%, 5 m/s 99% and 38%, 30 m/s 93% and 28% of one core.
- [ ] **`ascent-route-replay-test` fails** (also at 246dc50): at 17 mph with the right blinker, `DesireHelper` gives `turnRight` and the test expects `none`. The blinker timing changed in `early-e2e/0005`. Find out which one is correct.

## Pre-Linux Boot & Bootloader

- [x] **Port Qualcomm `boot_stats` driver (no `/dev/mem`).** Implemented `pkgs/kernels/patches/qcom-sdm845-boot-stats.patch` (`CONFIG_QCOM_BOOT_STATS`, DT node `boot-stats@3f6b0` under `sram@14680000`) exposing PBL/XBL/ABL 32.768 kHz IMEM timestamps at `/sys/kernel/qcom_boot_stats` without `CONFIG_DEVMEM`, collected automatically into journald and `/data/nixpilot/boot-metrics.jsonl` by `nixpilot-boot-confirm.service`.
- [ ] **Replace ABL with newer EDK2 or alternative bootloader.** Evaluate replacing stock Qualcomm ABL (`abl_a`/`abl_b`) on comma four (`mici`) with a modern/stripped EDK2 build or a minimal alternative bootloader (e.g., U-Boot / `uniLoader` / custom fast-path chainloader) to remove unnecessary UEFI/fastboot delays and shrink pre-Linux boot latency.
- [ ] **Investigate replacing XBL/FBL (RE required).** Flagged as a longer-term possibility: even earlier bootloader stages (FBL/XBL) could potentially be replaced if we reverse-engineer how comma four's SDM845 initializes DDR/UFS/clocks/PMIC and verify whether secure-boot fuses / chain-of-trust checks allow unsigned or self-signed early-stage images.

## Test without the device

- [ ] **Models on an x86 NVIDIA GPU.**
  - Done: the host build compiles the models for `CPU:LLVM`, `model-runner` compiles for `CUDA:PTX` and compares against CPU, and `model-runner replay` runs process replay on the demo route.
  - Next: replay many segments (all 16 of the demo route, then own routes) and compare patchsets with each other, not only devices.
  - Check: the error pattern (powers of two that scale with the value) suggests float16 inside the model. Confirm from the ONNX, and compare `--float16` with the QCOM output on hardware.
  - Nix: the build sandbox has no GPU. Run it as an app (`nix run`), or on NixOS allow GPU checks with `programs.nix-required-mounts` and `requiredSystemFeatures = [ "cuda" ]`.
  - Reference: [Jetlink](https://github.com/zoompilot/jetlink) (MIT) runs openpilot's large driving model on an NVIDIA PC, a Jetson or a Mac, and sends the outputs to the comma over USB 3 while driving.
- [x] **Panda STM32H7 emulation.** `panda-renode-test-<patchset>` (`tests/panda-renode`) runs the firmware on Renode's STM32H7 with the models that the panda needs, and drives it through the panda library over USB/IP: hardware type (cuatro), version, signature, health, CAN on the three buses.
  - Done: `examples/ascent-2023/scripts/test-panda-ascent-angle-renode.py` verified **25/25** Subaru Ascent 2023 Angle-LKAS safety checks directly on the compiled ARM firmware for both `panda-fw-example-ascent-2023` and `panda-fw-starpilot`, injecting checksummed/countered frames onto isolated FDCAN1/2/3 buses.
  - Not emulated: the register check (Renode does not keep all register bits) and the LSI clock check, both allowed faults; the SPI link of the comma 3X/4 (the test uses USB); the harness relay, sound, fan, ignition.

## Forks: StarPilot and others

StarPilot (`github.com/StarPilotHQ/StarPilot`, the FrogPilot line) is the primary downstream fork. Remaining differences from upstream openpilot:

- [ ] **Own AGNOS kernel/builder.** `agnos.json` points to StarPilot's own system image "20.8.3" (`StarPilot-Driving/StarPilot-Resources`), not comma's 20.8. Sources: `StarPilotHQ/agnos-builder` and `StarPilotHQ/agnos-kernel-sdm845`. Package StarPilot's kernel fork and agnos-builder fork as Nix builds.
- [ ] **Models downloaded at runtime.** The model manager (`openpilot/starpilot/models/manager.py`) downloads models from StarPilot's Hugging Face bucket. Package the models that are used as fixed-output fetches, or allow the download.
- [x] **Ascent 2023 angle LKAS.** Audited StarPilot vs `ascent-2023` (elkoled) in `patchsets/vehicles/ascent-2023/AUDIT.md` (and empirically measured the `±200°` EPS rack ceiling in `patchsets/vehicles/ascent-2023/EPS_ANGLE_LIMIT.md`). Note: `patchsets/starpilot/opendbc/0001-safety-tests-100-percent-line-coverage.patch` needs a rebase on `test_subaru_main_aol.py` when bumping the `starpilot` flake input past `3a144892`.
- [ ] **sunnypilot** (for comparison): normal git submodules (forked panda, msgq, tinygrad, opendbc, plus `neural-network-data`), comma's AGNOS, so it is close to drop-in for this flake.
