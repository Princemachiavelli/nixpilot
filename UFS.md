# UFS Hang at the Linux Start (`comma4` / SDM845)

This file has all that is known about the hang: symptoms, data, theories, fixes, tests and the plan to find the cause. Newest results are in Section 9.

## 1. Summary

- **Symptom:** in about 1 of 20 to 60 starts, the UFS controller stops answering 0.35 s to 0.5 s after the kernel start. Linux then has no root file system.
- **Where:** usually at the first query after the third well-known LUN (read unit descriptor of LUN 0). One time (`ab-v5-8`) at a normal SCSI command before it (INQUIRY to LUN 49456). Thus it is not one bad command.
- **Cause:** not proven. In all 6 hangs of the A/B test, the display/GPU driver or the CPU0 frequency driver started during the LUN scan. This overlap was in only 29 of 155 good starts. Without it: 0 hangs in 126 starts (Section 9).
- **Before the fix:** the kernel waited without end, and the hardware watchdog reset the board. The restart took about 65 s with `watchdog.open_timeout=25` (about 96 s with the default of 60 s).
- **Now:** the kernel resets the UFS controller and continues. **11 of 11 real hangs recovered** (2026-12-29, 256 starts). The delay is about 7.5 s, or 22.6 s if a normal SCSI command stops.
- **Open question:** does the hang also occur with the stock XBL? There is no data. All boots in the journal used U-Boot.

| Item | Value |
|---|---|
| UFS device | Samsung KLUDG4U1EA-B0C1, rev 0200 |
| Controller | `ufshc@1d84000`, `qcom,sdm845-ufshc`, UFSHCI 2.1 (`ufs_version=0x210`) |
| Kernel | 7.3.9, `driver_async_probe=*` |
| Boot chain | PBL, `XBL_SC`, U-Boot 2026.10 (`31f48fd7…`), `systemd-boot`, Linux |

## 2. What occurs

Order in a good start (all in the asynchronous scan of the UFS driver):
1. Controller and link start, device reset (at about 0.29 s).
2. The three well-known LUNs are found: 49488 (device), 49476 (RPMB), 49456 (boot).
3. `ufshcd_devfreq_init()` starts the clock scaling. The first check comes 60 ms later.
4. `scsi_scan_host()` finds LUN 0 to 5. The first command is the query "read unit descriptor, idn 2, index 0".

In a hang, step 4 gets no answer. In 101 good starts, the time from the third well-known LUN to LUN 0 was 1.7 ms (minimum), 1.9 ms (median), 6.8 ms (90 %), 8.2 ms (maximum).

Sequence of a hang (`run-fix2-58`):

| Time | Event |
|---|---|
| 0.351 s | Third well-known LUN found |
| 0.353 s | Last good message (`sg2`) |
| 1.874 s | Query timeout (1.5 s). The abort clears the doorbell. Error -5. |
| 4.594 s | Second try: same |
| 7.154 s | Third try: timeout. The doorbell does **not** clear in 1 s (`-110`). |
| 8.154 s | `WARNING: drivers/scsi/scsi_error.c:334 scsi_eh_scmd_add`. Then nothing. |
| about 29 s | Watchdog pretimeout, then reset |

## 3. All logged hangs

Times of the other drivers are in ms, relative to the third well-known LUN. "-" = not started before the stop.

| Log | Start order in the kernel | Third WLUN | Display (DSI) | GPU | Clock clean-up | CPU0 frequency change | First abort |
|---|---|---|---|---|---|---|---|
| HANG1 | before | 0.419 s | -1.1 | 0.9 | -6.3 | -128.5 | 1.94 s |
| run-base-15 | before | 0.377 s | -3.1 | -1.2 | -2.1 | -94.1 | 1.91 s |
| run-fix-30 | clean-up after the scan | 0.394 s | -2.7 | -0.6 | - | -130.0 | 1.94 s |
| run-fix2-58 | clean-up, display and GPU after the scan | 0.351 s | - | - | - | -0.4 | 1.87 s |

**Hang rate:**

| Kernel | Starts | Hangs |
|---|---|---|
| Before all fixes (counted from restart times, not all have logs) | about 80 | about 5 |
| Clock clean-up after the scan | 33 | 1 |
| Clock clean-up, display and GPU after the scan | 61 | 1 |
| Final kernel (recovery fix, original start order) | 29 | 0 |
| Final kernel, starts of the `nixos-init` test (2026-12-29, Section 3.1) | 95 | 5, all recovered |

The numbers are too small to compare the versions. At a rate of 1 in 40, 29 starts without a hang occur by chance in about half of the cases.

### 3.1 Real hangs with the recovery fix (2026-12-29)

Found in the start series of the `nixos-init` test (`~/nixpilot-boot-logs/2026-12-29-nixos-init-ab`). They occurred with both init versions. The hang is before PID 1, thus the init has no effect on it.

| Log | Kernel phase | Whole start | Stopped command | Failed units |
|---|---|---|---|---|
| ab-v2-10 | 8.47 s | 19.6 s | not saved | 0 |
| ab-v3-1 | 8.49 s | 19.9 s | not saved | 0 |
| ab-v4-6 | 8.44 s | 19.7 s | not saved | 0 |
| ab-v5-6 | about 8.5 s | about 20 s | query, tag 0 | 0 |
| ab-v5-8 | 23.53 s | 34.4 s | **INQUIRY to LUN 49456, tag 10** | 0 |

A normal kernel phase is 0.9 s. The kernel logs of the last two are in `~/ufs-ab/logs-2026-12-29-init/`. The journal of the first three was not available.

New facts from `ab-v5-8`:
- The stop came **before** the third well-known LUN was found and before `devfreq` started. Neither of them is necessary.
- The log order is: second well-known LUN, DSI, clean-up of unused clocks and power domains, GPU, stop.
- The controller also did not process the task management commands (abort `0x01`, LUN reset `0x08`), and their doorbells did not clear. The registers are the same as in all other hangs (IS 0, HCS 0x10f, no link error), but UTRLDBR is 0x400 (slot 10).
- Only the reset of the controller helped.
- In `ab-v5-6`, DSI and GPU also started at the time of the stop.

## 4. Register data

The UFSHCI registers at the first abort are the same in all 4 logs, except `0x64`:

| Offset | Name | Value | Meaning |
|---|---|---|---|
| 0x18 | AHIT | 0x0c96 | Auto-hibernate after 150 ms |
| 0x20 | IS | 0 | No interrupt waits: no completion and no error |
| 0x30 | HCS | 0x10f | Device present, both lists ready, UIC ready |
| 0x34 | HCE | 1 | Controller on |
| 0x38 to 0x48 | UECPA to UECDME | 0 | No link error |
| 0x58 | UTRLDBR | 1 | Slot 0 (the query) is open |
| 0x60 | UTRLRSR | 1 | List runs |
| 0x64 | UTRLCNR | 001e01ff, 1fe00001, 001fe001, 1e00001f | Slots that completed before (different in each boot) |

- The driver counts no PA, DL, NL, TL or DME error, no fatal error, no link start failure.
- Hibernate counts are 0 (hardware and software). The link did not go to sleep, and the clock scaling had not run.
- Clocks at the abort: core 200 MHz, UniPro 150 MHz, ICE 300 MHz (maximum speed).
- The device reset count is 1 (the normal reset at the start).
- The transmit unit (`UFS_DBG_RD_REG_TXUC`) shows the address of the command descriptor of the query.

**Reading of the data:** the controller has the command, but there is no answer and no error. Either the device does not answer, or a memory access of the controller does not end. The doorbell that does not clear at the third try points to the controller or the bus. This is not proven.

## 5. Theories

| Theory | Status | Reason |
|---|---|---|
| Hang at the end of the shutdown | **Wrong** | `[59.19] watchdog0: pretimeout event` with an open timeout of 60 s: Linux had started, but not `systemd`. |
| Interconnect node race | **Different bug, fixed** | It caused the missing USB and LTE (Section 8). |
| Clean-up of unused clocks and power domains | **Not the cause** | `run-fix-30` and `run-fix2-58` hung before the clean-up. |
| Display or GPU start is necessary for the hang | **Wrong** | `run-fix2-58` hung before they started. |
| Display or GPU start makes the hang more frequent | **Probable** | It was near the stop in 5 of the 6 hangs with a kernel log, but (-3 to +4 ms) only in 14 of 101 good starts. |
| One bad command or a step of the UFS driver (`devfreq`, first query) | **Wrong** | `ab-v5-8` stopped at a normal INQUIRY before these steps. |
| A bus or voltage vote of another driver at this moment | Possible | It would connect the GPU start (3 hangs) and the CPU frequency change (0.4 ms before, `run-fix2-58`). |
| Clock scaling (`devfreq`) changes the clock | Not probable | The first change is possible only 60 ms later. The start of `devfreq` is still one of the few steps between the last good and the first bad command. |
| U-Boot leaves UFS, clocks, SMMU or power in a state that XBL does not | Open | A/B test, Section 9. Against it: Linux resets the controller and the device, and about 50 commands work before the stop. |
| SMMU or bus access of the controller stops | Open | Fits the doorbell that does not clear. No SMMU fault was logged. |
| Defect or firmware error of the UFS device | Open | Only one `comma4` was tested. |

Until 2026-12-28 all stops were at the same query, and a step in the UFS driver looked necessary. `ab-v5-8` refutes this. What fits the data best now is a disturbance from outside the UFS driver (clock, bus vote, power or SMMU change of a second driver) that hits the command that is open at this moment. This is not proven.

One candidate to test: the display, the GPU and UFS use the SMMU, and SDM845 firmware has a "wait for safe" logic between the display and the SMMU that is known to slow down UFS and USB. Linux switches it off (`qcom_sdm845_smmu500_reset()`). The logs do not have the error "Failed to turn off SAFE logic", thus this probably works, and the candidate is weak.

## 6. Why Linux did not recover

Two errors in the kernel. Both are independent of the cause.

1. **The SCSI error handler does not wake up.** The UFS driver sends queries as reserved commands. `scsi_queue_rq()` does not set `SCMD_STATE_INFLIGHT` for them. `scsi_eh_wakeup()` waits for `scsi_host_busy() == host_failed`, but the reserved command is not counted as busy. The WARNING at `scsi_error.c:334` shows this.
2. **Deadlock with the clock scaling.** The LUN scan holds `scan_mutex` and waits for the disk. The `devfreq` work waits for `scan_mutex`. `ufshcd_err_handler()` waits for the `devfreq` work. Thus the reset never starts.

## 7. Fixes

| Change | File | Commit |
|---|---|---|
| Reset the controller after a query timeout. Do not scale the clocks during a scan. | `pkgs/kernels/patches/ufs-reset-after-query-timeout.patch` | 18bb537 |
| Reset the board sooner if `systemd` does not start | `os/modules/uefi-boot.nix` (`watchdog.open_timeout=25`) | 18bb537 |

Tried and removed: wait for all asynchronous probes before the late init steps, and start the display and GPU after the scan. The hang occurred with both.

**No cost in a normal start.** The 1.5 s is the timeout that the driver already had. It is only used when the disk does not answer. The recovery needs 7 s to 10 s, because the driver tries the query 3 times first. A possible improvement is to stop the tries after the first timeout (about 2 s).

**Small margin:** if an INQUIRY stops, the kernel waits 20 s for it (`scsi_mod.inq_timeout`). `ab-v5-8` needed 23.5 s, and the watchdog resets the board at about 25 s (`watchdog.open_timeout=25`). A reset also recovers, but it needs a second start. Proposal: `scsi_mod.inq_timeout=5`. Not done: the kernel must not change during the A/B test.

### Test with a simulated stop
A test kernel does not send the query of LUN 0 and all commands after it, until the controller is reset (`ufshcd_core.test_stuck_arm`: 1 = the doorbell does not clear, 2 = it clears). The boot entry had one try (`+1.conf`), so that `systemd-boot` starts the previous version if the test fails.

| Kernel | Mode | Result |
|---|---|---|
| Fix 1 only | 1, 2 | No recovery, watchdog reset (found the deadlock) |
| Fix 1 and 2 | 1 | Recovered. Kernel phase 10.6 s, start 23.7 s in total, 0 failed units, no disk errors |
| Fix 1 and 2 | 2 | Recovered. Kernel phase 7.5 s, start 18.6 s in total, 0 failed units, no disk errors |

One new message is normal in this case: `devfreq 1d84000.ufshc: dvfs failed with (-16) error` (scaling was skipped during the scan).

Other tests of the final kernel: `device-tcg` boot VM, `uefi-boot` VM and the full `sim` VM passed.

## 8. Found during the search

- **Interconnect node race (fixed, 18bb537):** two providers probed at the same time and both created the same node. USB, LTE and an i2c bus then never probed. No lost link in at least 55 starts with the fix.
- **Disk names are not fixed:** the LUNs are found in parallel, and `sde` and `sdf` could change places. Two places use `/dev/sde`: `stage2-init.c` (access rights) and `os/agnos/patches/magic-slot-label.patch` (slot label). Use `/dev/disk/by-partlabel` where possible. No failure was seen.

## 9. A/B test: stock XBL against U-Boot

**Question:** does the hang depend on the boot firmware?

| | A: U-Boot | B: stock XBL |
|---|---|---|
| `xbl_b` | `31f48fd7…` | trim XBL `554246d6…` (stock `XBL_Core`, tested before) |
| Then | `systemd-boot` from the ESP | ABL and `boot_a` |
| Kernel | `grhf8clg…-linux-7.3.9` | the same, from `xhv7ig2c…-agnos-mainline-mici-boot.img` |
| Root and services | system `zxnm9bjq…` | the same (`/sbin/init`) |

- **Count as a hang:** `ufshcd_abort` or `ufshcd_err_handler` in the kernel log, or a watchdog reset at the Linux start.
- **Blocks:** change the firmware after each block, so that temperature and time have the same effect on both.
- **Size:** at a rate of 1 in 40, 160 starts without a hang have a chance of about 2 %. The aim is at least 160 starts for each side.
- **Known differences:** ABL gives its own command line parts, and has no `watchdog.open_timeout=25`. `boot_a` must first get the new image. The old one has a different kernel.
- **Risk:** the stock XBL has no `ubguard`. If Linux does not start in B, the way back is EDL (`~/qdl-recovery/recover-xbl_b` on `orin-nx-aa`).

**If only A hangs:** compare the UFS, clock, SMMU and interconnect state at the Linux start. **If both hang:** the cause is in Linux or in the device. Then change one kernel setting at a time: `driver_async_probe`, `cpufreq.off=1`, no UFS clock scaling, no auto-hibernate.

### Results
U-Boot side: started 2026-12-29, 02:20, with U-Boot `6cde0064…` and system `lng38rni…` (e2e-rt, generation 140), not with the versions in the table above. The stock XBL side is not started.

**U-Boot, block 1 (02:20 to 03:47):** 161 starts (with 1 trial start), 6 hangs (1 in 27), all recovered, 0 watchdog resets. Time from the restart command to SSH: median 31 s, maximum 52 s (the INQUIRY hang).

| Log | Stopped command | Clock clean-up | DSI probe | GPU supplies | CPU0 frequency | Kernel phase |
|---|---|---|---|---|---|---|
| 1229-030402 | INQUIRY to 49456 | -0.4 | 1.0 | 3.4 | -129 | about 23.5 s |
| 1229-031327 | query | -0.1 | 1.1 | 2.8 | -73 | 8.35 s |
| 1229-032104 | query | -0.7 | -0.3 | 1.6 | -89 | 8.32 s |
| 1229-033020 | query | -1.0 | about 12 (after the stop) | 15.8 | **0.7** | 8.35 s |
| 1229-033756 | query | -1.3 | -1.6 | 0.6 | -95 | 8.35 s |
| 1229-034124 | query | -2.2 | -1.7 | -0.1 | -140 | 8.41 s |

Times are in ms, relative to the second well-known LUN (49476).

Messages in the window from 2.5 ms before the second well-known LUN to 2 ms after the third one:

| Event in the window | Hangs | Good starts | p (Fisher, one-sided) |
|---|---|---|---|
| DSI probe | 5 of 6 | 25 of 155 | 9e-4 |
| GPU supplies | 4 of 6 | 14 of 155 | 1.5e-3 |
| Clock clean-up | 6 of 6 | 50 of 155 | 1.5e-3 |
| Charger Type-C role | 6 of 6 | 41 of 155 | 5e-4 |
| CPU0 frequency | 1 of 6 | 4 of 155 | 0.17 |
| **Display/GPU or CPU0 frequency** | **6 of 6** | **29 of 155** | |

- With this overlap, 6 of 35 starts hung (17 %). Without it, 0 of 126.
- The 4 hangs of 2026-12-28 also fit: 3 with the display and GPU, 1 (`run-fix2-58`) with the CPU0 frequency 0.4 ms before the third well-known LUN. In that kernel, the display, the GPU and the clean-up started after the scan. This explains why that change alone did not prevent the hang.
- The clean-up and the charger message are often at the same time, but the clean-up came after the stop in 2 older hangs. Thus it is not necessary.
- **Working theory:** display, GPU and CPU frequency all change bus and memory bandwidth votes (interconnect, RPMh). A change at the moment of a UFS access could stop the memory access of the controller. Not proven.

Scripts: `~/ufs-ab/tools/ana.py`, `ana2.py`. Logs: `~/ufs-ab/logs-uboot/`.

## 10. How to see it

```bash
sudo dmesg | grep -E 'ufshcd_abort|ufshcd_err_handler|dvfs failed'      # recovered hang in this boot
sudo journalctl -k --grep 'ufshcd_err_handler'                         # earlier boots
sudo cat /var/lib/systemd/pstore/console-ramoops-0                     # after a watchdog reset (needs loglevel=7)
```
PM8998 reset registers (`0x8c0` and up), read at the next start: watchdog reset `c2=02 c4=40`, normal reboot `c4=80`.

Raw data on the build host (not in the repository): `~/ufs-ab/logs-2026-12-28/` (more than 100 kernel logs), `~/ufs-ab/ufs-test-stuck.patch` (simulated stop).