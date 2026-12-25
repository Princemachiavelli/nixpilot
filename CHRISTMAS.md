# NixPilot Holiday Roundup (comma four / SDM845 Mainline)

A high-level summary of the major OS, kernel, UI, connectivity, and tooling milestones landed on Native NixOS for comma four (`mici`).

- **Commit range:** [`1c3c25f...e58ab9e`](https://github.com/Princemachiavelli/nixpilot/compare/1c3c25f...e58ab9e) (42 commits)

---

## Highlights

### 1. Boot Speed & Continuous Splash

- **Slimmed mainline Linux 7.3 kernel & C stage-2 init:** Pruned hundreds of unused arm64 drivers (`29 MiB -> 20 MiB` Image), booted on the `performance` governor, enabled EROFS + overlayfs `/etc`, and replaced the shell/Perl stage-2 init with a tiny compiled C binary (`~90–120 ms`).
- **Removed early userspace stalls:** Eliminated blocking systemd serial terminal probes, skipped redundant `blkid`/storage rules on internal UFS, pre-mounted partitions directly in stage-2, moved DSP wake out of the critical path, and enabled `Type=notify` + watchdogs across core services.
- **Zero-blink XBL → Linux → UI handoff:** Preserved Qualcomm continuous-splash display/DSI/SMMU state across kernel probe, unified OLED brightness (`0xA5`) and factory gamma handling, added dual-slot (`_a` blue / `_b` red) XBL splash patching with non-overlapping status/slot margins, and eliminated the black gap on UI handoff.
- **Full-chain telemetry:** Ported Qualcomm `qcom_boot_stats` (PBL/XBL/ABL IMEM timestamps without `/dev/mem`) and added automatic per-boot reporting (`nixpilot-boot-confirm` / `/data/nixpilot/boot-metrics.jsonl`).

### 2. SDM845 `kexec` Support

- Fixed mainline SDM845 `kexec` blockers across Adreno 630 GMU, MPSS remoteproc, and `ath10k` Wi-Fi so the device can warm-reboot straight into a new kernel without traversing PBL/XBL/ABL.
- Wired `kexec.target` into the splash and shutdown path for clean `"Kexec"` state feedback and fast kernel switches.

### 3. Native Rust UI (`nixpilot-ui`) & Automated UI Testing

- Built a pure-Rust drop-in replacement for openpilot's `mici` Python/raylib UI (`tiny-skia` + `fontdue` + direct DRM handoff + evdev multitouch + pure-Rust `msgq`/VisionIPC/Cap'n Proto), running at `~1.6 ms` CPU/frame and `~30 MiB` RSS with `~100 ms` cold start.
- Fixed onroad 3D camera/model alignment (road-surface Z offsets, `1.05×` wide crop, vanishing-point `CAM_Y_OFFSET`) and cleaned up HUD layout (road name + MADS/E2E pills stacked cleanly above the torque bar, non-overlapping DSP Vision & confidence ball rails).
- Added a full host test suite (`nixpilot-ui-test`): 14 Rust unit tests (projection math, Cap'n Proto decoding, topic expiry, CIE 1931 brightness, alert watchdogs, HUD layout), upstream Python projection parity checks (`< 0.25 px`), `--render-frame` headless route rendering, and an interactive QEMU + noVNC device mockup.

### 4. Modem, Wi-Fi & Time Sync

- **~5× faster LTE bring-up:** Made Quectel modem bring-up idempotent across warm boots, started LTE/modem early after udev trigger, added bounded auto-recovery, and fixed `modem.service` lock permissions.
- **Native offline/cellular time & timezone:** Wired Quectel NITZ timezone updates (`/etc/localtime`) and native `chronyd` SOCK refclocks for both cellular NITZ and onroad/cold-RTC u-blox GNSS.
- **Wi-Fi reliability:** Fixed connected-state UI races and mainline `ath10k` / `wpa_supplicant` bring-up across normal boots and `kexec`.

### 5. Driving Stack, DSP Vision & Flash Wear Protection

- **Onroad stability:** Switched mainline Adreno 630 to `performance` governor while onroad to eliminate frame-drop latency spikes; fixed Subaru Ascent 2023 cold-start ECU fingerprinting (`Ecu.engine` non-essential).
- **Hexagon CDSP Vision:** Fixed VisionIPC `/tmp` visibility and comma four wide-camera fallback so `vision-signs` and `vasm` run live on the Hexagon v65 CDSP.
- **92% smaller QCOM model builder closure & UFS wear guards:** Replaced Clang/LLVM with a 409 KB cross-compiled `libtcc` for QCOM model builds (shrinking unshared device build inputs from `~2.2 GB` to `175 MB`), added `ufs-utils` wear inspection, and enforced cgroup I/O write throttling & logger storage caps.

---

## Boot Timing: Before vs. After (`boot-final`)

Measured on live comma four (`mici`, `mainline-pix-sng-e2e`) from early Native NixOS bring-up through the latest `boot-metrics` (`nixpilot-boot-confirm`) output. Linux timestamps are monotonic from kernel start; Pre-Linux is hardware IMEM (`qcom_boot_stats`):

| Milestone | Before (Early Bring-Up) | After — Warm Reboot | After — Cold 12V Boot | Notes / Improvement |
| :--- | ---: | ---: | ---: | :--- |
| **Pre-Linux (PBL + XBL + ABL)** | ~1.88 s *(unmeasured)* | **1.85–1.88 s** | **2.00–2.33 s** | **0.00 s** on `kexec` (bypassed) |
| **Linux Kernel + Stage-2 Init** | ~2.10 s+ | **0.75–0.81 s** | **0.75–0.81 s** | ~0.98 s on `kexec` (**~2.6× faster**) |
| **Boot Splash Ready (`magic`)** | ~4.60 s *(after blink)* | **1.90–2.10 s** | **1.91–2.10 s** | Zero-blink cont-splash from XBL |
| **Interactive UI First Frame** | ~13.80 s *(Python/raylib)* | **2.43–2.83 s** | **2.42–2.64 s** | **~5× faster** (`-11 s`, ~2.9–3.1 s `kexec`) |
| **`comma.service` (`READY=1`)** | ~5.83 s+ | **3.30–3.73 s** | **3.25–3.54 s** | **~1.7× faster** |
| **LTE Connected + NITZ TZ** | 31.23 s *(forced reset)* | **6.0–6.8 s** *(NITZ ~5.0 s)* | **20.5–22.1 s** *(NITZ ~19.5 s)* | **~5× faster warm**, **~10 s faster cold** |
| **Wi-Fi Connected (clean signal)** | ~25.3 s | **~15.9 s** *(wlan0 11.1 s)* | **~15.9 s** *(wlan0 11.1 s)* | `networkd` + `wpa_supplicant` (no NM) |
| **Total `systemd-analyze`** | 14.30 s | **6.40–7.22 s** | **11.0–11.5 s** *(incl. cold LTE/GNSS)* | **~2.1× faster warm** |

### Optimization Progression (Warm Boot UI Handoff)

1. **~13.8 s** — Initial Native NixOS boot (Python UI, Perl `setup-etc.pl`, stock defconfig, full udev/blkid).
2. **12.1 s** — EROFS + overlayfs `/etc` (`etc-overlay`) and early LTE/chrony rework.
3. **10.9 s** — `performance` boot governor, big-core pinning, lazy UI imports.
4. **5.3 s** — Compiled C stage-2 init (`87 ms`), skipped UFS `blkid`, removed `PrivateTmp` journal-flush bottleneck.
5. **4.5 s** — Eliminated `663 ms` systemd serial DSR probe stall and `userborn` mount churn.
6. **3.7 s** — Skipped `333 ms` `DCS_TERMINFO_Q` probe, pre-mounted filesystems in C stage-2, parallelized DSP wake.
7. **3.6 s** — Minimalized SDM845 kernel (`29 MiB -> 20 MiB` Image).
8. **2.4–2.8 s** — Native Rust `nixpilot-ui` + zero-blink continuous splash & instant Frame 1 handoff (`0` failed units).
