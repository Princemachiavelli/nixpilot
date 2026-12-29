# Offroad-only native `tribuchet-worker` for Adreno GPU `[qcom-gpu]` builds.
#
# Uses tribuchet (Mic92/tribuchet#452) with `mandatory-features = [ "qcom-gpu" ]`
# and `extra-sandbox-paths` so a remote tribuchet hub routes ONLY Adreno GPU model
# compilations (`openpilot-qcom-models*`) here — never general `aarch64-linux` builds —
# and ONLY while the vehicle is parked (`IsOffroad = 1`).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.qcomBuilder;
  workerEnabled = cfg.enable && config.nixpilot.cgroupCpus && cfg.package != null && cfg.hub != null;

  workerStateDir = "/data/tribuchet/worker";
  workerBuildsDir = "${workerStateDir}/builds";

  powersaveSync = pkgs.writeShellScript "nixpilot-tribuchet-powersave" ''
    set -u
    BUILDS_DIR="${workerBuildsDir}"
    HELD_FLAG="/run/tribuchet/powersave-held"
    RUN_FLAG="/run/nixpilot-powersave-disabled"
    PERSIST_FLAG="/data/nixpilot/powersave-disabled"
    POWERSAVE="${config.nixpilot.pkgs.nixpilot-powersave}/bin/nixpilot-powersave"

    has_active_jobs() {
      [ -d "$BUILDS_DIR" ] && [ -n "$(ls -A "$BUILDS_DIR" 2>/dev/null || true)" ]
    }

    if systemctl is-active --quiet tribuchet-worker.service && has_active_jobs; then
      # Respect an existing manual powersave disable lock so we don't re-enable when builds finish.
      if [ ! -e "$HELD_FLAG" ] && { [ -e "$RUN_FLAG" ] || [ -e "$PERSIST_FLAG" ]; }; then
        exit 0
      fi
      mkdir -p /run/tribuchet
      touch "$HELD_FLAG"
      "$POWERSAVE" disable >/dev/null || true
    else
      if [ -e "$HELD_FLAG" ]; then
        rm -f "$HELD_FLAG"
        "$POWERSAVE" enable >/dev/null || true
      fi
    fi
  '';

  offroadGate = pkgs.writeShellScript "nixpilot-tribuchet-gate" ''
    set -u
    # manager.py writes it. Without it, the state is not known: do not build.
    if [ "$(cat /data/params/d/IsOffroad 2>/dev/null || true)" != 1 ]; then
      if systemctl is-active --quiet tribuchet-worker.service; then
        echo "nixpilot-tribuchet-gate: vehicle is onroad, stopping tribuchet-worker"
        systemctl stop --no-block tribuchet-worker.service || true
      fi
      systemctl start --no-block nixpilot-tribuchet-powersave.service || true
    else
      if ${
        lib.optionalString (cfg.auth == "tailscale") "[ -S /var/run/tailscale/tailscaled.sock ] && "
      }! systemctl is-active --quiet tribuchet-worker.service; then
        echo "nixpilot-tribuchet-gate: vehicle parked${
          lib.optionalString (cfg.auth == "tailscale") " & tailscale up"
        }, starting tribuchet-worker"
        systemctl start --no-block tribuchet-worker.service || true
      fi
    fi
  '';

  ioGuard = pkgs.writeShellScript "nixpilot-tribuchet-io-guard" ''
    set -u
    LIMIT=${toString cfg.maxWriteBytes}
    total=0
    for f in \
      /sys/fs/cgroup/system.slice/tribuchet-worker.service/io.stat \
      /sys/fs/cgroup/app.slice/tribuchet-agent@*.service/io.stat; do
      [ -r "$f" ] || continue
      bytes=$(${pkgs.gawk}/bin/awk '{
        for (i = 1; i <= NF; i++) {
          if (index($i, "wbytes=") == 1) sum += substr($i, 8)
        }
      } END { printf "%.0f", sum + 0 }' "$f" 2>/dev/null || echo 0)
      total=$((total + bytes))
    done
    if [ "$total" -gt "$LIMIT" ]; then
      echo "nixpilot-tribuchet-io-guard: write budget exceeded ($total > $LIMIT bytes); stopping tribuchet-worker" >&2
      systemctl stop --no-block tribuchet-worker.service || true
    fi
  '';
in
{
  options.nixpilot.qcomBuilder = {
    enable = lib.mkEnableOption "offroad-only tribuchet [qcom-gpu] worker for remote QCOM model builds";

    package = lib.mkOption {
      type = lib.types.nullOr lib.types.package;
      default = null;
      description = "tribuchet package supporting mandatory-features and extra-sandbox-paths.";
    };

    hub = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "https://oci-hub:7437";
      description = "tribuchet-hub gRPC URL (e.g. over Tailscale). Required to run the worker.";
    };

    auth = lib.mkOption {
      type = lib.types.enum [
        "tailscale"
        "mtls"
      ];
      default = "tailscale";
      description = "tribuchet hub authentication mode (\"mtls\" uses caCertFile/certFile/keyFile; \"tailscale\" uses tailscaled whois).";
    };

    caCertFile = lib.mkOption {
      type = lib.types.str;
      default = "/data/tribuchet/tls/ca.crt";
      description = "Path to Tribuchet CA certificate PEM when auth = \"mtls\".";
    };

    certFile = lib.mkOption {
      type = lib.types.str;
      default = "/data/tribuchet/tls/worker.crt";
      description = "Path to worker client certificate PEM when auth = \"mtls\".";
    };

    keyFile = lib.mkOption {
      type = lib.types.str;
      default = "/data/tribuchet/tls/worker.key";
      description = "Path to worker client private key PEM (loaded via systemd LoadCredential) when auth = \"mtls\".";
    };

    maxJobs = lib.mkOption {
      type = lib.types.ints.positive;
      default = 1;
      description = "Maximum concurrent tribuchet jobs (also sets the number of tribuchet-agent sockets).";
    };

    buildTimeoutSecs = lib.mkOption {
      type = lib.types.ints.positive;
      default = 1800;
      description = "Per-build timeout in seconds passed to tribuchet worker.toml.";
    };

    ioWriteBandwidthMax = lib.mkOption {
      type = lib.types.str;
      default = "10M";
      description = "Systemd cgroup v2 IOWriteBandwidthMax applied to /data for tribuchet worker and agents (requires CONFIG_BLK_DEV_THROTTLING=y).";
    };

    maxWriteBytes = lib.mkOption {
      type = lib.types.ints.positive;
      default = 5 * 1024 * 1024 * 1024;
      description = "Hard cumulative cgroup io.stat write cap (bytes) enforced by nixpilot-tribuchet-io-guard before stopping tribuchet-worker.";
    };

    mandatoryFeatures = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "qcom-gpu" ];
      description = "System features every build must require to be scheduled on this device.";
    };

    extraSandboxPaths = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [
        "/dev/kgsl-3d0?"
        "/dev/dri/renderD128?"
        "/run/opengl-driver/lib?"
      ];
      description = "Host GPU device and driver paths bound into tribuchet's Linux sandbox.";
    };

    extraSubstituters = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "Optional extra Nix binary cache substituters configured on the device.";
    };

    extraTrustedPublicKeys = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "Public signing keys corresponding to extraSubstituters.";
    };
  };

  config = lib.mkIf cfg.enable (
    lib.mkMerge [
      {
        nix.settings = {
          experimental-features = lib.mkAfter [
            "nix-command"
            "flakes"
          ];
          extra-substituters = lib.mkAfter cfg.extraSubstituters;
          extra-trusted-public-keys = lib.mkAfter cfg.extraTrustedPublicKeys;
        };
      }

      (lib.mkIf workerEnabled {
        # Static user so `id -u tribuchet` and `trusted-users = [ "tribuchet" ]` resolve
        # even while tribuchet-worker.service is stopped during driving.
        users.groups.tribuchet = { };
        users.users.tribuchet = {
          isSystemUser = true;
          group = "tribuchet";
        };

        # Persistent worker state, chunk store, and agent build scratch on /data (avoids
        # filling 12 GB /dev/root and eliminates heavy scratch writes on sda6).
        systemd.tmpfiles.rules = [
          "d ${workerStateDir} 0750 tribuchet tribuchet -"
          "d ${workerBuildsDir} 0750 tribuchet tribuchet -"
          "d /data/tribuchet/agents 0755 root root -"
        ];

        fileSystems."/var/lib/tribuchet" = {
          device = "/data/tribuchet/agents";
          fsType = "none";
          options = [
            "bind"
            "nofail"
            "x-systemd.requires-mounts-for=/data"
          ];
          neededForBoot = true;
        };

        services.tribuchet-worker = {
          enable = true;
          inherit (cfg) package;
          agents = cfg.maxJobs;
          keyFile = lib.mkIf (cfg.auth == "mtls") cfg.keyFile;
          settings = {
            inherit (cfg) hub auth;
            state-dir = workerStateDir;
            max-jobs = cfg.maxJobs;
            import-jobs = 2;
            build-timeout-secs = cfg.buildTimeoutSecs;
            chunk-store-bytes = 2 * 1024 * 1024 * 1024;
            mandatory-features = cfg.mandatoryFeatures;
            extra-sandbox-paths = cfg.extraSandboxPaths;
          }
          // lib.optionalAttrs (cfg.auth == "mtls") {
            ca-cert = cfg.caCertFile;
            cert = cfg.certFile;
          };
        };

        systemd.services = {
          # Started/stopped dynamically by nixpilot-tribuchet-gate based on IsOffroad.
          tribuchet-worker = {
            wantedBy = lib.mkForce [ ];
            serviceConfig = {
              IOAccounting = true;
              IOWriteBandwidthMax = "/data ${cfg.ioWriteBandwidthMax}";
              ReadWritePaths = [ workerStateDir ];
              ExecStopPost = "+${config.systemd.package}/bin/systemctl start --no-block nixpilot-tribuchet-powersave.service";
            };
          };

          # Overnight parked builds can use all 8 cores (stopping worker stops agent via PartOf=).
          "tribuchet-agent@" = {
            partOf = [ "tribuchet-worker.service" ];
            unitConfig.RequiresMountsFor = "/var/lib/tribuchet";
            serviceConfig = {
              Slice = "app.slice";
              CPUAffinity = "0-7";
              Nice = 5;
              IOSchedulingClass = "best-effort";
              IOSchedulingPriority = 4;
              IOAccounting = true;
              IOWriteBandwidthMax = "/data ${cfg.ioWriteBandwidthMax}";
            };
          };

          # Hard cumulative write-volume watchdog: stops tribuchet-worker if worker + agent
          # cgroup io.stat wbytes exceed maxWriteBytes (prevents UFS wear regressions).
          nixpilot-tribuchet-io-guard = {
            description = "Stop tribuchet-worker if cumulative cgroup disk writes exceed budget";
            path = [ config.systemd.package ];
            serviceConfig = {
              Type = "oneshot";
              ExecStart = ioGuard;
            };
          };

          # Disable CPU powersave (bring big cores 4-7 online) whenever >=1 tribuchet build is
          # active, and re-enable powersave once all builds finish (preserving manual locks).
          nixpilot-tribuchet-powersave = {
            description = "Toggle nixpilot-powersave off while tribuchet builds are active";
            path = [
              pkgs.coreutils
              config.systemd.package
            ];
            serviceConfig = {
              Type = "oneshot";
              ExecStart = powersaveSync;
            };
          };

          nixpilot-tribuchet-gate = {
            description = "Start tribuchet-worker only while parked (IsOffroad = 1)";
            wantedBy = [ "multi-user.target" ] ++ lib.optional (cfg.auth == "tailscale") "tailscaled.service";
            after = [ "comma.service" ] ++ lib.optional (cfg.auth == "tailscale") "tailscaled.service";
            path = [
              pkgs.coreutils
              config.systemd.package
            ];
            serviceConfig = {
              Type = "oneshot";
              ExecStart = offroadGate;
            };
          };
        };

        # Event-driven watcher (replaces 5s polling loop): reacts immediately whenever IsOffroad
        # flips or Tailscale recreates its socket, with zero idle wakeups while parked or driving.
        systemd.timers.nixpilot-tribuchet-io-guard = {
          description = "Periodic cgroup io.stat write cap check while tribuchet-worker is active";
          bindsTo = [ "tribuchet-worker.service" ];
          partOf = [ "tribuchet-worker.service" ];
          after = [ "tribuchet-worker.service" ];
          wantedBy = [ "tribuchet-worker.service" ];
          timerConfig = {
            OnActiveSec = "30s";
            OnUnitActiveSec = "30s";
          };
        };

        systemd.paths = {
          nixpilot-tribuchet-gate = {
            description = "Watch IsOffroad${
              lib.optionalString (cfg.auth == "tailscale") " and tailscaled socket"
            } for offroad tribuchet-worker gating";
            wantedBy = [ "multi-user.target" ];
            pathConfig.PathChanged = [
              "/data/params/d/IsOffroad"
            ]
            ++ lib.optional (cfg.auth == "tailscale") "/var/run/tailscale/tailscaled.sock";
          };
          nixpilot-tribuchet-powersave = {
            description = "Watch active tribuchet builds to toggle nixpilot-powersave";
            wantedBy = [ "multi-user.target" ];
            pathConfig.PathChanged = workerBuildsDir;
          };
        };
      })
    ]
  );
}
