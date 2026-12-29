# Installing & Bootstrapping nixpilot

This guide covers installing Native NixOS **nixpilot** onto a fresh comma four (`mici`) or comma 3X (`tizi`) running stock AGNOS, including how to bootstrap the Adreno 630 GPU `.pkl` models without a pre-populated binary cache.

> [!WARNING]
> **Experimental ADAS Software — Use at Your Own Risk.** Never drive a vehicle on a model-less image (Pass 1 of a scratch mainline bootstrap) or before verifying health checks. Always keep your hands ready to take over immediately.

---

## Which Install Method Should I Use?

| Method | Best for | Needs GitHub Release / Binary Cache? | Leaves Stock AGNOS Intact? |
|---|---|---|---|
| **1. Built-in "Custom Software" URL** (`os-branch`, Method 2) | End users installing a published build directly from the device screen | Yes — requires someone to have published `<patchset>-os` via `deploy-os-with-models-<ps>` | Yes (flashes inactive A/B slot) |
| **2. Direct SSH Flash** (`nix run .#flash-*`) | Self-builders bootstrapping a fresh device from an `x86_64-linux` Nix workstation | **No** (works completely from scratch) | Yes (flashes inactive A/B slot) |
| **3. Starter Flake** (`nix flake init -t github:Princemachiavelli/nixpilot`) | Personalizing SSH keys, params, Tailscale, `mapd`, profiles without forking `nixpilot` | Optional (uses `flash` / `switch` / `deploy-device`) | Yes |

> **Can a fresh comma four use the built-in Custom Software installer?**
> **Yes** — once an `os-branch` and GitHub Release have been published (`nix run .#deploy-os-with-models-<ps> -- --fork <github-user>`). Entering `installer.comma.ai/<github-user>/<ps>-os` on the device makes stock AGNOS clone the branch, detect `AGNOS_VERSION = "nixos-..."`, run its own `agnos.py --swap` updater to flash the NixOS `boot.img` and sparse `system.img` into the **inactive A/B slot**, and reboot into NixOS.
>
> Because `Princemachiavelli/nixpilot` does not currently host public prebuilt OS releases for general users, **most fresh installs today start with Direct SSH Flash (below)** — or you can publish your own release with `deploy-os-with-models-<ps>` and install it via the Custom Software screen.

---

## Prerequisites

1. **Workstation:** `x86_64-linux` running Nix with flakes enabled (`experimental-features = nix-command flakes`).
2. **Fresh comma device on stock AGNOS:**
   - Complete stock initial setup and connect the device to Wi-Fi.
   - Enable SSH (add your GitHub SSH key in [connect.comma.ai](https://connect.comma.ai) and toggle SSH in **Settings → Network → Advanced**).
   - Verify non-interactive SSH works and check the active A/B slot:

     ```bash
     export DEVICE=comma@<device-ip>
     export SSH_OPTS="-i ~/.ssh/id_ed25519"   # optional if default key works
     ssh $SSH_OPTS "$DEVICE" 'sudo abctl --boot_slot'
     # Expected: _a or _b
     ```

---

## Understanding QCOM GPU Models (`*-with-models-*`)

> [!IMPORTANT]
> **ONNX → `.pkl` models must be compiled on a real comma Adreno 630 GPU.**
> Tinygrad compiles and tunes the ONNX driving/driver-monitoring models directly against the on-device Qualcomm GPU driver, so an `x86_64` workstation cannot build `openpilot-qcom-models*` on its own. Without a pre-populated binary cache, you will need to:
>
> 1. **Boot a model-less closure first** (Pass 1 below for mainline Linux 7.3) or run `bootstrap-nix` on stock AGNOS 4.9, **and**
> 2. **Use the comma device as a `qcom-gpu` Nix remote builder** — either manually via `--builders` from your workstation, or automatically via CI / a build hub using `nixpilot.qcomBuilder.enable = true` (offroad-only `tribuchet` worker).

On-device `modeld` requires Adreno 630 tinygrad `.pkl` models (`driving_tinygrad.pkl`, `dmonitoring_model_tinygrad.pkl`, and camera warps). Those artifacts must either be fetched from a binary cache or compiled on an `aarch64-linux` device advertising the `qcom-gpu` Nix system feature:

- **Mainline Linux 7.3 (`mainline-pix`, comma four `mici`):** compiles against the mainline `drm/msm` GPU (`/dev/dri/renderD128`, without `/dev/kgsl-3d0`).
- **AGNOS 4.9 (`upstream`, `sunnypilot`, `starpilot`, comma four or 3X):** compiles against `/dev/kgsl-3d0`.

Both Native NixOS (`os/modules/hardware/default.nix`) and `bootstrap-nix` automatically configure `qcom-gpu` and `extra-sandbox-paths` on the comma device.

To route **only** `qcom-gpu` model derivations to the comma device manually (while cross-compiling everything else on your fast `x86_64` workstation), set `qcom-gpu` as both a **supported** and **mandatory** feature (fields 6 and 7) in `--builders`:

```bash
QCOM_BUILDER="ssh-ng://${DEVICE} aarch64-linux ${HOME}/.ssh/id_ed25519 4 1 qcom-gpu qcom-gpu"
```

For automated workstation/CI builds (so your comma only accepts `qcom-gpu` jobs while parked and stays out of the way while driving), enable `nixpilot.qcomBuilder` (`os/modules/qcom-builder.nix`, backed by `tribuchet`).

---

## Option A: Fresh comma four (`mici`) → Mainline Linux 7.3 (`mainline-pix`)

### If you have a binary cache with `openpilot-qcom-models-msm`

Flash directly in one command:

```bash
SSH_OPTS="-i ~/.ssh/id_ed25519" \
  nix run .#flash-with-models-mainline-pix -- "$DEVICE" --reboot
```

### Bootstrapping completely from scratch (no cache, no existing `qcom-gpu` builder)

Because stock AGNOS runs Linux 4.9 (`/dev/kgsl-3d0`) while `mainline-pix` models compile against mainline Linux 7.3 (`/dev/dri/renderD128`), bootstrap in two quick passes:

#### Pass 1: Flash Native NixOS (Linux 7.3) into the inactive A/B slot

```bash
SSH_OPTS="-i ~/.ssh/id_ed25519" \
  nix run .#flash-mainline-pix -- "$DEVICE" --reboot
```

What this does:

- Cross-compiles the Linux 7.3 kernel, NixOS userspace, and `openpilot` on your workstation.
- Reverse-tunnels the manifest over SSH (`127.0.0.1:8099`) and runs stock AGNOS's own `agnos.py --swap` to write `boot` + `system` to the **inactive** slot (stock AGNOS stays untouched in the other slot).
- Caps GPT boot retries to 3 so if anything goes wrong on boot, ABL automatically falls back to stock AGNOS.

Wait ~45–60s for the device to reboot into Native NixOS (Linux 7.3) and verify:

```bash
ssh $SSH_OPTS "$DEVICE" 'uname -r && ls -l /dev/dri/renderD128 && test -e /etc/NIXOS && echo OK'
```

> [!IMPORTANT]
> **Do not drive after Pass 1.** `modeld` intentionally requires pre-compiled `.pkl` models (`*-with-models-*`), which Pass 2 compiles next.

#### Pass 2: Compile the Adreno 630 `.pkl` models on the device & live-switch

Now that the comma four is booted on Linux 7.3 with `/dev/dri/renderD128` and `nix-daemon` advertising `qcom-gpu`, build and live-switch to the full model-bundled closure:

```bash
SSH_OPTS="-i ~/.ssh/id_ed25519" \
  nix run \
    --builders "ssh-ng://${DEVICE} aarch64-linux ${HOME}/.ssh/id_ed25519 4 1 qcom-gpu qcom-gpu" \
    .#switch-with-models-mainline-pix -- "$DEVICE"
```

This compiles only `openpilot-qcom-models-msm` on the comma four's Adreno 630 GPU, copies the small delta back, and live-switches via `switch-to-configuration` (no second full flash needed).

---

## Option B: Fresh comma four (`mici`) or 3X (`tizi`) → AGNOS 4.9 (`upstream`, `sunnypilot`, `starpilot`)

Because stock AGNOS already exposes `/dev/kgsl-3d0`, you can compile the `.pkl` models *before* flashing in a single flash pass:

1. **Install static aarch64 Nix onto stock AGNOS** (persisted under `/data/nix`, advertises `qcom-gpu`):

   ```bash
   nix run .#bootstrap-nix -- "$DEVICE" -i ~/.ssh/id_ed25519
   ```

2. **Build models on the device and flash Native NixOS into the inactive A/B slot:**

   ```bash
   # Replace `upstream` with `sunnypilot` or `starpilot` as desired
   SSH_OPTS="-i ~/.ssh/id_ed25519" \
     nix run \
       --builders "ssh-ng://${DEVICE} aarch64-linux ${HOME}/.ssh/id_ed25519 4 1 qcom-gpu qcom-gpu" \
       .#flash-with-models-upstream -- "$DEVICE" --reboot
   ```

---

## Option C: Publishing a Custom Software URL (`os-branch`, Method 2)

If you want to install onto one or more comma devices directly from the on-device **Custom Software** prompt (`installer.comma.ai/<owner>/<patchset>-os`) — or roll back by switching branches in the UI:

```bash
# Requires GitHub CLI (`gh auth login`) and a fork repo github.com/<owner>/openpilot
nix run \
  --builders "ssh-ng://${DEVICE} aarch64-linux ${HOME}/.ssh/id_ed25519 4 1 qcom-gpu qcom-gpu" \
  .#deploy-os-with-models-mainline-pix -- --fork <your-github-username>
```

This pushes a `mainline-pix-os` branch containing `AGNOS_VERSION` and `agnos.json`, uploads `boot.img.xz` and sparse `system.img.xz` to a GitHub Release on your fork, and lets any fresh comma four install via:

```text
installer.comma.ai/<your-github-username>/mainline-pix-os
```

---

## Option D: Using Your Own Starter Flake (No Forking Required)

Once you want declarative SSH keys, openpilot params, Tailscale, offline `mapd`, or custom multi-profile specialisations:

```bash
mkdir my-comma && cd my-comma
nix flake init -t github:Princemachiavelli/nixpilot
```

Edit `flake.nix` (set `patchset`, `device`, `withModels = true`, `sshKeys`, and desired modules), build `.#toplevel`, and deploy it to a running Native NixOS device using `scripts/deploy-device` from a `nixpilot` checkout:

```bash
TOPLEVEL=$(nix build --no-link --print-out-paths \
  --builders "ssh-ng://${DEVICE} aarch64-linux ${HOME}/.ssh/id_ed25519 4 1 qcom-gpu qcom-gpu" \
  .#toplevel)

NIXPILOT_SSH_KEY=~/.ssh/id_ed25519 \
  /path/to/nixpilot/scripts/deploy-device --host "$DEVICE" "$TOPLEVEL" base
```

---

## Post-Install Verification

After booting Native NixOS with models installed:

```bash
# Verify active profile, kernel, boot slot, and zero failed systemd units
ssh $SSH_OPTS "$DEVICE" 'nixpilot-profile && systemctl --failed'

# Run standardized offroad/onroad health check
./scripts/device-health-check "$DEVICE"
```

---

## Day-2 Updates & Safe Rollback

### Incremental updates

Once running Native NixOS, use `switch-with-models-*` (or `scripts/deploy-device`):

```bash
SSH_OPTS="-i ~/.ssh/id_ed25519" \
  nix run .#switch-with-models-mainline-pix -- "$DEVICE"
```

- The script copies the changed store paths and starts `nixpilot-switch` of the new system on the device. While you drive, the switch waits until cruise and openpilot are off. The screen shows what to do. In Park or offroad it does not wait.
- **Kernel changes with `nixpilot.uefiBoot`:** the switch writes the new kernel to the ESP. It starts at the next reboot. If openpilot does not stay active after three starts, `systemd-boot` starts the previous generation.
- **Kernel changes with ABL (without `uefiBoot`):** the switch refuses. ABL starts the kernel from `boot_a/b`, so use `flash-*` again.
- **First update of a system from before `nixpilot-switch`:** put the car in Park, and set `NIXOS_NO_CHECK=1`.

### Returning to Stock AGNOS

Native NixOS never overwrites the other A/B slot or stock `/data/openpilot`:

- **From SSH on NixOS (swap back to the untouched stock AGNOS slot):**

  ```bash
  # Check which slot you are currently on (_a or _b), then activate the other (0 = a, 1 = b)
  ssh $SSH_OPTS "$DEVICE" 'sudo abctl --boot_slot'
  ssh $SSH_OPTS "$DEVICE" 'sudo abctl --set_active 0 && sudo reboot'   # or 1 for slot _b
  ```

- **From a computer via USB:** re-flash stock AGNOS anytime using [flash.comma.ai](https://flash.comma.ai).
