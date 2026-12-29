# Mainline U-Boot Possibilities & Notes (`comma4` / SDM845)

Companion to [uboot.md](uboot.md): explains U-Boot's boot-stage terminology (including Driver Model / `DM`), summarizes what is already live, and catalogs useful capabilities unlocked by replacing Qualcomm `XBL_Core` (EDK2) and `abl` with mainline U-Boot 2026.10.

---

## 1. What Is "DM" (`dm-f` / `dm-r`) in U-Boot?

**DM** stands for **Driver Model** — U-Boot's device/driver framework (conceptually similar to the Linux kernel's device model). It walks the embedded device tree (`sdm845-comma-mici.dtb`), instantiates `udevice` objects, groups them into `uclass`es (storage, clocks, PMIC, watchdog, serial, etc.), and binds/probes drivers lazily or on demand.

Because U-Boot starts at its fixed load address (`0x9FC00000` in `xbl_b` `PHDR[11]`) and later relocates itself to the top of RAM, **DM initializes twice**:

1. **`dm-f` — Pre-relocation DM (`initf_dm`, `EVT_DM_POST_INIT_F`)**
   - Runs before relocation (when `.bss` is not yet usable) and binds only minimal nodes marked `bootph-all` / `bootph-pre-ram` (e.g., `nulldev-serial` and early platform devices).
   - Previously took **~509 ms** (`804 → 1313 ms`) because U-Boot normally leaves the MMU and data cache off until after relocation, forcing FDT parsing from uncached DDR.
   - With `pkgs/xbl-uboot/ubcache.c` enabling temporary page tables + data cache in `guard_early()`, `dm-f` dropped to **~4 ms** (`807 → 811 ms`).
2. **`dm-r` — Post-relocation DM (`initr_dm`, `EVT_DM_POST_INIT_R`)**
   - Runs after U-Boot relocates itself to upper RAM and builds its permanent MMU page tables.
   - Binds the full device tree (~193 devices across 24 uclasses on `comma4`: UFS host + QMP PHY, GCC clocks, RPMh, SPMI/PMIC, `APSS_WDT_TMR1`, PSCI reset, etc.).
   - Currently takes **~105 ms** (`811 → 916 ms`), including relocation itself.

### Current Pre-Linux Boot Timeline (`ubstamp`)

| Stage | Time (Arm counter) | Delta | What happens |
|---|---:|---:|---|
| `start` | 807 ms | 807 ms | Qualcomm `PBL` + `XBL_SC` handoff to U-Boot at `0x9FC00000` (`guard_early` arms 10 s WDT + enables early dcache) |
| `dm-f` | 811 ms | +4 ms | Pre-relocation Driver Model init |
| `dm-r` | 916 ms | +105 ms | Relocation to upper RAM + full Driver Model init |
| `init` | 940 ms | +24 ms | Remaining `board_init_r` init (including `qcom_wdt` 30 s arm) |
| `ufs` | 1043 ms | +103 ms | `scsi scan` (UFS PHY/link HS-G3 2-lane bring-up, 6 LUNs) |
| `guard` | 1044 ms | +1 ms | `ubguard` trial/hang check |
| `board` | 1105 ms | +61 ms | PM8998 GPIO10/13 drive strength, `rpmhvote ldoa28 3300`, TrustZone `qupfw` PIL load |
| `dtb` | 1379 ms | +274 ms | `ubcap` check → `bootefi bootmgr` → `systemd-bootaa64.efi` → loads Linux `Image` + DTB → `ft_system_setup()` |
| Linux | ~1500 ms | +120 ms | `ExitBootServices()` → kernel entry |

---

## 2. Current State (Already Implemented)

- **Super-early watchdog arm & crash preservation** (`pkgs/xbl-uboot/ubdiag.c`, `guard_early()`): Runs in `EVT_FSP_INIT_F` before DM init and relocation, disables TrustZone SDI, arms `APSS_WDT_TMR1` for 10 s (extended to 30 s by `qcom_wdt`), uses `CONFIG_PANIC_HANG=y` so crashes wait for the watchdog bite (preserving DDR counters), and triggers EDL after 5 consecutive early hangs.
- **Early MMU & data cache** (`pkgs/xbl-uboot/ubcache.c`): Temporary pre-relocation page tables in `guard_early()`, saving ~690 ms.
- **Automatic fallback (`ubguard`) & declarative UEFI Capsule self-update (`ubcap`)** (`pkgs/xbl-uboot/ubdiag.c`, `pkgs/xbl-uboot/image.nix`, `os/modules/uefi-boot.nix`):
  - NixOS installs `/EFI/UpdateCapsule/xbl-uboot.cap` on the ESP at each switch.
  - Before applying an update, `ubcap` backs up the currently running proven `xbl_b` to `/XBLREST.IMG` + `/XBLREST.CRC` and starts a `/UBTRIAL.BIN` trial (deleted by `systemd-tmpfiles` once Linux boots).
  - `ubguard` restores `/XBLREST.IMG` after 3 failed trials or DDR hang loops, dumps a 16-boot ring buffer to `/UBGUARD.LOG` before restoring, and drops to EDL if even the fallback hangs repeatedly.
  - `ubcap` rejects a capsule when a segment of the image does not agree with its SHA-256 table. `ubguard` and `ubcap` use only the active boot LUN.
- **Boot timestamps & failure counters in DTB** (`pkgs/xbl-uboot/ubstamp.c`): Injects `u-boot,stamp-{start,dm-f,dm-r,init,ufs,guard,board,dtb}-us`, `u-boot,early-failures`, and `u-boot,hang-count` into `/chosen`. `os/modules/scripts/boot-metrics.py` already logs the 8 stage timestamps into `/data/nixpilot/boot-metrics.jsonl`.
- **Upstream NixOS `systemd-boot` + boot counting + reclaimed RAM** (`os/modules/uefi-boot.nix`, `pkgs/xbl-uboot/default.nix`): +54 MiB usable RAM over stock ABL, full 36 MiB `framebuffer@9d400000` deleted in headless mode, CDSP enabled via NixOS device-tree overlay, no ABL/`boot_a` juggling.

---

## 3. Useful Possibilities Mainline U-Boot 2026.10 Unlocks

### A. Reliability & Post-Mortem Diagnostics

1. **Save `ramoops` after a watchdog bite**
   - `ramoops@b0000000` survives a watchdog bite. A power cut clears it.
   - Linux already saves it: `PSTORE_CONSOLE=y`, and `systemd-pstore` moves the old console to `/var/lib/systemd/pstore` at the next boot. A copy by U-Boot helps only when the next boot does not get that far, or when the user removes power first.
   - The hang count of `ubguard` is **not** a usable trigger. `ubguard_linux_start()` sets it to 0 immediately before Linux starts, so it never counts a kernel hang. The trigger is the reset reason (item 2).
   - `ubguard` saves the console zone as `/RAMOOPS.LOG` on the ESP after a warm reset (watchdog bite). `boot-metrics.py` decodes it to `/data/nixpilot/hang-console-<boot_id>.log`. A second bite overwrites the first file.
   - Limit: `quiet loglevel=3` hides almost all messages, also from this console. To examine a hang, start with `loglevel=7`.
   - The "shutdown hang" was a UFS hang at the start of Linux (see `uboot.md`). A hook that shows the kernel messages during the shutdown is thus not necessary.

2. **Reset reason and failure telemetry**
   - `boot-metrics.py` records `u-boot,early-failures`, `u-boot,hang-count` and the raw reset reason registers. It moves `/boot/UBGUARD.LOG` to `/data/nixpilot/` and logs a warning.
   - U-Boot exports two raw sources: the watchdog status register (`0x1798000C`, read before U-Boot arms the watchdog again) as `u-boot,wdt-status`, and the PM8998 PON registers `0x8C0` to `0x8CF` as `u-boot,pon-regs`.
   - The PON registers separate a watchdog bite (warm reset, DDR keeps its data) from a normal reboot (hard reset). See the table at the end.

3. **Hardware cleanup before Linux: rejected**
   - The SMMU fault with SID `0x818` is not a stray U-Boot entry. The Linux camera node has `<&apps_smmu 0x0810 0x8>`, which includes `0x818`. The cause is probably in the buffer mapping of the camera driver.
   - The `qcom-spmi-rradc` `-110` error belongs in the Linux driver, which can write the same PMIC registers.

### B. Recovery & Bench Development Workflows

4. **Kernel test loop without UFS writes, over USB Ethernet and HTTP** (later, bench only)
   - U-Boot 2026.10 has `CONFIG_NET_LWIP`, `CONFIG_EFI_HTTP_BOOT` and a USB Ethernet gadget. All are off in this build, and `CONFIG_NET=n`.
   - The connection has no authentication, so it must not be in a production build. The root file system must contain the modules of the test kernel.
   - It needs working USB in U-Boot first (item 5).

5. **USB-C recovery without `qdl` / EDL**
   - Create `/UBUMS` on the ESP and reboot. U-Boot removes the file, then shows the ESP as a USB disk (`ums 0 scsi 0:b`). An eject on the host goes back to a normal boot. After 5 minutes, U-Boot does this itself (`ums` has no limit of its own and feeds the watchdog).
   - Tested on `comma4` with `orin-nx-aa`: the disk is there 29 s after the reboot command, writes run at 21 MB/s, and Linux is back 29 s after the eject.
   - USB 2 only. U-Boot has no driver for the USB 3 PHY, and with that PHY in the device tree the controller does not start. `rpmhvote` turns on the USB 2 PHY rails (LDO1, LDO12, LDO24), as stock `XBL_Core` does.
   - It does not start automatically after failures: it gives the ESP to any USB host. When Linux does not start, use EDL. When Linux starts, `sudo reboot edl` goes to EDL without a hand on the device (`qcom-scm-reboot-edl.patch`).

6. **A tested U-Boot in `xbl_a` (UFS Boot LUN 1)**
   - The boot ROM does not change the LUN when `xbl_b` fails. A change to `xbl_a` still needs EDL (`set_lun1.xml`) or a running U-Boot or Linux.
   - `ubguard` and `ubcap` used LUN 2 always. A U-Boot from `xbl_a` would save a possibly broken `xbl_b` as its fallback. They now read the active boot LUN from the UFS device (`bBootLunEn`) and use only that slot.
   - `xbl_a` on the device has a tested U-Boot, `657289f2…` (2026-12-28). `xbl_b` has the final build, `a15105b8…`. To change the boot LUN from Linux: `sudo ufs-utils attr -w 1 -t 0 -p /dev/bsg/ufs-bsg0` (1 = `xbl_a`, 2 = `xbl_b`), then read `boot_lun_enabled` and reboot.
   - Later: real A/B updates. Write the other LUN, compare it, then change `bBootLunEn`. A power cut during the write then does no damage.

### C. Boot Speed, ESP Capacity & Stack Simplification

7. **Compressed ARM64 kernel (`CONFIG_EFI_ZBOOT=y` → `vmlinuz.efi`): not necessary now**
   - The kernel `Image` is 20.8 MB (not 35–45 MiB). Four generations and the U-Boot files need about 91 MB of the 134 MB ESP, so they fit without compression.
   - `configurationLimit = 2` is a setting, not a limit of the ESP. `scripts/deploy-device` keeps the same number in the store (`--delete-generations +2`). To keep more, change both.
   - With zstd the kernel is about 7.5 MB. The effect on the boot time is not known: UFS reads less, but the CPU must decompress.

8. **Shorter boot before Linux: measure first**
   - A smaller `u-boot.bin` does not make `XBL_SC` faster. `pack-xbl-uboot.py` always fills `PHDR[11]` to 2 MiB, and `XBL_SC` reads and hashes all of it. That needs a smaller `p_filesz` first (not tested).
   - A hook in `board_late_init` is too early: it runs before the UFS scan, and `qupfw` and `ubguard` need the UFS. The shell itself is not a known cost. The `board` stage (61 ms) does real work.
   - The largest parts are PBL + `XBL_SC` (807 ms), `board → dtb` (274 ms) and `dm-r` (105 ms). Add timestamps inside the last two before any change.

9. **Remove `boot_a`/`boot_b` and the `kexec` code** (later)
   - Only after `uefiBoot` is proven on real drives. A manual recovery to the stock XBL still starts `boot_a`.
   - `LoaderEntryOneShot` does not work: `CONFIG_EFI_RT_VOLATILE_STORE` is off, so Linux cannot write EFI variables. Use a file on the ESP.
   - The `kexec` code is in `os/modules/hardware/`, not in `boot-rollback.nix`.

### D. Hardware UX, Multi-Board Portability & Security

10. **Minimal early OLED sign-of-life & original splash image (DSI + DPU in U-Boot): works, off by default**
    - `pkgs/xbl-uboot/dwosplash.c`. Set `nixpilot.uefiBoot.splash = true` to use it. Tested on `comma4` on 2026-12-29, see "Splash test" below. The text below is the plan from before the test.
    - In headless mode (`CONFIG_VIDEO=n`), the screen stays dark for ~10+ s until Linux brings up `panel-dwo-240x536` — making cold-start delays look dead.
    - **Showing the original splash image is feasible and reuses existing plumbing:**
      - **Splash data (trivial):** `/dev/disk/by-partlabel/splash` (built by `scripts/make-splash-img.py`) is a 16 KiB `DDPH\x01` header + uncompressed 24-bit Windows BMP at `0x4000` (slot A) / `0x84000` (slot B). U-Boot can read it from UFS and blit it into the 240×536 XRGB8888 framebuffer at `0x9D400000` (~514 KiB) in <5 ms.
      - **SDM845 hardware bring-up (the real work):** Mainline U-Boot has no upstream SDM845 DPU/DSI driver (`mach-snapdragon` only provides `video_simple` for an already-running framebuffer). Because `comma4`'s DWO 240×536 OLED is a **MIPI DSI video-mode panel** (`MIPI_DSI_MODE_VIDEO | MIPI_DSI_MODE_VIDEO_BURST`, 1-lane RGB888, 60 Hz — no internal GRAM), U-Boot needs a board-specific single-pipe display driver (~600–1,000 LoC, hardcoded for `240×536@60` on SDM845) covering four hardware blocks:
        1. **Power & clocks:** `MDSS_GDSC`, `DISPCC` clocks (`mdp`, `dsi0`, `esc0`, `byte0`, `pclk0`), panel/DSI-PHY regulators via `RPMh` (`vreg_l14a_1p88`, `vreg_l26a_1p2`, `vreg_l1a_0p875`, PM8998 GPIO13 `lcd3v3`), and TLMM GPIO 6 panel reset.
        2. **SDM845 10nm DSI PHY + PLL (`0xAE94400`):** Lock the PLL for the 1-lane RGB888 bitclock (~263 Mbps) and configure lane timings.
        3. **DSI 6G v2.2 Host (`0xAE94000`):** Send the `dwo_240x536_on()` DCS init sequence in LP mode (including brightness `0x51 0xA5`), then switch to HS Video Burst mode.
        4. **DPU 4.0 (`0xAE01000`) single-pipe scanout:** Configure 1 SSPP (fetching `0x9D400000`) → `LM_0` → `PP_0` → `INTF_1` (video timings `240+20+20+40 × 536+20+4+12`) → `CTL_0` flush, plus MDSS SMMU bypass/stream setup compatible with Linux `arm-smmu`.
      - **Trade-offs & `cont_splash` handoff:**
        - **RAM cost:** Only **2 MiB** (re-keep the shrunk `splash_region@9d400000` proven in `XBL.md`, vs stock's 36 MiB).
        - **Boot time:** `dwo_240x536_on()` requires ~350 ms of OLED power/sleep-out/display-on delays, but Linux's existing `drm-msm-sdm845-cont-splash.patch` + `panel-dwo-cont-splash.patch` (`boot_on`) adopts the running panel without re-running `dwo_240x536_on()`. Measured: the U-Boot driver adds 0.47 s before Linux, and Linux gets only 0.1 s back at the first UI frame.
        - **Handoff blink test (`panel-dwo-cont-splash.patch`):** `boot_display_on_pending` currently pulses `0x28 (DISPLAY_OFF) → msleep(50) → 0x29 (DISPLAY_ON)` on the first userspace brightness write (a workaround for silent UEFI `DisplayDxe` leaving the panel latched dark). Flag/test this via a tunable (e.g. `wake_pulse_ms` module param):
          1. With `dwosplash` actively driving `0x11 → 0x29 → 0x51 A5` + live 60 Hz video, test skipping the pulse completely (`-1` / disabled) for a zero-blink handoff into `magic.service`.
          2. If any wake pulse is still needed (or for silent UEFI fallback), sweep `50 ms → 17 ms (1 frame) → 1 ms → 0 ms` (back-to-back `0x28`/`0x29`) to find the minimum reliable delay.
        - **Bonus:** A live framebuffer in U-Boot also allows drawing `ubguard` recovery or capsule-update status indicators on top of (or instead of) the splash.
        - **Simpler alternative (no U-Boot display code):** Keep U-Boot headless and render the BMP from early Linux as soon as `/dev/dri/card0` probes (~2.5–3 s), trading away visibility during U-Boot/early-kernel hangs.

11. **Multi-board support: deferred**
    - Only useful when there is a second board to test. The DTB, the memory size, the panel and the PMIC setup are fixed for `mici`.

12. **UEFI Secure Boot and signed capsules: rejected**
    - `xbl_b` is not signed. Linux root or EDL can replace U-Boot itself, so Secure Boot after it gives almost no protection.
    - Damage is a real risk, and it needs only a hash: `ubcap` checks the SHA-256 table in the XBL image before the installation.

---

## Priority Order

1. **Capsule hash check** in `ubcap`. A power cut during a deploy can leave a damaged capsule on the ESP. The old checks (length, ELF magic) accepted it, and a damaged `xbl_b` needs EDL.
2. **Telemetry** in `boot-metrics.py`.
3. **Reset reason:** save `ramoops` in U-Boot after a watchdog bite.
4. **Active boot LUN** in `ubguard` and `ubcap`, then a tested `xbl_a`.
5. **USB:** test on the bench, then turn on `enableUsbRecovery`. All five steps are done (see below).

## Status (2026-12-28)

| Step | QEMU / build | `comma4` |
|---|---|---|
| 1. Capsule hash check | passed: a damaged capsule is removed, `xbl_b` does not change | a good capsule was installed. A damaged one was not tested on the device. |
| 2. Telemetry | decoders tested | passed: `uboot_health` and the saved console are in the metrics |
| 3. Reset reason, `ramoops` | passed | passed: all CPUs stopped on purpose, watchdog bite, console saved with its last line |
| 4. Active boot LUN, `xbl_a` | passed, also with a broken `xbl_b` | passed: start from `xbl_a`, then back to `xbl_b` |
| 5. USB recovery | build passed | passed: read, write, eject, 5-minute limit |
| EDL from `orin-nx-aa` | - | passed: `reboot edl` (12 s), write `xbl_b` (3 s), automatic restart |

**PM8998 PON registers** (`pon_regs` in `boot-metrics.jsonl`). Linux can read them too:
```bash
sudo dd if=/sys/kernel/debug/regmap/0-00/registers bs=144 count=1 iflag=skip_bytes skip=$((0x8c0*9))
```
| Previous boot ended with | `8c0` | `8c2` | `8c4` | `8c5` | `8c7` | others |
|---|---|---|---|---|---|---|
| Watchdog bite | 01, 21 | 02 | 40 | 02 | 80 | 00 |
| Normal reboot, kernel panic, `qdl` reset | 01, 21, 61 | 00 | 80 | 02 | 80 | 00 |

`8c0` is not usable: it has the same values in both cases. `ubguard` uses `8c2` and `8c4`. The watchdog status register (`wdt_status`) was 0 also after a bite, so it is not usable. There is no sample after a power cut yet.

### Splash test (2026-12-29)

10 reboots without and 10 with the splash, same system (generation 131, C init), medians in ms. The two stamps count from the start of the SoC, the other rows from the start of Linux.

| | No splash | Splash |
|---|---|---|
| `board` stamp | 1106 | 1107 |
| `dtb` stamp | 1393 | 1865 |
| `magic.service` | 2873 | 2825 |
| `nixpilot-ui.service` | 4035 | 3604 |
| First UI frame | 4100 | 4004 |
| `comma.service` | 7993 | 7991 |

- All 10 splash starts were good: Linux took over the DSI and the DPU, no SMMU fault, no restore. One start without the splash had the known UFS stall (7.5 s).
- In 2 of the 10 splash starts, the first UI frame came at 6.7 s. This also occurred in two single starts without the splash, so the splash is probably not the cause.
- A person saw the picture on the panel. Registers cannot show a dark panel.
- **Result of each start:** `/proc/device-tree/chosen/u-boot,splash`, 14 big-endian words: step (8 = last), error, `S2CR`, GDSC, `DSI_CTRL`, PLL, frame count 1 and 2, line, BMP error, time in us, DSI version, DSI error, DSI FIFO status. After a hang, word 8 of a record in `/UBGUARD.LOG` has the step (`boot-metrics.py` does not decode it yet).

Causes of the failures before it worked:
1. **DSI registers are 4 bytes higher than in `dsi.xml`** (`DSI_6G_REG_SHIFT` in Linux). Without this, each write went to a wrong register, and the "DMA done" check read back its own write.
2. **The hypervisor emulates the global registers of the APPS SMMU, and cannot decode a load or store with writeback.** The compiler made `ldr w20, [x28], #-36` from a plain `readl()`: immediate reset. `CONFIG_KVM_VIRT_INS=y` prevents this in all drivers. The build without the splash does not have it, so there `qcom-hyp-smmu.c` depends on the choice of the compiler.
3. **`S2CR` type BYPASS becomes FAULT** (read back: `0x20000`), so the display needs a context bank with its translation off.

Open:
- Slow memory in one start with the splash: `UFS.md`, section 9.2, and `DISPLAY.md`. It did not come back in 80 starts with `sdm845-keep-boot-display-clocks.patch`, but the cause is not proven. The splash is off by default, and on in `examples/ascent-2023`.
- A very short blip on the U-Boot splash, before `magic` shows its picture. The cause is not known. Accepted for now.
- A deploy installs the U-Boot of the system. A system without `nixpilot.uefiBoot.splash` removes the splash at the next reboot.

Solved (2026-12-29, seen by a person on `comma4`):
- **Black gap of about 1 s before the `magic` splash:** Linux stopped the display clocks as unused at 0.62 s, 15 ms before the display driver took them. The panel then stayed dark until a display off/on pulse. `sdm845-keep-boot-display-clocks.patch` keeps the clocks on.
- **Flash at the handoff:** this was the off/on pulse. With the clocks on, the panel does not need it: `wake_pulse_ms=-1`, which `nixpilot.uefiBoot.splash` sets.
- **Blue flash after the `magic` splash:** the gamma curves went to the panel one register for each video frame (2.8 s), so the panel showed half-written values. `drm-msm-dsi-batch-commands.patch` and `panel-dwo-gamma-batch.patch` send all values of one color together: 83 ms.

**Open:** a kernel panic (`panic=5`) is a hard reset, so `ramoops` lost its log in the test. A warm reset would keep it.

**EDL recovery:** on `orin-nx-aa`, `~/qdl-recovery/recover-xbl_b [image]`. The `qdl` 2.9.1 there does not accept `set_lun2.xml`. It sets the boot LUN itself, from the partition label `xbl_a` in `rawprogram_lun2.xml`.
