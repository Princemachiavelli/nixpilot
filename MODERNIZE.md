# Nixpilot Modernization Plan

This document plans the incremental replacement of deprecated, EOL, or legacy
dependencies across **openpilot** (upstream-targeted PRs) and **nixpilot NixOS**
(mainline Linux 7.3 OS modernization), while keeping stock **AGNOS 4.9** and
**AGNOS+Nix** build paths clean and low-maintenance.

---

## 0. Architecture: Keeping AGNOS + NixOS Clean Without Doubling LOC

A key constraint is avoiding dual-implementation bloat (e.g. carrying both
`json11` and `nlohmann/json` indefinitely) while still supporting stock AGNOS
4.9, AGNOS+Nix, and NixOS mainline builds.

### Two-Tier Strategy

1. **Openpilot dependencies (`json11`, `acados`, `inputs`, `pycapnp`, Wi-Fi RSSI, `qbootctl`) — Upstream-first via `patchsets/`**
   - Every item in Section 1 is **kernel-independent**: it works identically on
     stock AGNOS 4.9, AGNOS+Nix, and NixOS mainline.
   - Do **not** fork openpilot into NixOS-only vs AGNOS-only codepaths. Instead,
     author clean upstream PRs against `commaai/openpilot` (and
     `commaai/dependencies` where applicable) and carry them temporarily in
     `patchsets/` (matching the existing `patchsets/mainline-pix/` pattern).
   - **Why LOC stays minimal:** Nix's package scope (`pkgs/scope.nix` +
     `pkgs/comma-deps.nix`) is lazy. Legacy shims (e.g. `comma-deps-json11`,
     ~10 lines) stay inert for patched builds and keep unpatched forks
     (`starpilot`, `sunnypilot`) building with zero extra branching. Once each
     PR merges upstream and pins sync via `scripts/sync-pins`, both the
     patchset and the legacy Nix derivation are deleted — net LOC strictly
     decreases.
   - **Exception — `SCons`:** Maintained as the backward-compatible build system
     for AGNOS and AGNOS+Nix (`openpilot/build.nix` + `openpilot/patch-scons-nix.sh`).

2. **OS / hardware stack (`brightnessd`, `qbootctl`, `iwd`, `ModemManager`, AGNOS scripts) — Freeze AGNOS 4.9, modernize `agnos-mainline`**
   - With the two-scope split (`nixpilot.pkgs` + `nixpilot.firmwarePkgs`),
     `os/modules/hardware/agnos-4.9.nix` is completely isolated from
     `os/modules/hardware/agnos-mainline.nix`.
   - Keep `agnos-4.9.nix` frozen as a minimal fallback slot (no backporting
     `iwd` or `ModemManager` onto Linux 4.9 where `systemd 258` sandboxing and
     downstream Qualcomm drivers add risk).
   - Modernize `agnos-mainline.nix` directly and upstream hardware fixes (such
     as `panel-dwo-240x536.c` `max_brightness_percent`) to
     `commaai/agnos-builder#779` / `commaai/openpilot`.

---

## 1. Openpilot Dependency Modernizations (Upstream PR Track)

### 1.1 Replace `json11` with `nlohmann/json` YES

**Current state:**
`pkgs/json11.nix` builds Dropbox's archived C++11 library (last commit
2017-04-11, removed from nixpkgs, requires `#include <cstdint>` patch for modern
GCC). Across `commaai/openpilot`, `json11` appears in **14 C++ files** (108
matching lines total):

- **Device runtime (1 file + 1 test):**
  - `openpilot/common/swaglog.cc` (6 lines; includes a comment working around
    `dropbox/json11#38` locale bug)
  - `openpilot/common/tests/test_swaglog.cc` (2 lines)
- **Desktop tools (11 files):**
  - `openpilot/tools/replay/route.{h,cc}` (5 lines)
  - `openpilot/tools/cabana/{routes,settings,ui/mainwin,ui/dialogs/routesdialog}.cc` (22 lines)
  - `openpilot/tools/jotpluggler/{sketch_layout,layout_io,map,custom_series,app}.cc` (59 lines)
- **Build plumbing:** `SConstruct` (2 lines), `openpilot/common/SConscript` (3
  lines), `pyproject.toml`, `uv.lock`.

**`nlohmann/json` vs `yyjson` comparison:**

| Criterion | `nlohmann/json` (nixpkgs `3.12.0`) | `yyjson` (nixpkgs `0.13.0`) |
|---|---|---|
| API fit vs `json11` | Near 1:1 C++ (`j["k"]`, `j.is_object()`, `j.dump()`, initializer lists) | C API (`yyjson_doc_free`, manual mutable doc ownership) |
| Estimated PR size | ~180–250 LOC across 14 files | ~450–650 LOC across 14 files |
| Packaging | **Header-only** (`single_include/nlohmann/json.hpp`); eliminates `libjson11.a` static linking | Compiled C library (`libyyjson.a`) |
| Compile time | +1–2 s per TU (mitigated via `<nlohmann/json_fwd.hpp>` in `route.h`) | Instant |
| Upstream acceptance | Very high (de facto standard C++ JSON; tiny, idiomatic diff) | Lower (verbose C boilerplate in Qt/ImGui C++ tools) |

**Recommendation:** Use **`nlohmann/json`** (`v3.12.0`). YES

**Implementation plan:**

1. Upstream PR 1 (`commaai/dependencies`): add header-only `comma-deps-nlohmann-json`
   (or vendor single header `nlohmann/json.hpp` directly in `openpilot/third_party/`
   if comma prefers zero wheel overhead for a single header).
2. Upstream PR 2 (`commaai/openpilot`):
   - Port `swaglog.cc` + `test_swaglog.cc` (and drop the `json11#38` workaround
     comment, verifying `LC_NUMERIC` behavior).
   - Port `tools/replay`, `tools/cabana`, and `tools/jotpluggler` using
     `nlohmann::json::parse(..., nullptr, false)` (`is_discarded()`) so error
     handling remains exception-free like `json11`.
   - Remove `json11` from `SConstruct`, `openpilot/common/SConscript`, and
     `pyproject.toml`.
3. Nix side: add `comma-deps-nlohmann-json` shim in `pkgs/comma-deps.nix`
   wrapping `pkgs.nlohmann_json` (~10 lines). Keep `pkgs/json11.nix` only while
   unpatched forks (`starpilot`/`sunnypilot`) still reference it; delete once
   merged/synced.
4. **Impact on AGNOS vs NixOS:** Identical improvement for both; removes a
   compiled library from `libcommon` on both AGNOS and NixOS.

---

### 1.2 Upgrade `acados` + `blasfeo` + `hpipm` (and Drop Unused `qpOASES`) YES

**Current state:**
`pkgs/acados/default.nix` pins `acados` to a July 2023 commit (`8af9b0ad`) with
three vendored submodules (`blasfeo`, `hpipm`, `qpOASES`) and a Rust
`t_renderer` (0.1.0). Because it is 3 years stale, it requires:

- `-Wno-implicit-function-declaration` and `-Wno-incompatible-pointer-types`
- `-DCMAKE_POLICY_VERSION_MINIMUM=3.5` (CMake 4 compat)
- `-z noexecstack` (glibc 2.41+ rejects `dlopen` on `libblasfeo.so` without
  `.note.GNU-stack`)

**Key finding in openpilot:**
Only **2 files** touch `acados` (`lat_mpc` was already removed upstream):

- `openpilot/selfdrive/controls/lib/longitudinal_mpc_lib/long_mpc.py`
- `openpilot/selfdrive/controls/lib/longitudinal_mpc_lib/SConscript` (+ 6 lines in `SConstruct`)

Furthermore, `long_mpc.py:198` uses `PARTIAL_CONDENSING_HPIPM` exclusively —
**`qpOASES` is dead weight** (compiled and linked into
`libacados_ocp_solver_long.so` purely from legacy `lat_mpc` config).

**Upgrade path:**

1. Target current upstream `acados` (`v0.4.x` / `v0.5.x`) with
   `-DACADOS_WITH_QPOASES=OFF` (drops the entire `qpOASES` submodule and
   `libqpOASES_e.so.3.1`).
2. Check system-library reuse against nixpkgs (`pkgs.blasfeo` `0.1.4.3`,
   `pkgs.hpipm` `0.1.4`): upstream `acados` supports `-DACADOS_WITH_SYSTEM_BLASFEO`
   / external HPIPM or matching submodule pins; verify ABI compatibility and
   `.note.GNU-stack` in modern `blasfeo` (upstream PR to nixpkgs `blasfeo` if
   still missing).
3. Port `long_mpc.py` (~20–40 LOC) for newer `acados_template` API changes
   (`ocp.solver_options.N_horizon` replacing deprecated `ocp.dims.N`,
   `AcadosOcpSolver.generate()` signature, Cython wrapper `acados_ocp_solver_pyx.pyx`
   template path) and remove `libqpOASES_e.so.3.1` from `SConscript`.
4. **Verification:** Run openpilot's longitudinal MPC unit tests and
   `process_replay` longitudinal trajectories comparing solver outputs to `<1e-6`
   tolerance plus solve-time benchmark on comma 4 (ARM64 Cortex-A55/A75).
5. **Upstream PRs:**
   - `commaai/dependencies`: bump `acados` wheel (dropping `qpOASES`).
   - `commaai/openpilot`: update `long_mpc.py`, `SConscript`, `uv.lock`.
   - `NixOS/nixpkgs`: package `acados` cleanly (removing custom `pkgs/acados/`).
6. **Impact on AGNOS vs NixOS:** Works identically on both; removes all
   compiler-warning suppression hacks and drops `qpOASES`.

---

### 1.3 Replace `inputs` 0.5 (`joystick_control.py`) YES

**Current state:**
`inputs` 0.5 (unmaintained since 2018, not in nixpkgs, packaged locally in
`pkgs/python/default.nix`) is imported in **only one file** in the entire
codebase:

- `openpilot/tools/joystick/joystick_control.py` (~35 LOC using `get_gamepad()`
  and `UnpluggedError`, plus a `# TODO` on line 46 noting `inputs` cannot query
  device axis ranges or detect controller type).

Despite being a dev-only tool, `inputs` is listed in top-level `dependencies`
in `pyproject.toml`, forcing every device build to carry it.

**Refactor options (both very small, ~40–60 LOC):**

- **Option A — `evdev` (Linux) + optional dependency extra:**
  - Move joystick dependency out of core `dependencies` into
    `[project.optional-dependencies] joystick = ["evdev; sys_platform == 'linux'"]`
    (already in nixpkgs as `python3Packages.evdev`).
  - Refactor `Joystick` in `joystick_control.py` (~45 LOC) using
    `evdev.list_devices()`, `InputDevice.absinfo(code)` (fixes the line 46
    `TODO` — no hardcoded `0..255` min/max guessing), and non-blocking
    `read_loop()`.
  - Caveat: `evdev` is Linux-only (doesn't support macOS USB gamepads on dev
    laptops).
- **Option B — `raylib` gamepad API (cross-platform, zero new deps):**
  - Openpilot already ships `comma-deps-raylib` on Linux and macOS, which wraps
    gamepad polling (`IsGamepadAvailable`, `GetGamepadAxisMovement`,
    `GetGamepadButtonPressed`).
  - Caveat: `raylib`'s desktop backend initializes a window/context for input
    polling, making headless SSH/CLI use on a comma device awkward.

**Recommendation:** **Option A (`evdev` + optional extra)** for Linux/comma
devices (cleanest headless CLI, fixes the axis calibration `TODO`, already in
nixpkgs), optionally keeping a small macOS fallback or gating joystick support
to Linux in `joystick_control.py`.

**Impact on AGNOS vs NixOS:** Eliminates `inputs` from the default device Python
closure on both AGNOS and NixOS; ~50 LOC single-file PR upstream.

---

### 1.4 Unpin `pycapnp` (Resolve 2.2.x Memory Leak) YES - check if bumping nixpkgs would get fixed version

**Current state:**

- `openpilot/pyproject.toml:25`: `"pycapnp==2.1.0",  # 2.2 introduces a memory leak due to cyclic references`
- `pkgs/python/default.nix` overrides nixpkgs (`pycapnp 2.2.3`) back down to
  `2.1.0`.

**Upstream `capnproto/pycapnp` status:**

- `2.2.0`–`2.2.3` had multiple confirmed Cython/C++ reference-counting bugs:
  - [`capnproto/pycapnp#376`](https://github.com/capnproto/pycapnp/issues/376) —
    memory leak investigation in `to_bytes_packed()`
  - [`capnproto/pycapnp#398`](https://github.com/capnproto/pycapnp/pull/398) —
    memory leak in capability client helpers (fixed in **v2.2.4**)
  - [`capnproto/pycapnp#406`](https://github.com/capnproto/pycapnp/pull/406) —
    memory leak in `get_data_as_view()` (fixed in **v2.3.0**)
  - [`capnproto/pycapnp#407`](https://github.com/capnproto/pycapnp/pull/407) —
    **cyclic reference leak in `from_dict()`** fixed by checking field types via
    the C++ schema (fixed in **v2.3.0**)

**Plan:**

1. Write a reproducible RSS + `tracemalloc` soak test exercising openpilot's
   `cereal` hot paths (`new_message`, `to_bytes`, `from_bytes`, `to_dict`,
   `from_dict`, `LogReader` over a multi-segment route) on `pycapnp 2.1.0`,
   `2.2.3`, and **`>= 2.3.0`**.
2. If `>= 2.3.0` shows flat RSS:
   - Bump `pycapnp` in `NixOS/nixpkgs` (if not already at `>= 2.3.0`).
   - Open an upstream PR to `commaai/openpilot` updating `pyproject.toml` and
     `uv.lock` with the soak test results and links to `#406`/`#407`.
   - Delete the `pycapnp` downgrade override from `pkgs/python/default.nix`.

---

### 1.5 DSP Vision Models (V-ASM & Vision Signs): `SNPE 1.61` vs `QNN` vs `tinygrad` on SDM845 AGREED -> no changes now?

**Current inventory (`starpilot-dsp` / `pkgs/dsp-vision`):**

- **V-ASM:** `vasm.dlc` (3.0 MiB, QAT ShuffleNetV2 batch-2) + `libvasm_prep.so`
- **Vision Signs:** 8 `.dlc` files (`face.dlc`, `joint.dlc`, `pan96.dlc`,
  `reader*.dlc`, `traffic_signs_us_{stop_,}detector-feat.dlc`, ~21 MiB total) +
  2 small `.onnx` post-decoders (84 KiB, 59 KiB)
- **Runtime:** Legacy Qualcomm **SNPE 1.61** (`libSNPE.so`, `libhta.so`,
  `libsnpe_dsp_v65_domains_v2_skel.so`) running on SDM845's **Hexagon 685 (v65)
  CDSP** over FastRPC (`qcom-fastrpc` on mainline).

**Hardware reality on Snapdragon 845 (Adreno 630 GPU + Hexagon 685 v65 DSP):**

| Backend | SDM845 Hardware Support | Practical Assessment |
|---|---|---|
| **QNN HTP (Hexagon Tensor Processor)** | **Not supported** (requires Hexagon ≥ v68 / SM8350+) | Cannot run on SDM845. |
| **QNN DSP v65 (`libQnnDspV65Stub/Skel.so`)** | **Supported (legacy/maintenance mode)** — runtime blobs still ship in QAIRT/QNN SDK, though Hexagon SDK dropped `<v68` build targets | Lateral move only: still closed-source Qualcomm blobs + FastRPC + re-exporting `.dlc` → QNN context binaries. Low value unless SNPE 1.61 breaks on a future glibc/kernel. |
| **tinygrad QCOM / OpenCL GPU (Adreno 630)** | **Fully supported & production-proven** (openpilot's own `modeld` & `dmonitoringmodeld` run on Adreno 630 via `msm` DRM + `ir3` / OpenCL) | **Best on-device open-source path.** Standard CNNs (ShuffleNetV2, sign detectors/readers) run cleanly in FP16/INT8 on Adreno 630 with zero proprietary blobs and zero FastRPC. |
| **tinygrad DSP** | **Not viable on SDM845** (tinygrad's Hexagon DSP backend is experimental and not production-supported for v65 CDSP) | Do not target SDM845 DSP with tinygrad. |
| **Offload to Orin NX (`jetlink` / `wifi-ap`)** | Full CUDA / TensorRT / modern ONNX | Best path for larger/newer sign & VLM models without contending with `modeld` on Adreno 630. |

**Key blocker & plan for migrating V-ASM / Vision Signs to `tinygrad` GPU:**

1. **Weight format:** StarPilot currently distributes compiled `.dlc` blobs, not
   upstream `.onnx` weights. Converting to `tinygrad` requires obtaining (or
   exporting from StarPilot training repos) the `.onnx` models for `vasm` and
   `signs/*`.
2. **GPU budget on Adreno 630:** `modeld` (20 Hz) and `dmonitoringmodeld` (20
   Hz) share Adreno 630. Because V-ASM (~5–10 Hz, 3 MiB ShuffleNetV2) and sign
   readers (event-triggered on detections) are low-rate and small, compiling
   them with `tinygrad` FP16 (just like `openpilot/qcom-models.nix`) and pacing
   submission between `modeld` frames (or using low-priority GPU contexts)
   should fit within ~3–8 ms/inference — **must be benchmarked alongside live
   `modeld` frame-drop telemetry** before retiring the DSP runner.
3. **Recommendation:** Keep `pkgs/dsp-vision` (optional, behind
   `nixpilot.dsp.enable`) for existing `.dlc` blobs on mainline (`qcom-fastrpc`),
   and build new/future vision models directly for **tinygrad Adreno 630 GPU**
   (small models) or **Orin NX TensorRT** (heavy models). Do **not** invest in
   migrating `.dlc` → QNN DSP v65.

---

## 2. Mainline NixOS Stack Modernizations (`agnos-mainline`)

### 2.1 Fix `brightnessd` OLED Burn-In Protection on Mainline (Priority Bug Fix) YES - is this a bug in upstream?

**Root cause confirmed from device logs & kernel source:**
`brightnessd.service` is **enabled** (we masked `systemd-backlight@`, not
`brightnessd`), but on mainline Linux 7.3 it exits immediately on boot:

```text
brightnessd.py: max_brightness_percent sysfs attribute not present on this kernel; exiting cleanly
```

This is **not** because the display is off:

- On AGNOS 4.9, comma patched the downstream `qcom,dsi-display` driver to add
  `/sys/devices/platform/soc/soc:qcom,dsi-display@0/max_brightness_percent`.
- On `agnos-mainline`, `panel-dwo-240x536.c` (`agnos-builder#779`) registers
  `panel0-backlight` (`max_brightness = 255`), and `brightnessd.py` already
  checks `/sys/class/backlight/panel0-backlight/max_brightness_percent` as its
  first candidate path — **but `panel-dwo-240x536.c` does not yet create that
  sysfs attribute**, leaving OLED burn-in protection inactive!

**Plan:**

1. Add a ~30-line kernel patch to `pkgs/kernels/agnos-mainline.nix` (and open a
   PR against `suburbazine/agnos-builder` / `commaai/agnos-builder#779`) adding
   a `max_brightness_percent` sysfs attribute (`0..100`, default `100`) to
   `panel0-backlight` in `panel-dwo-240x536.c`:
   - In `dwo_240x536_bl_update_status()`, clamp
     `brightness = min_t(u16, brightness, (bl->props.max_brightness * ctx->max_brightness_percent) / 100);`
     before `mipi_dsi_dcs_set_display_brightness()`.
   - On sysfs store, update `ctx->max_brightness_percent` and call
     `backlight_update_status(bl)` so changes take effect immediately.
   - Add a udev rule in `agnos-mainline.nix` granting write permission on
     `max_brightness_percent` if non-root access is ever needed (`brightnessd`
     runs as `root`).
2. Verify on comma 4: `systemctl status brightnessd` stays `active (running)`,
   writing `50` to `max_brightness_percent` visibly halves panel luminance even
   when `brightness` is `255`, and after 1+ hour uptime `max_brightness_percent`
   steps down from `90` → `85` → ... → `30` and resets when screen blanks.

---

### 2.2 Migrate `abctl` → `qbootctl` YES

**Current state:**
`pkgs.qbootctl` (`0.2.2`, `linux-msm/qbootctl`) is **already installed** on
`agnos-mainline`, yet we still install the Python `abctl` script from
`agnos-builder-mainline` (`commaUserspace.bin`) and `vendor.bin`.

**All `abctl` callers:**

1. `openpilot/common/hardware/comma/hardware.h:50`: `abctl --boot_slot`
2. `openpilot/common/hardware/comma/agnos.py`: `abctl --boot_slot`,
   `--set_active <n>`, `--set_unbootable <n>`
3. `os/modules/comma-system.nix:167`: fallback `abctl --set_success` (only when
   `nixpilot-bootctl` is absent)
4. `os/image/flash.sh`: `abctl --boot_slot`, `abctl --set_active`, plus direct
   Python import of `abctl.GPT`
5. `os/image/manifest_check.py`: tests `agnos.py`'s `abctl` invocations
6. Note: `os/image/bootctl.py` (`nixpilot-bootctl`) directly manipulates GPT
   fields to set `RETRIES = 3` (which `qbootctl` does not expose as a custom
   count) and remains self-contained.

**`qbootctl 0.2.2` CLI mapping:**

| `abctl` call | `qbootctl` equivalent | Notes |
|---|---|---|
| `abctl --boot_slot` (prints `0` or `1`) | `qbootctl -c` (prints `Current slot: _a` / `_b`) | Parse `_a` → `0`, `_b` → `1` |
| `abctl --set_active <0\|1>` | `qbootctl -s <0\|1>` | Also updates UFS XBL boot LUN via BSG (`set_boot_lun`) |
| `abctl --set_success` | `qbootctl -m` | Marks current slot successful |
| `abctl --set_unbootable <0\|1>` | `qbootctl -u <0\|1>` | Marks slot unbootable |

**Migration plan:**

1. **Phase 1 (NixOS mainline — zero openpilot breakage):**
   - Replace Python `abctl` in `commaUserspace.bin` with a ~25-line POSIX shell
     `abctl` compatibility wrapper calling `qbootctl` (translating the 4 flags
     above).
   - Update `comma-system.nix:167` to call `qbootctl -m` when `nixpilot-bootctl`
     is absent.
   - Update `os/image/flash.sh` to stop importing `abctl.GPT` directly (use
     `qbootctl -s` or `nixpilot-bootctl`).
2. **Phase 2 (Upstream PR to `commaai/openpilot`):**
   - Teach `hardware.h` and `agnos.py` to prefer `qbootctl` when present,
     falling back to `abctl` on stock AGNOS.
3. **Testing:** Verify `qbootctl` (no args), `qbootctl -c`, `qbootctl -m`, and
   `abctl --boot_slot` on comma 4 (UFS LUNs `sde` + BSG XBL boot LUN check)
   before removing Python `abctl`. Do **not** test `-u` on active slot.

---

### 2.3 Switch NetworkManager Wi-Fi Backend from `wpa_supplicant` → `iwd` YES

**Current state:**

- `os/modules/comma-system.nix` overrides `wpa_supplicant.service` (originally
  needed to remove Linux 5.x sandboxing on AGNOS 4.9).
- **Critical openpilot coupling discovered in `openpilot/common/hardware/comma/hardware.py`:**
  - Line 58–71: `wpa_supplicant_cmd()` connects directly to the raw UNIX socket
    `/run/wpa_supplicant/wlan0`.
  - Line 214: `get_network_strength()` calls `wpa_supplicant_cmd("SIGNAL_POLL")`
    for Wi-Fi RSSI bars.
  - Line 234: `get_network_metered()` calls `wpa_supplicant_cmd("STATUS")` for
    the active SSID.
  - Switching NM to `iwd` without patching `hardware.py` will silently break
    Wi-Fi signal strength reporting and metered-Wi-Fi detection!
- **AP+STA concurrency coupling (`os/modules/wifi-ap.nix`):**
  - `wifi-ap.nix` creates virtual interface `ap0` on `wlan0`'s PHY (`ath10k_snoc`)
    and runs `hostapd` on `ap0`. `iwd` will aggressively manage/destroy virtual
    interfaces unless explicitly configured not to.

**Migration plan:**

1. **Upstream PR (`commaai/openpilot` — works on BOTH `wpa_supplicant` and `iwd`):**
   - Replace `wpa_supplicant_cmd()` in `openpilot/common/hardware/comma/hardware.py`
     with **NetworkManager D-Bus** (openpilot already ships `jeepney` and
     `openpilot/system/ui/lib/networkmanager.py`, which reads `ActiveAccessPoint`
     → `Strength` (0–100%) and `Ssid`!) — or `nl80211` / `iw dev wlan0 link`
     fallback.
   - Benefit: works identically on AGNOS 4.9 (`wpa_supplicant`) and mainline
     NixOS (`iwd`), and removes raw control-socket coupling.
2. **NixOS mainline module (`os/modules/hardware/agnos-mainline.nix`):**
   - Set `networking.networkmanager.wifi.backend = "iwd";` (mainline only; keep
     `wpa_supplicant` on `agnos-4.9.nix`).
   - Configure `networking.wireless.iwd.settings`:

     ```nix
     General = {
       UseDefaultInterface = true;
       ControlPortOverNL80211 = true;
     };
     Network = {
       EnableIPv6 = true;
     };
     ```

     and blacklist `ap0` via `iwd` CLI flag (`-I ap0` / `NetworkInterfaceBlacklist`
     or `wifi-ap.nix` `ExecStartPre`) so `iwd` never touches `hostapd`'s `ap0`.
   - Remove the `wpa_supplicant` service override when `backend == "iwd"`.
3. **On-device test plan (comma 4):**
   - Verify saved Wi-Fi profiles in `/data/etc/NetworkManager/system-connections`
     connect automatically on boot (WPA2 & WPA3-SAE).
   - Verify openpilot UI Wi-Fi scan, connect, forget, signal strength bars, and
     hotspot/tethering toggle (`openpilot/system/ui/lib/wifi_manager.py`).
   - Verify `nixpilot-wifi-ap` (`ap0` 5 GHz `hostapd`) runs concurrently with
     `wlan0` STA under `iwd` without `ath10k_snoc` errors.

---

### 2.4 Evaluate Cellular Modernization: `ModemManager` (QMI) vs `modem.py` + `pppd` YES YES

**Important upstream context (verified in openpilot & AGNOS 20.8):**
Comma **previously used ModemManager** on older AGNOS and **intentionally
migrated away from it** to `modem.py` + `pppd` in AGNOS 20.x because:

1. `openpilot/common/hardware/comma/hardware.py` no longer queries ModemManager
   D-Bus — it reads `/dev/shm/modem` JSON for all cellular state (`connected`,
   `network_type`, `iccid`, `mcc_mnc`, `imei`, `signal_quality`, `operator`,
   `band`, `channel`, `temperatures`, `tx_bytes`/`rx_bytes`).
2. `openpilot/common/esim/lpa.py` (SGP.22 eSIM manager) and
   `openpilot/system/qcomgpsd/qcomgpsd.py` (Quectel GNSS config) both acquire
   `/dev/shm/modem.lock` and issue raw AT commands directly on `/dev/modem_at0`.
   ModemManager normally claims all AT ports exclusively, which would collide
   with both unless carefully partitioned.

However, `pppd` over serial AT (`460800` baud) has real downsides: slow link
bring-up, serial framing overhead, manual `ip route` + `resolvectl` +
`/etc/ppp/ip-up` chrony workarounds, and no native NM/IPv6 integration.

**Two concrete paths to evaluate:**

#### Path A — `ModemManager` (QMI/MBIM on `cdc-wdm0` + `wwan0`) + Thin State Bridge (NixOS-native) PREFER THIS, but test first

- **How it works:**
  - Quectel EG25-G exposes multiple USB endpoints: DM (`ttyUSB0`), NMEA
    (`ttyUSB1`), AT (`ttyUSB2`), Modem/AT (`ttyUSB3`), plus QMI (`cdc-wdm0` +
    `wwan0` via `qmi_wwan` kernel driver).
  - Run `networking.modemmanager.enable = true` (nixpkgs `1.24.2`) with udev
    rules tagging **`ttyUSB2` (or `ttyUSB3`) with `ID_MM_PORT_IGNORE="1"`** and
    symlinking it to `/dev/modem_at0` so `lpa.py` and `qcomgpsd.py` retain
    exclusive, lock-free AT access while ModemManager controls the modem purely
    over **QMI (`cdc-wdm0` + `wwan0`)**!
  - NetworkManager natively manages `wwan0` (automatic route metric, DNS via
    `systemd-resolved`, native `chrony` dispatcher trigger — deletes
    `/etc/ppp/ip-up` hack and `pkgs.ppp` completely!).
  - Ship a small (~80–100 LOC) NixOS daemon `nixpilot-modem-state` watching
    ModemManager D-Bus (`org.freedesktop.ModemManager1`) and atomically writing
    `/dev/shm/modem` in the exact JSON schema `hardware.py` expects (**zero
    openpilot patches required**).
- **Pros:** Native QMI/RMNET packet interface (full LTE bandwidth, low latency,
  IPv6), native NM integration, eliminates `pppd`/`chat`/`modem.py`.
- **Risks to test first:**
  1. Confirm `CONFIG_USB_NET_QMI_WWAN=m` and `CONFIG_USB_WDM=m` are enabled in
     `agnos-mainline` kernel config (`lsusb -t` / `/dev/cdc-wdm0` on comma 4).
  2. Confirm whether `lpa.py` SIM-profile switching (`AT+CCHO`/`AT+CGLA` +
     modem reset) and `qcomgpsd.py` AT commands coexist cleanly when MM uses QMI
     on `cdc-wdm0` and ignores `/dev/modem_at0`.
  3. Confirm eSIM APN auto-config (`GsmApn` / `GsmRoaming` params in
     `/data/params/d/`) is synced into NM's GSM connection profile by
     `nixpilot-modem-state`.

#### Path B — Keep `modem.py`, Replace `pppd` with QMI/ECM (`wwan0`/`usb0`) (Upstream-friendly)

- Keep `modem.py` owning `/dev/shm/modem` + `/dev/shm/modem.lock`, and swap only
  `PPPSession` for `qmicli`/QMI or Quectel ECM (`AT+QCFG="usbnet",1` + DHCP on
  `usb0`).
- **Pros:** Directly upstreamable to `commaai/agnos-builder`, zero D-Bus daemon
  overhead, guaranteed compatibility with `lpa.py` and `qcomgpsd.py`.
- **Cons:** Still a custom Python connection manager instead of standard NM/MM.

**Test plan (execute on comma 4 before choosing Path A vs Path B):**

1. Inspect live Quectel EG25-G USB composition (`lsusb -vd 2c7c:0125`, `lsusb -t`,
   `ls -l /dev/cdc-wdm* /dev/ttyUSB* /sys/class/net/`) and current kernel
   `CONFIG_USB_NET_QMI_WWAN` / `CONFIG_USB_WDM` / `CONFIG_USB_NET_CDCETHER`.
2. Prototype Path A in a NixOS specialisation (`mainline-modemmanager`):
   - Measure cold-boot time to LTE IPv4/IPv6 + `chronyd` clock sync vs current
     `pppd`.
   - Measure LTE throughput & ping latency (`wwan0` QMI vs `ppp0`).
   - Run `qcomgpsd` GNSS lock test and `lpa.py` `list_profiles()` / `is_euicc()`.
   - Verify `hardware.py` (`get_network_type`, `get_sim_info`,
     `get_network_strength`, `get_imei`, `get_modem_temperatures`) and openpilot
     UI cellular settings/APN changes.
   - Verify Wi-Fi ↔ LTE failover and suspend/resume (ignition off/on).

---

### 2.5 AGNOS Script Migration — Drop `reference.nix` (1+ GiB Stock Rootfs) from Mainline YES, use small git src or implement ourself

**Current state:**
Even on `agnos-mainline`, `os/agnos/comma-userspace.nix` starts by copying
`${reference}/rootfs/usr/comma` (forcing Nix to fetch and unpack the entire
1+ GiB unfree stock AGNOS 20.8 Ubuntu sparse ext4 image!) and then overwrites
nearly every file with files already present in the git input
`agnos-builder-mainline`.

**Exact inventory of AGNOS userspace items still active on `agnos-mainline`:**

| Item | Current Role on Mainline | Disposition |
|---|---|---|
| `brightnessd.py` | OLED burn-in protection (90% → 30% over uptime) | **Keep & fix** kernel `max_brightness_percent` (Section 2.1); source directly from `agnos-builder-mainline` (or small Nix pkg). |
| `magic.py` + `bg.png` | Boot splash screen showing active slot (`NixOS slot _a`) | **Keep**; source directly from `agnos-builder-mainline` (with our splash overlay). |
| `power_monitor.py` & `power_drop_monitor.py` | Critical hardware safety (GPIO / voltage-drop fast `halt` to protect ext4) | **Keep**; source directly from `agnos-builder-mainline`. |
| `sound/init_audio.sh` + `asound.conf` | ALSA mixer init for SDM845 audio codec | **Keep**; already in `agnos-builder-mainline`. |
| `lte/lte.sh` + `modem.py` | Quectel power-on GPIO (`lte.sh`) + LTE daemon (`modem.py`) | Keep `lte.sh` (or move 20-line GPIO init into a native oneshot); replace `modem.py` if Path A (`ModemManager`) wins, else source `modem.py` directly from `agnos-builder-mainline`! |
| `abctl` | A/B GPT slot control | Replace with `qbootctl` + compat shim (Section 2.2). |
| `adb-param-watcher.{path,service}` + `set_adb.sh` | Watches `/data/params/d/AdbEnabled` | Replace with a 15-line native NixOS `systemd.paths` / `systemd.services` definition (or source from `agnos-builder-mainline`). |
| `comma.sh` | Legacy openpilot launcher | Already bypassed when `launchFromStore = true` (replaced by `comma-system.nix`). |
| `set_ssh.sh` | Toggle `sshd` | Only needed if openpilot UI SSH toggle invokes it; verify if still called and keep/replace with `systemctl`. |

**Big payoff:**
Every single file needed by `agnos-mainline` already exists in the tiny git
input `agnos-builder-mainline` (no LFS blobs needed!). Making
`commaUserspace` read directly from `agnos-builder-mainline` when
`mainline = true` completely removes `os/agnos/reference.nix` (and the unfree
1+ GiB AGNOS Ubuntu rootfs download/unpack) from mainline builds — while
`agnos-4.9.nix` continues using `reference.nix` + `vendor.nix` untouched.

---

## 3. Recommended Execution Order YES commit each item itself, test only after possible boot breaking changes

Ordered by impact, risk, and upstream readiness:

| Priority | Item | Effort / LOC | Target |
|---|---|---|---|
| **P0** | **Fix `brightnessd` on mainline** (`max_brightness_percent` in `panel-dwo-240x536.c`) | ~30 LOC C | Immediate OLED burn-in protection + PR to `agnos-builder#779` |
| **P1** | **Drop `reference.nix` from `agnos-mainline`** (`comma-userspace.nix` sources directly from `agnos-builder-mainline`) | ~40 LOC Nix | Removes 1+ GiB unfree Ubuntu rootfs fetch/unpack from mainline |
| **P1** | **Unpin `pycapnp` → `>= 2.3.0`** (soak test `#406`/`#407` fixes + upstream PR) | ~10 LOC + test | Drops legacy downgrade pin in `pkgs/python/default.nix` |
| **P1** | **Migrate `abctl` → `qbootctl`** (compat shim on mainline + upstream PR) | ~30 LOC | Uses nixpkgs `qbootctl` already on device |
| **P2** | **Replace `inputs` 0.5 → `evdev`** (optional extra + upstream PR) | ~50 LOC Py | Drops unmaintained 2018 dep from device Python closure |
| **P2** | **Replace `json11` → `nlohmann/json`** (upstream PR across 14 C++ files) | ~200 LOC C++ | Drops archived 2017 Dropbox lib & static link |
| **P2** | **Test & switch `wpa_supplicant` → `iwd`** (after patching `hardware.py` Wi-Fi RSSI to NM D-Bus) | ~60 LOC Py + Nix | Faster Wi-Fi, cleaner mainline networking, upstream PR |
| **P2** | **Prototype & test `ModemManager` (QMI) vs `modem.py` ECM/QMI** | ~100 LOC + device test | Eliminates `pppd`/serial dial-up & route delay if `lpa`/`qcomgpsd` coexist cleanly |
| **P3** | **Upgrade `acados` + drop `qpOASES`** (upstream PR + MPC numerical regression test) | ~80 LOC + Nix | Modern CMake/C11, drops `qpOASES` & `-z noexecstack` hacks |
| **P4** | **V-ASM / Vision Signs → `tinygrad` Adreno 630 GPU** (or Orin NX offload) | Model export + benchmark | Long-term replacement for EOL SNPE 1.61 once `.onnx` weights are available |

---

## 4. Implementation Status

All agreed P0–P3 items (plus `commaai/openpilot#37752` replacing NetworkManager with `systemd-networkd` Varlink + `wpa_supplicant`) are implemented on `main` as individual commits while preserving stock AGNOS 4.9 and unpatched fork (`upstream`/`starpilot`/`sunnypilot`) compatibility:

| Item | Commit | Summary & Verification |
|---|---|---|
| **2.1 Mainline `brightnessd` (`max_brightness_percent`)** | `b288394` | Added `max_brightness_percent` (`30..100`) sysfs attr to `panel-dwo-240x536` (`pkgs/kernels/patches/panel-dwo-max-brightness-percent.patch`). Cross-aarch64 Linux `7.3.7-mici` `camss-pix` kernel built cleanly. (Also applicable to upstream `agnos-builder#779` and `vamOS`.) |
| **2.5 Drop `reference.nix` on `agnos-mainline`** | `15ac574` | `os/agnos/comma-userspace.nix` sources scripts, units, and `a630_zap.*` directly from `agnos-builder-mainline`. Verified zero `agnos-reference` / `agnos-vendor` in `os-system-img-mainline-pix` closure. |
| **1.4 Upgrade `pycapnp` → `2.3.0`** | `aee60b8` | Bumped `pkgs/python/default.nix` from `2.1.0` → `2.3.0` (adds `jinja2` dep). Verified native + cross builds and 50,000-message `log.capnp` soak test (+0 KiB RSS delta). |
| **2.2 Migrate `abctl` → `qbootctl`** | `f4f79c0` | Replaced Python `abctl` on mainline with `pkgs.qbootctl` + `abctl` compatibility shim in `agnos-mainline.nix`; updated `comma-system.nix` and `os/image/flash.sh`. |
| **1.3 Replace `inputs` 0.5 → `evdev`** | `6985972` | `patchsets/modernize/openpilot/0001-joystick-replace-inputs-with-evdev.patch` ports `joystick_control.py` to Linux `evdev` (`EVIOCGABS` axis bounds), moves dep to optional `tools`, and drops custom `inputs 0.5` package. |
| **1.1 Replace `json11` → `nlohmann/json`** | `bdeeb05` | `patchsets/modernize/openpilot/0002-replace-json11-with-nlohmann-json.patch` ports all 14 C++ files (`swaglog`, `replay`, `cabana`, `jotpluggler`) to header-only `nlohmann/json 3.12.0`. Full host + cross-aarch64 builds verified. |
| **2.3 Wi-Fi `iw` nl80211 status (and `iwd` evaluation)** | `1c48577` | `patchsets/modernize/openpilot/0003-hardware-wifi-status-via-iw-nl80211.patch` queries Wi-Fi SSID/RSSI via kernel `iw dev wlan0 link` (zero D-Bus). Evaluated `iwd` (`src/ap.c`): lacks 802.11ac/VHT80 and configurable `beacon_int`, so `hostapd` is still required for `ap0`; superseded on mainline by `74b1391`. |
| **2.4 Cellular Quectel CDC-ECM (`usb0`)** | `8621ba0` | Added `nixpilot.cellularMode` (`"ecm"` default on mainline, `"ppp"` on 4.9) + `os/agnos/patches/modem-ecm-watchdog-nitz.patch` switching Quectel EG25-G to `AT+QCFG="usbnet",1` (`cdc_ether`, route-metric 1000) while preserving `/dev/shm/modem` + `/dev/shm/modem.lock` for `lpa.py` & `qcomgpsd.py`. |
| **1.2 Upgrade `acados` → `v0.6.2` & drop `qpOASES`** | `248b235` | Upgraded `pkgs/acados/default.nix` to `v0.6.2` (`blasfeo` `0a3df868`, `hpipm` `802bbac2`, `t_renderer v0.2.1`, `-DACADOS_WITH_QPOASES=OFF`, dropping old C/CMake compat flags). `0003-acados-upgrade-drop-qpoases.patch` updates `long_mpc.py` (`N_horizon`, `code_gen_options`, stage `1..N-1` `Zl`, scalar `time_tot`) and `SConscript`. Verified host + device builds, zero `qpOASES`, and live `LongitudinalMpc` solves (`0.063–0.074 ms`, `status=0`). |
| **#37752 Replace NetworkManager with `systemd-networkd` Varlink + `wpa_supplicant`** | `74b1391` | `patchsets/modernize/openpilot-networkd/0001-replace-networkmanager-with-networkd-wpa-supplicant.patch` replaces D-Bus NetworkManager/`jeepney` in `wifi_manager.py` with a zero-dependency `NetworkdVarlink` JSON client (`/run/systemd/netif/io.systemd.Network`), direct `wpa_supplicant` Unix socket (`/run/wpa_supplicant/wlan0`), `hostapd` tethering, and `/data/etc/wifi_metered.json`. `agnos-mainline.nix` switches to `systemd-networkd` (also replacing `dnsmasq` on `ap0` and adding `migrate-wifi-to-wpa.py` + `nixpilot-chrony-burst`), leaving **zero** `NetworkManager`, `iwd`, or `ppp` in the mainline closure. |
| **1.5 DSP Vision Models (SNPE 1.61)** | Deferred | No changes now; kept as long-term P4 once `.onnx` weights are available. |

### On-Device Verification Checklist (comma 4)

1. **OLED burn-in (`brightnessd`):** verify `/sys/class/backlight/panel0-backlight/max_brightness_percent` exists, reads `100`, and `systemctl status brightnessd.service` stays active.
2. **A/B slots (`qbootctl`):** verify `abctl --boot_slot` and `qbootctl -c` return the active slot cleanly.
3. **Networking (`systemd-networkd` + `wpa_supplicant` + `ap0`):**
   - Verify `migrate-wifi-to-wpa.py` imported saved Wi-Fi credentials into `/data/etc/wpa_supplicant/wpa_supplicant-wlan0.conf` and `wlan0` auto-connects with DHCP (`networkctl status wlan0`).
   - Verify openpilot Settings → Network lists scanned Wi-Fi networks, shows IPv4 from `NetworkdVarlink`, connects/forgets, toggles metered, and starts/stops `hostapd` tethering.
   - Verify `ap0` serves 5 GHz VHT80 + `networkd` DHCP (`10.42.0.10–50`, no default gateway) simultaneously with `wlan0` STA.
4. **Cellular ECM (`cdc_ether`):** verify `AT+QCFG="usbnet"` is `1`, `networkctl status` shows the `cdc_ether` interface at route-metric `1000`, `hardware.py` reports `cell4G` when Wi-Fi is disconnected, and `lpa.py` + `qcomgpsd` continue working over `/dev/modem_at0`.
5. **Longitudinal MPC (`acados v0.6.2`):** verify `controlsd` / `plannerd` longitudinal solve times on ARM64 and normal lead-following behavior.
