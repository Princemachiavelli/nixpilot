# nixpilot

![nixpilot — One flake to rule them all](assets/nixpilot-banner.svg)

Nix flake that packages openpilot and its forks (`upstream`, `starpilot`, `sunnypilot`, `mainline`, `mainline-camss`, `mainline-pix`, plus optional vehicle and feature patchsets) and builds a native NixOS replacement for AGNOS on comma devices.

> **New here?** See [`README-ONE-FLAKE.md`](README-ONE-FLAKE.md) for the **"One Flake to Rule Them All"** architecture, live QEMU/Renode & closed-loop simulation demos, system diagrams, and how monolithic openpilot forks decompose into composable NixOS modules and patchsets.

## Layout

| Path | Content |
|---|---|
| `flake.nix` | Minimal flake entry point: pinned inputs + `flake-parts` module imports |
| `flake/` | `flake-parts` modules: `pkgs`, `stacks`, `os`, `vms`, `apps`, `checks`, `devshell`, `formatting` |
| `treefmt.nix` | Repo-wide formatters and linters (`nix fmt`, `checks.treefmt`) |
| `overlays/` | Composed nixpkgs overlay split by reason: `kernels/` (AGNOS 4.9, vamOS 7.3, & agnos-mainline 7.3), `systemd/` (4.9 fallbacks), `packages.nix`, `python.nix` |
| `pkgs/` | Standalone derivations (`acados`, `casadi`, `imgui`, `json11`, `pd-mapper`, `raylib`, `comma-deps`, `python/`, `starpilot/`) |
| `openpilot/` | Fork- and vehicle-agnostic openpilot build engine (`build.nix`, `stack.nix`, `python-env.nix`, `components.nix`), device delivery (`deploy/`), and PC tools (`tools/`) |
| `os/` | Native NixOS OS for comma devices: exported NixOS `modules/` (with `compat.nix`), stock AGNOS reference/blobs (`agnos/`), and boot/system images + OTA manifests (`image/`) |
| `tests/` | All virtualized, containerized, and emulated test harnesses grouped by type (see below) |
| `patchsets/` | Selectable forks, kernel/camera platform patchsets, and isolated vehicle patchsets (`vehicles/`) |
| `scripts/` | Generic flake maintenance and benchmarking: `sync-pins`, `sync-lfs`, `export-patchset`, `device-camera-bench` |
| `GOAL.md` | AGNOS-to-NixOS replacement findings, install paths, and test results |
| `UPSTREAM.md` | Upstream nixpkgs / systemd / tinygrad / vamOS / Renode issues and local workarounds |
| `TODO.md` | Generic build, device, and fork engineering items |

## Patchsets

| Name | Kind | Content |
|---|---|---|
| `upstream` | reference | Unmodified `commaai/openpilot` + submodule pins. Reference for builds, tests, and the OS matrix. |
| `starpilot` | fork | StarPilot `stable` monorepo rebuilt from source (committed `.so` files stripped; `mapd` and `bundles` built by Nix). |
| `sunnypilot` | fork | sunnypilot `master` + forked submodules (`opendbc`, `panda`, `msgq`, `tinygrad`, `neural_network_data`) with `pyzmq`. |
| `mainline` | platform | vamOS mainline kernel (Linux 7.3) with DMA-BUF VisionIPC and the Spectra camera path. |
| `mainline-camss` | platform | vamOS mainline kernel (Linux 7.3) with DMA-BUF VisionIPC and the mainline CAMSS V4L2 camera path. |
| `mainline-pix` | platform | agnos-mainline Linux 7.3 kernel (`commaai/agnos-builder#779`, `mici` only) with CAMSS VFE170 PIX + GLES 3.1 GPU / NEON ISP (`camss-pix`), Venus V4L2, DMA-BUF VisionIPC, and open-source QRTR userspace. |
| `ascent-2023` | vehicle | Isolated under `patchsets/vehicles/ascent-2023/`: Subaru angle LKAS stack (`commaai/opendbc` #3945-#3949) + local fixes and checklist. |

## Build Types & Outputs

### Primary packages (`packages.x86_64-linux`)

No `default` package is set; choose the build type and patchset explicitly:

```bash
# Openpilot & fork builds
nix build .#panda-fw-<ps>                   # STM32H7 panda firmware (signed debug build + test_build.py)
nix build .#openpilot-host-<ps>             # PC build: daemons, UI, cabana, replay, jotpluggler, CPU models
nix build .#openpilot-host-minimal-<ps>     # PC build: runtime only (scons --minimal)
nix build .#openpilot-device-<ps>           # comma device (aarch64), cross-compiled
nix build .#openpilot-device-with-models-<ps> # comma device + shared pre-compiled QCOM .pkl models
nix build .#packages.aarch64-linux.qcom-models-<ps> # shared QCOM tinygrad models (needs qcom-gpu / cache)
nix build .#openpilot-device-python         # aarch64 Python 3.12 runtime environment

# Device delivery & native NixOS OS
nix build .#nix-branch-<ps>                 # Method (1): /data/nix closure branch for stock AGNOS
nix build .#nix-branch-with-models-<ps>     # Method (1) with pre-compiled QCOM .pkl models bundled
nix build .#os-branch-<ps>                  # Method (2): nix-branch + NixOS agnos.json/AGNOS_VERSION
nix build .#os-system-img-<ps>              # Native NixOS ext4 system partition image (matched kernel/camera)
nix build .#os-manifest-<ps>                # OTA update manifest (agnos.json + sparse .img.xz images)

# Shared kernels, blobs, and comparisons
nix build .#agnos-kernel .#agnos-boot-img .#agnos-vendor .#agnos-comma-userspace
nix build .#vamos-kernel .#vamos-kernel-spectra .#vamos-kernel-camss .#vamos-spectra-camera .#vamos-boot-img
nix build .#agnos-mainline-kernel .#agnos-mainline-kernel-camss-pix .#agnos-mainline-boot-img
nix build .#agnos-reference-diff            # comma AGNOS vs StarPilot AGNOS comparison report
```

Structured per-patchset trees (including source trees, `nix-branch-test`, and reports) are also exposed under `legacyPackages.x86_64-linux.stacks.<ps>.*` and `legacyPackages.x86_64-linux.reports.<ps>.*`.

### Checks & formatting (`checks.x86_64-linux`)

```bash
nix fmt                                     # format and lint Nix, Shell, Python, and Markdown (treefmt)
nix flake check                             # treefmt + safety, MISRA, car tests, panda-fw, Renode, preflights
```

Checks per patchset:

- `opendbc-safety-tests-<ps>`: panda safety unit tests (UBSan + 100% coverage gate)
- `opendbc-misra-<ps>`: MISRA C:2012 check with `cppcheck`
- `opendbc-car-tests-<ps>`: offline brand-agnostic car interface, fingerprint, platform, lateral limit, and per-brand tests
- `panda-fw-<ps>`: STM32H7 firmware compile + `tests/test_build.py`
- `panda-renode-test-<ps>`: STM32H7 firmware booted in Renode and tested over USB/IP
- `mapd-preflight-starpilot` / `bundles-preflight-starpilot`: StarPilot runtime launch/ABI checks
- `compat-invalid-*`: negative evaluation checks enforcing `os/modules/compat.nix` kernel/camera/device constraints
- `boot-img-check-<kernel>-<device>`: Android boot image header, signature, cmdline, format, and appended DTB checks for every valid `(kernel, device)` pair
- `camera-backend-<ps>`: verifies compiled `camerad` objects, VisionIPC buffer backend, and required shared libraries for every reference/platform patchset
- `gpu-isp-math-test-mainline-pix`: host-side mathematical and shader invariant tests for the `camss-pix` GLES 3.1 GPU ISP

### VM, container, and emulator test types (`tests/` & `legacyPackages.<system>.vms`)

| Type | Location | Outputs |
|---|---|---|
| **1. Device QEMU VMs (TCG / KVM)** | `tests/device-vm/` | `legacyPackages.x86_64-linux.vms.device-tcg.<ps>.{boot,stock-install,ab-update}` and `legacyPackages.aarch64-linux.vms.device-kvm.<ps>.{boot,stock-install,ab-update,baseline}` (only combinations valid for each patchset's kernel; `aarch64-linux` runs KVM over the cross-compiled images) |
| **1b. OS Compatibility Matrix** | `tests/device-vm/`, `tests/nixos-vm/` | Generated from `os/modules/compat.nix` for every valid `(kernel, camera)` pair (`agnos-spectra`, `vamos-{none,spectra,camss}`, `agnos-mainline-{none,camss-pix}`) on both TCG and KVM, plus `systemd-257`, `systemd-current`, and `nixos-systemd-257` |
| **2. NixOS x86_64 VM** | `tests/nixos-vm/` | `legacyPackages.x86_64-linux.vms.os-matrix.nixos-systemd-257` (`comma-system` + `systemd-legacy` + `isolation` on Linux 6.1) |
| **3. Container Simulation (`systemd-nspawn`)** | `tests/sim-container/` | `legacyPackages.x86_64-linux.vms.sim.<ps>.{cpu,cuda}` and `nix run .#sim-test-<ps>` (host CUDA:PTX) |
| **4. VFIO GPU KVM Guest** | `tests/gpu-vm/` | `nix run .#gpu-vm-test`, `nix run .#gpu-vm-model-test-<ps>`, `nix run .#gpu-driver -- nvidia\|vfio\|status` |
| **5. Panda STM32H7 Renode Emulator** | `tests/panda-renode/` | `checks.x86_64-linux.panda-renode-test-<ps>` |

### Host interactive, deploy, and flash apps (`apps.x86_64-linux`)

| Command | Purpose |
|---|---|
| `nix run .#model-runner-<ps> -- bench\|replay\|process-test` | Compile and run models on CUDA:PTX vs CPU reference, or run upstream process replay |
| `nix run .#ui-replay-<ps> -- [--web] [--live]` | Replay a route in the openpilot UI (optionally via noVNC with live decisions) |
| `nix run .#sim-test-<ps> -- OUT_DIR` | Run the `systemd-nspawn` drive simulation outside the sandbox with host CUDA |
| `nix run .#sim-test-relaxed-<ps>` / `sim-test-springbok-upstream` | Container simulation with relaxed personality or the Springbok 1.0 model |
| `nix run .#deploy-<ps> [-- --dry-run]` | Method (0): push patched source branch (stock AGNOS builds with scons) |
| `nix run .#deploy-nix-<ps> [-- --dry-run]` | Method (1): push `<ps>-nix` branch and upload `/data/nix` closure to binary cache |
| `nix run .#deploy-os-<ps> [-- --dry-run]` | Method (2): push `<ps>-os` branch and publish NixOS OTA release images |
| `nix run .#flash-<ps> -- comma@<ip> [--reboot]` | Development flash of the NixOS image to the inactive A/B slot over SSH |
| `nix run .#bootstrap-nix -- comma@<ip>` | Install persistent static aarch64 Nix (`/data/nix` → `/nix`) on stock AGNOS over SSH |
| `nix run .#bootstrap-tailscale -- comma@<ip> [--oauth \| --auth-key KEY]` | Install and register Tailscale (`/data/tailscale`) on stock AGNOS or NixOS over SSH |

## Openpilot Host & Device Builds

- **Host build (`openpilot-host-<ps>`)**: built with `clangStdenv`, nixpkgs `scons`, and source-built `comma-deps-*` / `uv.lock` Python packages (`pkgs/comma-deps.nix`, `pkgs/python/`). Models are compiled with tinygrad for `CPU:LLVM` from fixed-output LFS fetches (`openpilot/lfs.json`, updated via `scripts/sync-lfs`).
- **Device build (`openpilot-device-<ps>`)**: cross-compiled for `comma_arm64` from `x86_64-linux` using the same `openpilot/build.nix` function (`pkgsCross.aarch64-multiplatform.callPackage`). Uses AGNOS 4.9 or vamOS 7.3 uapi headers depending on the patchset's `deviceKernel`, removes build-time references, and enforces `disallowedReferences`.
- **Native NixOS modules (`nixosModules`)**: exported as `device`, `comma-system`, `hardware`, `isolation`, and `systemd-legacy`, configured under the `nixpilot.*` option namespace.

## Working with Patchsets & Forks

To try a different fork temporarily for one build:

```bash
nix build .#panda-fw-upstream --override-input opendbc github:<owner>/opendbc/<ref>
```

To export local commits into a patchset directory:

```bash
scripts/export-patchset <patchset-dir> <component> <repo-dir> <base>..<branch>
```

To update the upstream `openpilot` and submodule pins together:

```bash
scripts/sync-pins [<openpilot-rev>]
scripts/sync-lfs
```

## Development Shell

```bash
nix develop
```

Provides the Python 3.12 test environment, `treefmt`, `scons`, `arm-none-eabi-gcc`, `cppcheck`, `gcovr`, `ruff`, `codespell`, `git-lfs`, and `uv`.
