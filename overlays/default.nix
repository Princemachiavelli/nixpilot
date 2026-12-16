# All package changes against nixpkgs. Use the nixpkgs version (also when it is newer) unless there is
# a reason to change it, and write the reason next to the change.
{ agnos-kernel, nixpkgs-systemd257, nixpkgs-systemd258, vamos, vamos-spectra, vamos-camss }:
final: prev:
let
  lib = prev.lib;
  system = prev.stdenv.hostPlatform.system;

  olderSystemd = src: extraPatches: final.callPackage "${src}/pkgs/os-specific/linux/systemd" {
    stdenv = final.stdenv // {
      mkDerivation = f: final.stdenv.mkDerivation (fa: let a = if lib.isFunction f then f fa else f; in a // {
        separateDebugInfo = false;
        # the current kernel headers define EFSBADCRC and EFSCORRUPTED as aliases: the errno table of 257 sets the
        # entry twice (same value)
        env = (a.env or { }) // { NIX_CFLAGS_COMPILE = toString [ (a.env.NIX_CFLAGS_COMPILE or "") "-Wno-error=override-init" ]; };
        # the man pages of 257 do not build with the current lxml; the image has no documentation. The man output
        # stays (NixOS refers to it), empty.
        mesonFlags = map (f: if f == "-Dman=enabled" then "-Dman=disabled" else f) a.mesonFlags;
        # The user units that current NixOS lists (nixos/modules/system/boot/systemd/user.nix) and 257 does not have
        # (258 and newer; that list has no option to skip units): inert units with a false condition.
        postInstall = (a.postInstall or "") + ''
          mkdir -p $man/share/man
          user=$out/example/systemd/user
          mkdir -p $user/portable $user/sockets.target.wants
          # upstreamSystemWants of nixos/modules/system/boot/systemd.nix (no option to skip it)
          mkdir -p $out/example/systemd/system/factory-reset.target.wants
          for u in systemd-ask-password@.service systemd-ask-password.socket systemd-journalctl@.service \
              systemd-journalctl.socket dbus-org.freedesktop.import1.service systemd-importd.service \
              systemd-importd.socket machine.slice machines.target dbus-org.freedesktop.machine1.service \
              systemd-machined.service systemd-machined.socket systemd-nspawn@.service \
              dbus-org.freedesktop.portable1.service systemd-portabled.service systemd-storage-fs@.service \
              systemd-storage-fs.socket systemd-vmspawn@.service; do
            [ -e "$user/$u" ] || printf '[Unit]\nDescription=%s (not in systemd 257)\nConditionPathExists=/systemd-257-has-no-%s\n' "$u" "$u" > "$user/$u"
          done
        '';
        # current NixOS modules read more feature flags (withLogind, ...) from the package than 257 exports: the
        # flags of the current systemd package (the same defaults), then those of 257
        passthru = lib.filterAttrs (n: v: lib.hasPrefix "with" n && lib.isBool v) prev.systemd.passthru // (a.passthru or { });
      } // lib.optionalAttrs (extraPatches != [ ]) { patches = (a.patches or [ ]) ++ extraPatches; }
        # 258: no bash in the closure (a size rule of nixpkgs). The gnupg of current nixpkgs refers to bash; the
        # image has bash
        // lib.optionalAttrs (a ? disallowedRequisites) { disallowedRequisites = [ ]; });
    };
  };
in
{
  # An older systemd for the NixOS image on the AGNOS kernel (Linux 4.9): 258 needs Linux 5.4 (pidfd), 260 needs
  # 5.10 and has no code for older kernels (262 stops at boot on 4.9: no statx mount root). The package of an older
  # NixOS release (with its patches), built with current nixpkgs.
  # separateDebugInfo off: current stdenv needs __structuredAttrs with it and the reference limits (overrideAttrs
  # is too late, the check runs on the first evaluation); the image has no debug outputs.
  systemd257 = olderSystemd nixpkgs-systemd257 [ ];
  # 258 with the pidfd fallback of 257 (258 removed it: without pidfd_open, below Linux 5.4, every process
  # reference fails); statx() without the sync type flags when glibc emulates it (below Linux 4.11, the emulation
  # rejects AT_STATX_DONT_SYNC: PID 1 stopped at "Failed to determine whether /proc is a mount point"); the
  # posix_spawn() fallback of 257 without clone3() (below Linux 5.3: "Failed to spawn executor"); udevadm trigger
  # without the uevent UUID (below Linux 4.13 the kernel ignores the write: no device event); sd-event child
  # sources without pidfds (SIGCHLD and waitid(P_PID): udevd "Failed to create worker object"); SO_BINDTODEVICE
  # without SO_BINDTOIFINDEX (below Linux 5.0: resolved "Failed to listen on UDP socket 127.0.0.53:53").
  # Test: agnos-vm-test-systemd258-<patchset>.
  systemd258 = olderSystemd nixpkgs-systemd258 [
    ./systemd258-pidfd-fallback.patch ./systemd258-statx-fallback.patch ./systemd258-spawn-fallback.patch
    ./systemd258-uevent-uuid-fallback.patch ./systemd258-sd-event-child-fallback.patch
    ./systemd258-bindtoifindex-fallback.patch
  ];
  # the systemd of nixpkgs (262) with the same fallbacks (it has the posix_spawn() one) and the mount root and mount
  # ID from /proc/self/fdinfo (262 takes them only from statx(): Linux 5.8). Test: agnos-vm-test-systemd-current-<patchset>.
  systemdCurrent = prev.systemd.overrideAttrs (o: { patches = (o.patches or [ ]) ++ [ ./systemd262-linux49-fallbacks.patch ]; });


  # newer than nixpkgs (4.3.1): StarPilot's BlueALSA runtime requires 5.0.0 (soloist/bluealsa_runtime.py). Also
  # cross: gdbus-codegen runs on the build platform (glib of buildPackages); systemd is a library, not a build tool
  # (UPSTREAM.md)
  bluez-alsa = prev.bluez-alsa.overrideAttrs (o: {
    version = "5.0.0";
    src = final.fetchFromGitHub {
      owner = "Arkq";
      repo = "bluez-alsa";
      tag = "v5.0.0";
      hash = "sha256-g4HLurGkNSysHXyGArvOrsbOCdLB7uHYLvcWp+HveSI=";
    };
    # 5.0.0 moved the code generator to src/dbus/
    postPatch = "patchShebangs --build src/dbus/dbus-codegen.py";
    nativeBuildInputs = lib.remove final.systemdLibs o.nativeBuildInputs ++ [ final.buildPackages.glib ];
    buildInputs = o.buildInputs ++ [ final.systemdLibs ];
    # 5.0.0 installs the D-Bus interface XML, by default to the interfaces_dir of dbus-1 (/etc)
    configureFlags = o.configureFlags ++ [ "--with-dbus-iface-xml=${placeholder "out"}/share/dbus-1/interfaces" ];
  });

  # cross: the dashboard (web assets, platform-independent) is built with the Node.js of the host platform, so a
  # cross build compiles Node.js for the target. Use the dashboard of the build platform (UPSTREAM.md)
  frp = if prev.stdenv.buildPlatform.canExecute prev.stdenv.hostPlatform then prev.frp else prev.frp.overrideAttrs {
    preBuild = ''
      cp -r ${final.buildPackages.frp.web.frpc} web/frpc/dist
      cp -r ${final.buildPackages.frp.web.frps} web/frps/dist
    '';
  };

  # arm-none-eabi-gcc for the panda firmware, built from source: the nixpkgs package is Arm's prebuilt toolchain.
  # The GCC and binutils of nixpkgs for arm-none-eabi (pkgsCross.arm-embedded, with newlib); newer than Arm's 15.3
  # and comma's 13.2.1. The firmware links with -nostdlib.
  gcc-arm-embedded = final.symlinkJoin {
    name = "arm-none-eabi-gcc-${final.pkgsCross.arm-embedded.buildPackages.gcc.version}";
    paths = with final.pkgsCross.arm-embedded.buildPackages; [ gcc binutils ];
    inherit (final.pkgsCross.arm-embedded.buildPackages.gcc) version;
    meta.mainProgram = "arm-none-eabi-gcc";
  };

  # Renode (the panda emulation, nix/panda-renode) with fixes for the STM32H7 panda firmware (UPSTREAM.md):
  # Cortex-M MSR/MRS keep the APSR GE bits (DSP extension, the CPU self-test checks them); a USB control read ends
  # at a short packet (USB/IP waited for wLength bytes); a SETUP packet drops the unread EP0 IN data of the earlier
  # control transfer; the OTG EP0 stays active after a core soft reset; the OTG
  # IN token interrupt ITTXFE (the panda writes its bulk IN packets on demand); the format arguments of a BDMA log
  # message (an exception stopped the emulation)
  renode = prev.renode.overrideAttrs (o: { patches = (o.patches or [ ]) ++ [ ./renode-fixes.patch ]; });

  # not in nixpkgs: openpilot's JSON library (comma-deps-json11, UPSTREAM.md)
  json11 = final.callPackage ../nix/json11.nix { };

  # uapi headers of the AGNOS kernel (Qualcomm camera, video and ION interfaces) for the device build.
  # Linux 4.9 has no `make headers` target (5.3+), use headers_install.
  agnosKernelHeaders = (final.makeLinuxHeaders { version = "4.9-agnos"; src = agnos-kernel; }).overrideAttrs {
    buildPhase = ''
      make mrproper "''${makeFlags[@]}"
      make headers_install INSTALL_HDR_PATH=$PWD/usr "''${makeFlags[@]}"
    '';
  };

  # The AGNOS kernel (Linux 4.9 with the Qualcomm SDM845 drivers), tici_defconfig as in agnos-builder
  # build_kernel.sh. Same source as agnosKernelHeaders. Also builds Image-dtb (Image with the appended
  # device trees), which goes into the Android boot image for ABL.
  # Plus the devices of QEMU's virt machine (virtio-mmio disk, PL011 serial, PL031 clock), for the 4.9 VM test
  # (nix/agnos/vm.nix): one kernel for the device and the VM. These drivers bind only to their device tree nodes,
  # which the SDM845 device trees do not have.
  agnosKernel = (final.linuxManualConfig {
    version = "4.9.103-agnos";
    modDirVersion = "4.9.103";
    src = agnos-kernel;
    configfile = final.stdenv.mkDerivation {
      name = "agnos-kernel-config";
      src = agnos-kernel;
      depsBuildBuild = [ final.buildPackages.stdenv.cc ];
      nativeBuildInputs = with final.buildPackages; [ bison flex ];
      buildPhase = ''
        make ARCH=arm64 tici_defconfig
        # SCSI_VIRTIO: the disks of the stock AGNOS VM are sd* as UFS (boot.sh finds the partitions there)
        # HW_RANDOM_VIRTIO: 4.9 has no other entropy source in the VM, the random pool is never ready and
        # getrandom() blocks (systemd 258's resolved did not start)
        for o in VIRTIO VIRTIO_MMIO VIRTIO_BLK VIRTIO_CONSOLE SCSI_VIRTIO SERIAL_AMBA_PL011 SERIAL_AMBA_PL011_CONSOLE \
            RTC_DRV_PL031 HW_RANDOM_VIRTIO; do
          bash scripts/config --enable $o
        done
        make ARCH=arm64 olddefconfig
        for o in VIRTIO_MMIO VIRTIO_BLK SCSI_VIRTIO SERIAL_AMBA_PL011_CONSOLE ARM_GIC_V3 ARM_PSCI_FW HW_RANDOM_VIRTIO; do
          grep -qx "CONFIG_$o=y" .config
        done
      '';
      installPhase = "cp .config $out";
    };
    allowImportFromDerivation = true;
  }).overrideAttrs (old: {
    # 4.9 has no scripts_gdb target
    buildFlags = lib.remove "scripts_gdb" old.buildFlags ++ [ "Image-dtb" ];
    # the dtc of 4.9 has no -@ (overlay symbols)
    makeFlags = lib.remove "DTC_FLAGS=-@" old.makeFlags;
    # the nixpkgs randstruct seed patch is for 5.19+, 4.9 has no GCC randstruct plugin
    patches = [ ];
    postPatch = (old.postPatch or "") + ''
      # 4.9 calls /bin/pwd, which is not in the sandbox
      substituteInPlace Makefile --replace-fail /bin/pwd pwd
    '';
    # as build_kernel.sh: the vendor code has many warnings that newer compilers make errors
    env = (old.env or { }) // { KCFLAGS = "-w"; };
    # before the install phase cleans the build tree
    preInstall = (old.preInstall or "") + ''
      mkdir -p $out
      cp $buildRoot/arch/arm64/boot/Image-dtb $out/
    '';
    # nixpkgs joins the per-module certificates of its newer module signing (kmodigest), 4.9 makes none
    postInstall = lib.replaceStrings [ "cat > modules.cer\n" "xargs -d'\\n' rm\n" ] [ "cat > /dev/null || true\n" "xargs -d'\\n' rm -f\n" ]
      old.postInstall;
  });

  # The vamOS kernel (Linux 7.2 for the comma 3X and four, commaai/vamOS) on the nixpkgs 7.3 source (nixpkgs removed
  # 7.2 at its end of life): the vamOS patches and device trees, and its config as its build_kernel.sh makes it
  # (defconfig, then vamos.config: the drivers of the device built in, no initrd). For the NixOS image on mainline
  # Linux (agnos.kernel = "vamos"), with the systemd of nixpkgs. defconfig has the devices of QEMU's virt machine
  # (the VM test, nix/agnos/vm.nix).
  #
  # camera (agnos.camera), the two camera paths of vamOS:
  # - "none": vamOS master, no camera driver.
  # - "spectra": branch liberation-day-7.2 (vamos-spectra): master and the patches 0013, 0019-0033 (panel, shared
  #   GPIO, camcc, Venus encoder, audio), its device trees with sdm845-comma-spectra.dtsi, and the downstream Spectra
  #   driver as an external module (vamosSpectraCamera): the kernel ABI of openpilot's camerad, unchanged.
  # - "camss": branch liberation-day-camerad (vamos-camss, on 6.18): mainline CAMSS with the VFE PIX pipeline and
  #   userspace register control (0008), the OX03C10 and OS04C10 sensor drivers (0009, 0010) and its camera device
  #   tree nodes (vamos-camss.dtsi). camerad needs a V4L2 port for it.
  vamosKernelSrcFor = camera: let
    tree = if camera == "spectra" then vamos-spectra else vamos;
    # rebased on 7.3 (UPSTREAM.md): 0016 (7.3 added a recovery call in the same place), the ASoC patches 0029, 0030,
    # 0033 (7.3 added QUATERNARY_MI2S_RX handling and moved the card parsing code)
    rebased = {
      "0016-" = ./vamos-0016-ath10k-rx-amsdu-linux73.patch;
      "0029-" = ./vamos-0029-ASoC-sdm845-enable-tertiary-mi2s-and-amp-clock-linux73.patch;
      "0030-" = ./vamos-0030-ASoC-qcom-balance-device-tree-node-references-linux73.patch;
      "0033-" = ./vamos-0033-ASoC-sdm845-restrict-soundwire-to-slimbus-linux73.patch;
    };
    patchFor = n: let r = lib.findFirst (k: lib.hasPrefix k n) null (lib.attrNames rebased);
      in if r == null then "${tree}/kernel/patches/${n}" else rebased.${r};
    camssPatch = n: "${vamos-camss}/kernel/patches/${n}";
  in final.applyPatches {
    name = "linux-${final.linux_7_3.version}-vamos${lib.optionalString (camera != "none") "-${camera}"}-src";
    inherit (final.linux_7_3) src;
    patches = map patchFor (lib.sort lib.lessThan (lib.filter (lib.hasSuffix ".patch")
        (lib.attrNames (builtins.readDir "${tree}/kernel/patches"))))
      # 0008 rebased on 7.3: 7.3 has the CAMSS_INIT_BUF_COUNT loop and vfe_bpl_align_pix(), and 17x uses the common
      # vfe_get_output_v2() (the patch changes both)
      ++ lib.optionals (camera == "camss") [
        ./vamos-0008-media-camss-add-VFE-PIX-pipeline-and-userspace-register-control-linux73.patch
        (camssPatch "0009-media-i2c-add-OmniVision-OX03C10-sensor-driver.patch")
        (camssPatch "0010-media-i2c-add-OmniVision-OS04C10-sensor-driver.patch")
      ];
    # the device trees (0001 adds them to the Makefile); the firmware of CONFIG_EXTRA_FIRMWARE (regulatory.db),
    # a path relative to the source tree
    postPatch = ''
      cp ${tree}/kernel/dts/*.dts ${tree}/kernel/dts/*.dtsi arch/arm64/boot/dts/qcom/
      cp -r ${vamos}/kernel/firmware vamos-firmware
      # 7.3 renamed of_drm_get_panel_orientation() (drm_connector.h) to drm_of_get_panel_orientation() (drm_of.h)
      substituteInPlace drivers/gpu/drm/panel/panel-dwo-do0200fat07.c \
        --replace-fail of_drm_get_panel_orientation drm_of_get_panel_orientation \
        --replace-fail '#include <drm/drm_modes.h>' $'#include <drm/drm_modes.h>\n#include <drm/drm_of.h>'
    '' + lib.optionalString (camera == "camss") ''
      cp ${./vamos-camss.dtsi} arch/arm64/boot/dts/qcom/sdm845-comma-camss.dtsi
      chmod u+w arch/arm64/boot/dts/qcom/sdm845-comma-*.dts
      for d in mici tizi; do
        echo '#include "sdm845-comma-camss.dtsi"' >> arch/arm64/boot/dts/qcom/sdm845-comma-$d.dts
      done
    '';
  };
  vamosKernelFor = camera: let
    src = final.vamosKernelSrcFor camera;
    tree = if camera == "spectra" then vamos-spectra else vamos;
    # the options of each camera path (a list of NAME=VALUE), checked after olddefconfig
    cameraConfig = {
      none = [ ];
      # vamos.config of liberation-day-7.2 has the rest (DMA-BUF heaps, no automatic shared GPIO ownership)
      spectra = [ "MEDIA_SUPPORT=m" "VIDEO_DEV=m" "SDM_CAMCC_845=m" "DMABUF_HEAPS_SYSTEM=y" "VIDEO_QCOM_VENUS=m" ];
      # vamos.config of liberation-day-camerad
      camss = [ "MEDIA_SUPPORT=m" "MEDIA_CAMERA_SUPPORT=y" "I2C_QCOM_CCI=y" "SDM_CAMCC_845=y" "VIDEO_QCOM_CAMSS=m"
        "VIDEO_OX03C10=m" "VIDEO_OS04C10=m" ];
    }.${camera};
  in final.linuxManualConfig {
    inherit (final.linux_7_3) version modDirVersion;
    inherit src;
    configfile = final.stdenv.mkDerivation {
      name = "vamos${lib.optionalString (camera != "none") "-${camera}"}-kernel-config";
      inherit src;
      depsBuildBuild = [ final.buildPackages.stdenv.cc ];
      nativeBuildInputs = with final.buildPackages; [ bison flex ];
      buildPhase = ''
        make ARCH=arm64 defconfig
        printf '%s\n' ${lib.escapeShellArgs (map (o: "CONFIG_${o}") cameraConfig)} > camera.config
        KCONFIG_CONFIG=.config bash scripts/kconfig/merge_config.sh -m -y .config ${tree}/kernel/configs/vamos.config camera.config
        echo 'CONFIG_EXTRA_FIRMWARE_DIR="vamos-firmware"' >> .config
        # NixOS and systemd: autofs (systemd's automount units), the entropy of the VM (virtio-rng)
        for o in AUTOFS_FS HW_RANDOM_VIRTIO; do
          bash scripts/config --enable $o
        done
        make ARCH=arm64 olddefconfig
        for o in DRM_MSM=y DRM_PANEL_SAMSUNG_EA8074=y DRM_PANEL_DWO_DO0200FAT07=y SCSI_UFS_QCOM=y ATH10K_SNOC=y \
            EROFS_FS=y VIRTIO_MMIO=y VIRTIO_BLK=y SERIAL_AMBA_PL011_CONSOLE=y HW_RANDOM_VIRTIO=y AUTOFS_FS=y \
            DEVTMPFS=y CGROUPS=y ${lib.concatStringsSep " " cameraConfig}; do
          grep -qx "CONFIG_$o" .config || { echo "missing CONFIG_$o" >&2; exit 1; }
        done
      '' + lib.optionalString (camera == "spectra") ''
        # Spectra arbitrates its shared camera GPIOs itself (0021, README of kernel/spectra-camera)
        ! grep -q '^CONFIG_GPIO_SHARED=y' .config || { echo "CONFIG_GPIO_SHARED must be off for Spectra" >&2; exit 1; }
      '';
      installPhase = "cp .config $out";
    };
    allowImportFromDerivation = true;
  };
  # The uapi headers for openpilot on the vamOS kernel (patchsets with deviceKernel = "vamos"): Linux 7.3 with the
  # CAMSS VFE interface of 0008 (linux/qcom-camss-vfe.h, also as media/qcom-camss-vfe.h for camera_mainline.cc), the
  # DMA-BUF heap of msgq, and the Spectra ABI of the external module (media/cam_*.h, msm_camsensor_sdk.h,
  # msm_media_info.h), which vamOS installs to /usr/include the same way
  vamosKernelHeaders = (final.makeLinuxHeaders { version = "${final.linux_7_3.version}-vamos"; src = final.vamosKernelSrcFor "camss"; }).overrideAttrs (o: {
    installPhase = o.installPhase + ''
      mkdir -p $out/include/media
      cp ${vamos-spectra}/kernel/spectra-camera/uapi/media/*.h $out/include/media/
      cp $out/include/linux/qcom-camss-vfe.h $out/include/media/
    '';
  });
  vamosKernelSrc = final.vamosKernelSrcFor "none";
  vamosKernel = final.vamosKernelFor "none";
  # the kernel packages of each camera path; "spectra" with its external module
  vamosKernelPackagesFor = camera: (final.linuxPackagesFor (final.vamosKernelFor camera)).extend (kfinal: _:
    lib.optionalAttrs (camera == "spectra") {
      spectra-camera = kfinal.callPackage ../nix/agnos/spectra-camera.nix { src = "${vamos-spectra}/kernel/spectra-camera"; };
    });

  pythonPackagesExtensions = prev.pythonPackagesExtensions ++ [
    (pyFinal: pyPrev:
      # openpilot requires Python 3.12 (pycapnp)
      lib.optionalAttrs (pyPrev.python.pythonVersion == "3.12") (
        # comma's native dependencies (comma-deps-* of uv.lock): built by Nix, with the modules of comma's wheels
        # (nix/comma-deps.nix). pyFinal.pkgs: the package set of this Python's platform
        import ../nix/comma-deps.nix { inherit lib; pkgs = pyFinal.pkgs; python = pyFinal; }
        # nanobind, pycapnp, inputs, libdatachannel-py: from source, with the versions of uv.lock
        // import ../nix/python { inherit lib pyFinal pyPrev; pkgs = pyFinal.pkgs; }
        // {
          # nixpkgs scons (setup hook, env.patch: uses the build PATH) as a module of this Python,
          # SConstruct imports numpy and the comma-deps modules
          scons = pyFinal.toPythonModule (final.scons.override { python3Packages = pyFinal; });
        }
      ))
  ];
}
