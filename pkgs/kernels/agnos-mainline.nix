# The suburbazine Linux 7.3 mainline kernel (commaai/agnos-builder#779) for comma four (mici)
# on nixpkgs Linux 7.3, with selectable camera paths: "none" and "camss-pix" (VFE170 PIX + cam-comma-sensor),
# plus PMI8998 Type-C dual-role OTG support from suburbazine/agnos-builder#1.
{
  agnos-builder-mainline,
}:
final: prev:
let
  inherit (prev) lib;

  # suburbazine/agnos-builder#1 (PMI8998 SMB2 Type-C dual-role OTG + 1500 mA boost soft-start).
  # Fetched by exact commit SHA so we keep agnos-builder-mainline on #779 HEAD (with CAMSS PIX + RDI0).
  otgRev = "f258c8d5e191b0d85e9ff9562abe91aef4c6962c";
  fetchOtgPatch =
    name: hash:
    final.fetchurl {
      inherit name hash;
      url = "https://raw.githubusercontent.com/suburbazine/agnos-builder/${otgRev}/kernel/patches/${name}";
    };

  otgPatches = [
    (fetchOtgPatch "0009-power-supply-qcom-smbx-add-typec-role-switch.patch" "sha256-ngShTryDMk6aieBfcDF9SVpIjMnTDlbepBTdM1mOLrU=")
    (fetchOtgPatch "0010-power-supply-qcom-smbx-respect-sink-power-role.patch" "sha256-fPnCxeUoIfjVXrcfdTWdOrXcw5UwVqf1/OOS0y2/iXg=")
    (fetchOtgPatch "0011-power-supply-qcom-smbx-otg-1000ma-softstart.patch" "sha256-OCcq5FpAjiFuDSrzPklX/BCOwrn7T9kYc3thk8SDYGI=")
  ];

  # Nix-managed DTS fragment (appended via #include to sdm845-comma-mici.dts):
  # - Enables PMI8998 Type-C dual-role switching on the external USB-C port (a600000.usb)
  # - Drops opp-710000000 (RPMH_REGULATOR_LEVEL_TURBO_L1 = 416), which exceeds comma four's
  #   RPMh MX voltage table max (384 = TURBO / 675 MHz) and caused a6xx_gmu_init -EINVAL +
  #   stuck gcc-sdm845/sdm845-gpucc sync_state() pending on 506a000.gmu.
  miciUsbOtgDtsi = final.writeText "sdm845-comma-mici-usb-otg.dtsi" ''
    &gpu_opp_table {
      /delete-node/ opp-710000000;
    };

    &pmi8998_charger {
      interrupts = <0x2 0x13 0x4 IRQ_TYPE_EDGE_BOTH>,
                   <0x2 0x12 0x2 IRQ_TYPE_EDGE_BOTH>,
                   <0x2 0x16 0x1 IRQ_TYPE_EDGE_RISING>,
                   <0x2 0x13 0x6 IRQ_TYPE_EDGE_RISING>,
                   <0x2 0x13 0x7 IRQ_TYPE_EDGE_BOTH>;
      interrupt-names = "usb-plugin",
                        "bat-ov",
                        "wdog-bark",
                        "usbin-icl-change",
                        "type-c-change";

      connector {
        compatible = "usb-c-connector";
        power-role = "dual";
        data-role = "dual";
        try-power-role = "source";

        ports {
          #address-cells = <1>;
          #size-cells = <0>;

          port@0 {
            reg = <0>;

            pmi8998_typec_hs_in: endpoint {
              remote-endpoint = <&usb_1_dwc3_hs>;
            };
          };

          port@1 {
            reg = <1>;

            pmi8998_typec_ss_in: endpoint {
              remote-endpoint = <&usb_1_qmpphy_out>;
            };
          };
        };
      };
    };

    &usb_1_dwc3 {
      dr_mode = "otg";
      usb-role-switch;
      role-switch-default-mode = "peripheral";
    };

    &usb_1_dwc3_hs {
      remote-endpoint = <&pmi8998_typec_hs_in>;
    };

    &usb_1_qmpphy_out {
      remote-endpoint = <&pmi8998_typec_ss_in>;
    };
  '';

  # Minimal 81 KiB Adreno 630 firmware tree built into the kernel via CONFIG_EXTRA_FIRMWARE so
  # built-in CONFIG_DRM_MSM=y loads a630_sqe.fw, a630_gmu.bin, and a630_zap.* at t=0.8s before
  # rootfs mounts (eliminates all early drm/msm -2 firmware load errors).
  adrenoBuiltinFirmware = final.buildPackages.runCommand "adreno-a630-builtin-fw" { } ''
    mkdir -p $out/qcom
    cp -aL ${final.buildPackages.linux-firmware}/lib/firmware/qcom/a630_sqe.fw $out/qcom/
    cp -aL ${final.buildPackages.linux-firmware}/lib/firmware/qcom/a630_gmu.bin $out/qcom/
    cp -aL ${agnos-builder-mainline}/userspace/root/usr/lib/firmware/a630_zap.{mdt,b00,b01,b02} $out/
  '';

  # Nix-managed kernel config additions on top of mici_defconfig.fragment:
  # - NixOS / QEMU device VM drivers (autofs, virtio, PL011)
  # - OpenWrt ath_user_regd (5 GHz VHT80 AP on WCN3990)
  # - Dual-role USB-C OTG, host USB tethering/Ethernet/storage, and WireGuard (suburbazine/agnos-builder#1)
  extraKernelConfig = [
    "AUTOFS_FS"
    "HW_RANDOM_VIRTIO"
    "VIRTIO_MMIO"
    "VIRTIO_BLK"
    "SERIAL_AMBA_PL011"
    "SERIAL_AMBA_PL011_CONSOLE"
    "ATH_USER_REGD"
    "USB_ROLE_SWITCH"
    "USB_STORAGE"
    "USB_NET_CDC_NCM"
    "USB_NET_RNDIS_HOST"
    "USB_RTL8152"
    "USB_NET_AX88179_178A"
    "USB_WDM"
    "USB_NET_QMI_WWAN"
    "CRYPTO_USER_API_HASH"
    "CRYPTO_USER_API_SKCIPHER"
    "KEY_DH_OPERATIONS"
    "PKCS8_PRIVATE_KEY_PARSER"
    "WIREGUARD"
    "EROFS_FS"
    "OVERLAY_FS_REDIRECT_DIR"
    "OVERLAY_FS_METACOPY"
    "SCSI_SCAN_ASYNC"
    "BLK_DEV_THROTTLING"
    "DEBUG_INFO_NONE"
    "CPU_FREQ_DEFAULT_GOV_PERFORMANCE"
  ];

  # Prune unused arm64 defconfig subsystems (PCIe, UEFI, SATA, RAID, NUMA, DWARF debug info,
  # fbcon/fbdev emulation, non-QCOM SoCs/NICs/WLAN) to shrink Image.gz (faster ABL gunzip)
  # and eliminate synchronous pre-mount_root() fbcon + unused initcall overhead.
  disableKernelConfig = [
    "DEBUG_INFO"
    "DEBUG_INFO_DWARF_TOOLCHAIN_DEFAULT"
    "DEBUG_INFO_DWARF4"
    "DEBUG_INFO_DWARF5"
    "CPU_FREQ_DEFAULT_GOV_ONDEMAND"
    "CPU_FREQ_DEFAULT_GOV_SCHEDUTIL"
    "FRAMEBUFFER_CONSOLE"
    "FRAMEBUFFER_CONSOLE_ROTATION"
    "DRM_FBDEV_EMULATION"
    "DRM_SIMPLEDRM"
    "PCI"
    "EFI"
    "DMI"
    "ATA"
    "MD"
    "NUMA"
    "HIBERNATION"
    "PARAVIRT"
    "KEXEC"
    "KEXEC_FILE"
    "CRASH_DUMP"
    "ARCH_ASPEED"
    "ARCH_MICROCHIP"
    "USB_OHCI_HCD"
    "USB_EHCI_HCD"
    "WLAN_VENDOR_INTEL"
    "WLAN_VENDOR_BROADCOM"
    "WLAN_VENDOR_MEDIATEK"
    "WLAN_VENDOR_REALTEK"
    "WLAN_VENDOR_MARVELL"
    "NET_VENDOR_INTEL"
    "NET_VENDOR_BROADCOM"
    "NET_VENDOR_MELLANOX"
    "NET_VENDOR_MARVELL"
    "NET_VENDOR_REALTEK"
    "NET_VENDOR_STMMAC"
    "NET_VENDOR_CADENCE"
    "NET_VENDOR_SYNOPSYS"
    "NET_VENDOR_FREESCALE"
    "NET_VENDOR_TI"
    "NET_VENDOR_HISILICON"
    "NET_VENDOR_RENESAS"
    "NET_VENDOR_SAMSUNG"
    "NET_VENDOR_AMAZON"
    "NET_VENDOR_AMD"
    "NET_VENDOR_AQUANTIA"
    "NET_VENDOR_CAVIUM"
    "NET_VENDOR_SOLARFLARE"
    "NET_VENDOR_MICROCHIP"
    "NET_VENDOR_NXP"
    "NET_VENDOR_SOCIONEXT"
    "NET_VENDOR_XILINX"
  ];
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
      ++ otgPatches
      ++ [
        ./patches/qcom-smbx-typec-force-sink.patch
        ./patches/ath-user-regd-linux73.patch
      ];
    # Board DTS and out-of-tree drivers from agnos-builder#779 (matches build_kernel.sh),
    # plus Nix-managed USB-C dual-role OTG DTS fragment.
    postPatch = ''
      cp ${agnos-builder-mainline}/kernel/dts/sdm845-comma-mici.dts arch/arm64/boot/dts/qcom/
      cp ${miciUsbOtgDtsi} arch/arm64/boot/dts/qcom/sdm845-comma-mici-usb-otg.dtsi
      chmod u+w arch/arm64/boot/dts/qcom/sdm845-comma-mici.dts
      echo '#include "sdm845-comma-mici-usb-otg.dtsi"' >> arch/arm64/boot/dts/qcom/sdm845-comma-mici.dts
      cp ${agnos-builder-mainline}/kernel/drivers/panel-*.c drivers/gpu/drm/panel/
      chmod u+w drivers/gpu/drm/panel/panel-dwo-240x536.c drivers/power/supply/qcom_smbx.c
      # Use `git apply` (strict hunk-count & zero-fuzz validation) so malformed patches always fail hard.
      ${final.buildPackages.git}/bin/git apply ${./patches/panel-dwo-max-brightness-percent.patch}
      ${final.buildPackages.git}/bin/git apply ${./patches/qcom-smbx-system-dfl-wq.patch}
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
          for o in ${lib.concatStringsSep " " extraKernelConfig}; do
            bash scripts/config --enable $o
          done
          for o in ${lib.concatStringsSep " " disableKernelConfig}; do
            bash scripts/config --disable $o
          done
          bash scripts/config --set-str EXTRA_FIRMWARE "qcom/a630_sqe.fw qcom/a630_gmu.bin a630_zap.mdt a630_zap.b00 a630_zap.b01 a630_zap.b02"
          bash scripts/config --set-str EXTRA_FIRMWARE_DIR "${adrenoBuiltinFirmware}"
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
              TYPEC=y USB_ROLE_SWITCH=y USB_DWC3_DUAL_ROLE=y USB_STORAGE=y \
              USB_CONFIGFS_ECM=y USB_CONFIGFS_NCM=y USB_NET_CDC_NCM=y USB_NET_RNDIS_HOST=y \
              USB_RTL8152=y USB_NET_AX88179_178A=y USB_NET_CDCETHER=y USB_WDM=y USB_NET_QMI_WWAN=y \
              CRYPTO_USER_API_HASH=y CRYPTO_USER_API_SKCIPHER=y KEY_DH_OPERATIONS=y PKCS8_PRIVATE_KEY_PARSER=y \
              CHARGER_QCOM_SMB2=y WIREGUARD=y \
              EROFS_FS=y OVERLAY_FS=y OVERLAY_FS_REDIRECT_DIR=y OVERLAY_FS_METACOPY=y BLK_DEV_LOOP=y \
              SCSI_SCAN_ASYNC=y CPU_FREQ_DEFAULT_GOV_PERFORMANCE=y \
              VIRTIO_MMIO=y VIRTIO_BLK=y SERIAL_AMBA_PL011_CONSOLE=y \
              HW_RANDOM_VIRTIO=y AUTOFS_FS=y DEVTMPFS=y CGROUPS=y \
              ${lib.concatStringsSep " " cameraRequired}; do
            grep -qx "CONFIG_$o" .config || { echo "missing CONFIG_$o" >&2; exit 1; }
          done
          for o in PCI EFI FRAMEBUFFER_CONSOLE DRM_FBDEV_EMULATION NUMA ATA MD; do
            ! grep -q "^CONFIG_$o=" .config || { echo "CONFIG_$o must be disabled" >&2; exit 1; }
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
