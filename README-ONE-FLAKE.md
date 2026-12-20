# nixpilot — One Flake to Rule Them All

![nixpilot — One flake to rule them all](assets/nixpilot-banner.svg)

**One Nix flake to build, compose, verify, and ship openpilot, its forks, and a native NixOS OS for comma devices.**

[Technical Reference & Outputs](README.md) · [The Fork Problem](#the-fork-problem) · [Live Verification Demos](#live-verification-demos) · [Architecture Diagrams](#architecture-diagrams) · [Fork Decomposition](#decomposing-forks-into-nixos-modules--patchsets) · [Safety Boundaries](#safety-boundaries-what-lives-where) · [Branding](#branding--emblem)

---

## The Fork Problem

The openpilot ecosystem is packed with brilliant engineering—**sunnypilot**, **FrogPilot**, **StarPilot**, **carrotpilot**, **dragonpilot**, and mainline kernel initiatives like **vamOS** / **agnos-mainline**—yet every community fork is forced into the same monolithic git trap:

- **All-or-nothing lock-in:** Want sunnypilot's MADS, StarPilot's offline `mapd`, FrogPilot's quick profile switching, carrotpilot's turn/E2E tuning, and Linux 7.3 mainline cameras? Monolithic forks make you pick *one* repo and manually cherry-pick across six submodules (`openpilot`, `opendbc`, `panda`, `msgq`, `tinygrad`, `rednose`).
- **Drift between safety C and control Python:** Vehicle geometry (`wheelbase`, `steerRatio`, `slip_factor`) and takeover thresholds get duplicated across `opendbc/car/*/values.py`, `opendbc/safety/modes/*.h`, and `controlsd.py`—one rebase typo silently breaks Panda safety limits.
- **Unreproducible blobs & slow rebases:** Forks routinely commit prebuilt `.so` / Go binaries or drift thousands of commits behind upstream `commaai/openpilot`, breaking CI, MISRA gates, and hardware compatibility.
- **OS & companion tooling tangled into openpilot:** Tailscale, Wi-Fi hotspots, offline map tiles, nav bridges, and Android Auto head-unit relays shouldn't require mutating openpilot's source tree at all.

**nixpilot** replaces monolithic fork maintenance with **orthogonal, composable NixOS modules, typed vehicle definitions, and auditable patchsets**—all evaluated, cross-compiled, tested, and cached by **one flake**.

---

## Live Verification Demos

Every composed stack is verified automatically in Nix before touching a car—from emulated STM32H7 Panda silicon and QEMU `aarch64` A/B OTA VMs down to 100 Hz closed-loop CAN safety simulations.

### 1. QEMU `aarch64` Device VM (Linux 7.3 + A/B UFS) & Renode STM32H725 Panda Emulation

Real sandbox logs from `tests/device-vm/` (Trusted Firmware EL3 → Linux 7.3 `agnos-mainline` → NixOS 27.05 systemd + 6-LUN UFS A/B slot swap) alongside `tests/panda-renode/` (booting the signed STM32H725 Cuatro bootstub + `panda_h7.bin.signed` in Renode, connecting via USB/IP `1-0`, verifying the RSA signature, and looping 9/9 frames across all 3 emulated FDCAN buses with `bus_off=0`):

![QEMU aarch64 Device VM and Renode STM32H725 Panda Emulation](assets/demo-vm-panda-emulation.gif)

### 2. 100 Hz Closed-Loop E2E Lateral Maneuver & Subaru EPS Safety Simulator

Real 100 Hz telemetry from `tests/sim-container/lateral_maneuvers_closed_loop.py` coupling the patched `DesireHelper`, `LatControlAngle`, Subaru `CarController`, and `opendbc` `CANParser` (`0x124 ES_LKAS_ANGLE`) against a 2D kinematic bicycle + empirical Subaru Ascent EPS rack model (`±200.0°` hard travel ceiling, `≥ 223°` moving fault):

- **Scenario 2 (W Wardlow Rd):** holds straight at the stop bar with zero early cut-in, triggers dead-reckoned `turnLeft` cleanly at `15.4 m`, and completes a smooth 90° left turn with `0` faults.
- **Scenario 4 (Santa Fe Ave):** tight `-340°` right turn clamps active `0x124` strictly at `-198.0°` with saturation alert active (`0` EPS faults), pauses MADS cleanly during driver `-340°` manual takeover, and auto-resumes once unwound inside `±60°`.

![100 Hz Closed-Loop E2E Lateral Maneuver and Subaru EPS Safety Simulator](assets/demo-closed-loop-turn-sim.gif)

---

## Architecture Diagrams

### 1. One-Flake Five-Layer Composition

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

  subgraph L3["3. Typed Vehicle Module (patchsets/vehicles/module.nix)"]
    VEH["Single Source of Truth via lib.evalModules: wheelbase / steerRatio / slipFactor · MADS thresholds · FW quirks · OS defaults"]
  end

  subgraph L4["4. Composable Feature Patchsets (patchsets/features/)"]
    F1["Lateral: subaru-gen2-mads · blendful"]
    F2["Longitudinal: subaru-gen2-sng · subaru-gen2-long"]
    F3["Planning & UI: early-e2e · mapd · nixos-profiles-ui"]
  end

  subgraph L5["5. Native NixOS Modules & Specialisations (os/modules/)"]
    SVC["Services: mapd · nav-bridge · wifi-ap · tailscale · android-auto-gadget · boot-rollback · qcom-builder"]
    SPEC["Multi-Profile Closure: base · sng · long · mainline-pix · mainline-pix-sng-e2e"]
  end

  L1 --> L3
  L2 --> L5
  L3 --> L4
  L4 --> L5
  L5 --> GATE["Universal Verification Gate (nix flake check): UBSan 100% safety · MISRA C:2012 · STM32H7 Renode · CAN Route Replay · Closed-Loop Sim · QEMU/KVM OS Matrix"]
  GATE --> OUT["Single Reproducible Closure & R2 Binary Cache: Live ~7s profile switch + 2-boot automatic rollback"]
```

### 2. Single-Source Typed Vehicle Module → Safety C & Control Python

`patchsets/vehicles/module.nix` validates empirical vehicle constants at Nix evaluation time and stamps identical values into **both** STM32H7 Panda C safety headers and openpilot Python modules so C and Python can never drift:

```mermaid
flowchart LR
  MOD["patchsets/vehicles/ascent-2023/default.nix\nwheelbase=2.89m · steerRatio=16.5 · slipFactor=-5.8e-4\nmads.* takeover & resume thresholds"] --> EVAL["lib.evalModules + assertions\n(eval-time invariant checks)"]

  EVAL --> C["opendbc/safety/modes/subaru.h\nSTM32H7 Panda C Safety\nISO 3.59 m/s² + angle rate limits"]
  EVAL --> PY["opendbc/car/subaru/values.py\nCarSpecs & VehicleModel"]
  EVAL --> MADS["controlsd.py\nMADS Pause / Takeover / Resume"]

  NAV["navd + mapd + nav-bridge"] --> DH["DesireHelper (early-e2e)\n15-32m turn window · dead-reckoning\nsymmetric <15 / 15-20 / >=20 mph blinkers"]
  DH --> BLEND["modeld + Blendful\nPlan/Action turn blend"]
  BLEND --> LAC["LatControlAngle\nsafety-limited saturation alert"]
  PY --> LAC
  MADS --> CC["Subaru CarController\n0x124 ES_LKAS_ANGLE <= ±198°"]
  LAC --> CC
  CC -->|"CAN TX"| C
  C -->|"Verified CAN 0x124"| EPS["Subaru EPS Rack\n(±200° HW travel limit)"]
```

### 3. Multi-Profile NixOS Specialisations & Two-Boot Automatic Rollback

All driving profiles live inside one immutable NixOS closure (`flake/pkgs.nix`). Same-kernel profiles switch live in ~7 seconds; cross-kernel profiles flash `boot_<slot>` and arm a two-boot rollback watchdog (`os/modules/boot-rollback.nix`):

```mermaid
stateDiagram-v2
  [*] --> BaseAGNOS: "Boot AGNOS 4.9 (base)"

  BaseAGNOS --> LiveSNG: "nixpilot-profile sng (~7s live)"
  LiveSNG --> BaseAGNOS: "nixpilot-profile base (~7s live)"
  BaseAGNOS --> LiveLong: "nixpilot-profile long (~7s live)"
  LiveLong --> BaseAGNOS: "nixpilot-profile base (~7s live)"

  BaseAGNOS --> StageMainline: "nixpilot-profile mainline-pix-sng-e2e --boot"
  LiveSNG --> StageMainline: "Cross-kernel switch"

  StageMainline --> BootTry: "Flash boot_<slot> + set boot_tries=2 + reboot"
  BootTry --> MainlineOK: "Linux 7.3 boots + comma.service healthy"
  BootTry --> Rollback: "2 consecutive boot/service failures"

  MainlineOK --> LastWorking: "Drive watcher pins GC root (last-working)"
  Rollback --> BaseAGNOS: "Restore last-working boot_<slot> + toplevel"
```

### 4. Five-Tier Virtualized & Hardware-in-the-Loop Verification Matrix

```mermaid
flowchart LR
  subgraph T1["Tier 1 · Host Static & Unit"]
    A1["treefmt (nixfmt / ruff / rumdl / typos)"]
    A2["UBSan Panda Safety (100% line & branch)"]
    A3["MISRA C:2012 (cppcheck)"]
    A4["opendbc Car Tests + openpilot Core Tests"]
  end

  subgraph T2["Tier 2 · Silicon Emulation"]
    B1["STM32H725 Panda in Renode"]
    B2["Signed Bootstub + USB/IP + 3× FDCAN"]
  end

  subgraph T3["Tier 3 · Closed-Loop & Route Replay"]
    C1["Pinned Ascent rlog.zst -> UBSan libsafety"]
    C2["100 Hz Lateral Maneuver & EPS Sim"]
    C3["controlsd MADS / Blendful / mapd / aa-sender"]
  end

  subgraph T4["Tier 4 · Full Stack Sim"]
    D1["systemd-nspawn CPU / CUDA Drive Sim"]
    D2["VFIO GPU KVM Guest Model Runner"]
  end

  subgraph T5["Tier 5 · Target OS Matrix"]
    E1["QEMU TCG & KVM aarch64 Boot Matrix"]
    E2["6-LUN UFS Stock AGNOS -> NixOS A/B OTA"]
    E3["compat.nix Negative Eval & boot.img Checks"]
  end

  T1 --> T2 --> T3 --> T4 --> T5
```

### 5. Mainline Linux 7.3 (`agnos-mainline`) Zero-Copy Camera & GPU ISP Pipeline

```mermaid
flowchart LR
  SENS["3× CSI-2 Cameras (Road · Wide · Driver)"] --> CAMSS["Linux 7.3 CAMSS VFE170 PIX\nRAW10 / RDI Capture"]
  CAMSS -->|"DMA-BUF fd"| VIPC["VisionIPC (msgq #726)\nZero-Copy DMA-BUF Heap"]
  VIPC --> ISP["Adreno 630 GLES 3.1 GPU ISP\nDebayer · Tone Map · NV12 (SCHED_FIFO 54)"]
  ISP -->|"Zero-Copy NV12"| MODELD["modeld (tinygrad QCOM .pkl)\nPolicy & Vision Driving Model"]
  ISP -->|"Zero-Copy NV12"| VENUS["Mainline Venus V4L2 encoderd\nH.265 / HEVC Route Recording"]
  ISP --> UI["mici / tizi On-Road UI"]
```

### 6. Build, R2 Binary Cache & Three-Method Device Delivery Pipeline

```mermaid
flowchart LR
  PUSH["git push main"] --> CI[".github/workflows/build-main.yml\n21 Nix Checks + Cross-Build on oci-hub"]
  CI --> CACHE["R2 Binary Cache\ncache.mentalmolo.ch"]

  CACHE --> M0["Method (0): deploy-patchset\nPatched git branch (stock AGNOS scons)"]
  CACHE --> M1["Method (1): deploy-nix-patchset\n/data/nix closure overlay on stock AGNOS"]
  CACHE --> M2["Method (2): deploy-os-patchset\nNative NixOS A/B OTA (system.img + agnos.json)"]
  CACHE --> LIVE["deploy-device / nixos-rebuild\nDirect SSH / Tailscale closure pull"]
```

### 7. Companion Hardware: AAP 1.7, Wireless/USB Android Auto, Apple CarPlay & Waydroid (`comma4` + `orin-nx-aa`)

The `orin-nx-aa` NixOS module (`os/modules/android-auto-gadget.nix`, JetPack 7 + mainline Linux 6.18 BYOK) turns a Jetson Orin NX into a full **AAP 1.7** head-unit bridge—combining openpilot HUD, **real Android phone** Wireless/USB AA (`aa_phone_bridge.py`), **real iPhone** Apple CarPlay via CarlinKit Autobox (`aa_carplay_bridge.py`), and local **Waydroid** Android apps into either a tabbed/split Sway desktop (Jetson NVENC H.264) or **zero-reencode native passthrough** straight to the OEM head unit:

```mermaid
flowchart LR
  subgraph SRC["Inputs & Companion Sources"]
    C4["comma4 (nixpilot NixOS)\nopenpilot · navd · mapd · early-e2e\nUSB Gadget IPv6 Link-Local"]
    AND["Android Phone\nWireless AA (BlueZ RFCOMM WPP + TCP :5288)\nor USB-A AOA v2 Host"]
    IPH["iPhone (Apple CarPlay)\nCarlinKit CPC200-CCPA/CCPM\nAutobox USB Bulk (0x55AA55AA)"]
    WD["Waydroid Container\nLineageOS 20 Android 13 arm64\nLocal Apps"]
  end

  subgraph ORIN["Jetson Orin NX (orin-nx-aa NixOS · JetPack 7 + Linux 6.18)"]
    PB["aa_phone_bridge.py\nAAP 1.7 Head-Unit Client"]
    CB["aa_carplay_bridge.py\nCarPlay H.264 / Audio / Siri / Touch"]
    SWAY["Headless Sway + Waybar Tabs\nHUD · Browser · AA/CP · Split · Waydroid\n(aa_phone_viewer.py + NVENC nvv4l2h264enc)"]
    MUX["aa_sender.py (AAP 1.7 Dual-Mode Mux)\nSway NVENC H.264  OR  Zero-Reencode Passthrough\nAudio/Mic · Multi-Touch · SWC Keys · Cluster"]
  end

  C4 <--> SWAY
  AND <--> PB
  IPH <--> CB
  WD <--> SWAY
  PB -->|"phone-video/input.sock"| SWAY
  CB -->|"phone-video/input.sock"| SWAY
  PB -.->|"Zero-Reencode H.264"| MUX
  CB -.->|"Zero-Reencode H.264"| MUX
  SWAY <--> MUX
  MUX <-->|"USB-C FunctionFS AOA Gadget\n(tegra-xudc · ANX7447 UFP · 0x18D1:0x2D00)"| HU["OEM Head Unit (Subaru Starlink)\n1080p Display · Multi-Touch · Mic · SWC"]
```

---

## Decomposing Forks into NixOS Modules & Patchsets

The six colored lambdas in the **nixpilot** emblem represent how the signature strengths of the entire openpilot fork ecosystem decompose into clean, reusable Nix building blocks instead of competing monolithic repos:

| Emblem Arm | Ecosystem / Fork | What Monolithic Forks Bundle | Composable `nixpilot` Equivalent |
|---|---|---|---|
| **Nix Blue** (`#5277C3` → `#7EBAE4`) | **Upstream openpilot + Mainline** | Base driving stack + experimental kernel/camera branches | Pinned `inputs.openpilot` + surgical SRI-hashed `pkgs.fetchpatch` upstream PRs + `os/modules/compat.nix` (`agnos` / `vamos` / `agnos-mainline` × `spectra` / `camss` / `camss-pix`) |
| **Cosmic Violet** (`#7C3AED` → `#C084FC`) | **StarPilot** | Vendored monorepo, Go `mapd`, Subaru angle tuning, custom bundles | Source-built `pkgs/starpilot/mapd.nix` + `os/modules/mapd.nix` systemd service + isolated `patchsets/vehicles/<car>/` modules |
| **Dragon Crimson** (`#E11D48` → `#FB7185`) | **dragonpilot** | Regional car quirks, stock-ACC preservation, practical QoL patches | Per-vehicle quirk isolation (`patchsets/vehicles/`) + stock-ACC-preserving SNG (`patchsets/features/subaru-gen2-sng/`) decoupled from safety C |
| **Carrot Orange** (`#EA580C` → `#FB923C`) | **carrotpilot** | Turn/curve maneuvers, external nav integration, companion displays | `patchsets/features/early-e2e/` + `os/modules/nav-bridge.nix` + `os/modules/android-auto-gadget.nix` (head-unit projection outside openpilot) |
| **Solar Gold** (`#EAB308` → `#FDE047`) | **sunnypilot** | MADS always-on lateral, longitudinal/lateral split, speed & turn control | `patchsets/features/subaru-gen2-mads/` + typed `vehicle.mads.*` options + `patchsets/features/blendful/` + pinned reference `sunnypilot` stack for benchmarking |
| **Frog Emerald** (`#22C55E` → `#4ADE80`) | **FrogPilot** | Rich profile toggles, live behavior switching, UX customization | Native NixOS `specialisation.*` profiles + `patchsets/features/nixos-profiles-ui/` on-device switcher + typed `nixpilot.*` module toggles |

### How a Feature Graduates From a Fork Into a Module

1. **Pin the fork as a reference input (`flake.nix`):** Keep `sunnypilot`, `starpilot`, or any community fork buildable directly under the same `nix flake check` safety/MISRA/Renode gates so you can diff and benchmark apples-to-apples (`--override-input` works for one-off trials).
2. **Isolate the minimal patchset (`patchsets/features/<feature>/`):** Extract only the clean, orthogonal diff for one capability (e.g. `early-e2e`, `blendful`, `subaru-gen2-mads`, `mapd`), ordered as `0001-*.patch`, `0002-*.patch`, exported via `scripts/export-patchset`.
3. **Lift constants and services into NixOS modules (`os/modules/` & `patchsets/vehicles/`):**
   - Anything that runs as a daemon or OS integration (`mapd`, `nav-bridge`, `wifi-ap`, `tailscale`, `android-auto-gadget`, `qcom-builder`, `boot-rollback`) becomes a pure **NixOS module**—zero patches in openpilot.
   - Any vehicle parameter becomes a **typed Nix option** with eval-time assertions in `patchsets/vehicles/module.nix`.
4. **Gate it in `flake/checks.nix`:** Add a focused host unit test, closed-loop simulation, or real-route CAN replay check so every future upstream rebase proves the feature still works before touching a car.

---

## Safety Boundaries: What Lives Where

Decomposing forks into modules enforces a strict separation between **safety-critical code**, **driving policy**, and **system services**:

| Trust Boundary | Location | Rule | Verification Gate |
|---|---|---|---|
| **1. Safety-Critical C & Firmware** | `opendbc/safety/`, `panda/` | Minimal, auditable diffs; typed geometry stamped from Nix vehicle module | UBSan + **100% line & branch coverage**, MISRA C:2012 (`cppcheck`), STM32H7 Renode USB/IP test, real-route CAN replay (`ascent-route-replay-test`) |
| **2. Control & Planning Python** | `patchsets/features/*/openpilot/` | One capability per directory; clean conflict-free composition over upstream | Host unit & closed-loop tests (`controlsd-mads-card-test`, `modeld-turn-blend-test`, `ascent-longitudinal-test`, `lateral-maneuvers-test`, `openpilot-core-tests`) |
| **3. OS, Daemons & Companion Hardware** | `os/modules/*.nix` | Pure NixOS systemd units, kernel/camera matrices, A/B boot rollback | Eval-time `compat-invalid-*` negative checks, Android `boot.img` verification, `aa-sender-test`, `gpu-isp-math-test`, QEMU/KVM OS matrix |

---

## Working Specialisations & Target Declarative Module DSL

### Working Today: Multi-Profile NixOS Specialisations

Today, `flake/pkgs.nix` composes vehicle modules, mainline Linux 7.3 kernels, and orthogonal feature patchsets into a single bootable NixOS closure with **seven switchable profiles** on one comma four:

```nix
# Excerpt from flake/pkgs.nix — all profiles share one immutable Nix store closure
specialisation = {
  # Same-kernel live switches (~7s, AGNOS 4.9):
  sng.configuration.nixpilot = {
    openpilot = lib.mkForce (opOf stacks.ascent-2023-sng);
    blendful.enable = lib.mkForce true;
  };
  long.configuration.nixpilot = {
    openpilot = lib.mkForce (opOf stacks.ascent-2023-long);
    experimentalLongitudinal = lib.mkForce true;
  };

  # Cross-kernel switches (Linux 7.3 agnos-mainline + CAMSS VFE170 PIX GPU ISP + 2-boot rollback):
  mainline-pix-sng-e2e.configuration.nixpilot = {
    kernel = lib.mkForce "agnos-mainline";
    camera = lib.mkForce "camss-pix";
    openpilot = lib.mkForce (opOf stacks.ascent-2023-mainline-pix-sng);
    navigationEnabled = lib.mkForce true;
    earlyE2e = lib.mkForce true;
    navBridge.enable = lib.mkForce true;
    wifiAp.enable = lib.mkForce true;
    blendful.enable = lib.mkForce true;
  };
};
```

Switch profiles on the car directly from the touchscreen (`nixos-profiles-ui`) or over SSH:

```bash
sudo nixpilot-profile mainline-pix-sng-e2e --boot
```

### Target Declarative Module DSL

As more forks and vehicles are factored into `patchsets/features/` and `patchsets/vehicles/`, composing a custom openpilot OS collapses to a single NixOS configuration block—no fork repo required:

```nix
{
  nixpilot = {
    base = "upstream"; # upstream | sunnypilot | starpilot
    vehicle = "ascent-2023"; # typed geometry + FW quirks + MADS defaults

    lateral = {
      mode = "elkoled-angle"; # upstream | elkoled-angle
      alwaysOn = "mads"; # none | mads
      blendful.enable = true;
    };

    longitudinal = {
      mode = "stock-sng"; # stock | stock-sng | alpha-long
    };

    features = {
      earlyE2e.enable = true;
      mapd = {
        enable = true;
        region = "southern-california";
      };
      profilesUi.enable = true;
    };

    os = {
      kernel = "agnos-mainline"; # agnos | vamos | agnos-mainline
      camera = "camss-pix"; # spectra | camss | camss-pix
      navBridge.enable = true;
      wifiAp.enable = true;
      tailscale.enable = true;
      bootRollback.enable = true;
    };
  };
}
```

### Try Any Upstream PR or Fork in One Command

```bash
# Test a different opendbc PR against the full safety + MISRA + Renode gate
nix build .#checks.x86_64-linux.opendbc-safety-tests-upstream \
  --override-input opendbc github:<owner>/opendbc/<rev>

# Run the entire verification suite (formatting, safety, MISRA, car tests, host/replay sims)
nix flake check

# Build and deploy a pre-cached native NixOS closure to a comma device
nix build .#os-toplevel-with-models-ascent-2023
```

---

## Branding & Emblem

![nixpilot emblem](assets/nixpilot-logo.svg)

The **nixpilot** emblem fuses the six interlocking $\lambda$ arms of the **Nix snowflake**—each colored for a pillar of the openpilot fork ecosystem—around an obsidian hexagonal core framing the **comma** mark:

| Asset | Purpose |
|---|---|
| [`assets/nixpilot-logo.svg`](assets/nixpilot-logo.svg) | Standalone 512×512 emblem (works cleanly on both light and dark backgrounds) |
| [`assets/nixpilot-banner.svg`](assets/nixpilot-banner.svg) | 1120×300 hero lockup banner for READMEs, docs, and release notes |
| [`assets/demo-vm-panda-emulation.gif`](assets/demo-vm-panda-emulation.gif) | QEMU `aarch64` Linux 7.3 + A/B UFS VM & Renode STM32H725 Panda USB/IP demo |
| [`assets/demo-closed-loop-turn-sim.gif`](assets/demo-closed-loop-turn-sim.gif) | 100 Hz closed-loop E2E lateral maneuver & Subaru EPS `±198°` safety demo |

| Lambda Position | Color Gradient | Represents |
|---|---|---|
| Bottom-Left (`0°`) | `#3B5BA9` → `#5277C3` → `#7EBAE4` | **Nix / Upstream openpilot / Mainline** |
| Left (`60°`) | `#5B21B6` → `#7C3AED` → `#C084FC` | **StarPilot** |
| Top-Left (`120°`) | `#9F1239` → `#E11D48` → `#FB7185` | **dragonpilot** |
| Top-Right (`180°`) | `#B43403` → `#EA580C` → `#FB923C` | **carrotpilot** |
| Right (`240°`) | `#B45309` → `#EAB308` → `#FDE047` | **sunnypilot** |
| Bottom-Right (`300°`) | `#15803D` → `#22C55E` → `#4ADE80` | **FrogPilot** |
| Inner Hexagon Core | `#1C2333` → `#0B0F17` + `#FFFFFF` mark | **comma** driving core |

---

For the complete package, check, VM, and app reference, see [`README.md`](README.md).
