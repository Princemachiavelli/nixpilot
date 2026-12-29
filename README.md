# nixpilot

![nixpilot — One flake to rule them all](assets/nixpilot-banner.svg)

**One Nix flake to build, compose, verify, and ship openpilot, its forks, and a native NixOS OS for comma devices.**

> [!WARNING]
> **Experimental ADAS Software — Use at Your Own Risk.** `nixpilot` is an independent, community project unaffiliated with comma.ai. Modified `opendbc/safety/` code, debug-signed STM32H7 Panda firmware (`-DALLOW_DEBUG`), MADS, Early-E2E maneuvers, and experimental longitudinal control (including `subaru-gen2-long`, which has no hydraulic braking) can cause unexpected vehicle behavior, crashes, injury, or death. Always keep your hands ready to take over immediately and verify every safety/MISRA/Renode gate before touching a vehicle.

[Install Guide](INSTALL.md) · [Quickstart](#quickstart) · [Hardware & Kernel Matrix](#hardware--kernel-support-matrix) · [Live Demos](#live-verification-demos) · [Architecture](#architecture) · [Examples](examples/README.md) · [Full Reference](docs/reference.md)

---

## Why nixpilot?

The openpilot ecosystem is packed with great forks (**sunnypilot**, **StarPilot**, **FrogPilot**, **carrotpilot**, **dragonpilot**, **vamOS** / **agnos-mainline**), yet every monolithic fork falls into the same git trap:

- **All-or-nothing lock-in:** Mixing features across forks means manually cherry-picking across six submodules (`openpilot`, `opendbc`, `panda`, `msgq`, `tinygrad`, `rednose`).
- **Safety C / Python drift:** Vehicle geometry (`wheelbase`, `steerRatio`, `slip_factor`) gets duplicated across Python and STM32H7 C headers.
- **Unreproducible blobs & OS tangling:** Forks ship prebuilt binaries or patch openpilot just to add Tailscale, Wi-Fi hotspots, offline `mapd`, or companion displays.

**nixpilot** replaces monolithic fork maintenance with **composable NixOS modules, typed multi-brand vehicle definitions, and auditable patchsets**—built, cross-compiled, and verified in one flake. Out of the box, `upstream`, `sunnypilot`, and `starpilot` support **all 300+ vehicles** in `opendbc`.

---

## Hardware & Kernel Support Matrix

| Target | `agnos` (Linux 4.9) | `vamos` (Linux 7.3) | `agnos-mainline` (Linux 7.3) | Notes |
|---|---|---|---|---|
| **comma four (`mici`)** | Supported (`spectra`) | Supported (`none`, `spectra`, `camss`) | Supported (`none`, `camss-pix` GPU/NEON ISP + open QRTR) | Hardware-verified on Native NixOS + A/B rollback |
| **comma 3X (`tizi`)** | Supported (`spectra`) | Supported (`none`, `spectra`, `camss`) | Not supported (no upstream `tizi` DTS yet) | Enforced at eval time by `os/modules/compat.nix` |
| **comma three (`tici`)** | Not supported | Not supported | Not supported | No `tici` hardware config |
| **Jetson Orin NX** | — | — | JetPack 7 BYOK Linux 6.18 (`os/orin-nx/`) | Optional companion Android Auto / CarPlay / Waydroid / dashcam sidecar |

---

## Quickstart

### 1. Start Your Own Flake (No Forking Required)

```bash
mkdir my-comma && cd my-comma
nix flake init -t github:Princemachiavelli/nixpilot
```

Edit `flake.nix` to pick your `patchset` (`upstream`, `sunnypilot`, `starpilot`, `mainline-pix`), `device` (`mici` or `tizi`), SSH keys, declarative openpilot `params`, and optional services (`mapd`, `tailscale`, `blendful`, `profiles`), then build:

```bash
nix build .#toplevel
```

### 2. Build & Verify Directly From This Flake

All 300+ upstream cars work immediately with `upstream`, `sunnypilot`, `starpilot`, or `mainline-pix`:

```bash
# Run host formatting, safety (UBSan 100% coverage), MISRA C:2012, car tests, and STM32H7 Renode emulation
nix build --no-link \
  .#checks.x86_64-linux.treefmt \
  .#checks.x86_64-linux.opendbc-safety-tests-upstream \
  .#checks.x86_64-linux.opendbc-misra-upstream \
  .#checks.x86_64-linux.panda-fw-upstream \
  .#checks.x86_64-linux.panda-renode-test-upstream

# Build PC tools (UI, replay, cabana, jotpluggler) or cross-compiled aarch64 device openpilot
nix build .#openpilot-host-upstream
nix build .#openpilot-device-upstream

# Test any upstream opendbc PR against the full safety + MISRA + Renode gate
nix build .#checks.x86_64-linux.opendbc-safety-tests-upstream \
  --override-input opendbc github:<owner>/opendbc/<rev>
```

> [!NOTE]
> **Build times & QCOM GPU models:** Building all toolchains, kernels, and cross-compiled dependencies from scratch without a binary cache takes significant time. Pre-compiled Adreno 630 `QCOM:IR3` `.safetensors` models (`*-with-models-*`, [openpilot/qcom-models.nix](openpilot/qcom-models.nix)) cross-compile natively on `x86_64-linux` via Mesa Freedreno (`libtinymesa.so`, `QCOM_OFFLINE`) with zero on-device GPU builder required.

### 3. Rolling Back to Stock AGNOS

Native NixOS installs to the **inactive A/B slot** while leaving `/data/openpilot` untouched for the stock AGNOS slot. To return to stock AGNOS manually, swap back to the stock slot via `abctl` / fastboot or flash stock AGNOS via [flash.comma.ai](https://flash.comma.ai).

---

## Live Verification Demos

Every composed stack is verified automatically in Nix before touching a car—from emulated STM32H7 Panda silicon and QEMU `aarch64` A/B OTA VMs down to 100 Hz closed-loop CAN safety simulations. Both animations below are rendered directly from real sandbox test outputs by the reusable [`tools/sim-viewer/`](tools/sim-viewer/viewer.py) viewer (`nix run .#sim-viewer`), which also launches an interactive HTML5 Canvas browser dashboard:

```bash
# Run the closed-loop sim & HIL checks, then open the interactive browser viewer on their real outputs
sim=$(nix build --no-link --print-out-paths .#checks.x86_64-linux.lateral-maneuvers-test)
panda=$(nix build --no-link --print-out-paths .#checks.x86_64-linux.panda-renode-test-nixpilot)
vm=$(nix build --no-link --print-out-paths .#legacyPackages.x86_64-linux.vms.device-tcg.nixpilot.boot)

nix run .#sim-viewer -- serve \
  --sim-dir "$sim/trajectories" \
  --vm-log "$vm/console.log" \
  --panda-log "$panda/test.log" \
  --renode-log "$panda/renode.log" --open

# Or export deterministic GIFs directly from the same real outputs
nix run .#sim-viewer -- render-turn-gif --json "$sim/trajectories/scenario_4_eps_cap_340.json" --out assets/demo-closed-loop-turn-sim.gif
nix run .#sim-viewer -- render-hil-gif --vm-log "$vm/console.log" --panda-log "$panda/test.log" --renode-log "$panda/renode.log" --out assets/demo-vm-panda-emulation.gif
```

### 1. QEMU `aarch64` Device VM (Linux 7.3 + NixOS) & Renode STM32H725 Panda Emulation

Real sandbox logs from `tests/device-vm/` (Trusted Firmware EL3 → Linux 7.3 `agnos-mainline` → NixOS systemd + CPU/cgroup2 isolation checks) alongside `tests/panda-renode/` (booting the signed STM32H725 Cuatro bootstub + `panda_h7.bin.signed` in Renode, connecting via USB/IP, verifying the RSA signature, and looping 9/9 frames across all 3 emulated FDCAN buses with `bus_off=0`):

![QEMU aarch64 Device VM and Renode STM32H725 Panda Emulation](assets/demo-vm-panda-emulation.gif)

### 2. 100 Hz Closed-Loop E2E Lateral Maneuver & EPS Safety Simulator

Real 100 Hz telemetry from `tests/sim-container/lateral_maneuvers_closed_loop.py` coupling `DesireHelper`, `LatControlAngle`, `CarController`, and `opendbc` `CANParser` against a 2D kinematic bicycle + empirical EPS rack model:

![100 Hz Closed-Loop E2E Lateral Maneuver and Subaru EPS Safety Simulator](assets/demo-closed-loop-turn-sim.gif)

---

## Architecture

### Five-Layer One-Flake Composition

```mermaid
flowchart TB
  subgraph L1["1. Pinned Upstream & Reference Forks (flake.nix)"]
    UP["commaai/openpilot + opendbc / panda / msgq / tinygrad"]
    REF["Reference Forks Built From Source: sunnypilot · StarPilot · upstream PRs"]
  end

  subgraph L2["2. Platform, Kernel & Camera Matrix (os/modules/compat.nix)"]
    KERN["deviceKernel: agnos 4.9 · vamos 7.3 · agnos-mainline 7.3"]
    CAM["osCamera × osDevice: spectra · camss · camss-pix × mici · tizi"]
  end

  subgraph L3["3. Typed Multi-Brand Vehicle Schema (patchsets/vehicles/module.nix)"]
    VEH["lib.evalModules: CarSpecs geometry · lateral · longitudinal · fingerprint · MADS · features"]
  end

  subgraph L4["4. The nixpilot openpilot fork (nixpilot-main of openpilot / opendbc / panda)"]
    F1["Lateral: blendful · subaru-gen2-mads"]
    F2["Longitudinal: subaru-gen2-sng · subaru-gen2-long"]
    F3["Planning & UI: early-e2e · mapd · nixos-profiles-ui"]
  end

  subgraph L5["5. Native NixOS Modules & Profiles (os/modules/)"]
    SVC["params · mapd · nav-bridge · wifi-ap · tailscale · usb-gadget · live-switch · boot-health · profiles · orin-nx"]
  end

  L1 --> L3
  L2 --> L5
  L3 --> L4
  L4 --> L5
  L5 --> GATE["Verification Gate (nix flake check): UBSan 100% safety · MISRA C:2012 · STM32H7 Renode · Route Replay · Closed-Loop Sim · QEMU/KVM OS Matrix"]
```

### Safety Boundaries

| Trust Boundary | Location | Verification Gate |
|---|---|---|
| **1. Safety-Critical C & Firmware** | `opendbc/safety/`, `panda/` | UBSan + **100% line & branch coverage**, MISRA C:2012 (`cppcheck`), STM32H7 Renode USB/IP test, real-route CAN replay |
| **2. Control & Planning Python** | [Princemachiavelli/openpilot `nixpilot-main`](https://github.com/Princemachiavelli/openpilot/tree/nixpilot-main) | Host unit & closed-loop tests (`openpilot-core-tests`, `blendful-test`, `early-e2e-test`, `lateral-maneuvers-test`, `controlsd-mads-card-test`) |
| **3. OS, Daemons & Companion Hardware** | `os/modules/*.nix` | Eval-time `compat-invalid-*` checks, `boot-img-check-*`, `camera-backend-*`, `aa-sender-test`, QEMU/KVM OS matrix |

### Profiles and the Live Switch

Use `nixpilot.profiles.<name>` (`os/modules/profiles.nix`) to bundle multiple driving profiles into one immutable closure. `nixpilot-switch <toplevel> [profile]` on the device changes the system (`os/modules/live-switch.nix`). It waits until cruise and openpilot are off (or for Park), stops openpilot, and starts the new system. openpilot can engage again when the model is loaded. A profile with a different kernel type starts at the next boot. With `nixpilot.uefiBoot`, a new system that does not keep openpilot running goes back to the previous generation (`os/modules/boot-health.nix`):

```nix
nixpilot.profiles = {
  relaxed.extraConfig.nixpilot.params.force.LongitudinalPersonality = 2;
  mainline-pix = {
    kernel = "agnos-mainline";
    camera = "camss-pix";
    blendful = true;
  };
};
```

See [`examples/`](examples/README.md) for complete configurations (`examples/comma-four/` with three driving profiles, and `examples/orin-nx-starlink/` for Jetson Orin NX Android Auto / CarPlay / dashcam).

---

## Repository Layout

| Path | Content |
|---|---|
| `flake.nix`, `flake/` | Minimal flake entry point + `flake-parts` modules (`pkgs`, `stacks`, `os`, `orin`, `vms`, `apps`, `checks`, `devshell`, `formatting`) |
| `os/` | Native NixOS modules (`os/modules/`), stock AGNOS blobs/userspace (`os/agnos/`), boot/system image builders (`os/image/`), and generic Jetson Orin NX base module (`os/orin-nx/`) |
| `openpilot/` | Fork- and vehicle-agnostic build engine (`build.nix`, `stack.nix`, `qcom-models.nix`), deploy tooling (`deploy/`), and PC tools (`tools/`) |
| `patchsets/` | The selectable openpilot sources (upstream, forks), the mainline platform patches, and the typed vehicle modules (`vehicles/`). Driving features are commits in [Princemachiavelli/openpilot `nixpilot-main`](https://github.com/Princemachiavelli/openpilot/tree/nixpilot-main) |
| `examples/` | Example configurations (`comma-four`, `orin-nx-starlink`) |
| `templates/default/` | Starter downstream flake (`nix flake init -t ...`) |
| `overlays/`, `pkgs/` | Composed nixpkgs overlays (kernels, Linux 4.9 systemd fallbacks, Mesa freedreno, Renode) and standalone derivations (`acados`, `casadi`, `mapd`, `raylib`, `pd-mapper`, etc.) |
| `tests/` | Virtualized, containerized, emulated, and host unit/closed-loop test harnesses |
| `scripts/` | Generic maintenance and device scripts (`sync-pins`, `sync-fork-pins`, `sync-lfs`, `export-patchset`, `deploy-device`, `device-health-check`, `device-camera-bench`, `comma-usb-gadget`) |
| `docs/` | Technical reference ([`docs/reference.md`](docs/reference.md)), OS architecture ([`docs/architecture.md`](docs/architecture.md)), and E2E maneuvers survey ([`docs/e2e-maneuvers-sota.md`](docs/e2e-maneuvers-sota.md)) |

---

## Documentation & Governance

- [Full Build, Module, Check & App Reference](docs/reference.md)
- [Drive Catalog, Cloudflare R2 Storage & Drive Explorer](docs/drive-catalog.md)
- [Working Examples (`comma-four`, `orin-nx-starlink`)](examples/README.md)
- [AGNOS-to-NixOS Architecture Notes](docs/architecture.md)
- [Upstream Workarounds & PR Tracker](UPSTREAM.md) · [Engineering TODO](TODO.md)
- [Contributing](CONTRIBUTING.md) · [Security & Safety Policy](SECURITY.md) · [License (MIT)](LICENSE) · [Third-Party & Blob Notices](NOTICE)
