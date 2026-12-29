# Mainline U-Boot Direct `XBL_SC` Replacement (`comma4` / SDM845)

Status, solved issues, recovery, and headless debugging techniques for booting `comma4` (`mici`) directly via:

```text
PBL → XBL_SC → Mainline U-Boot 2026.10 (PHDR[11] @ 0x9FC00000) → systemd-bootaa64.efi → Linux 7.3.9-mici
```

completely bypassing Qualcomm `XBL_Core` (85 EDK2 DXEs) and `abl`.

---

## 1. Current Status

**Direct boot works (2026-12-28).** The production build is installed in `xbl_b` on `comma4`. The installed build passed more than 25 warm boots, with 0 failed units and 0 kernel warnings. Panda SPI, Bluetooth, touch controller and audio card are present. Display, Wi-Fi and camera streaming also work.

Also passed: 3 cold starts after power removal (with `dcache1`), LTE data, the speaker, and touch by hand. Not tested yet: a drive.

**Pre-drive check, incomplete (2026-12-28, parked, ignition on, cold start with the harness connected):** panda `normal` harness, ignition seen, frames on all 3 CAN buses with no bus errors, no steer fault. All 3 cameras and `modelV2` at 20 Hz, `carState` and `controlsState` at 100 Hz, all messages valid, `comma.service` with 0 restarts. One SMMU context fault (SID 0x818) occurred at 13.5 s, about when the cameras started. It did not repeat, and its cause is not known.

**First drive, same day: openpilot showed a communication alert.** The device tree on the ESP (`sdm845-comma-mici-reclaim.dtb`) has `/remoteproc-cdsp` disabled. The `boot.img` build enables it (`enableCdsp`), but the file on the ESP was made by hand. Without the CDSP, `dsp_runner` failed again and again, and `nixpilot-vision-signs` used most of CPUs 0-3 (about 90% busy). `driverMonitoringState` was then too slow (`commIssue`). With `nixpilot-vasm` and `nixpilot-vision-signs` stopped, CPUs 0-3 went to 44-60% and no new alert came in the next 20 s. The pre-drive check did not find this, because it did not look at the helper services or the CPU load. Fixed: the CDSP is on in the device tree. In the next check with ignition on (204 s, parked) there was no `commIssue` and no DSP error.

**NixOS installs all of it (2026-12-28).** `os/modules/uefi-boot.nix` uses the upstream modules: `boot.loader.systemd-boot` writes the ESP at each switch, and U-Boot installs its own update from a UEFI capsule on the ESP. No script or service of our own is necessary. Tested on `comma4`: `scripts/deploy-device`, U-Boot updates in both directions, and the restore of the last working U-Boot. Start to `multi-user.target`: about 12.4 s (U-Boot 1.4 s, `systemd-boot` 0.2 s, kernel 0.9 s, userspace 9.9 s). 0 failed units, and all 3 cameras at 20 fps.

Open question: with the harness connected, one cold start showed a dark screen for about 20 s and the user removed power again. The second start was good. The first start left no kernel log, so the cause is not known. The U-Boot of that start armed the watchdog only at the end of its init, so a hang before that point stayed dark. The installed build arms it at the start (see below). If this occurs again, wait at least 60 s, then read `/proc/device-tree/chosen/u-boot,early-failures`.

**Which firmware did this boot use?** `Das U-Boot` = this U-Boot. `Qualcomm Technologies` = a stock or trim XBL after a manual recovery.

```bash
dmesg | grep 'efi: EFI'                                  # this boot
journalctl _TRANSPORT=kernel --grep 'efi: EFI v'         # earlier boots
```

### Proven Working on Live `comma4` Hardware

- **Trampoline path (100% end-to-end to SSH):**
  - `PBL → XBL_SC → stock XBL_Core (xbl_b_trim.img) → uboot-trampoline → U-Boot 2026.10 → systemd-bootaa64.efi → Linux 7.3.9-mici`
  - Confirmed `dmesg`: `efi: EFI v2.11 by Das U-Boot`, `MemTotal = 3,742,380 KiB`, `0` failed systemd units.
- **Direct `XBL_SC → U-Boot` path (proven all the way to Linux `ExitBootServices()`):**
  - Verified live via on-device FAT16 console dumps (`/UBOOT_IMG1.LOG`, `/UBOOT_IMG2.LOG`, `/UBOOT_EBS.LOG` on `/dev/sda11`):
    1. `XBL_SC` loads and jumps into U-Boot `2026.10` inside `xbl_b` `PHDR[11]` (`0x9FC00000`, 2 MiB window).
    2. `save_boot_params` disables MMU/caches cleanly without touching `SP`, zeroes `reg0`, and selects `QCOM_BOOT_SOURCE_XBL` + internal `sdm845-comma-mici` DTB.
    3. `DRAM: 4 GiB`, `Core: 193 devices, 24 uclasses`, `WDT: Started watchdog@17980000` (`APSS_WDT_TMR1`).
    4. `qcom-ufshcd ufshc@1d84000` initializes UFS PHY & link directly from `XBL_SC` at **HS-G3, 2 lanes, FAST MODE, rate 2** — all 6 LUNs (`Device 0..5`) enumerate cleanly.
    5. FAT16 read & write on `/dev/sda11` works at 15–31 MiB/s; `ubootefi.var` persists `Boot0000 = scsi 0`.
    6. `bootefi bootmgr` starts **EFI Image #1** (`\EFI\BOOT\BOOTAA64.EFI` = `systemd-bootaa64.efi`).
    7. `systemd-boot` loads `/EFI/nixos/Image` + `/EFI/nixos/sdm845-comma-mici-reclaim.dtb` and starts **EFI Image #2** (Linux 7.3.9 EFI stub).
    8. Linux 7.3.9 EFI stub executes and calls **`ExitBootServices()`** (`[UB:efi_exit_boot_services]` confirmed in `/UBOOT_EBS.LOG`).
- **Display dark-screen regression (fixed & verified live):**
  - Patched `pkgs/kernels/patches/panel-dwo-cont-splash.patch` (`0x28 → 50 ms → 0x29` wake pulse on `cont_splash` handoff) and installed rebuilt `/EFI/nixos/Image` on `/dev/sda11`.
  - The mandatory `AGENTS.md` VM boot test passed with this patch on 2026-12-28.

### Current Device State

- `xbl_b` (`/dev/sdc1`, active Boot LUN) has the image of `.#xbl-uboot-image`, SHA-256 `31f48fd76ba28224…`.
- `/XBLREST.IMG` + `/XBLREST.CRC` on the ESP (`/dev/sda11`) are the last working U-Boot. U-Boot writes them itself. **Do not delete them. `ubguard` needs them.**
- The trim XBL (SHA-256 `554246d6a973cf0c822fe89c621927ae8a0bb4f9cb11853f9d303be400bdda93`) is only on `air1`, as `~/qdl-recovery/xbl_b_trim.img`.
- `boot_a` is not updated any more. After a recovery to the stock or trim XBL, its old kernel can miss the modules of the installed system.
- **`xbl_a` (`/dev/sdb1`) is NOT stock.** It has a tested U-Boot, `657289f2…` (2026-12-28, started from it one time). A deploy updates only the active boot LUN. Stock is `d4c95e35…` (`xbl_a.img` in `~/qdl-recovery`).

---

## 2. What Stock `XBL_Core` Did That U-Boot Must Do

Upstream U-Boot supports SDM845 (`qcom_defconfig`), but its documentation covers only a start from ABL, after stock `XBL_Core` has set up the board. `linux-msm/xbltools` documents the same `xbl_core` replacement as this project, but it is a repack tool and has no board setup. These four items were missing:

| Item | Symptom in Linux | Fix |
|---|---|---|
| SMMU stream mask | `arm-smmu 15000000.iommu: error -EINVAL`, no root disk | U-Boot `qcom-hyp-smmu.c` wrote the UFS stream entry with mask 0. Linux needs `0x100/0xf` and rejects the partial overlap. `fix-smmu-stream-mask.patch` writes the mask from the device tree. (The older theory, that `XBL_SC` leaves an entry, was wrong.) |
| QUPv3 serial-engine firmware | No panda SPI, I2C or Bluetooth | `qupfw.c` gives the `qupfw` partition to TrustZone with PIL SCM calls (PAS ID `0x13`). |
| PM8998 GPIO10 and GPIO13 drive strength | 3.3 V enable pins are not driven | `pmic write 0xc945 1`, `pmic write 0xcc45 1`. |
| PM8998 LDO28 (3.3 V) | `edt_ft5x06 5-0038: touchscreen probe failed` | `rpmhvote ldoa28 3300`. The Linux device tree does not describe this rail. |

### Warnings

- Do not read or write `SE + 0x2000` (`SE_GENI_CLK_CTRL`) of a serial engine, from U-Boot or from Linux `/dev/mem`. TrustZone blocks that page and the SoC resets or hangs.
- Send RPMh commands one at a time. `rpmh_rsc_send_data()` waits only for the first command of a request. A longer request leaves a stale interrupt, and Linux prints a WARNING in `tcs_tx_done()`.

### Automatic fallback (`ubguard`)

`ubguard` is the first command in the production `bootcmd`. It restores `/XBLREST.IMG` to the active boot LUN (`bBootLunEn` of the UFS device: 1 = `xbl_a`, 2 = `xbl_b`) in two cases:

- **Trial:** while `/UBTRIAL.BIN` is on the ESP, each boot adds one to it. The fourth boot restores and ends the trial. This also finds a Linux panic loop.
- **Hang:** a count in DDR survives a watchdog bite. The fourth start in a row that does not get to the Linux start restores. DDR sometimes also survives a normal reboot, so the Linux start clears the count. (Before `dcache1`, normal reboots could add up to a false restore.)

Before a restore, `ubguard` writes the history of the last 16 starts to `/UBGUARD.LOG` on the ESP (format: `ubdiag.c`).

**Early hang:** `guard_early()` runs at the start of U-Boot, before the driver model. It turns off the TrustZone debug mode (SDI) and arms the hardware watchdog with 10 s. A hang before `ubguard` resets the board and U-Boot tries again. The sixth early start in a row goes to EDL. Tested on `comma4` with a build that hangs on purpose at that point: it recovered in each of 4 boots, about 20 s slower.

The fallback is the last working U-Boot: `ubcap` saves the image in `xbl_b` before each update, but not while a trial is open. If `xbl_b` already has the fallback image, `ubguard` does not write it again. It goes to EDL only if that image also hangs 7 times in a row.

U-Boot has no complete feature for this. `FWU` (A/B banks) needs a first-stage loader that chooses the bank, and here that is Qualcomm code. `bootcount` only counts and starts another command.

If the restore is not possible, it goes to EDL. Tests with the older fallback (trim XBL): QEMU (both counts, cold cycles, bad CRC), and on `comma4` with a build that crashes after `ubguard`: 3 failed boots, then the trim XBL was back, 52 s in total.

Limits:

- A failure in PBL or `XBL_SC`, before U-Boot, has no automatic recovery.
- An early failure that occurs on each start cannot restore `xbl_b`, because UFS is not usable there. A hang goes to EDL. A crash waits for the watchdog (`CONFIG_PANIC_HANG`), because a direct reset can clear the count in DDR. The crash case is tested only in QEMU.
- After `/UBTRIAL.BIN` is deleted, a failure in the Linux start does not restore U-Boot. `systemd-boot` goes back to the previous NixOS generation.

### Install a new U-Boot build

`NIXPILOT_SSH_KEY=<key> scripts/deploy-device --host <host> <toplevel> e2e-rt`, then reboot. The steps are automatic:

1. NixOS writes `/EFI/UpdateCapsule/xbl-uboot.cap` (the complete `xbl_b` image) to the ESP at each switch.
2. `ubcap` runs before `bootefi` and uses the active boot LUN. If it already has this image, `ubcap` removes the capsule. It also removes a damaged capsule (SHA-256 table in the XBL image). If not, it saves the installed image as the fallback, compares the copy, and starts a trial. Without a good copy there is no update.
3. The capsule code of U-Boot writes the active boot LUN and resets.
4. When Linux starts, a `systemd-tmpfiles` rule deletes `/UBTRIAL.BIN`. `systemd-bless-boot` marks the boot entry as good.

First installation on a device with `boot_a`: mount the ESP at `/boot`, delete the old system generations (their boot data has no initrd), and run `NIXOS_INSTALL_BOOTLOADER=1 <toplevel>/specialisation/e2e-rt/bin/switch-to-configuration boot`.

Tests: `checks.xbl-uboot-capsule-test` (update, restore, open trial, full ESP, damaged capsule, active `xbl_a`, saved kernel console) and `vms.os-matrix.uefi-boot` (NixOS installer, U-Boot, `systemd-boot`, Linux). On `comma4`: a marked test build was installed, then a trial count of 3 was written by hand. The next boot restored the previous U-Boot, and the boot after that did not restore again.

### Boot timestamps (`ubstamp`)

U-Boot adds its stage times to `/chosen` of the Linux device tree. `nixpilot-boot-metrics` reports them as `U-Boot: ...` and as `uboot_stamps_ms` in `boot-metrics.jsonl`. The fallback XBL does not write them. `boot-metrics.jsonl` also has the failure counts and the raw reset reason registers (`uboot_health`), and the start history after a restore (`ubguard_log`). After a watchdog bite, `ubguard` saves the kernel console, and the service moves it to `/data/nixpilot/hang-console-<boot_id>.log` (`hang_console`).

```bash
for s in start dm-f dm-r init ufs guard board dtb; do echo "$s $((16#$(od -An -tx1 /proc/device-tree/chosen/u-boot,stamp-$s-us | tr -d ' \n'))) us"; done
```

| Stage | Before | Installed | Meaning |
|---|---|---|---|
| `start` | 804 ms | 807 ms | Start of U-Boot. The time before it is PBL + `XBL_SC`. |
| `dm-f` | 1313 ms | 811 ms | Driver model init before relocation |
| `dm-r` | 1603 ms | 916 ms | Relocation and driver model init after it |
| `init` | 1627 ms | 940 ms | U-Boot init done |
| `ufs` | 1731 ms | 1043 ms | UFS scan done |
| `guard` | 1733 ms | 1044 ms | `ubguard` done |
| `board` | 1794 ms | 1105 ms | Board setup done, `systemd-boot` starts |
| `dtb` | 2068 ms | 1379 ms | `systemd-boot` asks for the device tree fixup |

**Early data cache (`ubcache.c`):** U-Boot normally turns the MMU and data cache on only after relocation, so the driver model read the device tree from uncached memory. A small temporary memory map turns them on at the start. This saves 690 ms. The instruction cache alone did not change the times.

Linux starts about 0.12 s after `dtb` (measured by hand from `cntvct_el0`). Stock XBL + ABL needed about 1.85 s on the MPM sleep counter. The two counters can have different start points.

The time base is the Arm system counter. The exact time between power-on and counter zero is not measured. The first boot after a flash was 60 to 150 ms slower.

This replaces the `qcom_boot_stats` kernel driver, which read IMEM values that only ABL wrote. A first version that read the MPM sleep counter (`0x0C221000`), wrote IMEM (`0x146bf6b0`) and used an `ExitBootServices` event failed 3 boots, and `ubguard` restored the trim XBL. Which of the three was the cause is not known. `XBL_SC` keeps its own timing log at `0x1489F040`. **Do not read that address from Linux: the SoC resets.**

### Test history

| Build | Result |
|---|---|
| `v15` | Linux starts, SMMU `-EINVAL`, self-restore in 81 s. A watchdog bite resets the board and DDR keeps its data. |
| `v16` | SMMU fixed, full boot to SSH. No QUP firmware. |
| `v17`, `v18` | Hang on `SE + 0x2000`, self-restore. |
| `v19` | QUP firmware through TrustZone works. Touch fails. |
| `v20` | PMIC drive strength same as stock. Touch still fails. |
| `v21` | LDO28 on, touch works. Stale RPMh interrupt WARNING. One `late IOMMU probe` WARNING, not seen again. |
| `v22` | RPMh WARNING fixed. |
| production | `ubguard` added, 6 good boots in a row. |
| `stamp1` | IMEM timestamps. 3 failed boots, self-restore in 40 s. |
| `stamp2` | Device tree timestamps, 3 good boots in a row. 480 of 480 QEMU starts good. |
| `stamp3` | `init` stage added, 2 good boots in a row. 160 of 160 QEMU starts good. |
| `ehang1` | Hangs on purpose in the early start. The watchdog recovered it, but the old hang count then restored the trim XBL. Linux on the trim XBL had one UFS timeout (20 s) and recovered. |
| `ehang2` | Same with the start history. Recovered in 2 of 2 boots. |
| `icache1` | Hang count fixed, instruction cache on early: no gain. 3 good boots in a row. |
| `dcache1` | Data cache on early: 690 ms faster. 11 good boots. QEMU: 320 of 320 starts at EL1, 160 of 160 at EL2. |
| `ehang3` | Early hang with the data cache on. Recovered. |
| `panichang1` | A crash waits for the watchdog. More than 25 good boots. |
| `capsule1` | Installs its own updates from a capsule. |
| `31f48fd7` (production) | Saves the last working U-Boot as the fallback. Restore tested. |

**Wi-Fi missing after a boot (fixed 2026-12-28, kernel):** on about one third of the boots, the modem DSP crashed about 40 s after its start, one or more times, and `wlan0` came late. The cause is in Linux, not in U-Boot: `qcom_smd_qrtr` can drop the first message (HELLO) of the DSP while the driver starts. Linux then never announced `rmtfs`, `tqftpserv` and `pd-mapper` to the DSP. Fix: `pkgs/kernels/patches/qrtr-lost-hello.patch`. With the fix, Wi-Fi started in 14 of 14 boots. The same crash also occurred with stock `XBL_Core`.

**UFS hang at the Linux start (cause not known, recovery fixed 2026-12-28):** in 1 of about 20 to 60 starts, the UFS controller stops at the first query after the third well-known LUN (0.35 s to 0.45 s after the kernel start). Before this was found, it looked like a shutdown hang. The order of the clock clean-up, the display and the GPU is not the cause: the hang also occurred when they started after the disk scan. Without a fix, the hardware watchdog resets the board (`watchdog.open_timeout=25`, about 65 s in total). Fix: `pkgs/kernels/patches/ufs-reset-after-query-timeout.patch` resets the controller after a query timeout. Test on `comma4` with a simulated controller stop at the same query: Linux started after 7 s and 10 s more, without a reset. A real hang with this fix was not seen yet (15 of 15 restarts had no hang). To see one, look for `ufshcd_err_handler` in the kernel log.
**LTE and USB missing after a boot (fixed 2026-12-28, kernel):** two interconnect providers probed at the same time and both created the same node. The path of USB, LTE and the i2c bus then had no link, and these devices never probed. Fix: `pkgs/kernels/patches/interconnect-rpmh-node-race.patch`. No lost link in at least 55 starts with the fix.

**Charger ADC errors (fixed by a power cycle):** `qcom-spmi-rradc` reported `Error reading in continuous mode:-110` and the boot was about 1 s slower. It started when all ADC channels were read by hand (`/sys/bus/iio/devices/iio:device1/in_*_raw`), and it stayed after a warm reboot. Power removal cleared it. Do not read these files by hand. The error came back later without a known cause. `pkgs/kernels/patches/rradc-not-ready-no-data.patch` (2026-12-29) removes most of the delay: the kernel log then has one message, `Channel 0x92 is not ready`. The charger voltage is still missing until the power is removed.

---

## 3. Issues Encountered & Solved

| # | Symptom | Root Cause | Fix |
|---|---|---|---|
| 1 | Instant crash before `_main` on direct `XBL_SC` entry | `XBL_SC` jumps to `0x9FC00000` with **`SP = 0`** and MMU/caches possibly enabled; C `save_boot_params()` emitted a stack prologue (`stp x29, x30, [sp, #-16]!`). Also `x0` held arbitrary `XBL_SC` garbage, crashing `board_fdt_blob_setup()`. | Replaced `save_boot_params()` in `pkgs/xbl-uboot/fix-save-boot-params.patch` with pure stack-free AArch64 asm: mask DAIF, clear `SCTLR.{M,C,I}` for EL1/EL2, `tlbi`/`ic iallu`, zero `reg0` via `adrp`+`add`. Added `objdump` postInstall guard rejecting any `[sp` reference. |
| 2 | Early stack overflow out of `PHDR[11]` | Default `CONFIG_SYS_INIT_SP_BSS_OFFSET` placed initial SP outside the 2 MiB `0x9FC00000..0x9FE00000` segment. | Set `CONFIG_SYS_INIT_SP_BSS_OFFSET=0x100000`. |
| 3 | Autoboot aborted into interactive prompt and hung | `CONFIG_BOOTDELAY=0` still calls `tstc()`, and floating noise on `comma4`'s unconnected UART0 RX line triggered keypress abort (`Hit any key to stop autoboot: 0`). | Set `CONFIG_BOOTDELAY=-2` (completely compiles out `abortboot()` / interactive prompt interruption). |
| 4 | Hard SoC hang before `wdt_init` under direct `XBL_SC` | Without `XBL_Core` `ClockDxe`/`SerialDxe`, QUPv3 wrapper1 (`0xA84000`) AHB clock & `qupfw` are uninitialized; `serial_msm_geni` MMIO read hangs the bus. | Replaced `CONFIG_MSM_GENI_SERIAL` / `CONFIG_QCOM_GENI` with **`CONFIG_NULLDEV_SERIAL=y`** (`nulldev-serial` in `sdm845-comma-mici-u-boot.dtsi`). Zero MMIO, zero RX noise, smaller binary. |
| 5 | `bootflow scan -lb` failed immediately | `CONFIG_BOOTSTD_FULL=n` rejects flags (`Flags not supported: enable CONFIG_BOOTSTD_FULL`). | Use plain `bootflow scan` (no flags) or `bootefi bootmgr` / direct `load`+`bootefi`. Production now uses `bootefi bootmgr`. |
| 6 | Unaligned store / missing SMC flags in early probes | (a) 64-bit `str` to 4-byte-aligned address with MMU off triggers alignment fault. (b) Qualcomm SCM calls require `ARM_SMCCC_FAST_CALL` (`0x80000000`) and `x4..x7 = 0` (`ARM_SMCCC_QUIRK_QCOM_A6`). (c) Raw `APSS_WDT_TMR1` arm with `bark == bite` misbehaves. | Always use 8-byte-aligned DDR addresses when MMU is off; use `0xC2000502`/`0x82000502` with `x4..x7 = 0`; always set `bark < bite` (or let `qcom_wdt` driver arm WDT). |
| 7 | Display booted black until 30 s sleep cycle | `panel-dwo-240x536` `cont_splash` handoff needed explicit `0x28 → 50 ms → 0x29` wake pulse. | Fixed in `pkgs/kernels/patches/panel-dwo-cont-splash.patch` and verified on live `comma4`. |

---

## 4. Headless Debugging Constraints & Proven Techniques

### Hardware Constraints on `comma4`

- **No external UART headers, no JTAG, no hardware buttons** for fastboot/menu navigation.
- In headless `XBL_Core` mode (`CONFIG_VIDEO=n`, no `DisplayDxe`), the OLED panel is completely off until Linux `panel-dwo-240x536` initializes DSI.
- When `xbl_b` fails to boot Linux, recovery requires **EDL (`9008`)** via USB-C attached to `air1` (`192.168.4.21`, macOS ARM64).
- `sudo reboot edl` goes to EDL from Linux (`qcom-scm-reboot-edl.patch`). `orin-nx-aa` also has the recovery files: `~/qdl-recovery/recover-xbl_b [image]`. For the ESP as a USB disk, see `/UBUMS` in [UBOOT2.md](UBOOT2.md).

### Proven Technique 1 — Persistent FAT16 Console Capture (`CONFIG_FAT_WRITE=y`)

Capture full U-Boot + EFI serial output with **zero UART hardware** and survive cold resets & `qdl`:

1. In `save_boot_params`, zero cursor at `0x80000FF8` (`dc cvac; dsb sy`).
2. Hook `nulldev_serial_putc()` in `drivers/serial/serial_nulldev.c` to append every character into DDR at `0x80001000` (up to 60 KiB).
3. Flush to the FAT16 ESP (`/dev/sda11`, `scsi 0:b`) at any checkpoint:

   ```text
   fatwrite scsi 0:b 0x80001000 /UBOOT.LOG 0x4000
   ```

4. Read `/UBOOT.LOG` back after recovering to Linux (or via `qdl` / EDL). Works at 15–31 MiB/s (~1 ms per 16 KiB snapshot).

### Proven Technique 2 — Hands-Free Auto-EDL from U-Boot (Zero Physical Unplug)

Trigger Qualcomm EDL mode programmatically from U-Boot/EL1 via TZ SCM + PSCI (proven live in `v7` — `air1` enumerated `0x3801:9008` with zero `cableChangeOccurred`):

- Write `0x01` to the SDM845 TCSR download-mode cookie **`0x01FD3000`** using `QCOM_SCM_IO_WRITE`:
  - SMC64: `arm_smccc_smc(0xC2000502, 2, 0x01FD3000, 1, 0, 0, 0, 0, &res)`
  - SMC32 fallback: `arm_smccc_smc(0x82000502, 2, 0x01FD3000, 1, 0, 0, 0, 0, &res)`
- Issue `PSCI_SYSTEM_RESET`:
  - `arm_smccc_smc(0x84000009, 0, 0, 0, 0, 0, 0, 0, &res)`
- **Important:** Always zero `x4..x7` (`ARM_SMCCC_QUIRK_QCOM_A6`).

### Proven Technique 3 — `ramoops@b0000000` Warm-Reset Extraction

Capture Linux kernel crash/hang `dmesg` even when Linux dies long before rootfs/SSH:

- **Exact `sdm845-comma-mici` `ramoops` layout** (`reg = <0 0xB0000000 0 0x3FF000>`, `ecc-size = 0`):
  - `dmesg` (5 zones × `0x4C998`): `0xB0000000..0xB017EFF7`
  - `console-ramoops-0` (256 KiB): **`0xB017EFF8`** (header: `u32 sig="DBGC"`, `u32 start`, `u32 size`, `u8 data[]`)
  - `ftrace` (256 KiB): `0xB01BEFF8`
  - `pmsg` (2 MiB): `0xB01FEFF8..0xB03FEFF7` (`0xB03FE000` is in the last 4 KiB of this zone; it works as a warm-reset scratchpad because nothing writes `pmsg`)
- **Critical pitfalls:**
  1. `qdl` Firehose `<power value="reset"/>` triggers a **cold PMIC reset that wipes DDR**. Therefore, **U-Boot must copy `0xB017EFF8` to FAT16 (`/dev/sda11`) on Boot #2 after a warm reset (`APSS_WDT_TMR1` bite or Linux `panic=5`)**, *before* dropping to EDL!
  2. `quiet loglevel=3` suppresses almost all `console-ramoops` output. Temporarily switch the loader entry to **`loglevel=7 ignore_loglevel`** when capturing early boot failures.

### Proven Technique 3b — Self-Restore Without EDL (`ubdiag`)

`ubdiag` does one step per boot. The step number is in `/UBSTAGE.BIN` on the ESP, so a power cycle also moves it forward.

- Stage 0: hang on purpose to prove the watchdog bite. Stage 1: start Linux. Stage 2: save ramoops, write `/XBLREST.IMG` to `xbl_b`, compare, reset.
- Before each test, put these on the ESP: `XBLREST.IMG` (good `xbl_b` image), `XBLREST.CRC` (its CRC-32, 4 bytes, little-endian), `UBSTAGE.BIN` (`UBST` + 252 zero bytes).
- If a step fails, it goes to EDL. If Linux boots correctly, the next reboot still restores `xbl_b`. To keep U-Boot, set the stage to 0 or flash a build without `enableRamdumpLog`.

### Proven Technique 4 — `air1` EDL Detection & `qdl` Recovery over SSH

`comma4` uses **comma.ai USB VID `0x3801`** (not Qualcomm `0x05C6`), so `air1` runs a patched `qdl` (`~/qdl-recovery/qdl-comma4.nix` replaces `0x05c6` → `0x3801`):

- EDL: `0x3801:9008` (`QUSB_BULK_CID:0402_SN:C41D1393`)
- Ramdump: `0x3801:900e`

#### 1. Check whether `comma4` is enumerated in EDL on `air1`

On `air1` (macOS ARM64), `zsh` shadows `log` with a shell builtin, so always invoke `/usr/bin/log`:

```bash
ssh -i /run/secrets/ssh/personal 192.168.4.21 \
  '/usr/bin/log show --last 2m --predicate "subsystem == \"com.apple.iokit.IOUSBHostFamily\"" | grep -iE "3801|9008|900e|QUSB" | tail -n 20'
```

Also verify no stale `qdl` process is holding the USB device:

```bash
ssh -i /run/secrets/ssh/personal 192.168.4.21 'pgrep -af qdl || echo "no stale qdl"'
```

#### 2. Recover `xbl_b` (LUN 2) to known-good `xbl_b_trim.img`

`~/qdl-recovery/rawprogram_lun2.xml` always flashes **`xbl_b.img`** to UFS LUN 2 (`physical_partition_number="2"`, `start_sector="6"`, `num_partition_sectors="896"`, 4096 B sectors = `3,670,016` bytes), and `qdl` resets the device automatically afterward:

```bash
ssh -i /run/secrets/ssh/personal 192.168.4.21 '
  cd ~/qdl-recovery &&
  cp xbl_b_trim.img xbl_b.img &&
  ./qdl --storage ufs programmer.bin rawprogram_lun2.xml set_lun2.xml
'
```

#### 3. Upload and flash a new `xbl_b` U-Boot test image via `qdl`

```bash
scp -i /run/secrets/ssh/personal xbl_b_uboot_test.img 192.168.4.21:~/qdl-recovery/xbl_b.img
ssh -i /run/secrets/ssh/personal 192.168.4.21 '
  cd ~/qdl-recovery &&
  ./qdl --storage ufs programmer.bin rawprogram_lun2.xml set_lun2.xml
'
```

#### 4. Emergency fallback to `xbl_a` (Boot LUN 1)

Without rewriting any partition, just switch the active UFS boot LUN back to `1` (`xbl_a`):

```bash
ssh -i /run/secrets/ssh/personal 192.168.4.21 '
  cd ~/qdl-recovery &&
  ./qdl --storage ufs programmer.bin set_lun1.xml
'
```

#### 5. Notes & gotchas

- **`qdl` reset wipes DDR:** Firehose `<power value="reset"/>` performs a cold PMIC reset, which erases `ramoops` in DDR. Dump `ramoops` to FAT16 from U-Boot *before* entering EDL.
- **Fast flashing when Linux is already up:** No `qdl` or EDL needed — write `xbl_b` directly over SSH as user **`comma`** (not `root`):

  ```bash
  scp -i /run/secrets/ssh/personal -o ControlMaster=no -o ControlPath=none \
    xbl_b_uboot_test.img comma@100.102.238.81:/tmp/xbl_b.img
  ssh -i /run/secrets/ssh/personal -o ControlMaster=no -o ControlPath=none comma@100.102.238.81 \
    'sudo dd if=/tmp/xbl_b.img of=/dev/disk/by-partlabel/xbl_b bs=4096 conv=fsync && sync && sudo reboot'
  ```

- **Rebuilding patched `qdl` on `air1`** (if needed): `nix-build ~/qdl-recovery/qdl-comma4.nix -o ~/qdl-recovery/qdl-pkg && ln -sfn ~/qdl-recovery/qdl-pkg/bin/qdl ~/qdl-recovery/qdl`.

---

## 5. Planned Next Steps

1. Test a drive. Connect the harness directly: through the USB-C extender the panda reports `harness=notConnected`.
2. Check the GPS fix with open sky. (The cold start, CPU load, IMU, cameras and panda checks with ignition on passed.)
3. Find the cause of the SMMU fault (SID 0x818) at each camera start, and of the UFS hang.
4. Keep the log of a kernel panic: see "Open" in [UBOOT2.md](UBOOT2.md).
