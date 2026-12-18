# Plan: the suburbazine Linux 7.3.9 mainline stack in nixpilot

This plan adds a third device kernel and a fourth camera path to nixpilot. The source work is the set of open pull
requests by `suburbazine`, which were opened on 2026-12-16 and are not merged:

| PR | Head | Content |
|---|---|---|
| commaai/agnos-builder#779 | `suburbazine/agnos-builder@2285bc91` | Linux v7.3.9 (kernel.org tarball), mici device tree, patches 0001-0008 and 0012-0025, out-of-tree drivers (`cam-comma-sensor`, `panel-dwo-240x536`, `qcom-pmi8998-fg`), `mici_defconfig.fragment`, AGNOS userspace changes (Ubuntu 26.04, Mesa, `rmtfs`/`tqftpserv`/`pd-mapper`) |
| commaai/openpilot#39649 | `suburbazine/openpilot-upstream@8a514e73` | `camera_camss.cc` (V4L2 PIX/GPU/CPU modes), `gpu_isp.{h,cc}` (GLES 3.1 ISP), Venus `v4l_encoder.cc`, `dmabuf_qcom.py`, hardware/sensord/micd/pigeond bring-up |
| commaai/msgq#726 | open | VisionIPC DMA-BUF backend for mainline |
| tinygrad/tinygrad#19877 | open | QCOM backend fixes for the MSM DRM submit path |
| commaai/raylib#43 | open | DRM display fallback for mainline |

The report `~/Downloads/camera_code_efficiency_report.md` describes the same work.

## 1. Findings that constrain the design

1. **This work is not based on vamOS.** It has its own kernel lineage: a different base (v7.3.9, not vamOS 7.2
   rebased on 7.3), its own device tree (`sdm845-comma-mici.dts`, mici only, no tizi), its own patch numbering, and
   its own config. The vamOS patches and the suburbazine patches cannot be mixed.
2. **The CAMSS camera ABI is different from the vamOS CAMSS ABI.** vamOS `0008` (nixpilot `camera = "camss"`)
   exposes `qcom-camss-vfe.h` ioctls for register writes from userspace. Patch `0012` adds no uapi header. Instead,
   `camera_camss.cc` uses private V4L2 controls (`V4L2_CID_QCOM_VFE170_ISP_PRESET`, `V4L2_CID_QCOM_VFE170_LSC`, defined
   locally as `V4L2_CID_USER_BASE` offsets) and the sensor driver `cam-comma-sensor` in place of the vamOS
   `ox03c10`/`os04c10` drivers. The camerad of one path does not work on the kernel of the other path.
3. **camerad selects its backend at build time by header presence.** The PR's `SConscript` builds the Spectra backend
   when `/usr/include/media/cam_req_mgr.h` exists, and it builds `camera_camss.cc` + `gpu_isp.cc` otherwise. nixpilot's
   `vamosKernelHeaders` installs the Spectra headers on purpose, so this build would silently pick Spectra. The headers
   for the new kernel must not contain `cam_req_mgr.h`, or the patchset must patch the selection.
4. **The openpilot userspace also depends on the kernel lineage, not only the camera.** The PR hard-codes mainline
   device names of this DTS (`890000.i2c` for the IMU, `/dev/ttyHS1`, `5000000.gpu` devfreq, `ir:torch`, thermal
   zone names) and the Venus V4L2 encoder. The existing `mainline` patchsets carry dorapilot patches for vamOS that
   overlap (`msgq` DMA-BUF heap, `loggerd` msm_vidc control IDs).
5. **The pinned nixpkgs has `linux_7_3` = 7.3.7.** The PR pins `v7.3.9`. The minor version difference is acceptable:
   build on nixpkgs `linux_7_3`, the same base that the vamOS kernels use, and rebase only patches that fail.
6. **nixpilot already models kernel and camera as two options.** `nixpilot.kernel` (`agnos` | `vamos`) and
   `nixpilot.camera` (`none` | `spectra` | `camss`) live in `os/modules/hardware.nix`. Patchsets set them through
   `deviceKernel` and `osCamera` in `patchsets/default.nix`. The compatibility is implicit today: `camera` is ignored
   on `agnos`, and nothing rejects an invalid pair.

## 2. Decision: separate options with an explicit compatibility table

**Recommendation: keep `nixpilot.kernel` and `nixpilot.camera` as separate options and add one compatibility table
that the NixOS module and `mkPatchset` both check.** Do not merge them into one `kernel+camera` enum.

Reasons:

- **The kernel choice has effects that do not involve the camera.** The kernel selects systemd (`systemd-legacy.nix`),
  firmware handling, the GPU stack (Qualcomm blobs or Mesa), the boot.img DTB, sysfs names, and the VM tests.
  A combined enum would duplicate each of these branches for every camera value.
- **`camera = "none"` is a real test state.** `flake/vms.nix` boots `vamos-none` in the OS matrix. Bring-up of a new
  kernel starts with no camera, and a combined enum would need a `<kernel>-none` value for each kernel.
- **The camera paths are a property of the kernel lineage.** A table `kernel -> allowed cameras` states exactly that.
  It rejects invalid pairs at evaluation time with a readable message, which is the only benefit a combined enum has.
- **The existing code already has this shape.** The change is additive and keeps the current patchsets and outputs.

The table (one file, for example `os/modules/compat.nix`, imported by `hardware.nix` and `patchsets/default.nix`):

```nix
{
  # kernel        = { cameras = allowed camera paths; default = camera when unset; devices = supported boards; }
  agnos           = { cameras = [ "spectra" ];                    default = "spectra"; devices = [ "tizi" "mici" ]; };
  vamos           = { cameras = [ "none" "spectra" "camss" ];     default = "none";    devices = [ "tizi" "mici" ]; };
  agnos-mainline  = { cameras = [ "none" "camss-pix" ];           default = "none";    devices = [ "mici" ]; };
}
```

Enforcement:

- `hardware.nix`: `assertions` that `cfg.camera` is in `compat.${cfg.kernel}.cameras`, and `camera` defaults to
  `compat.${cfg.kernel}.default` through `lib.mkDefault`.
- `patchsets/default.nix` (`mkPatchset`): a Nix `assert` with the same check, so that an invalid patchset fails at
  evaluation before any NixOS system is built.
- `hardware.nix`: an assertion that `cfg.device` is in `compat.${cfg.kernel}.devices` (see "Device option" below).
- Optional cleanup: on `agnos` the camera is the built-in 4.9 Spectra driver. The table makes that explicit as
  `"spectra"`. Today the value is `"none"` and is ignored. This changes no derivation, only the option value and the
  `description` ("camera driver of the vamOS kernel" becomes "camera driver of the device kernel").

### Device option

Add `nixpilot.device`, an enum of the board names that openpilot's `get_device_type()` returns:

```nix
options.nixpilot.device = lib.mkOption {
  type = lib.types.enum [
    "mici" # comma four
    "tizi" # comma 3X
  ];
  default = "mici";
  description = "comma device that the image is built for: mici (comma four) or tizi (comma 3X)";
};
```

- **Values.** Only `mici` and `tizi`. openpilot's hardware code still names `tici` (comma three), but its release
  branches exist only for `tizi` and `mici` (`RELEASE_BRANCHES` in `openpilot/common/version.py`), and vamOS and the
  agnos-builder#779 kernel ship no comma three device tree. Add `tici` later only if a kernel in the table supports it.
- **Default `mici`.** The comma four is the only device that nixpilot has verified on hardware (TODO.md).
- **Effect on the boot image.** Today `os/image/boot-img.nix` appends both `sdm845-comma-mici.dtb` and
  `sdm845-comma-tizi.dtb` for vamOS, and ABL picks one at boot. The option replaces the `vamos` flag with a `dtbs` list
  derived from the device and the kernel: the vamOS kernel appends the DTB of `cfg.device`, and the
  `agnos-mainline` kernel appends `sdm845-comma-mici.dtb`. The AGNOS 4.9 kernel keeps its own `Image-dtb`, which
  already contains the device trees of both boards.
- **Effect on other settings.** Any setting that differs per board (for example the panel, the IMU bus, or the fan)
  can use `cfg.device` in place of a runtime check. Do not move such logic in this change unless a test needs it.
- **Patchsets.** Add `osDevice` to `mkPatchset` (default `"mici"`) next to `deviceKernel` and `osCamera`, and pass it
  through `os/default.nix` as `nixpilot.device = lib.mkDefault osDevice`. A comma 3X image is then either a new
  patchset or an override module in `nixosWith`.
- **Compatibility.** The `devices` column of the table gates the kernels. `agnos-mainline` with `device = "tizi"`
  fails evaluation with a message that this kernel has no comma 3X device tree.

Names to decide (my proposal in parentheses):

- The kernel value: (`"agnos-mainline"`, because the source is the agnos-builder port; alternative `"mainline-739"`).
- The camera value: (`"camss-pix"`, because it is CAMSS with the VFE170 PIX path and must stay distinct from vamOS
  `"camss"`).
- The openpilot patchset: (`mainline-pix`).

## 3. Implementation steps

Each step is one commit that builds on its own. All new files need `git add` before a Nix build.

### Step 1: flake inputs

- Add `agnos-builder-mainline = github:suburbazine/agnos-builder/2285bc916f79b1e670f25c7ac50a7a3d322d851f`
  (`flake = false`) to `flake.nix`.
- Use the source of nixpkgs `linux_7_3` (7.3.7 today), as `vamos.nix` does. No separate kernel source input.

### Step 2: kernel overlay `overlays/kernels/agnos-mainline.nix`

Model it on `overlays/kernels/vamos.nix`, and compose it in `overlays/kernels/default.nix`.

- `agnosMainlineKernelSrc`: `applyPatches` over `final.linux_7_3.src`. The `postPatch` copies
  `kernel/drivers/panel-*.c` to `drivers/gpu/drm/panel/`, `kernel/drivers/cam-*.{c,h}` to `drivers/media/i2c/`,
  `qcom-pmi8998-fg.c` to `drivers/power/supply/`, and `kernel/dts/sdm845-comma-mici.dts` to
  `arch/arm64/boot/dts/qcom/`. The patches are `kernel/patches/*.patch` in file-name order, the same as
  `build_kernel.sh`.
- `agnosMainlineKernelFor camera`: `linuxManualConfig` with a config derivation: `defconfig`, then
  `merge_config.sh` with `mici_defconfig.fragment`, then the NixOS options that `vamosKernelFor` adds (`AUTOFS_FS`,
  `HW_RANDOM_VIRTIO`, `VIRTIO_MMIO`, `VIRTIO_BLK`, `SERIAL_AMBA_PL011_CONSOLE`, `DEVTMPFS`, `CGROUPS`), then
  `olddefconfig`, then a `grep -qx` check of the required options.
  - `camera = "none"`: disable `VIDEO_QCOM_CAMSS` and the comma sensor option from patch `0005`.
  - `camera = "camss-pix"`: require `VIDEO_QCOM_CAMSS=m`, `I2C_QCOM_CCI=y`, `SDM_CAMCC_845`, and the `0005` sensor
    option.
  - Read the real option names from `mici_defconfig.fragment` and `0005` before writing the list.
- `agnosMainlineKernelHeaders`: `makeLinuxHeaders` of `agnosMainlineKernelSrcFor "camss-pix"` **without** the Spectra
  headers (finding 3). This makes the PR's `SConscript` pick `camera_camss.cc` with no patch.
- `agnosMainlineKernelPackagesFor camera`: `linuxPackagesFor` of the kernel.
- Expose `agnos-mainline-kernel` and `agnos-mainline-kernel-camss-pix` in `flake/os.nix`.
- Record in `UPSTREAM.md` every patch that does not apply on the chosen 7.3.x.

### Step 3: options and compatibility table

- Add `os/modules/compat.nix` (section 2).
- `hardware.nix`: extend the `nixpilot.kernel` and `nixpilot.camera` enums, add the assertions, and change the default
  of `camera` to the table default.
- Change the `lib.mkIf (cfg.kernel == "vamos")` block to a predicate `isMainline = cfg.kernel != "agnos"` for the
  settings that hold for any mainline kernel (`firmwareCompression = "none"`, `nixpilot.systemd = "nixpkgs"`,
  `cgroupCpus`, the `kernel != "agnos"` activation branch). Keep a separate `mkIf` per kernel for `kernelPackages`.
- `boot.kernelPackages = pkgs.agnosMainlineKernelPackagesFor cfg.camera` for `agnos-mainline`.
- udev for `camss-pix`: the `dma_heap` rule for the `gpu` group (as Spectra has), and access for `video` to
  `/dev/media*`, `/dev/v4l-subdev*`, and `/dev/video*`.
- Add `nixpilot.device` (section 2, "Device option") and `osDevice` in `mkPatchset`, `flake/pkgs.nix`, and
  `os/default.nix`.
- `os/image/boot-img.nix`: replace `vamos ? false` with a `dtbs` list and a `cmdline` argument. `os/default.nix`
  `bootImgFor` computes both from `nixpilot.kernel` and `nixpilot.device`. The `agnos-mainline` command line comes
  from `build_kernel.sh` of agnos-builder#779; compare it with `vamosCmdline`.

### Step 4: openpilot patchset `mainline-pix`

- Export the PR commits with `scripts/export-patchset patchsets/mainline-pix/openpilot openpilot <repo> <base>..<head>`
  so that the patches are pinned and reviewable. Do not fetch the PR `.diff` URL, because an open PR changes.
- The PR base must be rebased onto the nixpilot `openpilot` pin. Record conflicts.
- msgq: use the patches of msgq#726, not `patchsets/mainline/msgq`. Do not stack both, because both add a DMA-BUF
  backend.
- tinygrad: add tinygrad#19877 as `tinygrad.patches` (models on MSM DRM).
- raylib: check whether nixpilot's `pkgs/raylib.nix` needs raylib#43 for the UI on mainline DRM. vamOS already runs
  the UI, so first check what nixpilot does there.
- `mkPatchset` entry:

  ```nix
  mainline-pix = mkPatchset {
    kind = "platform";
    fork = defaultFork;
    deviceKernel = "agnos-mainline";
    osCamera = "camss-pix";
    openpilot.patches = patchesIn ./mainline-pix/openpilot;
    msgq.patches = patchesIn ./mainline-pix/msgq;
    tinygrad.patches = patchesIn ./mainline-pix/tinygrad;
  };
  ```

- `openpilot/stack.nix`: replace `ps.deviceKernel == "vamos"` with a lookup of the headers per kernel
  (`agnos` -> `agnosKernelHeaders`, `vamos` -> `vamosKernelHeaders`, `agnos-mainline` -> `agnosMainlineKernelHeaders`)
  and set `mainlineKernel = ps.deviceKernel != "agnos"`.
- camerad links `EGL`, `GLESv2`, and `gbm` in this backend. `openpilot/build.nix` must add Mesa (`libgbm`,
  `libGL`/`libglvnd`) to the device build inputs when the camera is `camss-pix`.
- The runtime mode is `CAMSS_MODE` (`auto` | `pix` | `gpu` | `cpu`). Add an option
  `nixpilot.cameraMode` (default `"auto"`) that sets the environment of the openpilot service only when
  `camera = "camss-pix"`, so that the CPU fallback can be selected without a rebuild.

### Step 5: device userspace

agnos-builder#779 changes `boot.sh`, `wifi.sh`, `comma.sh`, `abctl` (UFS BSG), `adbd`, `lte.sh`, `magic.py`, and
the power monitors for mainline. nixpilot takes these scripts from the stock AGNOS release (`os/agnos/comma-userspace.nix`).

- Compare each changed script with what nixpilot already does for `vamos` in `hardware.nix` and `comma-system.nix`.
- Take over only the changes that the vamos path does not already cover. Use the nixpkgs `rmtfs`, `tqftpserv`, and
  `pd-mapper` services, which the vamos path should already use.
- Leave out Ubuntu 26.04 packaging, `agnos-apps` raylib replacement, and `Dockerfile` changes.

### Step 6: tests for every camera pipeline

The goal is that each camera pipeline that nixpilot supports has a build, an evaluation check, and a device test.
The pipelines are the valid rows of the compatibility table, plus the runtime modes of `camss-pix`:

| Kernel | Camera | Runtime mode | ISP | Patchset | Build check | VM boot | Device test |
|---|---|---|---|---|---|---|---|
| `agnos` 4.9 | `spectra` (built in) | - | Spectra IFE + BPS (ICP firmware) | `upstream` | exists | exists | verified |
| `vamos` 7.3 | `none` | - | - | `upstream` (os-matrix) | exists | exists (`vamos-none`) | - |
| `vamos` 7.3 | `spectra` (external module) | - | Spectra IFE + BPS (ICP firmware) | `mainline` | exists | add | open |
| `vamos` 7.3 | `camss` (vamOS 0008) | - | VFE PIX, registers from userspace | `mainline-camss` | exists | add | open |
| `agnos-mainline` 7.3 | `none` | - | - | `upstream` (os-matrix) | add | add | - |
| `agnos-mainline` 7.3 | `camss-pix` | `pix` | VFE170 PIX (road), GPU (driver) | `mainline-pix` | add | add | add |
| `agnos-mainline` 7.3 | `camss-pix` | `gpu` | RDI raw + GLES ISP | `mainline-pix` | same build | - | add |
| `agnos-mainline` 7.3 | `camss-pix` | `cpu` | RDI raw + NEON ISP | `mainline-pix` | same build | - | add |

Generate the matrix from the compatibility table so that a new kernel or camera value adds its rows automatically:

- `flake/vms.nix`: one `os-matrix.<kernel>-<camera>` boot test per valid pair (TCG and KVM). The VM has no camera
  hardware, so the boot test checks that the kernel modules load or are absent as expected, that the udev rules
  apply, and that `camerad` starts and fails only for the missing hardware. The `<kernel>-none` rows need the virtio
  options from step 2.
- `flake/checks.nix`: one evaluation check per invalid pair that expects the assertion to fail, for example
  `{ kernel = "agnos-mainline"; camera = "spectra"; }`, `{ kernel = "vamos"; camera = "camss-pix"; }`, and
  `{ kernel = "agnos-mainline"; device = "tizi"; }`.
- Boot image check per valid kernel and device pair: the boot.img contains exactly the expected DTBs.
- Build checks per camera: the device build of each patchset links the expected backend (`camera_qcom2.o` +
  `spectra.o` for `spectra`, `camera_mainline.o` for `camss`, `camera_camss.o` + `gpu_isp.o` for `camss-pix`).
  This catches finding 3 (header-based backend selection) for every patchset, not only the new one.
- The PR adds `test_gpu_isp_math.py`; run it in the host build checks if it needs no GPU.
- Device test (manual, one script for every pipeline): flash the patchset to the inactive slot with
  `nix run .#flash-<ps> -- comma@<ip>`, then record the same metrics for each row: frames on all three cameras,
  frame drops, ISP latency, `camerad` CPU and GPU use, `modelV2` timing, and SoM power. For `camss-pix`, run the
  test once per `nixpilot.cameraMode` value. Store the results in GOAL.md as one table, so that the pipelines are
  compared on the same device and route. The report's numbers are the targets for `camss-pix`.

### Step 7: documentation

- README: the new kernel, camera path, and patchset rows; the new package outputs.
- GOAL.md: a "Mainline kernel" entry for this lineage next to vamOS.
- UPSTREAM.md: rebase notes and the PR numbers, so that the patches can be dropped when the PRs merge.
- TODO.md: tizi (comma 3X) has no device tree in this lineage.

## 4. Risks and open questions

- **The PRs are open and can change.** Pin the head commits, and re-export when they move. Upstream comma may also
  reject them in favor of vamOS.
- **Only mici is supported by `agnos-mainline`.** `nixpilot.device` and the `devices` column reject tizi for this
  kernel. Images built per device instead of with both DTBs change the vamOS boot image; check that ABL still boots
  a vamOS image with one appended DTB on the comma four.
- **Report numbers are not verified.** The report compares against vamOS line counts and AGNOS measurements from a
  different setup. Treat its performance claims as targets for the device test, not as facts.
- **QCOM models.** `openpilot/qcom-models.nix` compiles models on a device with KGSL. On MSM DRM with tinygrad#19877,
  the compiled `.pkl` files may differ. Check whether the cache key must include the kernel or the tinygrad patch.
- **One camera path or two.** If comma merges a different CAMSS design into vamOS, nixpilot carries three mainline
  camera paths. Re-evaluate after the PRs are reviewed.
