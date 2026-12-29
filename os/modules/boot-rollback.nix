# Cross-kernel NixOS specialisation support, two-layer boot counter / automatic rollback,
# and the `nixpilot-profile` switcher for the comma device (hardware.nix).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
  inherit (import ./lib/sandbox.nix { inherit lib; }) mkMainlineSandbox;

  bootctlPkg = pkgs.writeShellScriptBin "nixpilot-bootctl" ''
    export NIXPILOT_SYSTEMCTL="${config.systemd.package}/bin/systemctl"
    export NIXPILOT_REBOOT="${pkgs.util-linux}/bin/reboot"
    export NIXPILOT_LIBC="${pkgs.stdenv.cc.libc}/lib/libc.so.6"
    exec ${cfg.python}/bin/python3 ${../image/bootctl.py} "$@"
  '';

  lastWorkingPkg = pkgs.writeShellScriptBin "nixpilot-last-working" ''
    export NIXPILOT_SYSTEMCTL="${config.systemd.package}/bin/systemctl"
    if [ -x /run/current-system/sw/bin/nixpilot-python ]; then
      exec /run/current-system/sw/bin/nixpilot-python ${../image/last_working.py} "$@"
    fi
    exec ${cfg.python}/bin/python3 ${../image/last_working.py} "$@"
  '';

  profileScript = pkgs.writeShellScriptBin "nixpilot-profile" ''
        set -euo pipefail
        base=""
        if [ -L /nix/var/nix/profiles/system ] && [ -d /nix/var/nix/profiles/system ]; then
          base=$(readlink -f /nix/var/nix/profiles/system)
        elif [ -f /etc/nixpilot-base-system ]; then
          base=$(cat /etc/nixpilot-base-system)
        elif [ -L /sbin/init ]; then
          base=$(dirname "$(readlink -f /sbin/init)")
        else
          base=$(readlink -f /run/current-system)
        fi

        meta_val() {
          local f="$1" key="$2"
          [ -f "$f" ] || return 0
          sed -n "s/^''${key}=//p" "$f" | head -n 1
        }

        current=$(readlink -f /run/current-system)
        cur_kernel=$(meta_val "$current/nixpilot-meta" kernel)
        [ -n "$cur_kernel" ] || cur_kernel=$(meta_val /BUILD kernel)
        cur_boot_img=$(meta_val "$current/nixpilot-meta" boot_img)

        cmd=''${1:-status}
        shift || true

        case "$cmd" in
          status|list)
            echo "=== active (/BUILD) ==="
            cat /BUILD 2>/dev/null || true
            echo "=== boot counter / GPT ==="
            ${bootctlPkg}/bin/nixpilot-bootctl status || true
            echo "=== last-working GC root ==="
            ${lastWorkingPkg}/bin/nixpilot-last-working status || true
            echo "=== available profiles (root: $base) ==="
            bk=$(meta_val "$base/nixpilot-meta" kernel)
            bc=$(meta_val "$base/nixpilot-meta" camera)
            btag=""
            if [ -n "$bk" ] && [ -n "$cur_kernel" ] && [ "$bk" != "$cur_kernel" ]; then
              btag=" [reboot: $bk/$bc]"
            elif [ -n "$bk" ]; then
              btag=" [$bk/$bc]"
            fi
            echo "  base$btag"
            if [ -d "$base/specialisation" ]; then
              for p in "$base"/specialisation/*; do
                [ -e "$p" ] || continue
                pname=$(basename "$p")
                pk=$(meta_val "$p/nixpilot-meta" kernel)
                pc=$(meta_val "$p/nixpilot-meta" camera)
                ptag=""
                if [ -n "$pk" ] && [ -n "$cur_kernel" ] && [ "$pk" != "$cur_kernel" ]; then
                  ptag=" [reboot: $pk/$pc]"
                elif [ -n "$pk" ]; then
                  ptag=" [$pk/$pc]"
                fi
                echo "  $pname$ptag"
              done
            fi
            exit 0
            ;;
          confirm)
            exec ${bootctlPkg}/bin/nixpilot-bootctl confirm
            ;;
          rollback)
            exec ${bootctlPkg}/bin/nixpilot-bootctl rollback "$@"
            ;;
          mark-working)
            exec ${lastWorkingPkg}/bin/nixpilot-last-working mark "$@"
            ;;
        esac

        if [ "$cmd" = "last-working" ]; then
          if [ ! -L /nix/var/nix/gcroots/nixpilot-last-working ]; then
            echo "error: no last-working GC root recorded yet (complete a clean drive or run 'nixpilot-profile mark-working')" >&2
            exit 1
          fi
          target=$(readlink -f /nix/var/nix/gcroots/nixpilot-last-working)
          if [ ! -x "$target/bin/switch-to-configuration" ]; then
            echo "error: last-working target '$target' is missing from /nix/store" >&2
            exit 1
          fi
        elif [ "$cmd" = "base" ]; then
          target="$base"
        elif [ -d "$base/specialisation/$cmd" ]; then
          target="$base/specialisation/$cmd"
        else
          echo "error: unknown profile '$cmd' (run 'nixpilot-profile list')" >&2
          exit 1
        fi

        target=$(readlink -f "$target")
        target_kernel=$(meta_val "$target/nixpilot-meta" kernel)
        target_boot_img=$(meta_val "$target/nixpilot-meta" boot_img)

        boot_flag=0
        once_flag=0
        no_reboot_flag=0
        no_params_flag=0
        for arg in "$@"; do
          case "$arg" in
            --boot) boot_flag=1 ;;
            --once) once_flag=1 ;;
            --no-reboot) no_reboot_flag=1 ;;
            --no-params) no_params_flag=1 ;;
            *)
              echo "error: unknown flag '$arg' (allowed: --boot, --once, --no-reboot, --no-params)" >&2
              exit 1
              ;;
          esac
        done

        if [ "$cmd" = "last-working" ] && [ "$no_params_flag" -eq 0 ]; then
          ${lastWorkingPkg}/bin/nixpilot-last-working restore-params || true
        fi

        # Safety gate: allow switching offroad/parked, or onroad while moving IFF openpilot
        # and cruise (including Cruise Main / MADS) are confirmed disabled across ~0.5 s.
        onroad_moving=0
        if [ -x /run/current-system/sw/bin/nixpilot-python ]; then
          safety_out=$(/run/current-system/sw/bin/nixpilot-python - <<'PY'
    import subprocess, sys
    from openpilot.cereal import messaging

    sm = messaging.SubMaster(["carState", "deviceState", "selfdriveState", "carControl", "pandaStates"])
    for _ in range(15):
      sm.update(100)
      if sm.updated["carState"]:
        break

    if not sm.updated["carState"]:
      onroad_state = bool(sm.updated["deviceState"] and sm["deviceState"].started)
      card_running = subprocess.run(
        ["pgrep", "-f", r"selfdrive\.(car\.card|controls\.controlsd)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
      ).returncode == 0
      if onroad_state or card_running:
        sys.exit("error: onroad/card active but carState did not update; refusing profile switch")
      print("STATE=offroad")
      sys.exit(0)

    stable = 0
    for _ in range(15):
      v = float(sm["carState"].vEgo)
      if v < 0.1:
        print(f"STATE=parked vEgo={v:.2f}")
        sys.exit(0)
      required = ("carState", "selfdriveState", "carControl", "pandaStates")
      missing = [s for s in required if not sm.seen[s] or not sm.alive[s]]
      if missing:
        stable = 0
        reason = f"missing/stale topics {missing}"
      else:
        cs = sm["carState"]
        sd = sm["selfdriveState"]
        cc = sm["carControl"]
        ps_list = list(sm["pandaStates"])
        blockers = []
        if cs.cruiseState.available:
          blockers.append("cruiseMain=ON")
        if cs.cruiseState.enabled:
          blockers.append("cruiseActive=ON")
        if sd.enabled or sd.active:
          blockers.append(f"selfdrive=(en={sd.enabled},act={sd.active})")
        if cc.enabled or cc.latActive or cc.longActive:
          blockers.append(f"carControl=(en={cc.enabled},lat={cc.latActive},long={cc.longActive})")
        if not ps_list:
          blockers.append("pandaStates=empty")
        elif any(ps.controlsAllowed for ps in ps_list):
          blockers.append("panda.controlsAllowed=True")
        if not blockers:
          stable += 1
          if stable >= 5:
            print(f"STATE=onroad_disengaged vEgo={v:.2f}")
            sys.exit(0)
        else:
          stable = 0
          reason = ", ".join(blockers)
      sm.update(100)

    sys.exit(f"error: refusing onroad switch while moving (vEgo={v:.2f} m/s): {reason} — disable Cruise Main / openpilot first")
    PY
          )
          echo "$safety_out"
          case "$safety_out" in
            STATE=onroad_disengaged*) onroad_moving=1 ;;
          esac
        fi

        # Sync dual-slot XBL splash + EnvDxe/brightness patch (read-first, writes only when changed).
        if [ -x "$target/sw/bin/nixpilot-sync-splash" ]; then
          "$target/sw/bin/nixpilot-sync-splash" || true
        fi

        # Cross-kernel or updated boot.img switch
        defer_boot_arm=0
        if { [ -n "$cur_kernel" ] && [ -n "$target_kernel" ] && [ "$cur_kernel" != "$target_kernel" ]; } || \
           { [ -n "$cur_boot_img" ] && [ -n "$target_boot_img" ] && [ "$cur_boot_img" != "$target_boot_img" ]; }; then
          if [ "$onroad_moving" -eq 1 ]; then
            if [ -n "$cur_kernel" ] && [ -n "$target_kernel" ] && [ "$cur_kernel" != "$target_kernel" ]; then
              echo "error: cross-kernel switch ($cur_kernel -> $target_kernel) requires vehicle parked" >&2
              exit 1
            fi
            echo "onroad disengaged + same kernel ($cur_kernel): switching userspace live and arming boot.img with --no-reboot afterward..."
            defer_boot_arm=1
          else
            arm_args=()
            [ "$once_flag" -eq 1 ] && arm_args+=(--once)
            [ "$no_reboot_flag" -eq 1 ] && arm_args+=(--no-reboot)
            echo "kernel/boot.img switch ($cur_kernel -> $target_kernel) to profile '$cmd'..."
            exec ${bootctlPkg}/bin/nixpilot-bootctl arm "$target" "$current" "''${arm_args[@]}"
          fi
        fi

        if [ "$once_flag" -eq 1 ]; then
          echo "note: --once applies to cross-kernel switches; performing live non-persistent switch"
        fi

        if [ "$boot_flag" -eq 1 ]; then
          tmp_init="/sbin/.init.tmp.$$"
          rm -f "$tmp_init"
          ln -s "$target/init" "$tmp_init"
          mv -Tf "$tmp_init" /sbin/init
          sync
          echo "set default boot profile -> $cmd ($target)"
        fi

        echo "switching live to profile '$cmd' ($target)..."
        systemctl reset-failed nixpilot-profile-switch.service 2>/dev/null || true
        # Never attach --pipe to the caller: when invoked from the touchscreen UI (inside comma.service),
        # switch-to-configuration stops comma.service, closing the pipe and aborting switch-to-configuration
        # with SIGPIPE before comma.service is restarted. Always log to journald, and detach immediately
        # when invoked from inside comma.service.
        if [ "$defer_boot_arm" -eq 1 ]; then
          arm_cmd="${bootctlPkg}/bin/nixpilot-bootctl arm '$target' '$current' --no-reboot"
          [ "$once_flag" -eq 1 ] && arm_cmd="$arm_cmd --once"
          if grep -q "comma\.service" /proc/self/cgroup 2>/dev/null; then
            exec systemd-run --collect --unit=nixpilot-profile-switch --no-block /bin/sh -c "'$target/bin/switch-to-configuration' switch && $arm_cmd"
          fi
          exec systemd-run --collect --unit=nixpilot-profile-switch --wait /bin/sh -c "'$target/bin/switch-to-configuration' switch && $arm_cmd"
        fi
        if grep -q "comma\.service" /proc/self/cgroup 2>/dev/null; then
          exec systemd-run --collect --unit=nixpilot-profile-switch --no-block "$target/bin/switch-to-configuration" switch
        fi
        exec systemd-run --collect --unit=nixpilot-profile-switch --wait "$target/bin/switch-to-configuration" switch
  '';
in
{
  options.nixpilot.bootImg = lib.mkOption {
    type = lib.types.nullOr lib.types.package;
    default = null;
    description = "Signed Android boot.img for this NixOS system's kernel and device (used for cross-kernel specialisations and rollback)";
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
      boot_img=${lib.optionalString (!cfg.uefiBoot.enable) "${cfg.firmwarePkgs.bootImg}"}
      boot_loader=${if cfg.uefiBoot.enable then "systemd-boot" else "abl"}
      EOF
    '';

    # Run early so a broken cross-kernel trial boot rolls slot _a back to the previous kernel cleanly.
    # On mainline, use a systemd unit (instead of boot.postBootCommands) for nixos-init compatibility.
    boot.postBootCommands = lib.mkIf (!cfg.isMainline) (
      lib.mkBefore ''
        ${bootctlPkg}/bin/nixpilot-bootctl boot-gate || true
      ''
    );

    systemd.services.nixpilot-boot-gate = lib.mkIf cfg.isMainline {
      description = "NixOS cross-kernel boot trial gate (auto-rollback after failed trial boots)";
      before = [ "sysinit.target" ];
      wantedBy = [ "sysinit.target" ];
      unitConfig = {
        DefaultDependencies = false;
        ConditionPathExists = "/etc/nixpilot-boot-trial";
      };
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        ExecStart = "-${bootctlPkg}/bin/nixpilot-bootctl boot-gate";
      };
    };

    # Active only while /etc/nixpilot-boot-trial exists: starts early right after nixpilot-boot-gate
    # (independent of local-fs/boot/network) and reboots or rolls back after 90s if unconfirmed.
    systemd.services.nixpilot-boot-watchdog = {
      description = "NixOS cross-kernel boot trial watchdog (auto-rollback if unconfirmed)";
      after = [ "nixpilot-boot-gate.service" ];
      before = [ "shutdown.target" ];
      conflicts = [ "shutdown.target" ];
      wantedBy = [ "sysinit.target" ];
      unitConfig = {
        DefaultDependencies = false;
        ConditionPathExists = "/etc/nixpilot-boot-trial";
      };
      serviceConfig = {
        Type = "simple";
        ExecStart = "${bootctlPkg}/bin/nixpilot-bootctl watchdog --timeout 90";
      }
      // mkMainlineSandbox {
        enable = cfg.isMainline;
        noNewPrivileges = false;
        protectSystem = false;
        privateTmp = null;
        protectKernelTunables = false;
        caps = null;
        addressFamilies = [
          "AF_UNIX"
          "AF_NETLINK"
        ];
      };
    };

    # Mark the active A/B slot successful (and confirm any NixOS cross-kernel boot trial) as root
    # once openpilot (comma.service) is up and a default route appears (ECM modem lease or Wi-Fi/PPP).
    # If offline (no Wi-Fi / no SIM subscription), fall back after 30 s to confirming as long as
    # comma.service remains active so lack of network never triggers an unwanted A/B rollback.
    systemd.services.nixpilot-boot-confirm = {
      description = "Confirm A/B slot success and NixOS boot trial once openpilot is healthy";
      after = [
        "boot.service"
        "comma.service"
      ];
      wants = [ "comma.service" ];
      wantedBy = [ "multi-user.target" ];
      path = [
        pkgs.iproute2
        pkgs.gnugrep
        pkgs.coreutils
        pkgs.chrony
        pkgs.util-linux
        config.nix.package
        config.systemd.package
      ];
      # Type=simple + netlink `ip -o monitor route` (zero polling, never blocks multi-user.target).
      serviceConfig = {
        Type = "simple";
        ExecStart = pkgs.writeShellScript "nixpilot-boot-confirm" ''
          confirm_slot() {
            systemctl is-active --quiet comma.service || exit 1
            had_trial=0
            [ -f /etc/nixpilot-boot-trial ] && had_trial=1
            if [ -x /run/current-system/sw/bin/nixpilot-bootctl ]; then
              /run/current-system/sw/bin/nixpilot-bootctl confirm
            elif [ -x /run/current-system/sw/bin/qbootctl ]; then
              /run/current-system/sw/bin/qbootctl -m
            elif [ -x /run/current-system/sw/bin/abctl ]; then
              /run/current-system/sw/bin/abctl --set_success
            fi
            # Only after a cross-kernel base-system trial confirms, promote /nix/var/nix/profiles/system
            # (leaving it untouched during unconfirmed trials or cross-kernel specialisations).
            if [ "$had_trial" -eq 1 ] && [ -f /etc/nixpilot-base-system ]; then
              cur=$(readlink -f /run/current-system 2>/dev/null || true)
              base=$(cat /etc/nixpilot-base-system 2>/dev/null || true)
              if [ -n "$cur" ] && [ "$cur" = "$base" ]; then
                NIX_REMOTE=daemon nix-env -p /nix/var/nix/profiles/system --set "$cur" || true
              fi
              rm -f /nix/var/nix/gcroots/nixpilot-boot-trial
            fi
            ${cfg.python}/bin/python3 ${./scripts/boot-metrics.py} || true
            exit 0
          }
          if ip route show default 2>/dev/null | grep -q '^default '; then
            confirm_slot
          fi
          while IFS= read -r line; do
            case "$line" in
              default\ *|unicast\ default\ *)
                confirm_slot
                ;;
            esac
          done < <(timeout 30 ip -o monitor route)
          # Offline fallback (no Wi-Fi / unsubscribed SIM): confirm if comma.service stayed healthy.
          confirm_slot
        '';
      };
    };

    # Automatically promote /run/current-system to /nix/var/nix/gcroots/nixpilot-last-working
    # after a completed drive with zero safety/car/panda/comma errors.
    # On mainline kernels, driven purely by systemd.paths (inotify on IsOnroad — 0 B RAM & 0 wakeups parked).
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
      description = "Watch IsOnroad for event-driven last-working drive promotion";
      wantedBy = [ "multi-user.target" ];
      pathConfig.PathChanged = [ "/data/params/d/IsOnroad" ];
    };

    # Socket-activated privileged helper so openpilot UI can switch profiles without sudo.
    systemd.sockets.nixpilot-profiled = {
      description = "Privileged NixOS profile switcher socket for openpilot UI";
      wantedBy = [ "sockets.target" ];
      socketConfig = {
        ListenStream = "/run/nixpilot-profiled/sock";
        SocketMode = "0660";
        SocketGroup = "wheel";
        DirectoryMode = "0755";
        Accept = true;
      };
    };

    systemd.tmpfiles.rules = [
      "d /data/nixpilot 0755 root root -"
    ];

    systemd.services."nixpilot-profiled@" = {
      description = "Privileged NixOS profile switcher handler";
      serviceConfig = {
        ExecStart = pkgs.writeScript "nixpilot-profiled" ''
          #!${pkgs.python3}/bin/python3
          import json, pathlib, re, subprocess, sys

          def reply(obj):
            try:
              sys.stdout.write(json.dumps(obj) + "\n")
              sys.stdout.flush()
            except BrokenPipeError:
              pass

          raw = sys.stdin.readline(4096)
          if not raw:
            sys.exit(0)
          try:
            req = json.loads(raw)
          except (ValueError, TypeError) as e:
            reply({"ok": False, "error": f"invalid json: {e}"})
            sys.exit(0)
          if not isinstance(req, dict):
            reply({"ok": False, "error": "invalid request"})
            sys.exit(0)
          profile = str(req.get("profile", ""))
          reserved = {"rollback", "confirm", "mark-working", "status", "list"}
          if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", profile)
            or ".." in profile
            or profile in reserved
          ):
            reply({"ok": False, "error": "invalid profile"})
            sys.exit(0)
          allowed = {"base", "last-working"}
          base_file = pathlib.Path("/etc/nixpilot-base-system")
          if base_file.is_file():
            spec_dir = pathlib.Path(base_file.read_text().strip()) / "specialisation"
            if spec_dir.is_dir():
              allowed.update(p.name for p in spec_dir.iterdir() if p.is_dir())
          if profile not in allowed:
            reply({"ok": False, "error": f"unknown profile: {profile}"})
            sys.exit(0)
          cmd = ["${profileScript}/bin/nixpilot-profile", profile]
          if req.get("boot", True):
            cmd.append("--boot")
          r = subprocess.run(cmd, check=False)
          reply({"ok": r.returncode == 0})
        '';
        StandardInput = "socket";
        StandardOutput = "socket";
      };
    };

    environment.systemPackages = [
      bootctlPkg
      lastWorkingPkg
      profileScript
    ];
  };
}
