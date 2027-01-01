# nixpilot Technical Reference

Complete reference for flake outputs, NixOS modules, library functions, checks, VMs, and apps.

## Patchsets

| Name | Kind | Content |
|---|---|---|
| `upstream` | reference | Unmodified `commaai/openpilot` + submodule pins (all 300+ upstream cars). |
| `starpilot` | fork | StarPilot `stable` monorepo rebuilt from source (committed `.so` files stripped; `mapd` and `bundles` built by Nix). |
| `sunnypilot` | fork | sunnypilot `master` + forked submodules (`opendbc`, `panda`, `msgq`, `tinygrad`, `neural_network_data`) with `pyzmq`. |
| `mainline` | platform | vamOS mainline kernel (Linux 7.3) with DMA-BUF VisionIPC and the Spectra camera path. |
| `mainline-camss` | platform | vamOS mainline kernel (Linux 7.3) with DMA-BUF VisionIPC and the mainline CAMSS V4L2 camera path. |
| `mainline-pix` | platform | agnos-mainline Linux 7.3 kernel (`commaai/agnos-builder#779`, `mici` only) with CAMSS VFE170 PIX + GLES 3.1 GPU / NEON ISP (`camss-pix`), Venus V4L2, DMA-BUF VisionIPC, and open-source QRTR userspace. |
| `nixpilot` | fork | [Princemachiavelli/openpilot `nixpilot-main`](https://github.com/Princemachiavelli/openpilot/tree/nixpilot-main) with the matching opendbc and panda forks: Subaru Ascent 2023 angle LKAS, MADS, stop-and-go, Early E2E, Blendful, mapd, Jetlink and low-latency controls on Linux 7.3 (mici). The outputs use the profiles of [`examples/comma-four/`](../examples/comma-four/default.nix) |

## Exported Flake Library (`flake.lib`)

- `lib.compat` — valid `(kernel, camera, device)` compatibility matrix (`os/modules/compat.nix`)
- `lib.mkCommaSystem { patchset ? "upstream", withModels ? false, modules ? [ ] }` — build a Native NixOS comma system from any patchset + custom NixOS modules
- `lib.mkOrinSystem { modules ? [ ], buildPlatform ? "aarch64-linux" }` — build a Jetson Orin NX companion NixOS system
- `lib.mkStack` — low-level per-patchset openpilot build engine (`openpilot/stack.nix`)
- `lib.evalVehicle` / `lib.evalVehicleRaw` / `lib.vehicles` — typed multi-brand vehicle module evaluator and reference vehicles (`toyota-rav4-2023`, `hyundai-ioniq5`, `ascent-2023`)
- `lib.patchsets` — evaluated patchset definitions

## Exported NixOS Modules (`flake.nixosModules`)

| Module | Purpose |
|---|---|
| `default` / `device` | Complete self-contained comma device NixOS module (imports `comma-system`, `hardware`, `systemd-legacy`, `blendful`, `dsp`, `mapd`, `nav-bridge`, `profiles`, `qcom-builder`, `usb-gadget`, `vasm`, `vision-signs`, `wifi-ap`, and `tribuchet`) |
| `comma-system` | Core comma userspace, `/data` wiring, declarative `nixpilot.params`, `sshKeys`, `splashImage`, `remoteLog`, powersave, and `openpilot` launcher |
| `hardware` | SDM845 kernels (`agnos` / `vamos` / `agnos-mainline`), cameras, Qualcomm blobs / Mesa freedreno, QRTR stack, and `boot-health` / `isolation` / `tailscale` |
| `profiles` | Declarative `nixpilot.profiles.<name>` multi-profile NixOS specialisations builder |
| `blendful` | Typed Blendful lane-center curvature blending & camera-offset parameters |
| `dsp` | Qualcomm SDM845 Hexagon v65 Compute DSP runtime & FastRPC wiring (AGNOS 4.9 `/dev/adsprpc-smd` and mainline 7.3 `/dev/fastrpc-cdsp` via `quic/fastrpc` + CDSP DTB/cmdline enablement) |
| `vasm` | Standalone StarPilot V-ASM (Visual Adjacent-Spot Monitoring) daemon (`nixpilot-vasm.service`) running batch-2 QAT ShuffleNetV2 on Hexagon v65 CDSP at 10 Hz |
| `vision-signs` | Standalone StarPilot US Speed-Limit & STOP Sign detection/OCR daemon (`nixpilot-vision-signs.service`) on Hexagon v65 CDSP with opt-in `slcBlend` (`NIXPILOT_VISION_SLC=1`) |
| `mapd` | OSM speed-limit & curve-speed daemon (`pfeiferj/mapd`) with configurable `settings.*` and optional offline `tiles` / `region` / `osmData` |
| `nav-bridge` | HTTP/WebSocket navigation & HUD telemetry bridge |
| `tailscale` | Opt-in persistent Tailscale VPN on `/data/tailscale` (`nixpilot.tailscale.enable`) |
| `wifi-ap` | Local 5 GHz WCN3990 Wi-Fi AP for companion HUD/SSH links |
| `open-wifi` | Opt-in use of open Wi-Fi networks while offroad (`nixpilot.openWifi.enable`): accepts simple captive portals, prefers saved networks, and allows incoming connections (SSH) only through Tailscale on each network without a password |
| `wifi-fallback` | Opt-in use of LTE while Wi-Fi is connected without internet (`nixpilot.wifiFallback.enable`): TLS probes through Wi-Fi, and a default route to the next network while they fail |
| `subaru-auto-lock` | Opt-in lock of a parked Subaru through MySubaru remote services (`nixpilot.subaruAutoLock.enable`): 60 s after a drive and then each 30 min offroad it asks the car, and locks it when it is unlocked and all doors are closed. Optional ntfy messages (`ntfyUrl`) for the lock, for open doors and windows, and for a low 12 V battery |
| `usb-gadget` | Dual-role PMI8998 Type-C OTG & ECM/NCM USB-Ethernet gadget |
| `live-switch` | `nixpilot-switch`, `nixpilot-profile`, the UI socket, and the systemd targets of a live switch (`nixpilot-ready.target`, `nixpilot-updating.target`) |
| `boot-health` | `nixpilot-healthy.service` (bad generations fall back with `uefiBoot`; marks the slot good with ABL), boot metrics, and the `last-working` GC root watcher |
| `qcom-builder` | Opt-in offroad-only `tribuchet-worker` for `[qcom-gpu]` model compilations |
| `isolation`, `systemd-legacy` | CPU/IRQ isolation (`isolcpus`, cgroups) and Linux 4.9 systemd 258/257 compatibility |
| `orin-nx`, `orin-nx-seeed-j4012` | Generic NVIDIA Jetson Orin NX JetPack 7 BYOK base module + optional Seeed reComputer Robotics J4012 carrier board overlay |
| `android-auto-gadget`, `dashcam` | Orin NX AAP 1.7 USB-C sender (Phosh/Sway + Wireless/USB AA + CarPlay + Waydroid) and VIOFO/Novatek Wi-Fi dashcam viewer |

## Primary Packages (`packages.x86_64-linux`)

No `default` package is set; choose the build type and patchset explicitly:

```bash
# Openpilot & fork builds
nix build .#panda-fw-<ps>                         # STM32H7 panda firmware (signed debug build + test_build.py)
nix build .#openpilot-host-<ps>                   # PC build: daemons, UI, cabana, replay, jotpluggler, CPU models
nix build .#openpilot-host-minimal-<ps>           # PC build: runtime only (scons --minimal)
nix build .#openpilot-device-<ps>                 # comma device (aarch64), cross-compiled
nix build .#openpilot-device-with-models-<ps>     # comma device + shared pre-compiled QCOM:IR3 .safetensors models
nix build .#qcom-models-<ps>                      # shared QCOM:IR3 tinygrad models (cross-compiled on x86_64-linux)
nix build .#openpilot-device-python               # aarch64 Python 3.12 runtime environment

# Device delivery & native NixOS OS
nix build .#nix-branch-<ps>                       # Method (1): /data/nix closure branch for stock AGNOS
nix build .#nix-branch-with-models-<ps>           # Method (1) with pre-compiled QCOM:IR3 .safetensors models bundled
nix build .#os-branch-<ps>                        # Method (2): nix-branch + NixOS agnos.json/AGNOS_VERSION
nix build .#os-branch-with-models-<ps>            # Method (2) with pre-compiled QCOM:IR3 .safetensors models bundled
nix build .#os-toplevel-with-models-<ps>          # Native NixOS system toplevel + pre-compiled QCOM models
nix build .#os-system-img-<ps>                    # Native NixOS ext4 system partition image
nix build .#os-system-img-with-models-<ps>        # Native NixOS ext4 system image + QCOM models
nix build .#os-manifest-<ps>                      # OTA update manifest (agnos.json + sparse .img.xz images)
nix build .#os-manifest-with-models-<ps>          # OTA update manifest + QCOM models

# Shared kernels, blobs, comparisons, and Orin NX examples
nix build .#agnos-kernel .#agnos-boot-img .#agnos-vendor .#agnos-comma-userspace
nix build .#vamos-kernel .#vamos-kernel-spectra .#vamos-kernel-camss .#vamos-spectra-camera .#vamos-boot-img
nix build .#agnos-mainline-kernel .#agnos-mainline-kernel-camss-pix .#agnos-mainline-boot-img .#agnos-mainline-boot-img-dsp
nix build .#qcom-fastrpc .#dsp-vision-agnos .#dsp-vision-mainline
nix build .#agnos-reference-diff                  # comma AGNOS vs StarPilot AGNOS comparison report
nix build .#example-flash-orin-nx-aa              # Example Jetson Orin NX flash script (requires AA certs)
nix build .#example-orin-nx-aa-installer-iso      # Example Jetson Orin NX offline installer ISO
```

Structured per-patchset trees are also exposed under `legacyPackages.x86_64-linux.stacks.<ps>.*` and `legacyPackages.x86_64-linux.reports.<ps>.*`.

## Checks (`checks.x86_64-linux`)

```bash
nix fmt           # format and lint Nix, Shell, Python, and Markdown (treefmt)
nix flake check   # full check suite
```

- `opendbc-safety-tests-<ps>`: panda safety unit tests (UBSan + 100% coverage gate)
- `opendbc-misra-<ps>`: MISRA C:2012 check with `cppcheck`
- `opendbc-car-tests-<ps>`: offline brand-agnostic car interface, fingerprint, platform, and lateral limit tests
- `panda-fw-<ps>` & `panda-renode-test-<ps>`: STM32H7 firmware compile + `tests/test_build.py` + Renode USB/IP emulation
- `compat-invalid-*`: negative eval checks enforcing `os/modules/compat.nix`
- `vehicle-invalid-*`, `vehicle-override-propagation`, `vehicle-multi-brand-eval`: typed multi-brand vehicle schema checks
- `boot-img-check-<kernel>-<device>`: Android boot image header, signature, cmdline, format, and DTB checks
- `camera-backend-<ps>`: verifies compiled `camerad` objects, VisionIPC backend, and required shared libraries
- `python-tree-test`, `python-bytecode-check`: the Python environment of openpilot (`openpilot/python-tree.nix`, `openpilot/python-packages.nix`) imports the daemons without `PYTHONPATH`, and each module of the device environment has a valid `.pyc`
- `openpilot-core-tests`: upstream openpilot unit tests (`selfdrived`, `controls`, `car`, `navigation`)
- `gpu-isp-math-test-mainline-pix`, `nav-bridge-test`, `aa-sender-test`, `dsp-vision-test`, `dsp-vision-nixos-check`, `sim-viewer-test`, `drive-index-test`, `drive-analyze-test`, `mapd-preflight-starpilot`, `bundles-preflight-starpilot`
- `deploy-method0-{upstream,starpilot,nixpilot}`: offline end-to-end Method (0) `deploy.sh` + `git clone --recurse-submodules` regression checks
- `deploy-method1-{upstream,starpilot,nixpilot}` & `nix-branch-test-upstream`: Method (1) `/nix/store`-symlink hygiene, `compile_qcom_models.py --dry-run`, `os-branch` wiring, `deploy.sh --tree`, and full Ubuntu 24.04 read-only chroot `launch_openpilot.sh` runtime test
- Example Ascent 2023 behavioral checks: `blendful-test`, `early-e2e-test`, `lateral-maneuvers-test`, `controlsd-mads-card-test`, `modeld-turn-blend-test`, `ascent-longitudinal-test`, `ascent-route-replay-test`, `mapd-profiles-test`, `panda-fw-determinism`

## VM, Container & Emulator Test Harnesses

| Type | Location | Outputs |
|---|---|---|
| **1. Device QEMU VMs (TCG / KVM)** | `tests/device-vm/` | `legacyPackages.x86_64-linux.vms.device-tcg.<ps>.{boot,stock-install,ab-update}` and `legacyPackages.aarch64-linux.vms.device-kvm.<ps>.{boot,stock-install,ab-update,baseline}` |
| **1b. OS Compatibility Matrix** | `tests/device-vm/`, `tests/nixos-vm/` | Generated from `os/modules/compat.nix` for every valid `(kernel, camera)` pair plus `systemd-257`, `nixos-systemd-257`, `nixos-live-switch` (`nixpilot-switch` with a fake openpilot), and `nixos-dsp-vision` (live VisionIPC + emulated `dsp_runner` + ONNX Vision Signs + cereal) |
| **2. Container Simulation (`systemd-nspawn`)** | `tests/sim-container/` | `legacyPackages.x86_64-linux.vms.sim.<ps>.{cpu,cuda}` and `nix run .#sim-test-<ps>` |
| **3. VFIO GPU KVM Guest** | `tests/gpu-vm/` | `nix run .#gpu-vm-test`, `nix run .#gpu-vm-model-test-<ps>`, `nix run .#gpu-driver -- nvidia\|vfio\|status` |
| **4. Panda STM32H7 Renode Emulator** | `tests/panda-renode/` | `checks.x86_64-linux.panda-renode-test-<ps>` |

## Interactive, Deploy & Flash Apps (`apps.x86_64-linux`)

| Command | Purpose |
|---|---|
| `nix run .#model-runner-<ps> -- bench\|replay\|process-test` | Compile and evaluate models on CUDA:PTX vs CPU reference, or run process replay |
| `nix run .#ui-replay-<ps> -- [--web] [--live]` | Replay a route in the openpilot UI |
| `nix run .#sim-viewer -- serve\|render-turn-gif\|render-hil-gif` | Interactive browser viewer and GIF exporter for closed-loop trajectory JSONs and QEMU/Renode HIL logs |
| `nix run .#drive-index -- scan\|scan-ssh\|sync-r2\|query\|sql\|stats\|serve` | Deterministic telemetry segment classifier, Cloudflare R2 + DuckDB Parquet catalog, SQL CLI, and Drive Explorer web UI |
| `nix run .#drive-analyze -- summary\|events\|topics\|timeseries\|can\|compare\|pull` | Deep offline `rlog`/`qlog` drive telemetry, timing, CAN, event timeline, route comparison, and SSH pull (also while driving) |
| `nix run .#sim-test-<ps> -- OUT_DIR` | Run `systemd-nspawn` drive simulation with host CUDA |
| `nix run .#sim-test-relaxed-<ps>` / `sim-test-springbok-upstream` | Container simulation with relaxed personality or Springbok 1.0 model |
| `nix run .#flash-<ps> -- comma@<ip> [--reboot]` | Flash Native NixOS image to the inactive A/B slot over SSH (use `flash-with-models-<ps>` for QCOM models) |
| `nix run .#switch-<ps> -- comma@<ip> [profile]` | Incrementally update a running Native NixOS device (use `switch-with-models-<ps>` for QCOM models) |
| `nix run .#deploy-<ps> [-- --fork <owner> --dry-run]` | Method (0): push patched source branch (supports `--fork <owner>` on all patchsets) |
| `nix run .#deploy-nix-<ps> [-- --fork <owner> --dry-run]` | Method (1): push `<ps>-nix` branch and upload `/data/nix` closure (also `deploy-nix-with-models-<ps>`) |
| `nix run .#deploy-os-<ps> [-- --fork <owner> --dry-run]` | Method (2): push `<ps>-os` branch and publish NixOS OTA release (also `deploy-os-with-models-<ps>`) |
| `nix run .#bootstrap-nix -- comma@<ip>` | Install persistent static aarch64 Nix (`/data/nix` → `/nix`) on stock AGNOS over SSH |
| `nix run .#bootstrap-tailscale -- comma@<ip> [--oauth \| --auth-key KEY]` | Install and register Tailscale (`/data/tailscale`) over SSH |

## Generic Maintenance & Device Scripts (`scripts/`)

| Script | Purpose |
|---|---|
| `scripts/sync-pins [<openpilot-rev>]` | Update pinned `openpilot` and core submodule revisions in `flake.nix` & `flake.lock` |
| `scripts/sync-lfs` | Regenerate `openpilot/lfs.json` hashes from pinned `openpilot` |
| `scripts/export-patchset <patchset> <component> <repo-dir> <base>..<branch>` | Export git commits into `patchsets/` (supports `vehicles/<car>` subpaths) |
| `scripts/sync-fork-pins [<rev>]` | Pin the nixpilot openpilot fork and its opendbc and panda commits |
| `scripts/deploy-device [--copy-only] [--host <host>] <toplevel> [profile]` | `nix copy`, then `nixpilot-switch` on the device over SSH |
| `scripts/analyze-drive <subcmd> ...` | Wrapper for `tools/drive-analyze/analyze_drive.py` (`nix run .#drive-analyze`) |
| `scripts/device-health-check [--rt] [--json] [--strict] comma@<ip> [sec]` | Offroad/onroad comma device telemetry, RT/`spi0`, systemd, LTE/CDC-ECM, Tailscale, moving-vehicle safety gate & verdict |
| `scripts/system-health-check [--comma <host>] [--orin <host>] [--host] [--harness] [--json]` | Unified system health check across comma device, OBD-C harness, Jetson Orin NX Jetlink companion, and local workstation |
| `scripts/device-camera-bench comma@<ip> [sec]` | Standardized camera / modelV2 / power benchmark |
| `scripts/comma-usb-gadget [up\|down\|status] [comma@<ip>]` | Manage comma four USB-C Ethernet gadget & print peer IPv6 link-local |
