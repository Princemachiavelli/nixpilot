# Offline OpenStreetMap speed-limit & curve-speed daemon (pfeiferj/mapd v2) for Native NixOS.
#
# Runs as a lightweight Linux 4.9-compatible systemd service as user `comma`, publishing
# `mapdOut` (20 Hz) and `mapdExtendedOut` (1 Hz) over openpilot's msgq/cereal ring buffers
# using Nix-bundled offline OSM tiles (zero runtime downloads).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.mapd;
in
{
  options.nixpilot.mapd = {
    enable = lib.mkEnableOption "offline OSM speed-limit and curve-speed service (mapd)";
    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.pkgsStatic.nixpilot-mapd;
      description = "Static aarch64 mapd binary built for upstream commaai/msgq (NUM_READERS=25)";
    };
    region = lib.mkOption {
      type = lib.types.enum [ "southern-california" ];
      default = "southern-california";
      description = "Pre-fetched offline OSM region bundled into /nix/store";
    };
    osmData = lib.mkOption {
      type = lib.types.package;
      default = pkgs.buildPackages.nixpilotOsmData cfg.region;
      description = "Offline OSM tile directory containing offline/<lat>/<lon>/<cell>";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ cfg.package ];

    # Linux 4.9 compatible unit (no systemd 5.x sandboxing directives like ProtectProc/PrivateTmp)
    systemd.services.mapd =
      let
        defaultSettings = pkgs.writeText "mapd-default-settings.json" (
          builtins.toJSON {
            settings_version = 2;
            vision_curve_speed_control_enabled = false;
            map_curve_speed_control_enabled = true;
            speed_limit_control_enabled = true;
            external_speed_limit_control_enabled = false;
            conditional_speed_limit_control_enabled = false;
            speed_limit = {
              speed_limit_priority = "map";
              speed_limit_change_requires_accept = false;
              hold_speed_limit_while_changing_set_speed = true;
              speed_limit_offset = 0;
            };
          }
        );
        initSettings = pkgs.writeShellScript "mapd-init-settings" ''
          if [ -d /data/params/d ] && [ ! -f /data/params/d/MapdSettings ]; then
            cp ${defaultSettings} /data/params/d/MapdSettings
            chmod 0644 /data/params/d/MapdSettings
          fi
        '';
      in
      {
        description = "Offline OSM speed-limit and curve-speed daemon (mapd)";
        after = [ "boot.service" ];
        wantedBy = [ "multi-user.target" ];
        environment = {
          USE_MSGQ_PREFIX = "true";
          MAPD_BASE_PATH = "${cfg.osmData}";
          GOMAXPROCS = "2";
          GOMEMLIMIT = "64MiB";
        };
        serviceConfig = {
          User = "comma";
          Nice = 10;
          ExecStartPre = "${initSettings}";
          ExecStart = "${cfg.package}/bin/mapd";
          Restart = "always";
          RestartSec = "2s";
        };
      };
  };
}
