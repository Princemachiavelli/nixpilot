# The first process of agnos-mainline. The kernel mounts the root file system and starts $toplevel/init
# (boot.initrd.enable = false), and that must mount /etc before it can start systemd.
#
# nixpilot.init selects who does this:
#   c           stage2-init.c: the NixOS boot logic, the mounts and the device setup in one program
#   nixos-init  nixos-init of nixpkgs (pkgs/nixos-init). The parts for this device are normal units here:
#               the mounts are from a systemd generator, the rest from tmpfiles and two services.
# See INIT.md for the reasons and the measurements.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
  isMainline = cfg.kernel == "agnos-mainline";

  # Both programs replace $toplevel/activate at boot, so each script there needs an equivalent.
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

  nixosInit = cfg.pkgs.nixos-init-direct;

  mountGenerator = pkgs.runCommandCC "nixpilot-mount-generator" { } ''
    $CC -O2 -Wall -Wextra -Werror ${./scripts/mount-generator.c} -o $out
  '';

  # The files that agnosHardware and agnosHardwareMainline write at a live switch. Their content comes
  # from the toplevel, because nixpilot.version is a hash of /etc and cannot be in a unit. They are
  # files and not links to the toplevel: an older generation writes to them with `>`.
  rootFiles = pkgs.writeShellScript "nixpilot-root-files" ''
    system=$(readlink -f /run/current-system)

    replace() { # path, content: write only a change, so a normal boot does not write to the root slot
      [ "$(cat "$1" 2>/dev/null; echo .)" = "$2." ] && return
      printf %s "$2" > "$1.tmp" && mv -fT "$1.tmp" "$1"
    }
    replace /VERSION "$(< "$system/nixpilot-version")"
    replace /BUILD "$(< "$system/nixpilot-build")"$'\n'
    ${lib.optionalString (!cfg.isSpecialisation) ''replace /etc/nixpilot-base-system "$system"''}
    for f in /AGNOS /TICI; do
      [ -e "$f" ] || : > "$f"
    done

    firmware=${cfg.firmwarePkgs.mainlineFirmware}/lib/firmware
    if [ "$(readlink /lib/firmware)" != "$firmware" ]; then
      mkdir -p /lib && ln -sfn "$firmware" /lib/firmware.tmp && mv -fT /lib/firmware.tmp /lib/firmware
    fi
  '';

  # The panel driver applies the gamma curves when magic turns on the display. comma owns the
  # brightness; udev sets the same modes, but later.
  panelSetup = pkgs.writeShellScript "nixpilot-panel-setup" ''
    cd /sys/class/backlight/panel0-backlight || exit 0
    curves=/persist/comma/dwo_gamma_curves
    if [ -r "$curves" ] && [ -e gamma_curves ]; then
      cat "$curves" > gamma_curves
    fi
    chmod 0666 brightness bl_power
  '';

  earlyService = {
    conflicts = [ "shutdown.target" ];
    path = [ pkgs.coreutils ];
    unitConfig.DefaultDependencies = false;
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
  };
in
{
  imports = [ ./stage2-init.nix ];

  options.nixpilot.init = lib.mkOption {
    type = lib.types.enum [
      "c"
      "nixos-init"
    ];
    default = "c";
    description = "PID 1 before systemd on agnos-mainline: the custom C program, or nixos-init of nixpkgs with systemd units for the device setup (INIT.md).";
  };

  config = lib.mkMerge [
    (lib.mkIf isMainline {
      assertions = [
        {
          assertion = config.boot.postBootCommands == "";
          message = "nixpilot.init does not run boot.postBootCommands. Use a systemd unit.";
        }
        {
          assertion = unhandledActivationScripts == [ ];
          message = "nixpilot.init does not run these system.activationScripts at boot: ${lib.concatStringsSep ", " unhandledActivationScripts}";
        }
      ];
    })

    (lib.mkIf (cfg.init == "nixos-init") {
      assertions = [
        {
          assertion = isMainline && !config.boot.initrd.enable && config.system.etc.overlay.enable;
          message = "nixpilot.init = \"nixos-init\" needs the agnos-mainline kernel, no initrd, and system.etc.overlay.enable.";
        }
      ];

      # nixos-init finds the toplevel from the path of its executable, so $out/init is a copy, not a
      # link. $out/init.sh is the shell script of NixOS, for tests with init=.
      system.systemBuilderCommands = lib.mkAfter ''
        mv $out/init $out/init.sh
        cp ${nixosInit}/bin/nixos-init $out/init
        grep -qx CONFIG_EROFS_FS_BACKED_BY_FILE=y ${config.boot.kernelPackages.kernel.configfile} || {
          echo "nixos-init mounts the /etc image from a file: the kernel needs EROFS_FS_BACKED_BY_FILE" >&2
          exit 1
        }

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
      };

      # systemd stops all mounts for up to 1 second after 5 mount events in 1 second
      # (docs/ENVIRONMENT.md of systemd). A boot has more.
      systemd.managerEnvironment.SYSTEMD_DEFAULT_MOUNT_RATE_LIMIT_BURST = "1000";

      systemd.generators.nixpilot-mount-generator = mountGenerator;

      # systemd-tmpfiles-setup-dev-early.service applies these before local-fs.target. udev sets the
      # same modes (services.udev.extraRules), but only when its coldplug gets to the device.
      systemd.tmpfiles.rules = [
        "z /dev/dri/card0 0660 root gpu -"
        "z /dev/input/event* 0666 root input -"
        "z /dev/sde 0660 root disk -"
      ];

      systemd.services = {
        nixpilot-root-files = lib.mkMerge [
          earlyService
          {
            description = "Write the version files and the firmware link in the root file system";
            wantedBy = [ "sysinit.target" ];
            before = [
              # not before udev: that delays the coldplug, and all devices, by the run time of this
              # service. The firmware link of the last boot is still good, and a new image has one.
              "systemd-modules-load.service"
              "magic.service"
              "nixpilot-ui.service"
              "sysinit.target"
              "shutdown.target"
            ];
            serviceConfig.ExecStart = rootFiles;
          }
        ];
        nixpilot-panel = lib.mkMerge [
          earlyService
          {
            description = "Load the factory gamma curves of the OLED panel";
            wantedBy = [ "magic.service" ];
            after = [ "persist.mount" ];
            before = [
              "magic.service"
              "shutdown.target"
            ];
            serviceConfig.ExecStart = panelSetup;
          }
        ];
      };
    })
  ];
}
