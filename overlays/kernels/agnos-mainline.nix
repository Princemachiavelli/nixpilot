# The suburbazine Linux 7.3 mainline kernel (commaai/agnos-builder#779) for comma four (mici)
# on nixpkgs Linux 7.3, with selectable camera paths: "none" and "camss-pix" (VFE170 PIX + cam-comma-sensor).
{
  agnos-builder-mainline,
}:
final: prev:
let
  inherit (prev) lib;
in
{
  agnosMainlineKernelSrc = final.applyPatches {
    name = "linux-${final.linux_7_3.version}-agnos-mainline-src";
    inherit (final.linux_7_3) src;
    patches =
      (map (n: "${agnos-builder-mainline}/kernel/patches/${n}") (
        lib.sort lib.lessThan (
          lib.filter (lib.hasSuffix ".patch") (
            lib.attrNames (builtins.readDir "${agnos-builder-mainline}/kernel/patches")
          )
        )
      ))
      ++ [ ./patches/ath-user-regd-linux73.patch ];
    # Board DTS and out-of-tree drivers from agnos-builder#779 (matches build_kernel.sh)
    postPatch = ''
      cp ${agnos-builder-mainline}/kernel/dts/sdm845-comma-mici.dts arch/arm64/boot/dts/qcom/
      cp ${agnos-builder-mainline}/kernel/drivers/panel-*.c drivers/gpu/drm/panel/
      cp ${agnos-builder-mainline}/kernel/drivers/cam-*.c ${agnos-builder-mainline}/kernel/drivers/cam-*.h drivers/media/i2c/
      cp ${agnos-builder-mainline}/kernel/drivers/qcom-pmi8998-fg.c drivers/power/supply/
    '';
  };

  agnosMainlineKernelFor =
    camera:
    let
      src = final.agnosMainlineKernelSrc;
      cameraRequired =
        {
          none = [ ];
          camss-pix = [
            "VIDEO_QCOM_CAMSS=m"
            "I2C_QCOM_CCI=m"
            "SDM_CAMCC_845=y"
            "VIDEO_COMMA_CAM_SENSOR=m"
          ];
        }
        .${camera};
    in
    final.linuxManualConfig {
      inherit (final.linux_7_3) version;
      # mici_defconfig.fragment sets CONFIG_LOCALVERSION="-mici"
      modDirVersion = "${final.linux_7_3.modDirVersion}-mici";
      inherit src;
      configfile = final.stdenv.mkDerivation {
        name = "agnos-mainline${lib.optionalString (camera != "none") "-${camera}"}-kernel-config";
        strictDeps = true;
        inherit src;
        depsBuildBuild = [ final.buildPackages.stdenv.cc ];
        nativeBuildInputs = with final.buildPackages; [
          bison
          flex
        ];
        buildPhase = ''
          make ARCH=arm64 defconfig
          KCONFIG_CONFIG=.config bash scripts/kconfig/merge_config.sh -m -y .config \
            ${agnos-builder-mainline}/kernel/configs/mici_defconfig.fragment
          # NixOS (autofs for systemd automounts), QEMU device VM drivers (virtio + PL011 console),
          # and OpenWrt ath_user_regd so iw reg set US unlocks 5 GHz VHT80 AP mode on WCN3990.
          for o in AUTOFS_FS HW_RANDOM_VIRTIO VIRTIO_MMIO VIRTIO_BLK SERIAL_AMBA_PL011 SERIAL_AMBA_PL011_CONSOLE ATH_USER_REGD; do
            bash scripts/config --enable $o
          done
        ''
        + lib.optionalString (camera == "none") ''
          for o in VIDEO_QCOM_CAMSS VIDEO_COMMA_CAM_SENSOR; do
            bash scripts/config --disable $o
          done
        ''
        + ''
          make ARCH=arm64 olddefconfig
          for o in DRM_MSM=y DRM_PANEL_DWO_240X536=y BATTERY_QCOM_PMI8998_FG=y SCSI_UFS_QCOM=y \
              ATH10K_SNOC=m ATH_USER_REGD=y VIDEO_QCOM_VENUS=m DMABUF_HEAPS_SYSTEM=y EXT4_FS=y \
              VIRTIO_MMIO=y VIRTIO_BLK=y SERIAL_AMBA_PL011_CONSOLE=y \
              HW_RANDOM_VIRTIO=y AUTOFS_FS=y DEVTMPFS=y CGROUPS=y \
              ${lib.concatStringsSep " " cameraRequired}; do
            grep -qx "CONFIG_$o" .config || { echo "missing CONFIG_$o" >&2; exit 1; }
          done
        ''
        + lib.optionalString (camera == "none") ''
          for o in VIDEO_QCOM_CAMSS VIDEO_COMMA_CAM_SENSOR; do
            ! grep -q "^CONFIG_$o=" .config || { echo "CONFIG_$o must be disabled for camera=none" >&2; exit 1; }
          done
        '';
        installPhase = "cp .config $out";
      };
      # Explicit config avoids IFD on configfile (same options nixpkgs generic.nix passes to build.nix)
      config = {
        CONFIG_MODULES = "y";
        CONFIG_FW_LOADER = "y";
        CONFIG_RUST = "n";
      };
    };

  # Uapi headers for openpilot on the agnos-mainline kernel (deviceKernel = "agnos-mainline"):
  # Linux 7.3 headers WITHOUT Spectra's media/cam_req_mgr.h so openpilot#39649 selects camera_camss.cc.
  agnosMainlineKernelHeaders = final.makeLinuxHeaders {
    version = "${final.linux_7_3.version}-agnos-mainline";
    src = final.agnosMainlineKernelSrc;
  };

  agnosMainlineKernel = final.agnosMainlineKernelFor "none";

  agnosMainlineKernelPackagesFor =
    camera: final.linuxPackagesFor (final.agnosMainlineKernelFor camera);
}
