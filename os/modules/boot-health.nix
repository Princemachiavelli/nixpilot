# Is this boot good? The result goes to the boot loader, and the last good system stays in the store.
#
#   systemd-boot (nixpilot.uefiBoot): a new entry has some tries. nixpilot-healthy.service must succeed before
#       systemd-bless-boot marks it good. If not, the system reboots until the tries end, and systemd-boot starts
#       the previous generation.
#   ABL (the first image from flash.sh, and the kernels without U-Boot): marks the slot successful. A switch
#       cannot write boot_a/b: a new kernel needs flash.sh again.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
  uefi = cfg.uefiBoot.enable;
  inherit (import ./lib/sandbox.nix { inherit lib; }) mkMainlineSandbox;

  lastWorkingPkg = pkgs.writeShellScriptBin "nixpilot-last-working" ''
    export NIXPILOT_SYSTEMCTL="${config.systemd.package}/bin/systemctl"
    if [ -x /run/current-system/sw/bin/nixpilot-python ]; then
      exec /run/current-system/sw/bin/nixpilot-python ${../image/last_working.py} "$@"
    fi
    exec ${cfg.python}/bin/python3 ${../image/last_working.py} "$@"
  '';

  # Good: one start of comma.service that stays active. Each restart begins the time again.
  healthy = pkgs.writeShellScript "nixpilot-healthy" ''
    end=$((SECONDS + ${toString cfg.bootHealth.timeoutSec}))
    id="" since=0
    while [ "$SECONDS" -lt "$end" ]; do
      state=$(systemctl show -P ActiveState comma.service)
      now=$(systemctl show -P InvocationID comma.service)
      if [ "$state" = failed ]; then
        break
      elif [ "$state" != active ] || [ "$now" != "$id" ]; then
        id=$now since=$SECONDS
      elif [ $((SECONDS - since)) -ge ${toString cfg.bootHealth.stableSec} ]; then
        exit 0
      fi
      sleep 1
    done
    echo "comma.service is not healthy: $state" >&2
    ${lib.optionalString uefi ''
      # systemd-boot started <entry>+<tries left>-<tries done>.conf. After the last try it uses the previous
      # generation. More tries: there is no good entry, so keep this system running for a repair over SSH.
      # A good entry has no counter, and keeps running too.
      entry=$(tr -d '\0' 2>/dev/null < /sys/firmware/efi/efivars/LoaderBootCountPath-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f || true)
      tries=''${entry##*-} tries=''${tries%.conf}
      if [[ "$tries" =~ ^[0-9]+$ ]] && [ "$tries" -le ${toString cfg.uefiBoot.tries} ]; then
        echo "reboot after try $tries of this boot entry" >&2
        systemctl --no-block reboot
      fi
    ''}
    exit 1
  '';
in
{
  options.nixpilot.bootImg = lib.mkOption {
    type = lib.types.nullOr lib.types.package;
    default = null;
    description = "Android boot.img for the kernel and device of this system (flash.sh writes it for ABL)";
  };
  options.nixpilot.bootHealth = {
    stableSec = lib.mkOption {
      type = lib.types.ints.positive;
      default = 20;
      description = "Time that comma.service must stay active before a boot is good.";
    };
    timeoutSec = lib.mkOption {
      type = lib.types.ints.positive;
      default = 180;
      description = "Time after which a boot without a healthy comma.service is bad.";
    };
  };

  config = {
    system.systemBuilderCommands = lib.optionalString (cfg.firmwarePkgs.bootImg != null) ''
      ln -s ${cfg.firmwarePkgs.bootImg} $out/nixpilot-boot.img
      cat > $out/nixpilot-meta <<EOF
      kernel=${cfg.kernel}
      camera=${cfg.camera}
      device=${cfg.device}
      profile=${cfg.profile}
      rev=${cfg.nixpilotRev}
      boot_img=${lib.optionalString (!uefi) "${cfg.firmwarePkgs.bootImg}"}
      boot_loader=${if uefi then "systemd-boot" else "abl"}
      EOF
    '';

    system.preSwitchChecks = lib.mkIf (!uefi) {
      nixpilot-boot-img = ''
        boot_img() { ${pkgs.gnused}/bin/sed -n 's/^boot_img=//p' "$1/nixpilot-meta" 2>/dev/null || true; }
        booted=$(boot_img /run/booted-system)
        if [ -n "$booted" ] && [ "$booted" != "$(boot_img "$1")" ]; then
          echo "This system has a different kernel, and ABL starts the kernel from boot_a/b. Install it with flash-<patchset>."
          exit 1
        fi
      '';
    };

    systemd.services.nixpilot-healthy = {
      description = "Check that openpilot stays active after the boot";
      after = [ "comma.service" ];
      before = [
        "boot-complete.target"
        "shutdown.target"
      ];
      conflicts = [ "shutdown.target" ];
      requiredBy = lib.optional uefi "boot-complete.target";
      wantedBy = lib.optional (!uefi) "multi-user.target";
      # multi-user.target does not wait for it
      unitConfig.DefaultDependencies = false;
      restartIfChanged = false;
      path = [
        config.systemd.package
        pkgs.coreutils
      ];
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        ExecStart = healthy;
        ExecStartPost = lib.mkIf (!uefi) "/run/current-system/sw/bin/abctl --set_success";
        TimeoutStartSec = "infinity";
      };
    };

    systemd.services.nixpilot-boot-metrics = {
      description = "Record the boot times";
      after = [ "comma.service" ];
      wantedBy = [ "multi-user.target" ];
      restartIfChanged = false;
      path = [
        pkgs.iproute2
        pkgs.gnugrep
        pkgs.coreutils
        pkgs.chrony
        pkgs.util-linux
        config.systemd.package
      ];
      # Type=simple: multi-user.target does not wait for it
      serviceConfig = {
        # Time for the network and the clock
        ExecStart = "${pkgs.runtimeShell} -c 'sleep 30; exec ${cfg.python}/bin/python3 ${./scripts/boot-metrics.py}'";
        RemainAfterExit = true;
      };
    };

    # Automatically promote /run/current-system to /nix/var/nix/gcroots/nixpilot-last-working
    # after a completed drive with zero safety/car/panda/comma errors.
    # On mainline kernels, driven purely by systemd.paths (inotify on IsOffroad — 0 B RAM & 0 wakeups parked).
    systemd.services.nixpilot-last-working = {
      description = "NixOS last-working specialisation drive watcher";
      after = [ "boot.service" ];
      wantedBy = lib.optionals (!cfg.isMainline) [ "multi-user.target" ];
      serviceConfig =
        (
          if cfg.isMainline then
            {
              Type = "oneshot";
              User = "root";
              Nice = 15;
              ExecStart = "${lastWorkingPkg}/bin/nixpilot-last-working watch-once";
            }
          else
            {
              Type = "simple";
              User = "root";
              Nice = 15;
              ExecStart = "${lastWorkingPkg}/bin/nixpilot-last-working watch";
              Restart = "always";
              RestartSec = "5s";
            }
        )
        // mkMainlineSandbox {
          enable = cfg.isMainline;
          rwPaths = [
            "-/data/nixpilot"
            "/nix/var/nix/gcroots"
            "/dev/shm"
          ];
          privateDevices = true;
          privateNetwork = true;
          caps = [ "CAP_DAC_OVERRIDE" ];
          addressFamilies = [ "AF_UNIX" ];
        };
    };

    systemd.paths.nixpilot-last-working = lib.mkIf cfg.isMainline {
      description = "Watch IsOffroad for event-driven last-working drive promotion";
      wantedBy = [ "multi-user.target" ];
      pathConfig.PathChanged = [ "/data/params/d/IsOffroad" ];
    };

    systemd.tmpfiles.rules = [
      "d /data/nixpilot 0755 root root -"
    ];

    environment.systemPackages = [ lastWorkingPkg ];
  };
}
