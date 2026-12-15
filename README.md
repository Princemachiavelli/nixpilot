# openpilot-nix

Nix flake that builds the openpilot stack from selectable forks and patchsets.

Current scope: opendbc tests, panda firmware, and an installable openpilot branch for each patchset.
Next steps: openpilot host build, openpilot userspace for AGNOS, then a Nix-based OS.

## Layout

| Path | Content |
|---|---|
| `flake.nix` | Inputs (openpilot and its submodules, pinned together) and outputs |
| `nix/components.nix` | openpilot and its submodules: upstream repo and submodule path |
| `nix/stack.nix` | `mkStack`: the derivations for one patchset |
| `nix/openpilot-python.nix` | Python environment for the openpilot host build |
| `overlays/default.nix` | All package changes and additions against nixpkgs (comma-deps, AGNOS kernel headers), each with its reason. Default: use the nixpkgs version. |
| `nix/comma-deps.nix` | comma's native dependencies (`comma-deps-*` of `uv.lock`) built by Nix, with the Python modules of comma's wheels |
| `nix/python/` | Python packages at the versions of `uv.lock` that nixpkgs does not have, from source |
| `UPSTREAM.md` | nixpkgs problems found here (cross-compiling and others), with the local workaround |
| `nix/deploy.sh` | Pushes a patchset as an installable openpilot branch |
| `nix/ui_replay.sh` | `ui-replay`: the UI on a recorded drive, optionally as a web page and with this build's decisions |
| `nix/agnos/` | NixOS for the comma device: `system.nix` (comma system), `hardware.nix` (device), proof of concept |
| `nix/sim/` | The comma system with openpilot on a recorded drive, as a NixOS container test |
| `patchsets/default.nix` | The patchsets: a source and an ordered patch list for each component |
| `patchsets/<name>/<component>/*.patch` | Vendored patches: commits that needed a manual rebase, and our own commits (`local/`, applied in file-name order) |
| `scripts/export-patchset` | Writes the commits of a git branch to a patchset directory |
| `scripts/sync-pins` | Pins openpilot to a commit and each submodule input to that commit's gitlink |

## Patchsets

| Name | Content |
|---|---|
| `upstream` | The unmodified pins. Use it as the reference. |
| `ascent-2023` | Angle LKAS stack from commaai/opendbc #3945-#3949 (elkoled), Ascent 2023 enable on non-release builds, Ascent 2023 FW versions from community forks, and fixes for the rebase onto the pinned opendbc. |

## Commands

```bash
nix flake check                              # all tests and firmware builds for all patchsets
nix build .#panda-fw-ascent-2023             # panda firmware (result/panda_h7.bin.signed)
nix build .#opendbc-src-ascent-2023          # patched opendbc source tree
nix build .#openpilot-src-ascent-2023        # openpilot with all patched submodules
nix build .#openpilot-host-ascent-2023       # openpilot built on the PC: daemons, cabana, replay, jotpluggler, tests
nix build .#openpilot-host-minimal-ascent-2023  # only what openpilot needs to run (scons --minimal)
nix build .#openpilot-device-ascent-2023        # comma device (aarch64), cross-compiled, without the models
nix build .#openpilot-device-python             # Python with the runtime packages for the device (aarch64)
nix run .#deploy-ascent-2023 -- --dry-run    # show what deploy pushes
nix run .#model-runner-ascent-2023 -- bench  # models on the NVIDIA GPU against the CPU reference
nix run .#model-runner-ascent-2023 -- replay # modeld on the demo route, GPU against CPU
nix run .#deploy-ascent-2023                 # push the installable branch
nix run .#ui-replay-ascent-2023 -- --web --live  # UI + this build's decisions on the demo route, in a browser
nix run .#model-runner-ascent-2023 -- process-test  # openpilot's process replay against the upstream references
nix run .#sim-test-ascent-2023 -- OUT_DIR        # NixOS container test with CUDA models (outside the sandbox)
nix build .#checks.x86_64-linux.opendbc-safety-tests-ascent-2023
nix develop                                  # python, scons, arm-none-eabi-gcc, cppcheck, gcovr, ruff
```

Checks for each patchset:

- `opendbc-safety-tests-<ps>`: all panda safety tests (UBSan run and coverage run), and 100% line and branch coverage
- `opendbc-misra-<ps>`: MISRA C:2012 check of the safety code with cppcheck
- `opendbc-car-tests-<ps>`: car interface, fingerprint, platform and lateral limit tests (no network)
- `panda-fw-<ps>`: panda firmware build

## Change a patchset

1. Edit the branch in the opendbc git checkout (for example `../opendbc`, branch `ascent-2023`).
2. Export our own commits (the commits after the elkoled stack, a3126da5 in `../opendbc`):
   ```bash
   scripts/export-patchset ascent-2023 opendbc/local ../opendbc a3126da5..ascent-2023
   ```
   Upstream commits that apply without changes are not vendored. `patchsets/default.nix` fetches them with
   `fetchpatch` from their GitHub commit URL. Vendor a commit only when it needs a manual rebase.
3. Run `nix flake check`.

## openpilot host build

`openpilot-host-<ps>` builds openpilot on the PC like a developer checkout after `scons`:

- Python: `nix/openpilot-python.nix`. No prebuilt wheels: comma's native dependencies (`comma-deps-*`) are
  nixpkgs packages or source builds at comma's commits (acados, raylib, ImGui) with the modules of comma's wheels
  (`nix/comma-deps.nix`). nanobind, pycapnp, inputs and libdatachannel-py are source builds at the versions of
  `uv.lock` (`nix/python/`). The other packages come from nixpkgs.
- Compiler: clang (`clangStdenv`) for all host code, like the clang flags in `SConstruct`. The panda firmware
  uses `arm-none-eabi-gcc` built from source (nixpkgs GCC for `pkgsCross.arm-embedded`), which is newer than
  comma's 13.2.1 (see `TODO.md`).
- Build: nixpkgs scons on the same Python, with its setup hook (`sconsFlags`).
- Models: compiled with tinygrad for `CPU:LLVM`. The LFS files (`nix/lfs.json`, made by `scripts/sync-lfs`) are
  fixed-output fetches from comma's Hugging Face bucket: the LFS oid is the SHA-256 of the file. All LFS files
  are fetched except the 729 MB big model for chestnut (comma's USB GPU).

## openpilot device build

`openpilot-device-<ps>` cross-compiles openpilot for the comma device (SConstruct arch `comma_arm64`) on x86_64.
`nix/openpilot.nix` is one function for the host and device builds; the package set selects the platform
(`pkgs.callPackage` or `pkgsCross.aarch64-multiplatform.callPackage`). A native aarch64 builder can use the
same function.

- Compiler: the stdenv clang for aarch64. Kernel headers: the uapi headers of the AGNOS kernel (camera, V4L2, ION).
- scons runs on the x86 Python. The nixpkgs `sysconfigdata` hook gives the aarch64 Python headers and module suffix.
- comma-deps: scons imports the aarch64 comma-deps modules (`--site-dir`) for the library and header paths.
- Code generators (capnpc, acados, rednose): x86 binaries, and the x86 host build first on `PYTHONPATH`.
- Not built: the compiled models (tinygrad `DEV=QCOM` needs the device GPU, see `TODO.md`), the `.pyi` type stubs.
- Output references: only runtime packages (aarch64 glibc, libstdc++, Python, numpy, comma-deps), 695 MB closure.
  Build-time paths (debug info header paths, generator inputs) are removed with `remove-references-to`, and
  `disallowedReferences` stops the build if one remains. Shebangs are the upstream ones (`#!/usr/bin/env python3`).

## Device runtime Python

`openpilot-device-python` is Python 3.12 for aarch64 with the runtime packages of openpilot and its submodules
(`run` in `nix/openpilot-python.nix`), cross-compiled. Packages come from nixpkgs, or from source builds where
nixpkgs has none or a different version is required (`overlays/default.nix`). The device tree uses
`#!/usr/bin/env python3`, so this environment must be first on `PATH`.

Tested under QEMU user mode (`qemu-aarch64` with the interpreter, not the env wrapper): msgq, Params, the
acados MPC, the car Kalman filter, the Ascent car interface and all runtime imports.

## Models on an NVIDIA GPU

```bash
nix run .#model-runner-ascent-2023 -- --help
nix run .#model-runner-ascent-2023 -- bench               # CUDA:PTX, random inputs, 20 frames, 3 seeds
nix run .#model-runner-ascent-2023 -- bench --float16     # FLOAT16=1, like the device
nix run .#model-runner-ascent-2023 -- replay              # demo route, segment 2, 60 frames
nix run .#model-runner-ascent-2023 -- replay --route '<dongle>|<route>' --segment 0
```

Compiles the patchset's models for a tinygrad device (cached in `~/.cache/nixpilot/models`) and runs them and
the CPU models of the host build on the same seeded inputs. `CUDA:PTX`: tinygrad makes PTX, the NVIDIA driver
compiles it. It needs only `libcuda` of the driver (`CUDA_PATH`, default `/run/opengl-driver/lib/libcuda.so`),
no CUDA toolkit (unfree). It is an app, not a check: the build sandbox has no GPU.

RTX 3070 Ti, driver 595: driving model 8.9 ms per frame (CPU 395 ms), driver monitoring 2.0 ms (CPU 313 ms).
The outputs agree with the CPU to a few float16 steps (the differences are powers of two that scale with the value).

`replay` runs modeld and dmonitoringmodeld with openpilot's process replay on the frames and logs of a route
segment (default: the public demo route `5beb9b58bd12b691|0000010a--a51155e496`), once with the CPU models
and once with the `--dev` models (also the camera warps, compiled for the same device), and compares the plan
(curvature, acceleration, velocity, lead, lane lines). The route files are downloaded from the comma API and
cached in `/tmp/comma_download_cache`. Own routes: the comma device records all the needed files (rlog and
fcamera/ecamera/dcamera hevc); a dashcam video is not enough.

Demo route, 60 frames: curvature differs by 1e-5, velocity and lead distance by up to 0.09 m (values 12 to 77),
probabilities by 2e-3. CUDA 8.0 ms per frame (CPU 400 ms), driver monitoring 3.7 ms (CPU 319 ms).

## Tests on the PC

**`ui-replay`** plays the demo route (or `-- <replay options> <route>`) and shows the UI and the three cameras.
`--web` puts them on a virtual display and serves it as a noVNC page (`--listen 0.0.0.0 --port 6080`); the mouse
is the touch input. `--live` does not replay the recorded decisions: this build runs modeld and
dmonitoringmodeld (CUDA, `LIVE_DEV`), dmonitoringd, radard, plannerd, controlsd and selfdrived on the recorded
cameras, CAN and car state, so the UI shows the decisions of this build.

**`model-runner process-test`** runs openpilot's `selfdrive/test/process_replay/test_processes.py` against the
upstream CI references of the pinned commit (all brands, the control processes). It must report no differences.

**`sim-test-<patchset>`** is a NixOS test with a systemd-nspawn container (`nix/sim`): the comma system module
(`nix/agnos/system.nix`, the same as on the device) and the openpilot processes of `--live` as systemd units on
the demo route. The test waits for the models, then `nix/sim/check.py` measures for 30 s: the rate of each output,
the model execution time, the engaged fraction and the controls output, next to the same values of the recorded
drive. Output: `check.json` and a screenshot `ui.png` of the UI.

- CUDA without PCI passthrough: the container uses the host kernel, so it gets `/dev/nvidia*` and the host's
  `/run/opengl-driver` (libcuda must match the kernel module). The Nix sandbox has no GPU, so `nix run` builds
  the test driver and `nix/sim/run-test.sh` runs it as the normal user in a user namespace (subuid range) with a
  delegated cgroup. Needs: unprivileged user namespaces, a subuid/subgid range, a systemd user manager.
- `nix build .#sim-test-<patchset>` is the CPU variant in the sandbox (needs the `nixos-test` and `uid-range`
  system features). The CPU models are too slow for 20 Hz; use it only to debug the GPU variant.
- The model units run with `NIXPILOT_NAN_DEBUG`: `model-runner` checks the weights on the device against the
  file and logs the first non-finite model output (saved as `nan-dump.npz` in OUT_DIR). The test fails on such a
  log line. Results: GOAL.md, "What is missing".
- Not tested: the device boot (4.9 kernel, systemd version, boot.img), the Qualcomm blobs, the hardware units,
  the aarch64 build.

## Deploy to the device

| Command | Branch | On the device |
|---|---|---|
| `nix run .#deploy-<patchset>` | `<patchset>`: the patched source | stock AGNOS builds it with scons |
| `nix run .#deploy-nix-<patchset>` | `<patchset>-nix`: the Nix build (`nix-branch`) | stock AGNOS, the closure in `/data/nix` (bind mount to `/nix`) from the binary cache |
| `nix run .#deploy-os-<patchset>` | `<patchset>-os`: the Nix build and the NixOS image | openpilot's updater flashes the image (GitHub release) to the inactive slot |
| `nix run .#flash-<patchset> -- comma@<ip>` | none | development: the image to the inactive slot over ssh (`agnos.py --swap`) |

All take `-- --dry-run` (deploy) or install only after the reboot (flash, `--reboot`). Tests without a device:
`nix build .#nix-branch-test-<patchset>` (the nix branch on an Ubuntu root without `/nix`) and
`nix build .#agnos-manifest-check-<patchset>` (agnos.py installs the image manifest to partition files).

`nix run .#deploy-<patchset>` pushes:

1. each changed submodule (for example opendbc) to `<fork>/<repo>`, branch `nixpilot/<patchset>`
2. openpilot to `<fork>/openpilot`, branch `<patchset>`, with `.gitmodules` and the gitlinks pointing to step 1

The commit trees are exactly the Nix outputs. Each commit has the current branch head as parent, so the
branches only move forward and the device updater can follow them. If nothing changed, deploy reuses the
existing commits. It stops if a submodule input does not match the gitlink of the openpilot input
(run `scripts/sync-pins`).

Install on the device with `installer.comma.ai/<fork>/<patchset>`, for example
`installer.comma.ai/Princemachiavelli/ascent-2023`. The device builds openpilot, the models and the panda
firmware at the first start (no `prebuilt` file).

## Try a different fork

Temporarily, for one build:

```bash
nix build .#panda-fw-upstream --override-input opendbc github:bravochar/opendbc/ascent-2023-master
```

Permanently: add a flake input with `flake = false` and add a patchset in `patchsets/default.nix` that uses it as `src`.

## Firmware notes

- The firmware is built with `-DALLOW_DEBUG` and signed with the public debug key, like an on-device build of a non-release branch. The angle LKAS safety needs `ALLOW_DEBUG`.
- This build is a compile check, not a deployable file. On the device, `pandad` compares the panda firmware with the firmware that the device built itself and reflashes it if they are different (`selfdrive/pandad/pandad.py`, `up_to_date()`).
- `gcc-arm-embedded` comes from nixpkgs (15.x), comma uses 13.2.1. The `panda-fw` check runs panda's `tests/test_build.py`.

## Read the car's FW versions without comma hardware

`scripts/read-subaru-fw` reads the ECU firmware versions through a BLE ELM327 OBD-II adapter (macOS or Linux, needs `uv`).
It sends only the read-only requests that openpilot uses to fingerprint the car, and prints the result in the format of `fingerprints.py`.

```bash
scripts/read-subaru-fw --id F2FEC676-160A-7C16-4043-E8AE6F35570E --log elm.log
```
