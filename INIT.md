# Init on agnos-mainline: nixos-init

PID 1 on `agnos-mainline` is `nixos-init` of nixpkgs. It replaced our C program (`stage2-init.c`, 668 lines). There is
no option to select another init. The code is in [`init.nix`](os/modules/hardware/init.nix) and
[`pkgs/nixos-init`](pkgs/nixos-init).

**Result on the device:** 132 of 141 units start earlier than with the C init, and no unit starts significantly later.

## 1. How a boot works

1. The kernel mounts the root file system and starts `$toplevel/init` (`boot.initrd.enable = false`).
2. `nixos-init` does two things at the same time:
   - It sets up `/nix/store`, `/run/current-system`, `/bin`, `/usr/bin` and the `/etc` overlay.
   - It mounts all file systems with `neededForBoot = true`, and `/run/wrappers`.
3. It starts systemd. `/data`, `/tmp`, `/firmware`, `/dsp`, `/persist` and `/var/log/journal` are there already.
4. `systemd-tmpfiles-setup-dev-early.service` sets the access rights of the devices, and makes `/lib/firmware`,
   `/VERSION` and `/BUILD`.

| Part | Standard interface |
|---|---|
| Early mounts | `fileSystems.<name>.neededForBoot`. NixOS adds `x-initrd.mount`, so systemd does not stop these mounts or wait for them. |
| Slot of `/firmware` and `/dsp` | fstab has `uefiBoot.slotSuffix`. PID 1 prefers `androidboot.slot_suffix=` of the kernel command line. |
| Access rights of devices | `z` rules in `systemd.tmpfiles.rules` |
| `/VERSION`, `/BUILD` | Links to `/run`. A boot writes nothing to the root file system. |
| OLED gamma curves | `OpenFile=` of `magic.service`: systemd opens the two root files, and `magic` copies one to the other |
| `/etc/nixpilot-base-system` | `nixpilot-base-system.service`, not in a specialisation |

If PID 1 does not find a partition in 500 ms, it writes a warning, and systemd tries the fstab entry again.

## 2. Measurements

comma four, 10 boots of each version in alternating groups of 5, same kernel and same U-Boot (2026-12-29). Medians in ms after the
start of PID 1.

| Point | C init | nixos-init | Difference |
|---|---|---|---|
| systemd starts | 112 | 93 | -19 |
| `local-fs.target` | 1379 | 1384 | +5 (noise) |
| `magic` ready | 2013 | 1975 | -39 |
| First UI frame | 3157 | 3113 | -44 |
| `sysinit.target` | 3883 | 3791 | -92 |
| `comma.service` | 6786 | 6727 | -58 |
| `multi-user.target` | 9099 | 8991 | -108 |

- 141 units were compared: 132 are faster. 9 have a later median (1 ms to 63 ms), and none of these is significant
  (Mann-Whitney test, |z| < 2).
- With all boots of the last two versions (22, and 42 with the C init), `local-fs.target` is 1372 ms against 1376 ms.
- Against the old system without the ADC fix (section 3), `comma.service` starts 430 ms earlier.
- No failed unit. The UFS stall (`UFS.md`) occurred with both versions, before PID 1 starts.
- The kernel of this test did not have `ufs-scan-before-bandwidth-votes.patch`, which came later. The test was not repeated with it.

What made the first version slower than the C init, and the fix:

| Cause | Fix |
|---|---|
| `tmp.mount` and `run-wrappers.mount` start after `local-fs-pre.target`, one `mount` process each | Mount them in PID 1 |
| `/var/log/journal` came late, so the journal flush waited 380 ms | Mount it in PID 1 |
| Two services with shell scripts (265 ms) before the splash | `tmpfiles` rules and `OpenFile=` |
| Module loading and `nixpilot-rmtfs-stage` took CPU time from the device nodes | `After=systemd-tmpfiles-setup-dev-early.service` |
| `kmod-static-nodes`, `systemd-remount-fs` and `systemd-journald` ran with `Nice=10` | Normal priority ([`isolation.nix`](os/modules/isolation.nix)) |
| `rtc-offset.sh` started 6 processes | Builtins of bash |

## 3. The charger loop

`systemd-journald` reads the `uevent` file of the device of each kernel message. For `pmi8998-charger`, this read waited 250 ms for
an ADC that does not answer (see "Charger ADC errors" in [`uboot.md`](uboot.md)), failed, and caused the next kernel message. The rate
limit of the kernel stopped this loop after about 4 s.

If the first message came before journald was ready, `sysinit.target` waited too. This occurred in 0 of 32 boots with the
C init, and in 5 of 32 with nixos-init, because everything starts earlier. Two changes prevent it:

- [`rradc-not-ready-no-data.patch`](pkgs/kernels/patches/rradc-not-ready-no-data.patch): the driver returns `-ENODATA`, as it does
  for its other channels. The ADC itself still does not answer until you remove the power.
- journald has normal priority, and is ready 190 ms earlier.

## 4. The patches of nixos-init

The README of `nixos-init` lists "As PID 1 if there is no initrd" as in scope, but upstream has no code for it.

| Patch | Content | Upstream |
|---|---|---|
| `etc-overlay.patch` | `/etc` overlay with the new mount API, without a loop device | Part of [#607292](https://github.com/NixOS/nixpkgs/pull/607292), open on 2026-12-28 |
| `fixes.patch` | Group and mode of `/nix/store`, empty prefix, no write for a correct link | Not sent |
| `direct-init.patch` | The entry point without an initrd | Not sent |
| `early-mounts.patch` | `early_mounts` in the bootspec: mount file systems before systemd starts | Not sent |

Details that are easy to break:

- `$out/init` is a **copy** of the binary. With a link, `/proc/self/exe` does not show the toplevel.
- The kernel needs `EROFS_FS_BACKED_BY_FILE=y`. The build checks it.
- `firmware` in the bootspec must be `/firmware/image`, because nixos-init writes it over the value of the kernel command line.
- nixos-init does not run `system.activationScripts` or `boot.postBootCommands` at boot. An assertion stops the build when a new script
  has no equivalent.
- PID 1 uses only the internal disks for partition labels. A USB disk can have the same labels.
- `/VERSION` and `/BUILD` must not be links to the store: the activation script of each generation writes to them with `>` at a live switch.
- `$out/init.sh` is the shell init of NixOS, for tests with `init=`.

## 5. Decisions

- **Why not a systemd initrd?** In a VM it added about 1.2 s.
- **Why not only fstab?** systemd stops all mount jobs for up to 1 s after 5 mount events in 1 s (`src/core/mount.c`).
  `SYSTEMD_DEFAULT_MOUNT_RATE_LIMIT_BURST=1000` removes this stop, and we set it. But a mount of fstab also waits for udev: about 300 ms in a VM.
- **Why not a generator?** The first version had one (137 lines of C). It wrote mount units that do not wait for udev. It was slower than the
  C init on the device (`local-fs.target` +140 ms), and `neededForBoot` is more standard.
- **What if PID 1 fails?** The kernel restarts after 5 s, and the boot counter of systemd-boot selects the previous generation.

## 6. Tests

| Test | What it checks |
|---|---|
| `checks.nixos-init-direct-test` | The unit tests of the crate, with all patches |
| `vms.device-tcg.example-ascent-2023.boot` | The device image with a disk that has the partitions of the device |
| `vms.os-matrix.slot-b` | The same image with `androidboot.slot_suffix=_b`: PID 1 must mount `modem_b` and `dsp_b` |
| `vms.os-matrix.uefi-boot` | U-Boot, systemd-boot and Linux, with the ESP that NixOS writes |

Slot `_b` was tested in the VM, not on a device.

Next: send `fixes.patch`, `direct-init.patch` and `early-mounts.patch` to nixpkgs.
