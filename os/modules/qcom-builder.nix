# Offroad-only native `tribuchet-worker` for Adreno GPU `[qcom-gpu]` builds.
#
# Uses tribuchet (Mic92/tribuchet#452) with `mandatory-features = [ "qcom-gpu" ]`
# and `extra-sandbox-paths` so a remote tribuchet hub routes ONLY Adreno GPU model
# compilations (`openpilot-qcom-models*`) here — never general `aarch64-linux` builds —
# and ONLY while the vehicle is parked (`IsOnroad != 1`).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.qcomBuilder;
  workerEnabled = cfg.enable && config.nixpilot.cgroupCpus && cfg.package != null && cfg.hub != null;

  offroadGate = pkgs.writeShellScript "nixpilot-tribuchet-gate" ''
    set -u
    is_onroad() {
      [ -f /data/params/d/IsOnroad ] && [ "$(cat /data/params/d/IsOnroad 2>/dev/null || true)" = "1" ]
    }
    if is_onroad; then
      if systemctl is-active --quiet tribuchet-worker.service; then
        echo "nixpilot-tribuchet-gate: vehicle is onroad, stopping tribuchet-worker"
        systemctl stop --no-block tribuchet-worker.service || true
      fi
    else
      if [ -S /var/run/tailscale/tailscaled.sock ] && ! systemctl is-active --quiet tribuchet-worker.service; then
        echo "nixpilot-tribuchet-gate: vehicle parked & tailscale up, starting tribuchet-worker"
        systemctl start --no-block tribuchet-worker.service || true
      fi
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

        services.tribuchet-worker = {
          enable = true;
          inherit (cfg) package;
          agents = 1;
          keyFile = lib.mkIf (cfg.auth == "mtls") cfg.keyFile;
          settings = {
            inherit (cfg) hub auth;
            max-jobs = 1;
            import-jobs = 2;
            chunk-store-bytes = 512 * 1024 * 1024;
            mandatory-features = cfg.mandatoryFeatures;
            extra-sandbox-paths = cfg.extraSandboxPaths;
          }
          // lib.optionalAttrs (cfg.auth == "mtls") {
            ca-cert = cfg.caCertFile;
            cert = cfg.certFile;
          };
        };

        systemd.services = {
          # Started/stopped dynamically by nixpilot-tribuchet-gate based on IsOnroad.
          tribuchet-worker.wantedBy = lib.mkForce [ ];

          # Overnight parked builds can use all 8 cores (stopping worker stops agent via PartOf=).
          "tribuchet-agent@" = {
            partOf = [ "tribuchet-worker.service" ];
            serviceConfig = {
              Slice = "app.slice";
              CPUAffinity = "0-7";
              Nice = 5;
              IOSchedulingClass = "best-effort";
              IOSchedulingPriority = 4;
            };
          };

          nixpilot-tribuchet-gate = {
            description = "Start tribuchet-worker only while parked (IsOnroad != 1)";
            wantedBy = [
              "multi-user.target"
              "tailscaled.service"
            ];
            after = [
              "tailscaled.service"
              "comma.service"
            ];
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

        # Event-driven watcher (replaces 5s polling loop): reacts immediately whenever IsOnroad
        # flips or Tailscale recreates its socket, with zero idle wakeups while parked or driving.
        systemd.paths.nixpilot-tribuchet-gate = {
          description = "Watch IsOnroad and tailscaled socket for offroad tribuchet-worker gating";
          wantedBy = [ "multi-user.target" ];
          pathConfig.PathChanged = [
            "/data/params/d/IsOnroad"
            "/var/run/tailscale/tailscaled.sock"
          ];
        };
      })
    ]
  );
}
