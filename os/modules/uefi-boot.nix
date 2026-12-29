# Native UEFI boot for comma four (SDM845): U-Boot in xbl_b (pkgs/xbl-uboot) starts systemd-boot
# from the ESP, and systemd-boot starts Linux. ABL and boot_a/b are not used.
#
# All of it uses upstream NixOS and systemd parts, without own install scripts or services:
#   - `boot.loader.systemd-boot` writes the boot loader, kernels, device trees and entries to the ESP
#     at each `switch-to-configuration switch|boot`.
#   - Boot counting: a new entry has `tries` attempts. `systemd-bless-boot` marks it good after
#     boot.service. An entry without attempts left is skipped for the previous generation.
#   - `hardware.deviceTree.overlays` turns on the vision DSP (CDSP).
#   - `boot.loader.systemd-boot.extraFiles` puts the firmware on the ESP as a UEFI capsule. If xbl_b has
#     a different image, U-Boot saves that one as the fallback (/XBLREST.IMG), installs the capsule, and
#     restores the fallback if three starts do not get to the tmpfiles rule below.
{
  config,
  lib,
  options,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.uefiBoot;
  espMount = config.boot.loader.efi.efiSysMountPoint;
  emptyInitrd =
    pkgs.buildPackages.runCommand "empty-initrd" { nativeBuildInputs = [ pkgs.buildPackages.cpio ]; }
      ''
        mkdir -p $out root/dev
        (cd root && find . -print0 | sort -z | cpio --null -o -H newc -R +0:+0 --reproducible --quiet) > $out/initrd
      '';
in
{
  options.nixpilot.uefiBoot = {
    enable = lib.mkEnableOption "native UEFI boot via systemd-boot (boot counting + devicetree) on the ESP";

    espDevice = lib.mkOption {
      type = lib.types.str;
      default = "/dev/disk/by-partlabel/cache";
      description = "Block device for the FAT EFI System Partition (/boot).";
    };

    deviceTreeName = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = "qcom/sdm845-comma-mici.dtb";
      description = "Relative DTB path under kernel dtbs/ passed to systemd-boot (null to omit).";
    };

    tries = lib.mkOption {
      type = lib.types.ints.positive;
      default = 3;
      description = "Number of boot-counting attempts (+N) before systemd-boot falls back automatically.";
    };

    configurationLimit = lib.mkOption {
      type = lib.types.ints.positive;
      default = 2;
      description = "NixOS generations with an entry on the ESP. scripts/deploy-device keeps the same number in the store.";
    };

    slotSuffix = lib.mkOption {
      type = lib.types.str;
      default = "_a";
      description = "Slot of the root file system, and of /firmware (modem_<slot>) and /dsp (dsp_<slot>). PID 1 prefers androidboot.slot_suffix= of the kernel command line.";
    };

    splash = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Show the image of the splash partition from U-Boot until magic starts. Off by default because of the slow memory problem (UFS.md, section 9.2).";
    };

    firmware = lib.mkOption {
      type = lib.types.nullOr lib.types.package;
      default =
        let
          p = config.nixpilot.pkgs;
        in
        if cfg.splash then
          p.xbl-uboot-image.override { xbl-uboot = p.xbl-uboot.override { enableSplash = true; }; }
        else
          p.xbl-uboot-image;
      defaultText = lib.literalExpression "config.nixpilot.pkgs.xbl-uboot-image, with enableSplash if splash is true";
      description = "Firmware that U-Boot installs to xbl_b (null: do not manage the firmware).";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = !config.nixpilot.patchXblSplash;
        message = "nixpilot.patchXblSplash changes the XBL partition that has U-Boot (nixpilot.uefiBoot).";
      }
    ];

    fileSystems.${espMount} = {
      device = cfg.espDevice;
      fsType = "vfat";
      noCheck = true;
      # nofail: Linux starts also without the ESP. No automount: each service with ProtectSystem=
      # opens /boot, and would wait for a missing ESP. The tmpfiles rule below needs the mount.
      options = [
        "fmask=0077"
        "dmask=0077"
        "nofail"
        "x-systemd.device-timeout=10s"
        "x-systemd.before=systemd-tmpfiles-setup.service"
      ];
    };

    boot.loader = {
      efi.canTouchEfiVariables = false;
      efi.efiSysMountPoint = "/boot";
      timeout = lib.mkForce 0;
      initScript.enable = lib.mkForce false;
      systemd-boot = {
        enable = true;
        editor = false;
        consoleMode = "keep";
        inherit (cfg) configurationLimit;
        # The profiles of one generation have the same kernel. Sort them after the base entries, so
        # that a bad kernel falls back to the previous generation without a try of each profile.
        sortKey = lib.mkIf config.nixpilot.isSpecialisation "nixos-profile";
        bootCounting = {
          enable = true;
          inherit (cfg) tries;
        };
        extraFiles = lib.mkIf (cfg.firmware != null) {
          "EFI/UpdateCapsule/xbl-uboot.cap" = "${cfg.firmware}/xbl-uboot.cap";
        };
      };
    };

    # Linux started: end the firmware trial of U-Boot (ubguard).
    systemd.tmpfiles.rules = lib.mkIf (cfg.firmware != null) [ "r ${espMount}/UBTRIAL.BIN" ];

    # ABL and boot_a (after a manual recovery of the stock XBL) start /sbin/init: the same profile as now.
    systemd.tmpfiles.settings.nixpilot-fallback-init."/sbin/init"."L+".argument =
      "/nix/var/nix/profiles/system"
      + lib.optionalString config.nixpilot.isSpecialisation "/specialisation/${config.nixpilot.profile}"
      + "/init";

    # The kernel mounts the root file system itself (boot.initrd.enable = false), but the installer of
    # systemd-boot needs an initrd in the boot data. Give it an empty one: without /init in it, the
    # kernel continues with root=.
    boot.bootspec.writer = ''
      ${options.boot.bootspec.writer.default}
      ${pkgs.buildPackages.jq}/bin/jq --sort-keys --arg initrd ${emptyInitrd}/initrd \
        '."org.nixos.bootspec.v1".initrd = $initrd' $out/boot.json > boot.json
      cp boot.json $out/boot.json
    '';

    hardware.deviceTree = lib.mkIf (cfg.deviceTreeName != null) {
      enable = true;
      name = cfg.deviceTreeName;
      filter = baseNameOf cfg.deviceTreeName;
      overlays = lib.mkIf config.nixpilot.dsp.enable [
        {
          name = "enable-cdsp";
          dtsText = ''
            /dts-v1/;
            /plugin/;
            / {
              compatible = "qcom,sdm845";
              fragment@0 {
                target-path = "/remoteproc-cdsp";
                __overlay__ {
                  status = "okay";
                  firmware-name = "cdsp.mdt";
                };
              };
            };
          '';
        }
      ];
    };

    # The command line of boot.img, and the parts that ABL adds.
    boot.kernelParams = lib.mkForce (
      lib.splitString " " config.nixpilot.bootImg.cmdline
      ++ [
        "root=PARTLABEL=system${cfg.slotSuffix}"
        "rootwait"
        "ro"
        # Reset the board if systemd does not start in this time (seconds). A normal start needs 2 to 5.
        "watchdog.open_timeout=25"
        "androidboot.slot_suffix=${cfg.slotSuffix}"
        "androidboot.hardware=qcom"
      ]
      # The kernel keeps the picture of U-Boot on, so the panel needs no display off/on pulse.
      ++ lib.optional cfg.splash "panel_dwo_240x536.wake_pulse_ms=-1"
    );

    # systemd-bless-boot marks the entry good after boot-complete.target. A failed boot.service
    # (hardware setup) stops that, and the entry loses one of its tries at each boot.
    systemd.generators.systemd-bless-boot-generator = lib.mkForce "${config.systemd.package}/lib/systemd/system-generators/systemd-bless-boot-generator";
    systemd.services.boot = {
      requiredBy = [ "boot-complete.target" ];
      before = [ "boot-complete.target" ];
    };
  };
}
