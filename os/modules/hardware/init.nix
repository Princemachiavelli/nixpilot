# The first process of agnos-mainline: nixos-init of nixpkgs (pkgs/nixos-init). The kernel mounts the root
# file system and starts $toplevel/init (boot.initrd.enable = false). That mounts /etc and the file systems
# with neededForBoot, as an initrd does, and starts systemd. The device setup is in tmpfiles rules and units.
# See INIT.md for the reasons and the measurements.
{
  config,
  lib,
  utils,
  ...
}:
let
  cfg = config.nixpilot;

  # nixos-init replaces $toplevel/activate at boot, so each script there needs an equivalent.
  handledActivationScripts = [
    "specialfs"
    "etc"
    "udevd"
    "agnosHardware"
    "agnosHardwareMainline"
    "nixpilotSplash" # only for a live switch
    "binsh"
    "modprobe"
    "usrbinenv"
  ];
  # Read the name before the text: agnosHardware.text needs nixpilot.version, and that needs the kernel.
  unhandledActivationScripts = lib.filter (
    name:
    let
      script = config.system.activationScripts.${name};
    in
    name != "script"
    && !(lib.elem name handledActivationScripts)
    && (if builtins.isAttrs script then script.text or "" else script) != ""
  ) (lib.attrNames config.system.activationScripts);

  # In the order of the mounts. A unit of systemd.mounts has the same fields with other names.
  earlyMounts =
    map
      (
        fs:
        {
          inherit (fs) device options;
          target = fs.mountPoint;
          fstype = fs.fsType;
        }
        # ABL can start the other slot: PID 1 takes the slot from the kernel command line.
        // lib.optionalAttrs (lib.elem fs.mountPoint slotMounts) {
          device = lib.removeSuffix cfg.uefiBoot.slotSuffix fs.device;
          device_suffix = {
            param = "androidboot.slot_suffix";
            default = cfg.uefiBoot.slotSuffix;
          };
        }
      )
      (lib.filter (fs: utils.fsNeededForBoot fs && fs.mountPoint != "/") config.system.build.fileSystems)
    ++ map (unit: {
      device = unit.what;
      target = unit.where;
      fstype = unit.type;
      options = lib.splitString "," unit.options;
    }) (lib.filter (unit: unit.where == "/run/wrappers") config.systemd.mounts);
  slotMounts = [
    "/firmware"
    "/dsp"
  ];

  panel = "/sys/class/backlight/panel0-backlight";
in
{
  config = lib.mkIf (cfg.kernel == "agnos-mainline") {
    assertions = [
      {
        assertion = !config.boot.initrd.enable && config.system.etc.overlay.enable;
        message = "nixos-init as PID 1 needs no initrd, and system.etc.overlay.enable.";
      }
      {
        assertion = config.boot.postBootCommands == "";
        message = "nixos-init does not run boot.postBootCommands. Use a systemd unit.";
      }
      {
        assertion = unhandledActivationScripts == [ ];
        message = "nixos-init does not run these system.activationScripts at boot: ${lib.concatStringsSep ", " unhandledActivationScripts}";
      }
    ];

    # nixos-init finds the toplevel from the path of its executable, so $out/init is a copy, not a
    # link. $out/init.sh is the shell script of NixOS, for tests with init=.
    system.systemBuilderCommands = lib.mkAfter ''
      mv $out/init $out/init.sh
      cp ${cfg.pkgs.nixos-init-direct}/bin/nixos-init $out/init
      grep -qx CONFIG_EROFS_FS_BACKED_BY_FILE=y ${config.boot.kernelPackages.kernel.configfile} || {
        echo "nixos-init mounts the /etc image from a file: the kernel needs EROFS_FS_BACKED_BY_FILE" >&2
        exit 1
      }

      # nixpilot.version is a hash of /etc, so the text cannot be in a tmpfiles rule
      printf %s ${lib.escapeShellArg cfg.version} > $out/nixpilot-version
      cat > $out/nixpilot-build <<EOF
      system=$out
      openpilot=${cfg.openpilot}
      version=${cfg.version}
      nixpilot_rev=${cfg.nixpilotRev}
      profile=${cfg.profile}
      kernel=${cfg.kernel}
      camera=${cfg.camera}
      EOF
    '';
    boot.bootspec.extensions."org.nixos.nixos-init.v1" = {
      etc_overlay_mutable = config.system.etc.overlay.mutable;
      # nixos-init writes this to firmware_class.path. The value is the same as on the command line.
      firmware = lib.mkForce "/firmware/image";
      early_mounts = earlyMounts;
    };

    # systemd stops all mounts for up to 1 second after 5 mount events in 1 second
    # (docs/ENVIRONMENT.md of systemd). A boot has more.
    systemd.managerEnvironment.SYSTEMD_DEFAULT_MOUNT_RATE_LIMIT_BURST = "1000";

    # systemd-tmpfiles-setup-dev-early.service applies these before udev and local-fs.target.
    systemd.tmpfiles.rules = [
      # udev sets the same modes (services.udev.extraRules), but only when its coldplug gets to the device
      "z /dev/dri/card0 0660 root gpu -"
      "z /dev/input/event* 0666 root input -"
      "z /dev/sde 0660 root disk -"
      "z ${panel}/brightness 0666 - - -"
      "z ${panel}/bl_power 0666 - - -"
      "L+ /lib/firmware - - - - ${cfg.firmwarePkgs.mainlineFirmware}/lib/firmware"
      "f /AGNOS 0644 - - -"
      "f /TICI 0644 - - -"
      # Links to /run, so a boot does not write to the root file system. The activation script of each
      # generation writes to them with `>` at a live switch, and that must not go to the store.
      "L+ /VERSION - - - - /run/nixpilot-version"
      "L+ /BUILD - - - - /run/nixpilot-build"
      "C /run/nixpilot-version 0644 - - - /run/current-system/nixpilot-version"
      "C /run/nixpilot-build 0644 - - - /run/current-system/nixpilot-build"
    ];

    systemd.services = {
      systemd-tmpfiles-setup-dev-early.serviceConfig.ExecStart = [
        ""
        (lib.concatStringsSep " " (
          [ "systemd-tmpfiles --create --boot --graceful" ]
          ++ map (prefix: "--prefix=${prefix}") [
            "/dev"
            panel
            "/lib/firmware"
            "/AGNOS"
            "/TICI"
            "/VERSION"
            "/BUILD"
            "/run/nixpilot-version"
            "/run/nixpilot-build"
          ]
        ))
      ];

      # A specialisation keeps the value of its base system. A live switch and scripts/deploy-device
      # write it too: this is for the start of another generation.
      nixpilot-base-system = lib.mkIf (!cfg.isSpecialisation) {
        description = "Record the base system for the switch between profiles";
        wantedBy = [ "multi-user.target" ];
        before = [ "comma.service" ];
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
        };
        script = ''
          system=$(readlink -f /run/current-system)
          [ "$(cat /etc/nixpilot-base-system 2>/dev/null)" = "$system" ] || printf %s "$system" > /etc/nixpilot-base-system
        '';
      };
    };
  };
}
