# Local HTTP bridge for pushing NavDestination over Tailscale / LAN (iPhone Shortcuts, Apple Maps Share Sheet).
#
# Runs as user `comma` so it writes `/data/params/d/NavDestination` via openpilot Params and reads
# non-blocking `gpsLocation*` / `navInstruction` status over msgq.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.navBridge;
  np = config.nixpilot;
  inherit (import ./lib/sandbox.nix { inherit lib; }) mkMainlineSandbox;
  navBridgeScript = pkgs.writeScript "nixpilot-nav-bridge" ''
    #!${np.python}/bin/python3
    ${builtins.readFile ../../pkgs/nixpilot-nav-bridge/nav_bridge.py}
  '';
in
{
  options.nixpilot.navBridge = {
    enable = lib.mkEnableOption "local HTTP NavDestination bridge (Tailscale / LAN)";
    bindAddress = lib.mkOption {
      type = lib.types.str;
      default = "0.0.0.0";
      description = "Address for nixpilot-nav-bridge HTTP listener (reachable on Tailscale and LAN).";
    };
    port = lib.mkOption {
      type = lib.types.port;
      default = 8082;
      description = "TCP port for nixpilot-nav-bridge HTTP listener.";
    };
  };

  config = lib.mkIf cfg.enable {
    networking.firewall.allowedTCPPorts = [ cfg.port ];

    # Socket-activated on demand: 0ms / 0 RAM at boot; systemd listens on bindAddress:port and
    # spawns nixpilot-nav-bridge.service on first HTTP connection (exits cleanly after 15m idle).
    systemd.sockets.nixpilot-nav-bridge = {
      description = "HTTP listener socket for nixpilot-nav-bridge (Tailscale / LAN)";
      wantedBy = [ "sockets.target" ];
      socketConfig = {
        ListenStream = "${cfg.bindAddress}:${toString cfg.port}";
        ReusePort = true;
      };
    };

    # Mainline systemd sandboxing is applied conditionally via mkMainlineSandbox (omitted on AGNOS 4.9).
    systemd.services.nixpilot-nav-bridge = {
      description = "Local HTTP bridge for openpilot NavDestination (Tailscale / LAN)";
      after = [ "boot.service" ];
      environment = {
        PYTHONDONTWRITEBYTECODE = "1";
        PYTHONPATH = np.openpilotPythonPath;
      };
      serviceConfig = {
        User = "comma";
        Group = "comma";
        Nice = 10;
        ExecStart = "${navBridgeScript} --bind ${lib.escapeShellArg cfg.bindAddress} --port ${toString cfg.port} --idle-timeout 900";
        Restart = "on-failure";
        RestartSec = "3s";
      }
      // lib.optionalAttrs (config.nixpilot.isMainline or false) {
        Type = "notify";
        WatchdogSec = "60s";
      }
      // mkMainlineSandbox {
        enable = config.nixpilot.isMainline or false;
        rwPaths = [
          "/data"
          "/dev/shm"
        ];
        privateDevices = true;
        addressFamilies = [
          "AF_UNIX"
          "AF_INET"
          "AF_INET6"
        ];
      };
    };
  };
}
