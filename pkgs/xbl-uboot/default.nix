# Mainline U-Boot (qcom_defconfig + CONFIG_EFI_LOADER=y) configured as a drop-in
# replacement for Qualcomm SDM845 XBL_Core (PHDR[11] @ 0x9FC00000, 2 MiB) on comma four (mici).
#
# Boots directly from XBL_SC at 0x9FC00000 (QCOM_BOOT_SOURCE_XBL), arms the SDM845 APSS
# hardware watchdog (APSS_WDT_TMR1, 30s) for automatic boot-counting fallback on hangs,
# initializes UFS via upstream ufs-qcom + phy-qcom-qmp-ufs, exposes the full 3.65 GiB DDR
# memory map (carving out all no-map TZ/HYP/PIL reserved-memory regions as PTE_TYPE_FAULT),
# and launches unmodified upstream \EFI\BOOT\BOOTAA64.EFI (systemd-bootaa64.efi) via
# modern bootstd (`bootflow scan -lb` -> scsi_bootdev -> efi_bootmgr), bypassing ABL entirely.
{
  lib,
  buildUBoot,
  agnos-builder-mainline,
  buildPackages,
  writeText,
  enableDevUsb ? false,
}:
let
  miciUbootDtsi = writeText "sdm845-comma-mici-u-boot.dtsi" ''
    / {
      /* Exact comma four (mici) 4 GiB LPDDR4X range verified from stock ABL /proc/iomem
       * (0x80000000..0x17DFA0000 = 4,161,152 KiB). Required by qcom_parse_memory() when
       * booting directly from XBL_SC (QCOM_BOOT_SOURCE_XBL) without an external FDT. */
      memory@80000000 {
        device_type = "memory";
        reg = <0x00 0x80000000 0x00 0xfdfa0000>;
      };
    };

    /* Match our Linux 7.3.9 reclaimed reserved-memory layout (+54 MiB over stock Android ABL):
     * delete unused downstream camera-mem (5 MiB), disabled SLPI (20 MiB), and full 36 MiB
     * framebuffer (no DisplayDxe splash when U-Boot replaces XBL_Core). */
    &{/reserved-memory} {
      /delete-node/ framebuffer@9d400000;
      /delete-node/ camera-mem@8bf00000;
      /delete-node/ slpi@96700000;
    };

    &slpi_pas {
      /delete-property/ memory-region;
    };

    &mdss {
      /delete-property/ memory-region;
    };
  '';

  commaEnv = writeText "comma-mici.env" ''
    stdin=serial
    stdout=serial
    stderr=serial
    boot_targets=scsi
    bootmeths=efi_mgr efi
    preboot=scsi scan
    bootcmd=bootflow scan -lb
    ${lib.optionalString enableDevUsb ''
      fastboot=fastboot -l $fastboot_addr_r usb 0
    ''}
  '';
in
(buildUBoot {
  defconfig = "qcom_defconfig";

  extraConfig = ''
    CONFIG_TEXT_BASE=0x9fc00000
    CONFIG_DEFAULT_DEVICE_TREE="qcom/sdm845-comma-mici"
    CONFIG_ENV_DEFAULT_ENV_TEXT_FILE="board/qualcomm/comma-mici.env"
    CONFIG_BOOTDELAY=${if enableDevUsb then "1" else "0"}

    # Modern bootstd (bootflow -> scsi_bootdev -> efi_mgr/efi) — drop legacy OS/script loaders
    CONFIG_BOOTSTD=y
    CONFIG_BOOTSTD_FULL=n
    CONFIG_BOOTSTD_DEFAULTS=n
    CONFIG_BOOTSTD_BOOTCOMMAND=y
    CONFIG_BOOTMETH_GLOBAL=y
    CONFIG_BOOTMETH_EFI_BOOTMGR=y
    CONFIG_BOOTMETH_EFILOADER=y
    CONFIG_BOOTMETH_EXTLINUX=n
    CONFIG_BOOTMETH_SCRIPT=n
    CONFIG_BOOTMETH_DISTRO=n
    CONFIG_BOOTMETH_ANDROID=n
    CONFIG_BOOTM_PLAN9=n
    CONFIG_BOOTM_RTEMS=n
    CONFIG_BOOTM_VXWORKS=n
    CONFIG_BOOTEFI_HELLO_COMPILE=n
    CONFIG_BOOTEFI_TESTAPP_COMPILE=n
    CONFIG_FIT=n

    # UEFI + PSCI reset + hardware watchdog (APSS_WDT_TMR1 30s auto-reset on early hang)
    CONFIG_EFI_LOADER=y
    CONFIG_EFI_BOOTMGR=y
    CONFIG_SYSRESET_PSCI=y
    CONFIG_WDT=y
    CONFIG_WDT_QCOM=y
    CONFIG_WATCHDOG_AUTOSTART=y
    CONFIG_WATCHDOG_TIMEOUT_MSECS=30000

    # We flash xbl_a/xbl_b directly from Linux; UEFI capsule updates are unnecessary
    CONFIG_EFI_RUNTIME_UPDATE_CAPSULE=n
    CONFIG_EFI_CAPSULE_ON_DISK=n
    CONFIG_EFI_CAPSULE_FIRMWARE_RAW=n

    # Trim non-SDM845 SoC clock drivers and unused peripherals
    CONFIG_VIDEO=n
    CONFIG_MMC=n
    CONFIG_CMD_MMC=n
    CONFIG_NET=n
    CONFIG_CMD_NET=n
    CONFIG_DM_ETH=n
    CONFIG_DWC_ETH_QOS=n
    CONFIG_PCI=n
    CONFIG_BUTTON=n
    CONFIG_BUTTON_CMD=n
    CONFIG_BUTTON_QCOM_PMIC=n
    CONFIG_BUTTON_KEYBOARD=n
    CONFIG_DM_KEYBOARD=n
    CONFIG_CMD_BMP=n
    CONFIG_CMD_BOOTMENU=n
    CONFIG_CLK_QCOM_APQ8016=n
    CONFIG_CLK_QCOM_APQ8096=n
    CONFIG_CLK_QCOM_MILOS=n
    CONFIG_CLK_QCOM_QCM2290=n
    CONFIG_CLK_QCOM_QCS404=n
    CONFIG_CLK_QCOM_QCS615=n
    CONFIG_CLK_QCOM_QCS8300=n
    CONFIG_CLK_QCOM_SA8775P=n
    CONFIG_CLK_QCOM_SM6115=n
    CONFIG_CLK_QCOM_SM6125=n
    CONFIG_CLK_QCOM_SM6350=n
    CONFIG_CLK_QCOM_SM7150=n
    CONFIG_CLK_QCOM_SM8150=n
    CONFIG_CLK_QCOM_SM8250=n
    CONFIG_CLK_QCOM_SM8550=n
    CONFIG_CLK_QCOM_SM8650=n
    CONFIG_CLK_QCOM_SC7280=n
    CONFIG_CLK_QCOM_X1E80100=n
    ${lib.optionalString (!enableDevUsb) ''
      CONFIG_USB=n
      CONFIG_USB_GADGET=n
      CONFIG_USB_FUNCTION_FASTBOOT=n
      CONFIG_CMD_USB=n
      CONFIG_CMD_USB_MASS_STORAGE=n
      CONFIG_CMD_DFU=n
      CONFIG_DFU=n
      CONFIG_DFU_MMC=n
      CONFIG_DFU_SCSI=n
    ''}
  '';

  filesToInstall = [
    "u-boot.bin"
    "u-boot.dtb"
    "u-boot"
    ".config"
  ];

  postInstall = ''
    mkdir -p $out/bin
    install -m 0755 ${./pack-xbl-uboot.py} $out/bin/pack-xbl-uboot
    sed -i "1s|.*|#!${buildPackages.python3}/bin/python3|" $out/bin/pack-xbl-uboot
  '';

  extraMeta.platforms = [ "aarch64-linux" ];
}).overrideAttrs (old: {
  nativeBuildInputs = (old.nativeBuildInputs or [ ]) ++ [ buildPackages.xxd ];
  postPatch = (old.postPatch or "") + ''
    cp ${agnos-builder-mainline}/kernel/dts/sdm845-comma-mici.dts dts/upstream/src/arm64/qcom/sdm845-comma-mici.dts
    chmod u+w dts/upstream/src/arm64/qcom/sdm845-comma-mici.dts
    cp ${miciUbootDtsi} arch/arm/dts/sdm845-comma-mici-u-boot.dtsi
    cp ${commaEnv} board/qualcomm/comma-mici.env
  '';
})
