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

  # Fixes from comma's own mainline port (commaai/agnos-builder#700, Linux 7.3.11, not merged). They are not in #779:
  # - 0002: the serial clock runs before the receiver starts (GNSS on ttyHS0 at the first open after a boot)
  # - 0005-0008: ath10k and the modem: restarts and a modem stop do not lose Wi-Fi or stall the SoC
  # - 0012: the MMNOC TBU power domains do not stay on (SoC hang when the display goes off through KMS)
  # - 0016: UFS uses HS-G3 at its highest clock
  # - 0041: one cache pass for each DMA-BUF sync, not one for each attached device
  # - 0044: no deepest CPU idle state while the GPU has power (wake-up latency of modeld)
  # 0043 (modem crash) is ported: patches/ath10k-snoc-survive-modem-crash.patch.
  comma700Rev = "677bb8b9f31123f00a1824e0aee9e46db5452b6e";
  comma700Patches =
    lib.mapAttrsToList
      (
        name: hash:
        final.fetchurl {
          inherit name hash;
          url = "https://raw.githubusercontent.com/adeebshihadeh/agnos-builder/${comma700Rev}/kernel/patches/${name}";
        }
      )
      {
        "0002-serial-qcom-geni-start-the-serial-clock-before-enabl.patch" =
          "sha256-rxOZK/qYxg9LIQAa59SnnG3SLBECGWi3AkXi2s7Yeyc=";
        "0005-wifi-ath10k-initialise-the-HTC-TX-works-before-a-sta.patch" =
          "sha256-CUBvWsc5EsFKgdVHUKGKvjr/t4e5kYr6cobaN1AEegg=";
        "0006-wifi-ath10k-snoc-keep-the-copy-engine-IRQs-balanced-.patch" =
          "sha256-lpLHxm2X6E2UoGxSk39lpPPlkcyTcHq9Vn104U+J9rU=";
        "0007-remoteproc-qcom_q6v5_mss-send-SSR-before-shutdown-be.patch" =
          "sha256-N3BtdhO0Rks1O7BBL8Q7bYJ7hh8S9nO0V4A/HPpYbwM=";
        "0008-wifi-ath10k-snoc-switch-WLAN-off-before-a-graceful-m.patch" =
          "sha256-o4JJzGmO+TwogjDVMmPKfYQbmQLwHJ+5AS1qttOKEp4=";
        "0012-clk-qcom-gcc-sdm845-don-t-keep-the-MMNOC-TBU-GDSCs-o.patch" =
          "sha256-4RtnflK17txeHAVl/2orkYBG7infQdsFxxSFo/F63tg=";
        "0016-scsi-ufs-qcom-allow-HS-G3-at-150-MHz-on-pre-v4-contr.patch" =
          "sha256-xcDXJRyfrfWoDdZ1HY59Y9eNaJ9bRC8hrVuIOIcBb8M=";
        "0041-dma-buf-heaps-system-clean-the-caches-once-per-sync.patch" =
          "sha256-Dwj5GWXpgeN5VeFMFYCOq6ofnIRx+oACTzWJYaeTP/E=";
        "0044-drm-msm-adreno-hold-a-CPU-latency-request-while-the-.patch" =
          "sha256-6/9vRPCVfld8KB67uldJDrvPyTFIn5f3pamzeD8/KjE=";
      };

  # Nix-managed DTS fragment (appended via #include to sdm845-comma-mici.dts):
  # - Enables PMI8998 Type-C dual-role switching on the external USB-C port (a600000.usb)
  # - Preserves Qualcomm's stock 710 MHz Adreno 630 OPP (TURBO_L1 = 416 on gfx.lvl;
  #   `a6xx-gmu-clamp-mx-dep-votes.patch` clamps secondary mx.lvl to TURBO = 384, matching AGNOS 4.9).
  miciUsbOtgDtsi = final.writeText "sdm845-comma-mici-usb-otg.dtsi" ''
    /* Qualcomm ABL looks up `/reserved-memory/splash_region` (not `framebuffer@9d400000`) to
     * patch continuous-splash FB address/size and preserve display handoff across ExitBootServices.
     * Under native UEFI (systemd-boot), shrink splash_region from 36 MiB -> 2 MiB (mici 240x536x4
     * FB is 514 KiB; stock Android ABL overrides this size automatically if booted via boot_a) and
     * reclaim unused downstream camera-mem (5 MiB) + disabled SLPI remoteproc memory (20 MiB). */
    &{/reserved-memory} {
      /delete-node/ framebuffer@9d400000;
      /delete-node/ camera-mem@8bf00000;
      /delete-node/ slpi@96700000;

      splash_region: splash_region@9d400000 {
        reg = <0x0 0x9d400000 0x0 0x200000>;
        no-map;
      };
    };

    &slpi_pas {
      /delete-property/ memory-region;
    };

    &mdss {
      memory-region = <&splash_region>;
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
    "EXT4_USE_FOR_EXT2"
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
    "NFT_FIB"
    "NFT_FIB_IPV4"
    "NFT_FIB_IPV6"
    "QCOM_WDT"
    "WATCHDOG_NOWAYOUT"
    "WATCHDOG_SYSFS"
    "PANIC_ON_OOPS"
    "SOFTLOCKUP_DETECTOR"
    "HARDLOCKUP_DETECTOR"
    "BOOTPARAM_HARDLOCKUP_PANIC"
    "NO_HZ_FULL"
    "EFI"
    "EFI_STUB"
    "RCU_NOCB_CPU"
    "KEXEC"
    "KEXEC_FILE"
    "WLAN_VENDOR_REALTEK"
    "WLAN_VENDOR_MEDIATEK"
  ];

  # Loadable USB Wi-Fi 6 / 6E / 7 modules (=m so 0 bytes added to uncompressed boot Image):
  # - Realtek rtw89 USB: RTL8832CU/8852CU (BrosTrend AXE5400 Wi-Fi 6E), 8852BU, 8852AU, 8851BU, 8922AU
  # - MediaTek mt76 USB: MT7921U (Wi-Fi 6/6E), MT7925U (Wi-Fi 7)
  extraKernelModuleConfig = [
    "RTW89"
    "RTW89_8852CU"
    "RTW89_8852BU"
    "RTW89_8852AU"
    "RTW89_8851BU"
    "RTW89_8922AU"
    "MT76"
    "MT7921U"
    "MT7925U"
  ];

  # Prune unused arm64 defconfig subsystems (PCIe, UEFI, SATA, RAID, MTD/MMC, CROSS_EC, SCMI,
  # PS/2, 8250/legacy UARTs, non-DWC3 USB, non-DPU/10nm DRM_MSM, CAN/DSA/NFC/TV/CoreSight,
  # NUMA, DWARF/KALLSYMS_ALL, fbcon/fbdev, non-QCOM SoCs/NICs/WLAN) to cut uncompressed Image
  # size roughly in half (faster ABL UFS load + fewer synchronous initcalls).
  disableKernelConfig = [
    "DEBUG_INFO"
    "DEBUG_INFO_DWARF_TOOLCHAIN_DEFAULT"
    "DEBUG_INFO_DWARF4"
    "DEBUG_INFO_DWARF5"
    "KALLSYMS_ALL"
    "CPU_FREQ_DEFAULT_GOV_ONDEMAND"
    "CPU_FREQ_DEFAULT_GOV_SCHEDUTIL"
    "NO_HZ_IDLE"
    "FRAMEBUFFER_CONSOLE"
    "FRAMEBUFFER_CONSOLE_ROTATION"
    "DRM_FBDEV_EMULATION"
    "DRM_SIMPLEDRM"
    "DRM_MSM_MDP4"
    "DRM_MSM_MDP5"
    "DRM_MSM_DP"
    "DRM_MSM_HDMI"
    "DRM_MSM_HDMI_HDCP"
    "DRM_MSM_DSI_28NM_PHY"
    "DRM_MSM_DSI_20NM_PHY"
    "DRM_MSM_DSI_28NM_8960_PHY"
    "DRM_MSM_DSI_14NM_PHY"
    "DRM_MSM_DSI_7NM_PHY"
    "PCI"
    "DMI"
    "ATA"
    "MD"
    "MTD"
    "MMC"
    "NUMA"
    "HIBERNATION"
    "PARAVIRT"
    "CRASH_DUMP"
    "ARCH_ASPEED"
    "ARCH_MICROCHIP"
    "SOC_TI"
    "CROSS_EC"
    "CHROME_PLATFORMS"
    "ARM_SCMI_PROTOCOL"
    "ARM_SCPI_PROTOCOL"
    "CORESIGHT"
    "SERIO"
    "INPUT_MOUSE"
    "INPUT_JOYSTICK"
    "INPUT_TABLET"
    "SERIAL_8250"
    "SERIAL_MSM"
    "SERIAL_XILINX_PS_UART"
    "SERIAL_FSL_LPUART"
    "SERIAL_FSL_LINFLEXUART"
    "USB_OHCI_HCD"
    "USB_EHCI_HCD"
    "USB_CHIPIDEA"
    "USB_MUSB_HDRC"
    "USB_DWC2"
    "USB_ISP1760"
    "SPI_CADENCE_QUADSPI"
    "SPI_PL022"
    "SPI_DESIGNWARE"
    "I2C_DESIGNWARE_CORE"
    "I2C_DESIGNWARE_PLATFORM"
    "I2C_RK3X"
    "I2C_MUX"
    "NET_DSA"
    "CAN"
    "NFC"
    "MEDIA_ANALOG_TV_SUPPORT"
    "MEDIA_DIGITAL_TV_SUPPORT"
    "MEDIA_SDR_SUPPORT"
    "MEDIA_RADIO_SUPPORT"
    "MEDIA_TUNER"
    "MEDIA_CEC_SUPPORT"
    "BT_HCIBTUSB"
    "BT_HCIUART_LL"
    "BT_HCIUART_BCM"
    "BT_HCIUART_MRVL"
    "SND_USB"
    "SND_SOC_FSL"
    "SND_SOC_XILINX"
    "SOUND_OSS_CORE"
    "QCOM_HIDMA"
    "QCOM_HIDMA_MGMT"
    "QCOM_EBI2"
    "ARM_SBSA_WATCHDOG"
    "ARM_SP805_WATCHDOG"
    "ARM_SMC_WATCHDOG"
    "GPIO_DWAPB"
    "GPIO_MB86S7X"
    "GPIO_PL061"
    "GPIO_XGENE"
    "GPIO_MAX732X"
    "GPIO_PCA953X"
    "PHYLIB"
    "MDIO_BUS_MUX"
    "USB_BELKIN"
    "USB_ARMLINUX"
    "EXT2_FS"
    "EXT3_FS"
    "XFS_FS"
    "F2FS_FS"
    "CIFS"
    "CEPH_FS"
    "9P_FS"
    "WLAN_VENDOR_ADMTEK"
    "WLAN_VENDOR_ATMEL"
    "WLAN_VENDOR_BROADCOM"
    "WLAN_VENDOR_INTEL"
    "WLAN_VENDOR_INTERSIL"
    "WLAN_VENDOR_MARVELL"
    "WLAN_VENDOR_MICROCHIP"
    "WLAN_VENDOR_MORSEMICRO"
    "WLAN_VENDOR_NXP"
    "WLAN_VENDOR_PURELIFI"
    "WLAN_VENDOR_QUANTENNA"
    "WLAN_VENDOR_RALINK"
    "WLAN_VENDOR_RSI"
    "WLAN_VENDOR_SILABS"
    "WLAN_VENDOR_ST"
    "WLAN_VENDOR_TI"
    "WLAN_VENDOR_ZYDAS"
    "NET_VENDOR_ALIBABA"
    "NET_VENDOR_AMAZON"
    "NET_VENDOR_AMD"
    "NET_VENDOR_AQUANTIA"
    "NET_VENDOR_BROADCOM"
    "NET_VENDOR_CADENCE"
    "NET_VENDOR_CAVIUM"
    "NET_VENDOR_FREESCALE"
    "NET_VENDOR_HISILICON"
    "NET_VENDOR_INTEL"
    "NET_VENDOR_MARVELL"
    "NET_VENDOR_MELLANOX"
    "NET_VENDOR_MICROCHIP"
    "NET_VENDOR_MICROSEMI"
    "NET_VENDOR_NXP"
    "NET_VENDOR_PENSANDO"
    "NET_VENDOR_QUALCOMM"
    "NET_VENDOR_REALTEK"
    "NET_VENDOR_RENESAS"
    "NET_VENDOR_SAMSUNG"
    "NET_VENDOR_SMSC"
    "NET_VENDOR_SOCIONEXT"
    "NET_VENDOR_SOLARFLARE"
    "NET_VENDOR_STMICRO"
    "NET_VENDOR_STMMAC"
    "NET_VENDOR_SYNOPSIS"
    "NET_VENDOR_TI"
    "NET_VENDOR_XILINX"
    "NET_VENDOR_ZTE"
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
        ./patches/drm-msm-sdm845-cont-splash.patch
        ./patches/qcom-sdm845-kexec.patch
        ./patches/qcom-wdt-boot-arm-nowayout.patch
        ./patches/ath10k-qmi-retry-incompatible-state.patch
        ./patches/a6xx-gmu-clamp-mx-dep-votes.patch
        ./patches/fastrpc-sdm845-cap-unsupported.patch
        ./patches/qrtr-lost-hello.patch
        ./patches/interconnect-rpmh-node-race.patch
        ./patches/ufs-reset-after-query-timeout.patch
        ./patches/ufs-scan-before-bandwidth-votes.patch
        ./patches/qcom-scm-reboot-edl.patch
        ./patches/rradc-not-ready-no-data.patch
        ./patches/sdm845-keep-boot-display-clocks.patch
        ./patches/drm-msm-dsi-batch-commands.patch
      ]
      ++ comma700Patches
      # after 0005-0008 of comma700Patches
      ++ [ ./patches/ath10k-snoc-survive-modem-crash.patch ];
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
      ${final.buildPackages.git}/bin/git apply ${./patches/panel-dwo-cont-splash.patch}
      ${final.buildPackages.git}/bin/git apply ${./patches/panel-dwo-gamma-batch.patch}
      ${final.buildPackages.git}/bin/git apply ${./patches/qcom-smbx-system-dfl-wq.patch}
      cp ${agnos-builder-mainline}/kernel/drivers/cam-*.c ${agnos-builder-mainline}/kernel/drivers/cam-*.h drivers/media/i2c/
      chmod u+w drivers/media/i2c/cam-comma-sensor.c
      ${final.buildPackages.git}/bin/git apply ${./patches/cam-comma-sensor-vblank.patch}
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
      features.efiBootStub = true;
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
          for o in ${lib.concatStringsSep " " extraKernelModuleConfig}; do
            bash scripts/config --module $o
          done
          for o in ${lib.concatStringsSep " " disableKernelConfig}; do
            bash scripts/config --disable $o
          done
          # Prune non-SDM845 Qualcomm SoC pinctrl/interconnect/clock drivers and third-party
          # board MFDs/regulators/RTCs/hwmon/panels pulled in by arm64 defconfig + ARCH_QCOM=y.
          for sym in $(
            grep -E '^CONFIG_.*=[ym]$' .config | sed 's/=.*//; s/^CONFIG_//' | grep -E \
              '^(PINCTRL_|INTERCONNECT_QCOM_|CLK_(ELIZA|GLYMUR|HAWI|KAANAPALI|MAILI|NORD|QCM|QCS|SA|SAR|SC|SDM6|SDX|SHIKRA|SM|X1E|MILOS)|IPQ_|MSM_(GCC|MMCC|GPUCC|CAMCC|DISPCC|VIDEOCC)|QCM_|QCS_|SA_|SC_|SM_|X1E_|SDM_(GCC|DISPCC|GPUCC|CAMCC|VIDEOCC|LPASSCC)_6|MFD_|REGULATOR_|RTC_DRV_|SENSORS_|DRM_PANEL_)' \
              | grep -vE '^(PINCTRL_(MSM|SDM845|QCOM_SPMI_PMIC)|INTERCONNECT_QCOM_(BCM_VOTER|RPMH|RPMH_POSSIBLE|SDM845|OSM_L3)|MFD_(CORE|SPMI_PMIC|SYSCON)|REGULATOR_(QCOM_RPMH|QCOM_SPMI|QCOM_REFGEN|FIXED_VOLTAGE|GPIO|USERSPACE_CONSUMER)|RTC_DRV_(PM8XXX|PL031)|DRM_PANEL_(DWO_240X536|BRIDGE|ORIENTATION_QUIRKS))$'
          ); do
            bash scripts/config --disable "$sym"
          done
          bash scripts/config --set-val WATCHDOG_OPEN_TIMEOUT 60
          bash scripts/config --set-val PANIC_TIMEOUT 5
          bash scripts/config --set-val BOOTPARAM_SOFTLOCKUP_PANIC 1
          bash scripts/config --set-val DEFAULT_HUNG_TASK_TIMEOUT 120
          bash scripts/config --set-val BOOTPARAM_HUNG_TASK_PANIC 1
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
          echo "minimal config summary: =y:$(grep -c '=y$' .config) =m:$(grep -c '=m$' .config)"
          for o in DRM_MSM=y DRM_MSM_DPU=y DRM_MSM_DSI=y DRM_MSM_DSI_10NM_PHY=y DRM_PANEL_DWO_240X536=y \
              BATTERY_QCOM_PMI8998_FG=y CHARGER_QCOM_SMB2=y SCSI_UFS_QCOM=y PHY_QCOM_QMP_UFS=y \
              SDM_GCC_845=y SDM_DISPCC_845=y SDM_GPUCC_845=y SDM_VIDEOCC_845=y \
              PINCTRL_SDM845=y PINCTRL_QCOM_SPMI_PMIC=y \
              INTERCONNECT_QCOM_SDM845=y INTERCONNECT_QCOM_OSM_L3=y \
              REGULATOR_QCOM_RPMH=y REGULATOR_QCOM_SPMI=y REGULATOR_QCOM_REFGEN=y REGULATOR_FIXED_VOLTAGE=y \
              MFD_SPMI_PMIC=y SPMI_MSM_PMIC_ARB=y RTC_DRV_PM8XXX=y INPUT_PM8941_PWRKEY=y \
              POWER_RESET_MSM=y POWER_RESET_QCOM_PON=y \
              SERIAL_QCOM_GENI_CONSOLE=y I2C_QCOM_GENI=y SPI_QCOM_GENI=y SPI_SPIDEV=y \
              TOUCHSCREEN_EDT_FT5X06=y LEDS_QCOM_FLASH=y \
              QCOM_TSENS=y QCOM_LMH=y QCOM_LLCC=y QCOM_OCMEM=y KEXEC=y KEXEC_FILE=y ARM_QCOM_CPUFREQ_HW=y \
              QCOM_WDT=y WATCHDOG_NOWAYOUT=y WATCHDOG_HANDLE_BOOT_ENABLED=y WATCHDOG_OPEN_TIMEOUT=60 WATCHDOG_SYSFS=y \
              PANIC_ON_OOPS=y PANIC_TIMEOUT=5 SOFTLOCKUP_DETECTOR=y BOOTPARAM_SOFTLOCKUP_PANIC=1 \
              HARDLOCKUP_DETECTOR=y HARDLOCKUP_DETECTOR_BUDDY=y BOOTPARAM_HARDLOCKUP_PANIC=y \
              DETECT_HUNG_TASK=y DEFAULT_HUNG_TASK_TIMEOUT=120 BOOTPARAM_HUNG_TASK_PANIC=1 \
              NO_HZ_FULL=y RCU_NOCB_CPU=y \
              NFT_FIB=y NFT_FIB_IPV4=y NFT_FIB_IPV6=y \
              QCOM_Q6V5_MSS=m QCOM_Q6V5_PAS=m QCOM_FASTRPC=m SND_SOC_SDM845=m \
              ATH10K_SNOC=m ATH_USER_REGD=y BT_HCIUART_QCA=y \
              RTW89_8852CU=m RTW89_USB=m MT7921U=m MT7925U=m \
              VIDEO_QCOM_VENUS=m DMABUF_HEAPS_SYSTEM=y DMABUF_HEAPS_CMA=y \
              EXT4_FS=y EXT4_USE_FOR_EXT2=y VFAT_FS=y SQUASHFS=y \
              TYPEC=y USB_ROLE_SWITCH=y USB_DWC3_DUAL_ROLE=y USB_DWC3_QCOM=y USB_STORAGE=y \
              PHY_QCOM_QUSB2=y PHY_QCOM_QMP_COMBO=y \
              USB_CONFIGFS_ECM=y USB_CONFIGFS_NCM=y USB_NET_CDC_NCM=y USB_NET_RNDIS_HOST=y \
              USB_RTL8152=y USB_NET_AX88179_178A=y USB_NET_CDCETHER=y USB_WDM=y USB_NET_QMI_WWAN=y \
              CRYPTO_USER_API_HASH=y CRYPTO_USER_API_SKCIPHER=y KEY_DH_OPERATIONS=y PKCS8_PRIVATE_KEY_PARSER=y \
              WIREGUARD=y PSTORE_RAM=y BLK_DEV_THROTTLING=y \
              EROFS_FS=y OVERLAY_FS=y OVERLAY_FS_REDIRECT_DIR=y OVERLAY_FS_METACOPY=y BLK_DEV_LOOP=y \
              SCSI_SCAN_ASYNC=y CPU_FREQ_DEFAULT_GOV_PERFORMANCE=y \
              VIRTIO_MMIO=y VIRTIO_BLK=y SERIAL_AMBA_PL011_CONSOLE=y \
              EFI=y EFI_STUB=y \
              HW_RANDOM_VIRTIO=y AUTOFS_FS=y DEVTMPFS=y CGROUPS=y \
              ${lib.concatStringsSep " " cameraRequired}; do
            grep -qx "CONFIG_$o" .config || { echo "missing CONFIG_$o" >&2; exit 1; }
          done
          for o in PCI FRAMEBUFFER_CONSOLE DRM_FBDEV_EMULATION NUMA ATA MD MTD MMC CROSS_EC SERIAL_8250 DRM_MSM_MDP4 DRM_MSM_MDP5 DRM_MSM_DP DRM_MSM_HDMI PINCTRL_SM8550 INTERCONNECT_QCOM_SM8550 KALLSYMS_ALL; do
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

  # Interactive QEMU VM kernel variant (NOT used on comma four hardware):
  # adds virtio-gpu + virtio-input + fbcon on top of agnos-mainline so the full boot
  # sequence + magic.service + nixpilot-ui can be driven interactively over noVNC.
  agnosMainlineVmKernel =
    let
      base = final.agnosMainlineKernelFor "none";
      src = final.agnosMainlineKernelSrc;
      vmEnable = [
        "DRM_VIRTIO_GPU"
        "VIRTIO_INPUT"
        "DRM_FBDEV_EMULATION"
        "FRAMEBUFFER_CONSOLE"
        "INPUT_TABLET"
        "INPUT_MOUSE"
        "FONT_SUPPORT"
        "FONTS"
        "FONT_8x8"
        "FONT_MINI_4x6"
      ];
    in
    final.linuxManualConfig {
      inherit (final.linux_7_3) version;
      modDirVersion = "${final.linux_7_3.modDirVersion}-mici";
      features.efiBootStub = true;
      inherit src;
      configfile = final.stdenv.mkDerivation {
        name = "agnos-mainline-vm-kernel-config";
        strictDeps = true;
        inherit src;
        depsBuildBuild = [ final.buildPackages.stdenv.cc ];
        nativeBuildInputs = with final.buildPackages; [
          bison
          flex
        ];
        buildPhase = ''
          cp ${base.configfile} .config
          chmod u+w .config
          for o in ${lib.concatStringsSep " " vmEnable}; do
            bash scripts/config --enable $o
          done
          make ARCH=arm64 olddefconfig
          for o in DRM_VIRTIO_GPU=y VIRTIO_INPUT=y DRM_FBDEV_EMULATION=y FRAMEBUFFER_CONSOLE=y; do
            grep -qx "CONFIG_$o" .config || { echo "missing VM CONFIG_$o" >&2; exit 1; }
          done
        '';
        installPhase = "cp .config $out";
      };
      config = {
        CONFIG_MODULES = "y";
        CONFIG_FW_LOADER = "y";
        CONFIG_RUST = "n";
      };
    };

  agnosMainlineKernel = final.agnosMainlineKernelFor "none";

  agnosMainlineKernelPackagesFor =
    camera: final.linuxPackagesFor (final.agnosMainlineKernelFor camera);
}
