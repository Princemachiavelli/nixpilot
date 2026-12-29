# Live switch between NixOS systems and profiles, also on the road.
#
# systemd has the state:
#
#   nixpilot-ready.target          the driving stack (comma.service) works
#     | nixpilot-disengaged.service  waits until the driver turns cruise and openpilot off (or for Park, or offroad)
#     v
#   nixpilot-updating.target       conflicts with comma.service: openpilot is stopped, so it cannot engage
#     | switch-to-configuration      starts multi-user.target, which wants comma.service. That ends "updating".
#     v
#   nixpilot-ready.target          after nixpilot-ready.service: the model and the controls send messages
#
# `system.preSwitchChecks` starts the first two steps, so each `switch-to-configuration switch` has them
# (nixos-rebuild too). `nixpilot-switch` adds the profile link. NIXOS_NO_CHECK=1 skips the wait: only in Park.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
  systemctl = "${config.systemd.package}/bin/systemctl";
  systemProfile = "/nix/var/nix/profiles/system";
  path =
    lib.makeBinPath [
      pkgs.coreutils
      pkgs.gnused
    ]
    + ":/run/current-system/sw/bin";

  liveSwitch = command: {
    environment.PYTHONPATH = cfg.openpilotPythonPath;
    environment.PYTHONDONTWRITEBYTECODE = "1";
    serviceConfig = {
      Type = "oneshot";
      User = "comma";
      ExecStart = "${cfg.python}/bin/python3 ${./scripts/live-switch.py} ${command}";
      # live-switch.py has its own time limits
      TimeoutStartSec = "infinity";
    };
  };

  # Stops the driving stack at a safe moment. The units are those of the running system, so they use the
  # message definitions of the running openpilot.
  holdStack = pkgs.writeShellScript "nixpilot-hold-stack" ''
    case "$(${systemctl} show -P ActiveState comma.service)" in
      inactive | failed) exit 0 ;;
    esac
    if [ "$(${systemctl} show -P LoadState nixpilot-updating.target)" != loaded ]; then
      echo "The running system cannot wait for a safe moment. Put the car in Park and set NIXOS_NO_CHECK=1." >&2
      exit 1
    fi
    ${systemctl} start nixpilot-disengaged.service && ${systemctl} start nixpilot-updating.target
  '';

  # The body of nixpilot-switch.service. It continues when the caller (SSH, the UI) goes away.
  switchBody = pkgs.writeShellScript "nixpilot-switch-body" ''
    set -eu
    export NIX_REMOTE=daemon
    toplevel=$1 profile=$2 target=$3 live=$4
    ${config.nix.package}/bin/nix-env -p ${systemProfile} --set "$toplevel"
    # The UI reads the list of profiles from it
    printf %s "$toplevel" > /etc/nixpilot-base-system
    # The slow part, and all that the next boot needs, before openpilot stops
    "$target/bin/switch-to-configuration" boot
    [ "$live" = 1 ] || exit 0

    if [ "''${NIXOS_NO_CHECK:-}" != 1 ]; then
      printf '%s\n' "$profile" > /run/nixpilot-switch-profile
      # If the switch stops with an error, start the driving stack again
      trap '${systemctl} is-active -q nixpilot-updating.target && ${systemctl} start --no-block nixpilot-ready.target || true' EXIT
      # The check of the new system does this too. Here for a system from before that check.
      ${holdStack} || {
        echo "Not active now. It starts at the next boot." >&2
        exit 1
      }
    fi
    rc=0
    "$target/bin/switch-to-configuration" test || rc=$?
    [ "$rc" != 4 ] || echo "The new system is active, but some units failed." >&2
    ${systemctl} start --no-block nixpilot-gc.service || true
    exit "$rc"
  '';

  switchPkg = pkgs.writeShellScriptBin "nixpilot-switch" ''
    # Usage: nixpilot-switch <toplevel> [profile]
    set -eu
    export PATH=${path}
    toplevel=$(readlink -e "''${1:?usage: nixpilot-switch <toplevel> [profile]}")
    profile=''${2:-base}
    target=$toplevel
    [ "$profile" = base ] || target=$(readlink -e "$toplevel/specialisation/$profile") || {
      echo "error: $toplevel has no profile '$profile'" >&2
      exit 1
    }
    kernel() { sed -n 's/^kernel=//p' "$1/nixpilot-meta" 2>/dev/null || true; }
    live=1
    # The userspace of one kernel type does not work on the other
    [ "$(kernel /run/booted-system)" = "$(kernel "$target")" ] || live=0
    ${config.systemd.package}/bin/systemd-run --unit=nixpilot-switch --collect --wait --quiet \
      --service-type=exec -E NIXOS_NO_CHECK="''${NIXOS_NO_CHECK:-}" \
      ${switchBody} "$toplevel" "$profile" "$target" "$live" || {
        rc=$?
        ${config.systemd.package}/bin/journalctl -u nixpilot-switch --invocation=0 -n 40 -o cat --no-pager >&2
        exit "$rc"
      }
    if [ "$live" = 0 ]; then
      echo "The kernel type changes. Reboot to start $profile."
    else
      echo "$profile is active: $target"
    fi
  '';

  profilePkg = pkgs.writeShellScriptBin "nixpilot-profile" ''
    # Usage: nixpilot-profile [list | mark-working | last-working [--no-params] | base | <profile>]
    set -eu
    export PATH=${path}
    base=$(readlink -e ${systemProfile} || readlink -e /run/current-system)
    meta() { sed -n "s/^$2=//p" "$1/nixpilot-meta" 2>/dev/null || true; }
    cmd=''${1:-list}
    case "$cmd" in
      list | status)
        echo "active: $(meta /run/current-system profile) ($(readlink -f /run/current-system))"
        ${systemctl} --no-pager list-units --all --plain --no-legend nixpilot-ready.target nixpilot-updating.target || true
        nixpilot-last-working status || true
        echo "profiles of $base:"
        echo "  base [$(meta "$base" kernel)]"
        for p in "$base"/specialisation/*; do
          [ ! -e "$p" ] || echo "  ''${p##*/} [$(meta "$p" kernel)]"
        done
        ;;
      mark-working)
        exec nixpilot-last-working mark
        ;;
      last-working)
        target=$(readlink -e /nix/var/nix/gcroots/nixpilot-last-working) || {
          echo "error: no last-working system" >&2
          exit 1
        }
        [ "''${2:-}" = --no-params ] || nixpilot-last-working restore-params || true
        # The root keeps the files, but the boot menu has only the generations of the system profile. So make it
        # the newest generation: the complete system, if it is still there, or only this profile.
        for system in ${systemProfile}-*-link; do
          for p in "$system"/specialisation/*; do
            if [ "$(readlink -f "$p")" = "$target" ]; then
              exec ${switchPkg}/bin/nixpilot-switch "$system" "''${p##*/}"
            fi
          done
        done
        exec ${switchPkg}/bin/nixpilot-switch "$target"
        ;;
      *)
        exec ${switchPkg}/bin/nixpilot-switch "$base" "$cmd"
        ;;
    esac
  '';

  profiled = pkgs.writeScript "nixpilot-profiled" ''
    #!${pkgs.python3}/bin/python3
    import contextlib, json, os, pathlib, subprocess, sys

    try:
      profile = str(json.loads(sys.stdin.readline(4096))["profile"])
    except (ValueError, TypeError, KeyError):
      profile = ""
    specs = pathlib.Path("${systemProfile}/specialisation")
    known = {"base", "last-working"} | ({p.name for p in specs.iterdir()} if specs.is_dir() else set())
    if profile not in known:
      print(json.dumps({"ok": False, "error": "unknown profile"}))
      sys.exit()
    # The UI can close the socket before the end: the output goes to the journal
    r = subprocess.run(["${profilePkg}/bin/nixpilot-profile", profile], stdout=sys.stderr, check=False)
    with contextlib.suppress(OSError):
      os.write(1, json.dumps({"ok": r.returncode == 0}).encode() + b"\n")
  '';
in
{
  options.nixpilot.keepGenerations = lib.mkOption {
    type = lib.types.ints.positive;
    default = 4;
    description = "NixOS generations to keep in the store, and on the ESP with nixpilot.uefiBoot.";
  };

  config = {
    system.preSwitchChecks.nixpilot-disengaged = ''
      case "''${2-}" in
        switch | test) ${holdStack} ;;
      esac
    '';

    systemd.targets.nixpilot-updating = {
      description = "The driving stack is stopped for an update";
      conflicts = [
        "comma.service"
        "nixpilot-ready.target"
      ];
      after = [ "comma.service" ];
      # switch-to-configuration starts all active targets again. This one would stop comma.service.
      unitConfig.X-OnlyManualStart = true;
    };
    systemd.targets.nixpilot-ready = {
      description = "The driving stack is ready";
      wants = [ "comma.service" ];
      wantedBy = [ "multi-user.target" ];
    };

    systemd.services.nixpilot-disengaged = lib.mkMerge [
      (liveSwitch "wait")
      { description = "Wait for a safe moment to stop the driving stack"; }
    ];
    systemd.services.nixpilot-ready = lib.mkMerge [
      (liveSwitch "ready")
      {
        description = "Wait for the driving stack after a live switch";
        after = [ "comma.service" ];
        before = [ "nixpilot-ready.target" ];
        requiredBy = [ "nixpilot-ready.target" ];
        # Not at a normal boot
        unitConfig.ConditionPathExists = "/dev/shm/nixpilot-live-switch-armed";
      }
    ];

    # Only offroad: it reads the complete store. It stops when a drive starts.
    systemd.services.nixpilot-gc = {
      description = "Remove old generations and store paths";
      path = [ config.nix.package ];
      environment.NIX_REMOTE = "daemon";
      script = ''
        # manager.py writes it. Without it, the state is not known: do nothing.
        offroad() { [ "$(cat /data/params/d/IsOffroad 2>/dev/null)" = 1 ]; }
        offroad || exit 0
        nix-env -p ${systemProfile} --delete-generations +${toString cfg.keepGenerations}
        nix-store --gc &
        while kill -0 $! 2>/dev/null; do
          if ! offroad; then
            kill $! || true
            exit 0
          fi
          sleep 2
        done
        wait $!
      '';
      serviceConfig = {
        Type = "oneshot";
        Nice = 19;
        IOSchedulingClass = "idle";
      };
    };
    systemd.timers.nixpilot-gc = {
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "15min";
        OnUnitInactiveSec = "6h";
      };
    };

    # The UI (user comma) changes the profile through this socket, without sudo
    systemd.sockets.nixpilot-profiled = {
      description = "NixOS profile switch for the openpilot UI";
      wantedBy = [ "sockets.target" ];
      socketConfig = {
        ListenStream = "/run/nixpilot-profiled/sock";
        SocketMode = "0660";
        SocketGroup = "wheel";
        DirectoryMode = "0755";
        Accept = true;
      };
    };
    systemd.services."nixpilot-profiled@" = {
      description = "NixOS profile switch for the openpilot UI";
      serviceConfig = {
        ExecStart = profiled;
        StandardInput = "socket";
        StandardOutput = "socket";
        StandardError = "journal";
      };
    };

    environment.systemPackages = [
      switchPkg
      profilePkg
    ];
  };
}
