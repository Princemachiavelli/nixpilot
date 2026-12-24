# Goal

- Finish AGNOS -> NixOS Replacement.
- Start with raw AGNOS builder sourced Qualcomm SOC and board BSP but try to migrate to actual public Qualcomm BSP (latest version ideally).
- Look at existing flash/install tooling -> then plan and replace with Nix packaged Qualcomm tooling.
- Can we use systemd-repart to re-partition the disk and implement A/B partitioning?
- Ideally we can configure it such that stock AGNOS can we installed in the B partition or similar.
- Does AGNOS include a u-boot or EDK2 build?
- Once we package the Qualcomm drivers ourselves, I think we can link against them much like how programs target CUDA but load it at runtime (unsure here).
- Running a newer, mainline kernel would be awesome but not a primary/first goal unless it is easy.

---

## Findings and path (2026-12-13)

The sources: AGNOS 20.8 (agnos-builder 65b6cbf5, the release in openpilot's `agnos.json`), its images unpacked by
`nix build .#agnos-reference`, the GPT images in agnos-builder `firmware/`, and the static proof of concept in
`os/` (comparison: `nix build .#reports.os-compare`).

### How the comma device boots

```text
PBL (ROM) -> xbl_<slot> (LUN 1/2) -> tz, hyp, aop, devcfg -> abl_<slot> -> boot_<slot> -> system_<slot>: /sbin/init
```

- **ABL** is Qualcomm's LinuxLoader, a UEFI application built with Qualcomm's EDK2 tree. It loads an Android
  boot image (header v0): kernel with appended device trees, **no ramdisk**, page size 4096, signed with the
  Qualcomm test key `vble-qti.key` (public in agnos-builder). ABL adds the root partition of the active slot.
  The kernel mounts `system_<slot>` and starts `/sbin/init` (AGNOS: `/usr/comma/init`, which sets up CPU and
  IRQ isolation and then starts systemd).
- **Does AGNOS include U-Boot or EDK2? No.** xbl, abl, aop, tz, hyp, devcfg, ... are prebuilt binaries
  (agnos-builder `firmware/*.img`, git LFS; also in `agnos.json`). comma does not publish the ABL source (not
  found). The open source base is CodeLinaro's `abl/tianocore/edk2` for SDM845 (LA.UM.7.x tags).
- **Partitions** (UFS, 4096-byte sectors, 6 LUNs, `gpt_main_<lun>.img`):

  | LUN | partitions |
  |---|---|
  | 0 | persist (32 MiB), misc, keystore, frp, **system_a, system_b (11.6 GiB each)**, vm-system, vm-linux, systemrw, cache (128 MiB), **userdata (31 GiB, to the end)** |
  | 1, 2 | xbl_a + xbl_config_a, xbl_b + xbl_config_b |
  | 3 | cdt, ddr |
  | 4 | aop, tz, hyp, **modem** (120 MiB), bluetooth, mdtp, **abl**, **dsp**, keymaster, **boot (64 MiB)**, cmnlib, devcfg, qupfw, storsec, ImageFv: each `_a` and `_b`; then sec, devinfo, splash, logfs, ... |
  | 5 | modemst1, modemst2, fsg, fsc (modem calibration, do not touch) |

  The AGNOS system image is a 2 GiB file system (1.8 GiB used) in an 11.6 GiB partition.

### Answers

#### A/B and systemd-repart

- **The device already has A/B** for every boot partition and for `system`. The slot is selected with the
  Qualcomm GPT attribute bits (active, successful, unbootable, retry count) in LUN 4. Tools: AGNOS `abctl`,
  `qdl setactiveslot`, and the open `qbootctl` (in nixpkgs).
- **systemd-repart is not needed for A/B, and it cannot make this layout.** It only adds or grows partitions;
  it never shrinks or moves them. LUN 0 has no free space (userdata goes to the end). A new layout means
  writing a new `gpt_main_0.img` with qdl, and that erases userdata.
- **AGNOS in one slot, NixOS in the other: yes, without repartitioning.** Recommended: stock AGNOS in slot A,
  NixOS in slot B (`boot_b`, `system_b`: 11.6 GiB, so the Nix closure fits). `qbootctl -s b` (or
  `qdl setactiveslot b`) switches. ABL's retry count gives a fallback to slot A if NixOS does not boot, as long
  as NixOS marks the slot successful only after a good boot (`qbootctl -m`).
  - **Risk: the AGNOS updater.** openpilot installs a new AGNOS into the *inactive* slot when the AGNOS version
    changes (`launch_chffrplus.sh`, `system/hardware/tici/agnos.py`). From slot A it would overwrite NixOS in
    slot B. A patchset must disable this update on both sides.
  - Shared between the slots: userdata (`/data`: openpilot, params, routes), persist, modemst*, and both slots'
    firmware partitions. Use the same firmware versions in `_a` and `_b` (agnos-builder `flash_all.sh` writes
    both).

#### Flash and install tooling

| AGNOS today | Nix (nixpkgs) |
|---|---|
| agnos-builder `tools/qdl` (prebuilt Linaro QDL: EDL, Sahara + Firehose), `flash_all.sh` | `qdl` 2.8 |
| flash.comma.ai: `qdl.js` over WebUSB, firehose programmer `programmer.bin` (origin not documented) | `edl` (bkerler), same protocol |
| `tools/mkbootimg`, signing with openssl | `android-tools` (mkbootimg, unpack_bootimg, simg2img, avbtool) - used by `agnos-boot-img` |
| `abctl` (closed) | `qbootctl` |
| `load_kernel.sh`: `dd` boot.img over ssh | the same, or a `nixos-rebuild`-like script that writes `boot_b` + `system_b` |

Plan: `nix run .#flash-<patchset>`: `qdl` with the comma firehose programmer, writes only `boot_b` and
`system_b` (and optionally `setactiveslot b`). No firmware partitions, no GPT. Open item: a Nix fetch for the
programmer (from commaai/flash).

#### The Qualcomm drivers: "link like CUDA, load at run time"

Yes, and the PoC does it (`os/agnos/vendor.nix`):

- The closed userspace comes from the AGNOS system image (one fixed-output fetch, the exact shipped files),
  patched with autoPatchelf for the Nix glibc. Origin and license: next section.
- `libEGL_adreno.so` is **not** a glvnd vendor library (no `__egl_Main`). As in AGNOS, `libEGL.so.1` and
  `libGLESv2.so.2` point to the Adreno libraries. NixOS puts them in `/run/opengl-driver/lib`
  (`hardware.graphics.package`). Programs build against the normal sonames and find the vendor driver at run
  time through `addDriverRunpath`: the same mechanism as the NVIDIA/CUDA driver. To do: add `addDriverRunpath`
  to the UI programs of `openpilot-device` (now they link glvnd/mesa from nixpkgs).
- Most of openpilot needs **no** blob: the models use tinygrad's QCOM backend, which talks to `/dev/kgsl-3d0`
  with ioctls; camerad and the encoder use kernel interfaces (`media/cam_*`, V4L2). AGNOS stubs OpenCL
  (`libCB.so`). The blobs are for the UI (EGL/GLES), the modem and DSP daemons (QMI, rmt_storage, tftp_server,
  pdmappersvc, cnss_daemon) and the firmware files.

#### Where the Qualcomm blobs come from

- **Origin: Qualcomm's SDA845 Linux Embedded BSP, release family LE.UM.2.3.x** (Yocto "Rocko", glibc, kernel
  msm-4.9). SDA845 is the IoT/robotics name of SDM845. The evidence:
  - The Adreno libraries contain build paths `.../poky/build/tmp-glibc/work/sda845-oe-linux/adreno/1.0-r0/...`.
  - The AGNOS kernel merges "LE.UM.2.3.7" (2018-12). The old `abctl` cites CodeLinaro `qcomlt/abl` at LE.UM.2.3.7.
  - The QMI, diag and dsutils libraries link `libpcre.so.1` and glib, and `pdmappersvc` links `libjson-c.so.2`
    (comma patches these to Ubuntu's versions). These are Yocto Rocko libraries.
- **How comma got them: not documented.** The first agnos-builder release (2021-09, 4e38c8f) added them as
  opaque `.deb` files (`agnos-base`, `agnos-display`, `agnos-wlan`). They were unpacked to `userspace/root` in
  2026 (#562) and reduced to 48 files (#650-#652). comma rebuilt `cnss_daemon` itself (debug info:
  `/workdir/src/cnss-daemon`, `qmi-framework-inc`), so comma has at least some LE source. The private repos
  `agnos-firmware` and `edk2_tici` hold the bootloaders.
- **Standalone hosting: none.** The only sources are agnos-builder at a pinned commit (git and git LFS) and the
  AGNOS images (`commadist.azureedge.net/agnosupdate`). The Nix package uses the AGNOS image (one fetch, the
  hash comes from `agnos.json`).
- **Board vendors with the same BSP (login or purchase required):**
  - Thundercomm RB3 / DragonBoard 845c, "SDA845.LE.1.0" prebuilt images and an OE SDK: no source. The
    download needs a purchased kit and an account. A 2019 image is in the Wayback Machine:
    `web.archive.org/web/20221230103007id_/https://thundercomm.s3.ap-northeast-1.amazonaws.com/shop/doc/1544580412842651/A845-2.160400.10.00350.1-P1-D-201909041517.zip`
    (674 MB, release `A845-2.160400.10.00350.1`, 2019-09-04, machine `sda845-robot`).
    **Compared (2026-12-13):** `libgsl.so` is byte-identical to the AGNOS file. That proves the same Qualcomm
    BSP family. The other 26 blobs are different builds of the same libraries. **AGNOS has the newer Adreno
    driver:** build date 2019-03-27 vs 2018-12-18, the same shader compiler (E031.36.03.00). So this image gives
    no newer blobs. It has some libraries that AGNOS removed or stubbed: `libOpenCL.so` (Adreno OpenCL),
    `libGLESv1_CM_adreno.so`, the q3dtools, audio HAL (`libqahw`), QCMAP. Its `xbl_config.elf` has the same
    size as AGNOS `xbl_config` (98124 bytes). Newer LE releases for SDA845 may exist behind the Thundercomm
    or Qualcomm login; SDA845 LE development stopped around 2019-2020, so the gain is probably small.
  - Lantronix (Intrinsyc) Open-Q 845: Yocto Rocko on 4.9, support portal with login; product discontinued.
  - Inforce 6701: public release is Debian on an upstream kernel; others through sales.
  - Qualcomm CreatePoint / ChipCode / Software Center (qpm-cli): needs a Qualcomm licensee account.
- **Source:**

  | component | source |
  |---|---|
  | libcutils, liblog, libsync | public: CodeLinaro `clo/le/platform/system/core` (also Ubuntu `android-*`) |
  | qmi-framework (libqmi_cci, ...) | CodeLinaro LE repo needs a login. Public `qualcomm/qmi-framework` (BSD-3, 2024): other SONAMEs, QRTR only (no QMUX): not a drop-in replacement |
  | time-services | public daemon and header (`qualcomm/time-services`); no source for `libtime_genoff.so` |
  | cnss-daemon | CodeLinaro LE repo needs a login |
  | diag, dsutils, configdb, libxml, rmt_storage, tftp_server, pdmappersvc | not found |
  | Adreno GL, libgsl, libllvm-qcom, libCB | closed, no source anywhere |

- **License: no redistribution grant found** (no license file in agnos-builder or in the debs). The firmware
  `a630_gmu.bin` and `a630_sqe.fw` are in linux-firmware (`LICENSE.qcom`, redistributable). `agnos-vendor` is
  marked unfree, is fetched by hash and is not put in a binary cache.
- **So: the Adreno user-mode driver can not be built from source on the 4.9 kernel.** A login BSP gives the
  same prebuilt binaries, not source. The only path to an open GPU stack is mainline (msm DRM + Mesa
  freedreno), below.

#### Public BSP instead of the AGNOS blobs

| AGNOS blob | public replacement | works with the 4.9 kernel? |
|---|---|---|
| `rmt_storage` | `rmtfs` (nixpkgs) | no: needs mainline `qcom_rmtfs_mem` |
| `tftp_server` | `tqftpserv` (nixpkgs) | no: needs QRTR (mainline) |
| `pdmappersvc` | `pd-mapper` | no: needs QRTR |
| `abctl` | `qbootctl` (nixpkgs) | yes (only GPT bits) |
| `cnss_daemon` (WLAN) | not needed with mainline ath10k | - |
| Adreno EGL/GLES (`libEGL_adreno`, `libgsl`, KGSL) | Mesa freedreno/turnip | no: needs mainline msm DRM |
| QMI libraries | libqmi, ModemManager | partly (QMI over the modem device) |
| firmware (a630 sqe/gmu, ipa) | linux-firmware `qcom/` (a630_sqe, a630_gmu, sdm845/*) | the zap shader and the modem firmware are signed per device vendor: keep comma's |

The CodeLinaro msm-4.9 kernel (LA.UM.7.3 tags) is the public source of the downstream kernel. The current
"Qualcomm Linux" BSP (meta-qcom) covers only newer QCS chips, not SDM845. So **the public BSP for SDM845 is
the mainline kernel with the open daemons**; the migration away from the blobs and the move to mainline are
the same work.

#### Mainline kernel

- **comma is doing it: [commaai/vamOS](https://github.com/commaai/vamOS)**, "a new operating system for comma
  3X and comma four". It uses Linux 7.2 plus about 18 patches, with device trees `sdm845-comma-tizi` (3X) and
  `sdm845-comma-mici` (four). Working: UFS, display, touch, Wi-Fi, USB, modem, SPI (panda), GPU. Not working:
  **cameras**, Venus (encoder), sound, openpilot. The same boot.img format and test key as AGNOS.
- **Second mainline lineage: `agnos-mainline` (`commaai/agnos-builder#779`, `commaai/openpilot#39649`, `commaai/msgq#726`,
  `tinygrad/tinygrad#19877`, `commaai/raylib#43`)**: Linux 7.3.9 port for comma four (`mici` only, no `tizi` DTS) built on
  nixpkgs `linux_7_3` (7.3.7; all 22 patches apply cleanly) with out-of-tree `cam-comma-sensor`, `panel-dwo-240x536`,
  and `qcom-pmi8998-fg`. Uses CAMSS VFE170 PIX + GLES 3.1 GPU / NEON ISP (`nixpilot.camera = "camss-pix"`, selectable at
  runtime via `nixpilot.cameraMode` -> `CAMSS_MODE`), Venus V4L2 encoder, DMA-BUF VisionIPC (`visionbuf_dmabuf.cc`),
  open-source QRTR daemons (`rmtfs`, `tqftpserv`, `pd-mapper`, `qrtr`), UFS BSG `abctl`, and Mesa freedreno (zero
  closed `agnos-vendor` blobs in the system closure).
- tinygrad has an MSM DRM backend (`MSMIface`, Nov 2026) next to KGSL, so the models can run on mainline (`tinygrad#19877`
  also detects IR3 vs QCOMCL shader binaries from `obj.lib`, allowing precompiled `qcom-models` `.safetensors`/`.pkl`
  artifacts to run on mainline without `libllvm-qcom.so`). All `QCOM:IR3` `.safetensors` models cross-compile natively
  on `x86_64-linux` via `libtinymesa.so` (`QCOM_OFFLINE=KGSL|MSM`).
- Cameras: vamOS carries two camera paths (`spectra` external module and `camss` with `qcom-camss-vfe.h` ioctls);
  `agnos-mainline` carries `camss-pix` (private V4L2 controls + `cam-comma-sensor`). Valid `(kernel, camera, device)`
  combinations are enforced by `os/modules/compat.nix`.

##### Camera pipeline matrix (use `scripts/device-camera-bench comma@<ip>` for hardware rows)

| Kernel | Camera | `CAMSS_MODE` | Patchset | Build & backend check | VM boot (TCG) | Device test |
|---|---|---|---|---|---|---|
| `agnos` 4.9 | `spectra` | - | `upstream` | pass (`camera-backend-upstream`) | pass | verified |
| `vamos` 7.3 | `none` | - | `upstream` (`os-matrix`) | pass (`boot-img-check-vamos-*`) | pass | - |
| `vamos` 7.3 | `spectra` | - | `mainline` | pass (`camera-backend-mainline`) | wired (`os-matrix.vamos-spectra`) | open |
| `vamos` 7.3 | `camss` | - | `mainline-camss` | pass (`camera-backend-mainline-camss`) | wired (`os-matrix.vamos-camss`) | open |
| `agnos-mainline` 7.3 | `none` | - | `upstream` (`os-matrix`) | pass (`boot-img-check-agnos-mainline-mici`) | pass (`os-matrix.agnos-mainline-none`) | - |
| `agnos-mainline` 7.3 | `camss-pix` | `pix` | `mainline-pix` | pass (`camera-backend-mainline-pix`, `gpu-isp-math-test`) | pass (`os-matrix.agnos-mainline-camss-pix`) | verified (comma four / `mici`) |
| `agnos-mainline` 7.3 | `camss-pix` | `gpu` | `mainline-pix` | same build | - | open |
| `agnos-mainline` 7.3 | `camss-pix` | `cpu` | `mainline-pix` | same build | - | open |

### The main constraint: systemd vs Linux 4.9

- **systemd 258 removed cgroup v1 and needs Linux 5.4 or newer. systemd 260 needs 5.10 or newer.** nixpkgs has
  systemd 262. The AGNOS kernel is 4.9.103 (AGNOS runs Ubuntu's systemd 255 on it).
- So a NixOS that boots the AGNOS kernel needs **systemd 257 or older**:
  1. The OS layer from nixos-25.05 (the last release with systemd 257, end of life) while openpilot stays on
     current nixpkgs. Simple, but an old OS layer.
  2. systemd 257 as an overlay in current NixOS. **Chosen, done (2026-12-14).**
- The overlay (`pkgs.systemd257`, `overlays/default.nix`): the systemd package of nixos-25.05 (257.10 and its
  patches) built with current nixpkgs. Changes: no separateDebugInfo (current stdenv needs `__structuredAttrs`
  with it), `-Wno-error=override-init` (the current kernel headers alias EFSBADCRC and EFSCORRUPTED), no man
  pages (current lxml), the `with*` feature flags of the current package in passthru (the modules read them),
  empty user units and `factory-reset.target.wants` for the fixed unit lists of the modules.
- The module (`os/modules/systemd-legacy.nix`, in the device NixOS): `systemd.package` and `suppressedSystemUnits` for
  the upstream units that only 258 and newer have.
- Initrd: the device has none (ABL boots the kernel, the kernel mounts `system_<slot>` and starts `/sbin/init`;
  `boot.initrd.enable = false`). So the removal of the scripted initrd does not matter for the device. Only the VM
  test boots with an initrd: the systemd initrd with the current systemd, then 257 after switch-root. A 257
  initrd needs more work (missing binaries such as systemd-factory-reset), not needed now.
- cgroups as in AGNOS (`/usr/comma/init`): unified cgroup2 on `/sys/fs/cgroup` (Ubuntu's 255 runs so on 4.9;
  systemd uses v2 only for memory there), the CPU policy in a v1 cpuset hierarchy on `/dev/cpusets`.
  `os/modules/isolation.nix` does this in stage 2. Fixed 2026-12-14: cgroup2 is now mounted first (else systemd
  falls back to hybrid mode), and PID 1 is moved into the background group (stage 2 runs the commands in a
  child shell, `$$` moved only that shell: systemd and all units were outside the group).
- `agnos.version` now also hashes `systemd.package` and `/etc`: an image that differs only in the OS layer got
  the same `/VERSION`, and the updater would not flash it.
- Test: `nix build .#agnos-systemd257-test-<patchset>` (VM, Linux 6.1, the oldest in nixpkgs, with
  `RT_GROUP_SCHED` as the AGNOS kernel): multi-user.target, `systemd 257`, cgroup2 (not hybrid), the v1 cpusets
  with PID 1 in the background group (CPUs 0-1), the comma user and paths, comma's units load, no failed units
  except the ones that need the hardware. Passes. Not tested: the 4.9 kernel (needs the device).
- **4.9 VM (`tests/device-vm/boot.nix`, `agnos-vm-test-<patchset>`):** the device kernel itself in QEMU's virt machine
  (aarch64, TCG). `agnosKernel` also has virtio-mmio, virtio-blk, virtio-scsi, PL011 and PL031 (one kernel for
  the device and the VM; the drivers bind only to their device tree nodes). Firmware: TF-A (`tests/device-vm/tfa.nix`,
  `virt,secure=on`, `ARM_LINUX_KERNEL_AS_BL33`, GICv3, kernel at 0x40280000 after QEMU's DTB): the Qualcomm SCM
  driver calls the secure monitor early, BL31 answers "not supported", the driver falls back ("scm_call failed
  with error code -1"). Result (2026-12-14): **the NixOS image boots on 4.9.103 with systemd 257 to the login
  prompt**; `bpf-firewall` warnings for units with IP accounting (BPF cgroup maps, not on 4.9), not fatal.
  **`agnos-vm-test-ascent-2023` passes**: systemd 257.10, cgroup2 unified (no hybrid), the v1 cpusets with PID 1 in
  `background` (CPUs 0-1), `/VERSION`, no running start job after boot; failed units only those that need the
  device (`boot`, `comma`, `lte`, `wifi`, `agnos-debug`, the adb and ssh param watchers). Notes for the test: the
  `systemd.run=` unit needs `systemd.wants=` (NixOS' default.target has priority over the generator's), a PATH,
  and its output goes through `/dev/kmsg` (the serial getty's vhangup ends writes to ttyAMA0).
- **Newer systemd on 4.9** (`agnos.systemd = "257" | "258" | "current"`, `agnos-vm-test-systemd258`,
  `agnos-vm-test-systemd-current`): 262 and 258 both stop PID 1 at about 5 s ("Failed to determine whether /proc
  is a mount point: Invalid argument"). 258 removed the fallbacks for a kernel without `statx()` (4.11) and
  without `pidfd_open()` (5.4); 260 removed the code for kernels below 5.10. Not build flags: a 258 port would
  revert these upstream cleanups (`overlays/systemd258-pidfd-fallback.patch` is the first). 258 is the default since 2026-12-15 (its VM tests pass with the same failed units as 257);
  current systemd comes with a mainline kernel (vamOS).
- **Stock AGNOS in the VM (`tests/device-vm/stock-install.nix`, `agnos-stock-vm-test-<patchset>`), install method (1):**
  comma's system image (the reference) as `sda`, a GPT data disk as `sdb` with the AGNOS partition names
  (stock `boot.sh` finds partitions by PARTNAME on `sd*`), the aarch64 nix branch (`nix-branch-vm`: the cache is
  `file:///data/nix-cache` on userdata) and the installer's `continue.sh`. Stock units start the branch. Under
  TCG this takes hours; full runs (models) wait for PCIe passthrough of the GPU on the build host.
- `agnos-nixos-<patchset>` (aarch64), `agnos-manifest-<patchset>` (version `nixos-9f0de8645e37`, system image
  800 MB xz) and `agnos-manifest-check-<patchset>` (agnos.py flashes slot b, hashes match) build with it.
- With the mainline kernel (vamOS), current NixOS works without changes.

### Recommended path

1. **Done: static proof of concept** (`os/`). The AGNOS kernel (Nix, gcc 16), a boot.img with the AGNOS
   header and command line, the vendor blobs from the AGNOS image, comma's scripts and units, NixOS for the
   device (cross-compiled), its ext4 image, and the comparison report.
2. **First boot on 4.9, slot B** (needs the device): the image with the systemd 257 overlay (option 2 above), flash
   `boot_b` + `system_b` with `qdl`, keep AGNOS in slot A as the fallback. Disable the AGNOS updater in the
   patchset. Check: ABL accepts the image, `/sbin/init`, the blobs, firmware loading, camerad, the UI, the modem.
3. **Tooling**: `nix run .#flash-<patchset>` (qdl), slot switching (`qbootctl`), a deploy that starts the Nix
   openpilot tree directly instead of `/data/openpilot`.
4. **Mainline in parallel**: package the vamOS kernel as a second kernel (`agnos-kernel-mainline`), a NixOS on
   current systemd with the open daemons, Mesa and linux-firmware. It can boot from slot B like the 4.9 system.
   openpilot on it waits for the camera work (comma's).
5. **Later: U-Boot** (Qualcomm `qcom_defconfig`, chainloaded by ABL as a signed boot.img) for EFI/extlinux boot
   with a menu of NixOS generations, in addition to the A/B fallback.

Unknowns that only the device answers are in the "Not verified" part of `nix build .#agnos-compare-<patchset>`.

## Install paths (plan, 2026-12-14)

Two ways to put Nix builds on a device. Both must work with the normal openpilot install (installer URL on the
setup screen, then the updater), so that a user can also go back to stock.

### How openpilot installs and updates the OS

- Install: `installer.comma.ai/<owner>/<branch>` clones the branch to `/data/openpilot` and starts
  `launch_openpilot.sh`. Release branches (`release3`, StarPilot's prebuilt branch) contain compiled files and a
  `prebuilt` marker, so the device does not run scons.
- OS: `launch_chffrplus.sh` compares `/VERSION` with `AGNOS_VERSION` of the branch (`launch_env.sh`). When they
  are different, `openpilot/common/hardware/comma/agnos.py` flashes each image of the branch's
  `openpilot/system/hardware/comma/agnos.json` to the **inactive** slot (entries: `name`, `url` of an `.img.xz`,
  `hash`, `hash_raw`, `size`, `sparse`, `full_check`, `has_ab`), sets that slot active (`abctl --set_active`),
  and reboots. Images with the same `hash_raw` are skipped. ABL falls back to the old slot if the new one does not
  boot. StarPilot uses this path for its own AGNOS 20.8.3.

### (1) Nix-built openpilot and StarPilot on stock AGNOS

Today `deploy-<patchset>` pushes a **source** branch; the device builds it with scons. The goal is the Nix
build (`openpilot-device`), installable with the installer URL, on stock AGNOS.

The gap: Nix binaries reference `/nix/store` (glibc 2.44, the Nix Python). Stock AGNOS has no `/nix`, a read-only
root, glibc 2.39 (Ubuntu 24.04) and its Python in `/usr/local/venv`.

| Option | How | Assessment |
|---|---|---|
| b. Nix store on `/data`, bind-mounted to `/nix` | The store prefix stays `/nix/store` (binary caches work, no rebuild). The store is in `/data/nix`; the launch script bind-mounts it to `/nix`. | **First.** The same Nix closure as everywhere else. |
| a. Build for the AGNOS runtime (`pkgsAgnos`) | The Nix cross toolchain with the AGNOS root file system as sysroot (`agnos-reference` unpacks it): glibc 2.39, `/lib/ld-linux-aarch64.so.1`, the `/usr/local/venv` Python. | **Backup.** Same files as a comma release branch, but a second package set: a foreign sysroot for the C/C++ parts and the Python packages pinned to the AGNOS venv versions. Not small, only useful for this path. |
| c. Bundle (proot or user namespace) | `nix bundle` style | Overhead and real-time risk in the control processes. No. |

Work for option b:

1. **Mount point.** The AGNOS root is read-only and has no `/nix`. The branch's `launch_openpilot.sh` (comma user,
   sudo without password) does once per boot: if `/nix` is missing, `mount -o remount,rw /`, `mkdir /nix`,
   `mount -o remount,ro /` (an AGNOS update removes `/nix` again; the next start makes it again); then
   `mount --bind /data/nix /nix`. The whole `/nix`, not only `/nix/store`: Nix also needs `/nix/var` (the store
   database and the GC roots) on the same persistent partition.
2. **Getting the closure.** The branch is small: the launcher, a static `nix` (aarch64, `pkgsStatic.nix`) and the
   store path of the openpilot closure. The first start does `nix copy --from <binary cache> <path>` into
   `/data/nix` (binary cache: Cachix, an S3 bucket, or a `file://` cache as a GitHub release). Updates: the
   updater gets the new branch, the next start copies the new path; old paths go with `nix store gc` (a GC root
   for the current path).
3. **Start.** `launch_openpilot.sh` starts `manager.py` from the store path with the Nix Python
   (`openpilot-device` + `openpilot-device-python`, both already built). Params, routes and `/data/openpilot`
   paths stay the same: openpilot uses `BASEDIR` for its own files.
4. **Nix outputs.** `openpilot-closure-<patchset>` (the launcher, the store path), `deploy-<patchset> --nix`
   (pushes the branch, `nix copy --to` the cache).
5. **Checks before a device:** the aarch64 closure in the aarch64 VM (Mac, HVF): the launcher with a read-only
   root and `/data`, process-test and model replay with CPU models.
6. StarPilot: its own patchset (TODO.md). Its prebuilt branch also downloads models at run time and vendors
   mapd/jetlink: these must be in the Nix build or stay downloads.
   Scoping (2026-12-14, `git ls-remote` and tree listings of StarPilotHQ/StarPilot):
   - **No source branch.** `StarPilot` (2026-11-17), `stable` (2026-12-12) and `testing` (2026-12-14) all have
     the `prebuilt` marker and 29-46 committed `.so` files. But the sources stay in these branches (774 C/C++
     files, `SConstruct`, an SConscript for each native part, StarPilot's own too: `openpilot/starpilot/
     {audio/native, flm, models/runtime_bridge, spot_monitor, system/starport, ui/native}`). So Nix can build
     from `stable`: delete the committed `.so` files and `prebuilt`, then run scons as for upstream.
   - **Layout fits.** The same layout as the pinned upstream (`openpilot/`, `msgq_repo`, `opendbc_repo`,
     `panda`, `rednose_repo`, `teleoprtc_repo`, `tinygrad_repo`), vendored instead of submodules. `stack.nix`
     copies each component source to its path, so a patchset can set each submodule source to a subdirectory
     of the one StarPilot input. Small change: `stack.nix` reads `src.rev` for `.gitmodules` and `build.json`;
     a vendored component has no own rev (use the StarPilot rev, no `.gitmodules` entry). A patchset, not a
     refactor.
   - **Extra parts:** `mapd_repo` (Go: `buildGoModule`), `jetlink_repo`, `sentry_sdk_repo`,
     `tinygrad_model_runtime` (a second tinygrad for older models), the Python packages of its `uv.lock`.
   - **Binary blobs in the tree** (keep as blobs or replace): `starpilot/assets/vision_models/libSNPE.so` and the
     Hexagon DSP libraries (Qualcomm, keep), `soloist/pulseaudio` 16.1 and `soloist/bluealsa` (nixpkgs can build
     them).
   - **Status (2026-12-14):** input `starpilot` (stable 3a144892), patchset `starpilot` (`vendoredFrom`: each
     component is its directory of the one tree; `vendored = true`: no forks, the committed `.so` files are
     removed except the bundles `vision_models` and `soloist`). `openpilot-host-starpilot` builds (17 native
     objects, StarPilot's `flm` and `ui/native` too). `openpilot-device-starpilot` (cross) is in progress: the
     build-platform substitutions of `openpilot/build.nix` (`openpilot/patch-scons-nix.sh`) assume upstream's SConstruct and SConscripts
     (`submodule_python_paths` fixed; the nanobind stubgen lines of rednose next).
   - Import check (each process in its own interpreter): 47 of 50 import; `ui` (no display) and the webcam
     `camerad` fail the same way upstream; `galaxy.managed` needed `pillow` (now in `pythonPackages`).
     `nix-branch-test-starpilot` passes: the launcher on the Ubuntu root starts manager.py with the Nix Python
     and StarPilot's processes. `maps/operation_owner` calls `git` (AGNOS has it, the Ubuntu base does not).
   - **AGNOS for each fork** (2026-12-14): `os/` is one set for each patchset, from its own `agnos.json`
     (patchset option `agnosManifest` swaps the release). `nix build .#agnos-reference-diff` compares comma's
     20.8 with StarPilot's 20.8.3: own `abl`, `xbl`, `boot` and `system` (aop, devcfg, xbl_config are comma's);
     own kernel build (4.9.103, gcc 9.4); BlueZ and bluealsa (units `bluealsa`, `starpilot-bluetooth-radio`);
     18 more venv packages (aiohttp, onnx, opencv-python-headless, pyaudio, protobuf, crcmod, kaitaistruct, ...)
     and StarPilot builds of raylib and libdatachannel. So StarPilot's processes also depend on its OS venv:
     `pythonPackages` must follow it. Not done yet: StarPilot's kernel fork and agnos-builder fork as Nix builds
     (today `agnosKernel` is comma's for every patchset).
   - **Own AGNOS** (20.8.3, TODO.md): for (1) on stock AGNOS the branch must accept comma's AGNOS or install
     StarPilot's; for (2) our NixOS image replaces it (`agnos.json` of the patchset).

### (2) The Nix-built NixOS image in an A/B slot

| Method | How | Assessment |
|---|---|---|
| a. openpilot's OS update | A branch with `AGNOS_VERSION = "nixos-<rev>"` and an `agnos.json` that lists the Nix `boot.img` and the sparse `system` image (`.img.xz`, hashes, sizes); the firmware entries stay stock (same hashes: skipped). Install with the installer URL or switch branch in the UI. | **Recommended for users.** The device's own updater flashes the inactive slot and keeps the other slot as fallback. Going back to stock is a branch switch. |
| b. Nix-native flash | `nix run .#flash-<patchset>`: `qdl` over USB (EDL) or `ssh` + `dd` to `boot_<x>`/`system_<x>`, then `qbootctl -s <x>` | **For development**: no hosting, fast loop, also for a broken device. |

Requirements of the NixOS image for method a (so that the next update and the way back work):

- `/VERSION` (the `AGNOS_VERSION` of the branch), `/AGNOS`, `abctl` (closed AGNOS program: the blob, or a
  `qbootctl` wrapper with the same options), and marking the slot successful after a good boot.
- comma's start path: `comma.service` -> `comma.sh` -> `/data/openpilot/launch_openpilot.sh`, so the installed
  branch starts as on AGNOS.
- Images: `system` as a sparse image (`img2simg`), both `.xz`; `hash` of the decompressed download, `hash_raw`
  of the raw image (`os/agnos/reference.nix` reads the same fields). Hosting: GitHub release of the fork, or any
  HTTPS URL.
- Nix: `agnos-manifest-<patchset>` (the images and `agnos.json`), `deploy-<patchset> --os` adds them to the branch.

### What is missing

Found by the tests:

- **Fixed: NaN from the CUDA models in live runs.** Cause: tinygrad's `load_pickle` copies the weights from a DISK
  tensor of the `.pkl` file to the CUDA device; that copy was sometimes wrong (about 30 KB of the 68 MB driving
  weights, 450 KB of the DM weights differed from the file, also after a synchronize). The models then gave NaN
  (or wrong values) for the life of the process. `model-runner` now reads the file with numpy and copies from host
  memory; with `NIXPILOT_NAN_DEBUG` it compares the device weights with the file. On the device, openpilot's own
  `helpers.load_oob` (QCOM) is used, not this path. Report upstream (tinygrad DISK -> CUDA copy).
- **GPU sim-test result** (RTX host, CUDA:PTX, 4 of 4 runs pass; host `ui-replay --live`: 3 of 3 runs without
  NaN). check.py compares the same camera frames (here 3792-4391, 30 s) of the live run and the recording:

  | Value | Live (Nix build) | Recorded |
  |---|---|---|
  | modelExecutionTime | 12.6-13.6 ms | 29.7 ms (device) |
  | dmExecutionTime | 4.0-4.3 ms | 14.3 ms (device) |
  | faceProb mean | 0.941 | 0.953 |
  | engaged, latActive | 1.0, 1.0 | 1.0, 1.0 |
  | alerts | none | none |
  | curvature abs mean / p95 | 0.0011 / 0.0029 | 0.0009 / 0.0020 |
  | model desiredAcceleration mean | -0.10 | -0.04 |
  | plan aTarget mean / p95 | -0.057 / 0.46 | -0.044 / 0.35 |
  | lead dRel mean, hasLead | 32.9 m, 1.0 | 32.9 m, 1.0 |
  | LongControl feedforward mean | -0.057 | -0.044 |
  | LongControl integral mean | 0.45 | -0.05 |
  | controls accel mean / p95 | 0.39-0.43 / 0.87-0.91 | -0.09 / 0.31 |

  Decisions, in three checks:
  - The decision code: `model-runner process-test` (openpilot's process replay against upstream's CI references of
    the pinned commit; controlsd, card, plannerd, lagd on all reference segments): TEST SUCCEEDED (2026-12-14).
  - The models: CUDA equals the CPU reference in process replay (`model-runner replay`, 3058 modelV2 messages:
    desiredCurvature max diff 5.7e-5, desiredAcceleration 2.5e-3). No difference comes from the GPU.
  - Live against the recording: steering, the lead and the plan are close. The demo route was recorded with
    openpilot 0.10.4 (`1e627a7398`), the build is 0.11.3 (other driving model), so exact equality is not expected.
    Frame by frame over the full engaged run (2273 frames): planner aTarget correlation 0.93, mean abs diff
    0.12 m/s^2, mean diff +0.05 m/s^2.
  - The controls accel differs only by LongControl's PID integral (ki 0.5 on `aTarget - aEgo`). In the replay aEgo
    is the recorded value, so the car does not follow the request and the integral runs open-loop: the +0.05
    plan bias of the newer model, integrated over the run, gives 3.0 (ki x sum of the diff; the live integral is 1.6-2.0 from frame 2100;
    recorded -0.08-0.07). With the recorded plan, the same LongControl offline gives an integral of -0.16 to 0.05
    in the window, for start frames 0 to 3791. So this difference comes from the test method, not from the build. Do not compare
    the controls accel of an open-loop replay; compare the plan.
  - Closed loop (`nix/sim/longcontrol_closed_loop.py`): controlsd's LongControl on the live plan of the Nix build,
    the car following the command with a first-order lag (tau 0.3-1.0 s): in the window, accel mean -0.055
    (recorded -0.092), p95 0.50-0.59 (recorded 0.31), integral mean 0.003 (recorded -0.048; open-loop replay 1.68).
    The remaining p95 difference is not a build defect. It comes from the planner of 0.11.3 (shown 2026-12-14):
    - The recorded 0.10.4 drive: plan source `e2e` for 94% of the plans (cruise 6%, lead 1%), the plan is the
      model's `desiredAcceleration` (mean abs difference 0.007, corr 0.996).
    - 0.11.3 always takes the minimum of MPC, cruise and e2e, and the e2e plan gets **AccelBoost**
      (`controls/lib/accel_boost.py`, new in 0.11): with the default personality (standard) +0.15 m/s^2 and
      +10% of the model accel while the road ahead is clear. Default run: model p95 0.287 (recorded 0.349, so
      the model is not higher), plan p95 0.456 (about 0.287 x 1.1 + 0.15).
    - `nix run .#sim-test-relaxed-<patchset>` (LongitudinalPersonality relaxed: no boost): the live plan is
      exactly the model output (mean -0.296 / p95 0.101 for both), as in the recording.
    - The model output itself differs from the 0.10.4 model per window (frames 2956-3554: mean -0.30 vs
      -0.25, p95 0.10 vs 0.31): the model version, expected.
    A full vehicle simulation (openpilot's `tools/sim`) is still open.
- The frame skip before the first calibration in `model-runner run` is removed: the NaN on those frames came from
  the wrong weights too.
- comma's units `ssh-param-watcher` and `avahi-ssh-publish` use the Ubuntu name `ssh.socket` (NixOS: `sshd`):
  they fail in the NixOS container. Map the name in `comma-userspace.nix`.

For the device (2):

- **Boot blocker, resolved without a device:** systemd 257 overlay (see above). The first boot on 4.9 is open.
- Done, tested without a device (2026-12-14):
  - `agnos-manifest-<patchset>`: `agnos.json` (stock firmware entries, then the Nix boot.img and the system image
    as a sparse image with RAW and FILL chunks only: agnos.py writes no bytes for DONT_CARE chunks), the
    `.img.xz` files, `VERSION`. The image has `/VERSION` (`agnos.version`, a hash of its parts) and `abctl` (the
    AGNOS blob) on PATH; `launch_chffrplus.sh` already calls `sudo abctl --set_success` after a good start.
  - `agnos-manifest-check-<patchset>`: openpilot's `agnos.py` installs the manifest to slot b of partition files
    (local HTTP server, fake `abctl`): the stock firmware is skipped, boot and system of slot b equal the images,
    `--set_unbootable 1`, `--set_active 1`, slot a not written.
  - `os-branch-<patchset>` and `deploy-os-<patchset>` (method a): the nix branch with the Nix `agnos.json` and
    `AGNOS_VERSION`; the images go to the release `<version>` of the fork. On NixOS, `.nixpilot/setup.sh` uses the
    system store.
  - `flash-<patchset> <ssh destination>` (method b): serves the manifest from the PC and runs the device's
    `agnos.py --swap` (the same code path as the check).
- Open: run `deploy-os` or `flash` on the device (not done: the boot blocker below stops the image anyway, and
  ABL goes back to the old slot when the new one does not boot).
- Not testable without the device: ABL with the boot.img, the Qualcomm blobs, camerad, the modem, the hardware
  units, the panda (Renode for the STM32H7 firmware is a later option).

For (1):

- Done, tested without a device (2026-12-14): `nix-branch-<patchset>` (the prebuilt device tree, `prebuilt`,
  `launch_openpilot.sh` and `.nixpilot/`: setup.sh, a static aarch64 nix, the runtime store path, the cache URL),
  `deploy-nix-<patchset>` (branch `<patchset>-nix`, the closure to `nixCache`, default `https://<fork>.cachix.org`).
  The store is all of `/data/nix` bind-mounted to `/nix` (not only `/nix/store`: the database and GC roots in
  `/nix/var` must persist too).
- `nix-branch-test-<patchset>`: the same branch from the PC tree on an Ubuntu 24.04 base root (read-only, no
  `/nix`, writable `/data`, sudo) in the sandbox: the launcher makes `/nix`, copies the closure (127 paths) from a
  `file://` cache, `/` stays read-only, `launch_chffrplus.sh` starts manager.py with the Nix Python.
- Open: a Cachix cache (or other) for the fork and its signing key (`.nixpilot/public-key`; without it the copy
  uses `--no-check-sigs`); the first run on the device; the StarPilot patchset. `pkgsAgnos` only if the bind mount
  path fails on the device.

Tests that exist now (`README.md`):

- `model-runner process-test`: openpilot's process replay against upstream CI references (all brands, no diffs).
- `model-runner replay`: the driving and DM models on the demo route, CPU and CUDA, patchset comparison.
- `ui-replay --live`: this build's decisions in the UI on a recorded drive.
- `sim-test-<patchset>`: the comma system (`os/modules/comma-system.nix`) in a NixOS container with the openpilot
  processes as systemd units, CUDA models, check against the recorded drive. Container, so the PC kernel: it does
  not test the device boot.
- Next test step: the same module in an aarch64 VM (Mac, HVF, CPU models) to cover the aarch64 closure.

## VM and container test results (2026-12-14)

All tests run on the PC (x86_64, RTX 3070 Ti on VFIO), without a device.

| Test | What it does | Result |
|---|---|---|
| `agnos-stock-vm-test-<patchset>` | Method (1): stock AGNOS on the 4.9 kernel in QEMU, the nix branch installed as a fork, `launch_openpilot.sh` starts manager.py with the Nix Python | openpilot and StarPilot pass |
| `agnos-ab-vm-test-<patchset>` | Method (2): stock AGNOS on slot a runs openpilot's own `agnos.py --swap` with the Nix `agnos.json`; the host does ABL's work (slot by priority, the kernel of `boot_b`); boot 2 is the NixOS image from `system_b` with the checks of `vm.nix` | openpilot and StarPilot pass |
| `agnos-vm-test-<patchset>` | The NixOS image on the 4.9 kernel (systemd 258; `agnos-vm-test-systemd257-<patchset>`: 257) | passes |
| `mapd-preflight-starpilot` | StarPilot's own launch check of the Nix-built mapd | passes |
| `gpu-vm-test`, `gpu-vm-model-test-<patchset>` | The GPU in a KVM guest (VFIO): nvidia-smi, saxpy, `model-runner bench` | pass; driving 10.0 ms/frame (host 9.2), DM 2.2 ms (host 2.0), the same output errors as the host |
| `sim-test-<patchset>` (host CUDA) | The comma system in a NixOS container on the demo route, CUDA models | passes; modelExecutionTime 12.9 ms, dmExecutionTime 4.0 ms, faceProb 0.941, engaged 1.0, lead dRel 32.6 m (recorded 32.6 m). The same values as the runs above |

Bugs found by these tests (fixed):

- StarPilot: its `PATH` in the launcher; `stat` of LFS files that the tree does not have (mode fallback 444).
- ABL emulation: `abctl --set_active` keeps ACTIVE on both slots and lowers only the old priority, so ABL selects
  by priority. AGNOS's `Image-dtb` is Qualcomm's `UNCOMPRESSED_IMG` (16-byte magic, u32 size, Image, device
  trees): ABL starts the Image.
- The LUN order: one SCSI target for each LUN (the LUNs of one target came in reverse order; abctl uses
  `/dev/sdb`, `sdc`, `sde` and the UFS boot LUN ioctl on the sg node of sdb, emulated in `abctl_vm.py`).
- AGNOS gives every service `MemoryMax=128M` (`service.d/background.conf`) except the app units: the swap unit
  of the test masks it, as comma.service does.
- QEMU `secure=on` adds a secure RAM node with `status = "disabled"`; Linux 4.9 does not read the status and
  used it as RAM (external abort on flash). The DTB has the node removed.
- `mkfs.ext4` takes 1 KiB blocks for small images: the 4096-byte-sector LUNs need `-b 4096`.
- 8 CPUs as the SDM845: StarPilot's UI pins itself to cores 0-2 and 7 without a fallback (EINVAL with 4 CPUs).
- StarPilot starts the updater UI as `python3 -m openpilot.system.ui.updater` (openpilot: the binary).
- GPU guest: a serial getty hangs up ttyS0 (vhangup) and the test output stopped; `nixos-qemu-vm` sets the video
  driver with mkVMOverride (`mkOverride 9`). Host CUDA needs the GSP firmware of the open module
  (`hardware.firmware`) and the driver switch (`gpu-nvidia`, `gpu-vfio`) in the host configuration.
- mapd: built by Nix (`buildGoModule`, static with cgo from `pkgsStatic`, nixpkgs Go); StarPilot's checks of
  the Go version follow the build.

Open (needs the device): ABL and the Qualcomm blobs, camerad, the modem, the panda, the first `deploy-os` or
`flash`, and a binary cache for the fork.
