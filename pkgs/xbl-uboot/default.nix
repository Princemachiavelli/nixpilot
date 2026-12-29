# Mainline U-Boot (qcom_defconfig + CONFIG_EFI_LOADER=y) configured as a drop-in
# replacement for Qualcomm SDM845 XBL_Core (PHDR[11] @ 0x9FC00000, 2 MiB) on comma four (mici).
#
# Boots directly from XBL_SC at 0x9FC00000 (QCOM_BOOT_SOURCE_XBL), arms the SDM845 APSS
# hardware watchdog (APSS_WDT_TMR1, 30s) for automatic boot-counting fallback on hangs,
# initializes UFS via upstream ufs-qcom + phy-qcom-qmp-ufs, exposes the full 3.65 GiB DDR
# memory map (carving out all no-map TZ/HYP/PIL reserved-memory regions as PTE_TYPE_FAULT),
# and launches unmodified upstream \EFI\BOOT\BOOTAA64.EFI (systemd-bootaa64.efi) via
# `bootefi bootmgr`, bypassing ABL entirely. `ubguard` (ubdiag.c) runs first and restores the
# fallback xbl_b image from the ESP after repeated failed boots. See uboot.md.
{
  lib,
  buildUBoot,
  agnos-builder-mainline,
  buildPackages,
  writeText,
  enableDevUsb ? false,
  enableDebugVideo ? false,
  enableUsbConsole ? false,
  enableRamdumpLog ? false,
  # USB mass storage of the ESP on request: create /UBUMS on the ESP and reset
  enableUsbRecovery ? true,
  # Show the image of the splash partition from U-Boot (dwosplash.c)
  enableSplash ? false,
  # Test only: hang once in the early start, to prove that the watchdog recovers it
  enableEarlyHangTest ? false,
}:
let
  # The production build updates itself from the ESP. The debug builds do not.
  enableCapsule = !(enableDevUsb || enableDebugVideo || enableUsbConsole || enableRamdumpLog);
  miciUbootDtsi = writeText "sdm845-comma-mici-u-boot.dtsi" ''
    / {
      /* Exact comma four (mici) 4 GiB LPDDR4X range verified from stock ABL /proc/iomem
       * (0x80000000..0x17DFA0000 = 4,161,152 KiB). Required by qcom_parse_memory() when
       * booting directly from XBL_SC (QCOM_BOOT_SOURCE_XBL) without an external FDT. */
      memory@80000000 {
        device_type = "memory";
        reg = <0x00 0x80000000 0x00 0xfdfa0000>;
      };

      /* comma four has no external UART; under direct XBL_SC -> U-Boot (without XBL_Core
       * ClockDxe/SerialDxe), QUPv3 wrapper1 AHB clock & qupfw are uninitialized so reading
       * 0xA84000 inside serial_msm_geni hangs/fails before wdt_init. Use nulldev-serial. */
      nulldev_serial: serial-null {
        compatible = "nulldev-serial";
        bootph-all;
      };

      chosen {
        stdout-path = &nulldev_serial;
        ${lib.optionalString enableDebugVideo ''
          #address-cells = <2>;
          #size-cells = <2>;
          ranges;

          framebuffer@9d400000 {
            compatible = "simple-framebuffer";
            reg = <0x0 0x9d400000 0x0 0x00200000>;
            width = <240>;
            height = <536>;
            stride = <960>;
            format = "a8r8g8b8";
            rot = <3>;
          };
        ''}
      };
    };

    /* Match our Linux 7.3.9 reclaimed reserved-memory layout (+54 MiB over stock Android ABL):
     * delete unused downstream camera-mem (5 MiB), disabled SLPI (20 MiB), and (in headless
     * XBL_Core mode) the full 36 MiB framebuffer (no DisplayDxe splash). */
    &{/reserved-memory} {
      ${
        if enableDebugVideo || enableSplash then
          ''
            framebuffer@9d400000 {
              reg = <0x00 0x9d400000 0x00 0x00200000>;
            };
          ''
        else
          ''
            /delete-node/ framebuffer@9d400000;
          ''
      }
      /delete-node/ camera-mem@8bf00000;
      /delete-node/ slpi@96700000;
    };

    &slpi_pas {
      /delete-property/ memory-region;
    };
    ${lib.optionalString enableUsbRecovery ''

      /* USB 2 only: this U-Boot has no driver for the USB 3 PHY, and without it the controller does
       * not start. Linux has its own device tree. */
      &usb_1 {
        qcom,select-utmi-as-pipe-clk;
      };
      &usb_1_dwc3 {
        maximum-speed = "high-speed";
        phys = <&usb_1_hsphy>;
        phy-names = "usb2-phy";
      };
    ''}
    ${lib.optionalString (!enableDebugVideo) ''

      &mdss {
        /delete-property/ memory-region;
      };
    ''}
  '';

  # Board setup that stock XBL_Core does and Linux does not repeat:
  # - PM8998 GPIO10 and GPIO13 (3.3 V enables for touch and panel): output drive strength
  #   "low" (DIG_OUT_CTL = 1). The reset value is "no", so the pins are not driven, and
  #   Linux keeps the value that it finds.
  # - PM8998 LDO28 at 3.3 V (touchscreen supply). The Linux device tree does not describe it.
  # - QUPv3 serial engine firmware.
  boardPrep = "pmic dev pmic@0 && pmic write 0xc945 1 && pmic write 0xcc45 1; rpmhvote ldoa28 3300; qupfw";

  # Remove the flag first: a power cycle always goes back to a normal boot. An eject on the host ends
  # `ums`. The three rails supply the USB 2 PHY. Stock XBL_Core turns them on.
  usbRecovery = "if test -e scsi 0:b /UBUMS && fatrm scsi 0:b /UBUMS; then rpmhvote ldoa1 880; rpmhvote ldoa12 1800; rpmhvote ldoa24 3075; ums 0 scsi 0:b; reset; fi; ";

  commaEnv = writeText "comma-mici.env" ''
    stdin=${if enableUsbConsole then "usbacm" else "serial"}
    stdout=${
      if enableUsbConsole then
        "serial,usbacm"
      else if enableDebugVideo then
        "serial,vidconsole"
      else
        "serial"
    }
    stderr=${
      if enableUsbConsole then
        "serial,usbacm"
      else if enableDebugVideo then
        "serial,vidconsole"
      else
        "serial"
    }
    bootmeths=efi_mgr efi
    preboot=${
      if (enableDebugVideo || enableUsbConsole) then "" else "ubstamp init; scsi scan; ubstamp ufs"
    }
    bootcmd=${
      if enableUsbConsole then
        ''echo "=== U-Boot XBL USB-ACM console ready ==="; scsi scan; scsi info; ls scsi 0:b /EFI/BOOT; bootflow scan -le; echo "=== Interactive USB-ACM shell ready ==="''
      else if enableDebugVideo then
        ''scsi scan; scsi info; ls scsi 0:b /EFI/BOOT; bootflow scan -le; bootflow scan -lb; echo "=== TRYING bootefi bootmgr ==="; bootefi bootmgr; echo "=== ALL FAILED - reset in 15s ==="; sleep 15; reset''
      else if enableRamdumpLog then
        "ubdiag; ubstamp guard; ${boardPrep}; ubstamp board; fatwrite scsi 0:b 0x80001000 /UB_QUP.LOG 0x4000; bootefi bootmgr; fatwrite scsi 0:b 0x80001000 /UBOOT_FAIL.LOG 0x4000; reset"
      else
        "ubguard; ubstamp guard; ${lib.optionalString enableUsbRecovery usbRecovery}${boardPrep}; ubstamp board; ${lib.optionalString enableSplash "dwosplash slot_a; "}${lib.optionalString enableCapsule "ubcap; "}bootefi bootmgr; reset"
    }
    ${lib.optionalString (enableDevUsb || enableUsbConsole) ''
      fastboot=fastboot -l $fastboot_addr_r usb 0
    ''}
  '';
in
(buildUBoot {
  defconfig = "qcom_defconfig";

  extraConfig = ''
    CONFIG_TEXT_BASE=0x9fc00000
    # Keep initial SP strictly inside the 2 MiB PHDR[11] window (0x9FC00000..0x9FE00000)
    CONFIG_SYS_INIT_SP_BSS_OFFSET=0x100000
    CONFIG_DEFAULT_DEVICE_TREE="qcom/sdm845-comma-mici"
    CONFIG_ENV_DEFAULT_ENV_TEXT_FILE="board/qualcomm/comma-mici.env"
    # CRITICAL: BOOTDELAY=-2 skips abortboot()/tstc() completely. With BOOTDELAY=0,
    # floating noise on comma4's unconnected UART0 RX pin trips tstc() and aborts autoboot
    # into the interactive CLI prompt forever!
    CONFIG_BOOTDELAY=${if enableDevUsb then "1" else "-2"}

    # Note: ARCH_SNAPDRAGON hard-selects SAVE_PREV_BL_FDT_ADDR in arch/arm/Kconfig,
    # so we patch arch/arm/lib/save_prev_bl_data.c in postPatch to make save_boot_params()
    # a naked stack-free asm stub (XBL_SC jumps to 0x9FC00000 with SP=0!).
    CONFIG_SAVE_PREV_BL_INITRAMFS_START_ADDR=n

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
    # ft_system_setup() in ubstamp.c adds the boot timestamps to the device tree
    CONFIG_OF_SYSTEM_SETUP=y
    CONFIG_SYSRESET_PSCI=y
    CONFIG_WDT=y
    CONFIG_WDT_QCOM=y
    CONFIG_WATCHDOG_AUTOSTART=y
    # A crash waits for the watchdog. A watchdog bite keeps the failure counts in DDR (ubdiag.c),
    # a direct reset can lose them.
    CONFIG_PANIC_HANG=y
    CONFIG_WATCHDOG_TIMEOUT_MSECS=${if enableRamdumpLog then "15000" else "30000"}

    # Firmware updates: NixOS puts a capsule on the ESP, U-Boot writes it to xbl_b (image.nix).
    # Linux cannot set OsIndications, so the file alone starts the update.
    CONFIG_EFI_RUNTIME_UPDATE_CAPSULE=n
    ${
      if enableCapsule then
        ''
          CONFIG_EFI_CAPSULE_ON_DISK=y
          CONFIG_EFI_IGNORE_OSINDICATIONS=y
          CONFIG_EFI_CAPSULE_FIRMWARE_RAW=y
        ''
      else
        ''
          CONFIG_EFI_CAPSULE_ON_DISK=n
          CONFIG_EFI_CAPSULE_FIRMWARE_RAW=n
        ''
    }

    # Trim non-SDM845 SoC clock drivers and unused peripherals
    # Replace Qualcomm GENI UART with nulldev-serial (zero MMIO on unclocked QUPv3 when
    # booting directly from XBL_SC, zero floating UART0 RX noise, smaller & faster).
    CONFIG_REQUIRE_SERIAL_CONSOLE=n
    CONFIG_NULLDEV_SERIAL=y
    CONFIG_MSM_GENI_SERIAL=n
    CONFIG_MSM_SERIAL=n
    CONFIG_QCOM_GENI=n
    CONFIG_CMD_PMIC=y
    CONFIG_SYS_I2C_GENI=n
    ${
      if enableDebugVideo then
        ''
          CONFIG_VIDEO=y
          CONFIG_VIDEO_SIMPLE=y
          CONFIG_CONSOLE_ROTATION=y
          CONFIG_VIDEO_DAMAGE=n
          CONFIG_NO_FB_CLEAR=n
          CONFIG_VIDEO_SYNC_MS=0
          CONFIG_VIDEO_LOGO=n
          CONFIG_VIDEO_FONT_16X32=n
          CONFIG_VIDEO_FONT_8X16=y
          CONFIG_CMD_SLEEP=y
        ''
      else
        ''
          CONFIG_VIDEO=n
        ''
    }
    ${lib.optionalString enableSplash ''
      # The hypervisor emulates the global registers of the APPS SMMU. It cannot decode a load or
      # store with writeback, and the compiler can use one for a plain readl().
      CONFIG_KVM_VIRT_INS=y
    ''}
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
    ${lib.optionalString enableUsbConsole ''
      CONFIG_USB_FUNCTION_ACM=y
      CONFIG_CONSOLE_MUX=y
      CONFIG_PRE_CONSOLE_BUFFER=y
      CONFIG_PRE_CON_BUF_SZ=4096
      CONFIG_PRE_CON_BUF_ADDR=0x82000000
      CONFIG_CMD_DM=y
      CONFIG_CMD_REGULATOR=y
      CONFIG_CMD_CLK=y
    ''}
    ${lib.optionalString (!enableDevUsb && !enableUsbConsole) ''
      ${lib.optionalString (!enableUsbRecovery) ''
        CONFIG_USB=n
        CONFIG_USB_GADGET=n
        CONFIG_CMD_USB_MASS_STORAGE=n
      ''}
      CONFIG_USB_FUNCTION_FASTBOOT=n
      CONFIG_CMD_USB=n
      CONFIG_CMD_DFU=n
      CONFIG_DFU_MMC=n
      CONFIG_DFU=${if enableCapsule then "y" else "n"}
      CONFIG_DFU_SCSI=${if enableCapsule then "y" else "n"}
    ''}
  '';

  filesToInstall = [
    "u-boot.bin"
    "u-boot.dtb"
    "u-boot"
    ".config"
  ];

  postInstall = ''
    # Guard against GCC emitting a stack prologue in save_boot_params() before _main sets SP
    if aarch64-unknown-linux-gnu-objdump -d $out/u-boot | awk '/<save_boot_params>:/,/^$/' | grep -q '\[sp'; then
      echo "ERROR: save_boot_params touches SP before _main initializes the stack!" >&2
      aarch64-unknown-linux-gnu-objdump -d $out/u-boot | awk '/<save_boot_params>:/,/^$/' >&2
      exit 1
    fi
    mkdir -p $out/bin
    install -m 0755 ${./pack-xbl-uboot.py} $out/bin/pack-xbl-uboot
    sed -i "1s|.*|#!${buildPackages.python3}/bin/python3|" $out/bin/pack-xbl-uboot
  '';

  extraMeta.platforms = [ "aarch64-linux" ];
}).overrideAttrs
  (old: {
    nativeBuildInputs = (old.nativeBuildInputs or [ ]) ++ [ buildPackages.xxd ];
    patches = (old.patches or [ ]) ++ [
      ./fix-save-boot-params.patch
      ./fix-smmu-stream-mask.patch
      ./early-dcache.patch
      ./capsule-only-when-present.patch
    ];
    postPatch = (old.postPatch or "") + ''
      cp ${agnos-builder-mainline}/kernel/dts/sdm845-comma-mici.dts dts/upstream/src/arm64/qcom/sdm845-comma-mici.dts
      chmod u+w dts/upstream/src/arm64/qcom/sdm845-comma-mici.dts
      cp ${miciUbootDtsi} arch/arm/dts/sdm845-comma-mici-u-boot.dtsi
      cp ${commaEnv} board/qualcomm/comma-mici.env
      cp ${./qupfw.c} cmd/qupfw.c
      cp ${./rpmhvote.c} cmd/rpmhvote.c
      cp ${./ubdiag.c} cmd/ubdiag.c
      cp ${./ubstamp.c} cmd/ubstamp.c
      cp ${./ubcache.c} cmd/ubcache.c
      printf '\nobj-y += qupfw.o rpmhvote.o ubdiag.o ubstamp.o ubcache.o\n' >> cmd/Makefile
      ${lib.optionalString enableSplash ''
        cp ${./dwosplash.c} cmd/dwosplash.c
        echo 'obj-y += dwosplash.o' >> cmd/Makefile
      ''}
      ${lib.optionalString enableEarlyHangTest "echo 'CFLAGS_ubdiag.o += -DUBGUARD_TEST_EARLY_HANG' >> cmd/Makefile"}
      ${lib.optionalString enableRamdumpLog ''
        ${buildPackages.python3}/bin/python3 ${./patch-diag.py}
      ''}
    '';
  })
