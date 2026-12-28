# Native UEFI / systemd-boot configuration for comma four (SDM845) when abl_a runs
# abl-uefi-chainloader.img instead of Qualcomm's Android LinuxLoader.
#
# Uses stock upstream NixOS boot.loader.systemd-boot with:
#   - bootCounting (+3 -> +2 -> +1 automatic fallback to last blessed generation)
#   - native devicetree loading (hardware.deviceTree.name + Linux CONFIG_EFI_STUB=y)
#   - systemd-bless-boot.service ordered after boot.service (openpilot/hardware health gate)
{
  config,
  lib,
  ...
}:
let
  cfg = config.nixpilot.uefiBoot;
in
{
  options.nixpilot.uefiBoot = {
    enable = lib.mkEnableOption "native UEFI boot via systemd-boot (boot counting + devicetree) on the ESP";

    espDevice = lib.mkOption {
      type = lib.types.str;
      default = "/dev/disk/by-partlabel/cache";
      description = "Block device for the FAT32 EFI System Partition (/boot).";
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
      default = 5;
      description = "Maximum NixOS generations kept on the 128 MiB ESP.";
    };

    slotSuffix = lib.mkOption {
      type = lib.types.str;
      default = "_a";
      description = "Slot suffix passed to stage2-init for /firmware (modem_<slot>) and /dsp (dsp_<slot>).";
    };
  };

  config = lib.mkIf cfg.enable {
    fileSystems."/boot" = {
      device = cfg.espDevice;
      fsType = "vfat";
      options = [
        "fmask=0077"
        "dmask=0077"
        "nofail"
      ];
    };

    boot.loader = {
      efi.canTouchEfiVariables = false;
      timeout = lib.mkDefault 1;
      systemd-boot = {
        enable = true;
        editor = false;
        consoleMode = "keep";
        configurationLimit = cfg.configurationLimit;
        bootCounting = {
          enable = true;
          tries = cfg.tries;
        };
      };
    };

    hardware.deviceTree = lib.mkIf (cfg.deviceTreeName != null) {
      enable = true;
      name = cfg.deviceTreeName;
    };

    # Provide androidboot.slot_suffix when booting via systemd-boot instead of stock Android ABL
    # so stage2-init mounts /firmware (modem_<slot>) and /dsp (dsp_<slot>) cleanly, and pass
    # efi=noruntime since Qualcomm SDM845 XBL disables UEFI VariableServices (SecurityFlag=0xC4).
    boot.kernelParams = [
      "efi=noruntime"
      "androidboot.slot_suffix=${cfg.slotSuffix}"
    ];

    # Bless the current NixOS generation only after boot.service confirms hardware/openpilot health.
    systemd.services.systemd-bless-boot = lib.mkIf (config.systemd.services ? boot) {
      after = [ "boot.service" ];
      wants = [ "boot.service" ];
    };
  };
}
