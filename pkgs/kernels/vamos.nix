# The vamOS mainline kernel (Linux 7.2 for comma 3X and four, commaai/vamOS) rebased onto nixpkgs Linux 7.3,
# with selectable camera paths: "none", "spectra" (external module), and "camss" (mainline V4L2).
{
  vamos,
  vamos-spectra,
  vamos-camss,
}:
final: prev:
let
  inherit (prev) lib;
in
{
  # camera (nixpilot.camera), the two camera paths of vamOS:
  # - "none": vamOS master, no camera driver.
  # - "spectra": branch liberation-day-7.2 (vamos-spectra): master and the patches 0013, 0019-0033 (panel, shared
  #   GPIO, camcc, Venus encoder, audio), its device trees with sdm845-comma-spectra.dtsi, and the downstream Spectra
  #   driver as an external module (spectra-camera): the kernel ABI of openpilot's camerad, unchanged.
  # - "camss": branch liberation-day-camerad (vamos-camss, on 6.18): mainline CAMSS with the VFE PIX pipeline and
  #   userspace register control (0008), the OX03C10 and OS04C10 sensor drivers (0009, 0010) and its camera device
  #   tree nodes (vamos-camss.dtsi). camerad needs a V4L2 port for it.
  vamosKernelSrcFor =
    camera:
    let
      tree = if camera == "spectra" then vamos-spectra else vamos;
      # rebased on 7.3 (UPSTREAM.md): 0016 (7.3 added a recovery call in the same place), the ASoC patches 0029, 0030,
      # 0033 (7.3 added QUATERNARY_MI2S_RX handling and moved the card parsing code)
      rebased = {
        "0016-" = ./patches/vamos-0016-ath10k-rx-amsdu-linux73.patch;
        "0029-" = ./patches/vamos-0029-ASoC-sdm845-enable-tertiary-mi2s-and-amp-clock-linux73.patch;
        "0030-" = ./patches/vamos-0030-ASoC-qcom-balance-device-tree-node-references-linux73.patch;
        "0033-" = ./patches/vamos-0033-ASoC-sdm845-restrict-soundwire-to-slimbus-linux73.patch;
      };
      patchFor =
        n:
        let
          r = lib.findFirst (k: lib.hasPrefix k n) null (lib.attrNames rebased);
        in
        if r == null then "${tree}/kernel/patches/${n}" else rebased.${r};
      camssPatch = n: "${vamos-camss}/kernel/patches/${n}";
    in
    final.applyPatches {
      name = "linux-${final.linux_7_3.version}-vamos${
        lib.optionalString (camera != "none") "-${camera}"
      }-src";
      inherit (final.linux_7_3) src;
      patches =
        map patchFor (
          lib.sort lib.lessThan (
            lib.filter (lib.hasSuffix ".patch") (lib.attrNames (builtins.readDir "${tree}/kernel/patches"))
          )
        )
        # 7.3 renamed of_drm_get_panel_orientation() (drm_connector.h) to drm_of_get_panel_orientation() (drm_of.h)
        ++ [ ./patches/vamos-panel-dwo-linux73.patch ]
        # 0008 rebased on 7.3: 7.3 has the CAMSS_INIT_BUF_COUNT loop and vfe_bpl_align_pix(), and 17x uses the common
        # vfe_get_output_v2() (the patch changes both)
        ++ lib.optionals (camera == "camss") [
          ./patches/vamos-0008-media-camss-add-VFE-PIX-pipeline-and-userspace-register-control-linux73.patch
          (camssPatch "0009-media-i2c-add-OmniVision-OX03C10-sensor-driver.patch")
          (camssPatch "0010-media-i2c-add-OmniVision-OS04C10-sensor-driver.patch")
        ];
      # the device trees (0001 adds them to the Makefile); the firmware of CONFIG_EXTRA_FIRMWARE (regulatory.db),
      # a path relative to the source tree
      postPatch = ''
        cp ${tree}/kernel/dts/*.dts ${tree}/kernel/dts/*.dtsi arch/arm64/boot/dts/qcom/
        cp -r ${vamos}/kernel/firmware vamos-firmware
      ''
      + lib.optionalString (camera == "camss") ''
        cp ${./patches/vamos-camss.dtsi} arch/arm64/boot/dts/qcom/sdm845-comma-camss.dtsi
        chmod u+w arch/arm64/boot/dts/qcom/sdm845-comma-*.dts
        for d in mici tizi; do
          echo '#include "sdm845-comma-camss.dtsi"' >> arch/arm64/boot/dts/qcom/sdm845-comma-$d.dts
        done
      '';
    };

  vamosKernelFor =
    camera:
    let
      src = final.vamosKernelSrcFor camera;
      tree = if camera == "spectra" then vamos-spectra else vamos;
      # the options of each camera path (a list of NAME=VALUE), checked after olddefconfig
      cameraConfig =
        {
          none = [ ];
          # vamos.config of liberation-day-7.2 has the rest (DMA-BUF heaps, no automatic shared GPIO ownership)
          spectra = [
            "MEDIA_SUPPORT=m"
            "VIDEO_DEV=m"
            "SDM_CAMCC_845=m"
            "DMABUF_HEAPS_SYSTEM=y"
            "VIDEO_QCOM_VENUS=m"
          ];
          # vamos.config of liberation-day-camerad
          camss = [
            "MEDIA_SUPPORT=m"
            "MEDIA_CAMERA_SUPPORT=y"
            "I2C_QCOM_CCI=y"
            "SDM_CAMCC_845=y"
            "VIDEO_QCOM_CAMSS=m"
            "VIDEO_OX03C10=m"
            "VIDEO_OS04C10=m"
          ];
        }
        .${camera};
    in
    final.linuxManualConfig {
      inherit (final.linux_7_3) version modDirVersion;
      inherit src;
      configfile = final.stdenv.mkDerivation {
        name = "vamos${lib.optionalString (camera != "none") "-${camera}"}-kernel-config";
        strictDeps = true;
        inherit src;
        depsBuildBuild = [ final.buildPackages.stdenv.cc ];
        nativeBuildInputs = with final.buildPackages; [
          bison
          flex
        ];
        buildPhase = ''
          make ARCH=arm64 defconfig
          printf '%s\n' ${lib.escapeShellArgs (map (o: "CONFIG_${o}") cameraConfig)} > camera.config
          KCONFIG_CONFIG=.config bash scripts/kconfig/merge_config.sh -m -y .config ${tree}/kernel/configs/vamos.config camera.config
          echo 'CONFIG_EXTRA_FIRMWARE_DIR="vamos-firmware"' >> .config
          # NixOS and systemd: autofs (systemd's automount units), the entropy of the VM (virtio-rng)
          for o in AUTOFS_FS HW_RANDOM_VIRTIO; do
            bash scripts/config --enable $o
          done
        ''
        + lib.optionalString (camera == "none") ''
          # The arm64 defconfig has CAMSS as a module
          bash scripts/config --disable VIDEO_QCOM_CAMSS
        ''
        + ''
          make ARCH=arm64 olddefconfig
          for o in DRM_MSM=y DRM_PANEL_SAMSUNG_EA8074=y DRM_PANEL_DWO_DO0200FAT07=y SCSI_UFS_QCOM=y ATH10K_SNOC=y \
              EROFS_FS=y VIRTIO_MMIO=y VIRTIO_BLK=y SERIAL_AMBA_PL011_CONSOLE=y HW_RANDOM_VIRTIO=y AUTOFS_FS=y \
              DEVTMPFS=y CGROUPS=y ${lib.concatStringsSep " " cameraConfig}; do
            grep -qx "CONFIG_$o" .config || { echo "missing CONFIG_$o" >&2; exit 1; }
          done
        ''
        + lib.optionalString (camera == "none") ''
          ! grep -q '^CONFIG_VIDEO_QCOM_CAMSS=' .config || { echo "CONFIG_VIDEO_QCOM_CAMSS must be off without a camera" >&2; exit 1; }
        ''
        + lib.optionalString (camera == "spectra") ''
          # Spectra arbitrates its shared camera GPIOs itself (0021, README of kernel/spectra-camera)
          ! grep -q '^CONFIG_GPIO_SHARED=y' .config || { echo "CONFIG_GPIO_SHARED must be off for Spectra" >&2; exit 1; }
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

  # The uapi headers for openpilot on the vamOS kernel (patchsets with deviceKernel = "vamos"): Linux 7.3 with the
  # CAMSS VFE interface of 0008 (linux/qcom-camss-vfe.h, also as media/qcom-camss-vfe.h for camera_mainline.cc), the
  # DMA-BUF heap of msgq, and the Spectra ABI of the external module (media/cam_*.h, msm_camsensor_sdk.h,
  # msm_media_info.h), which vamOS installs to /usr/include the same way
  vamosKernelHeaders =
    (final.makeLinuxHeaders {
      version = "${final.linux_7_3.version}-vamos";
      src = final.vamosKernelSrcFor "camss";
    }).overrideAttrs
      (o: {
        installPhase = o.installPhase + ''
          mkdir -p $out/include/media
          cp ${vamos-spectra}/kernel/spectra-camera/uapi/media/*.h $out/include/media/
          cp $out/include/linux/qcom-camss-vfe.h $out/include/media/
        '';
      });

  vamosKernel = final.vamosKernelFor "none";

  # the kernel packages of each camera path; "spectra" with its external module
  vamosKernelPackagesFor =
    camera:
    (final.linuxPackagesFor (final.vamosKernelFor camera)).extend (
      kfinal: _:
      lib.optionalAttrs (camera == "spectra") {
        spectra-camera = kfinal.callPackage ../../os/agnos/spectra-camera.nix {
          src = "${vamos-spectra}/kernel/spectra-camera";
        };
      }
    );
}
