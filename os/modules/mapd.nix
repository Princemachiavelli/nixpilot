# OpenStreetMap speed-limit & curve-speed daemon (pfeiferj/mapd v2) for Native NixOS.
#
# Runs as a lightweight Linux 4.9-compatible systemd service as user `comma`, publishing
# `mapdOut` (20 Hz) and `mapdExtendedOut` (1 Hz) over openpilot's msgq/cereal ring buffers.
#
# Offline OSM data is completely configurable:
#   - Set `nixpilot.mapd.tiles = { "<lat>/<lon>" = "sha256-..."; }` for any 2-degree tiles worldwide
#   - Set `nixpilot.mapd.region = "southern-california"` for a built-in example region
#   - Set `nixpilot.mapd.osmData = <drv>` for a custom pre-built offline tile derivation
#   - Leave all three null to let mapd manage runtime OSM tiles under /data/media/0/osm
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.mapd;
  npPkgs = config.nixpilot.pkgs;
  s = cfg.settings;

  resolvedOsmData =
    if cfg.osmData != null then
      cfg.osmData
    else if cfg.tiles != null then
      npPkgs.osmTiles {
        name = if cfg.region != null then cfg.region else "custom";
        inherit (cfg) tiles;
      }
    else if cfg.region != null then
      npPkgs.osmData cfg.region
    else
      null;
in
{
  options.nixpilot.mapd = {
    enable = lib.mkEnableOption "OSM speed-limit and curve-speed service (mapd)";

    package = lib.mkOption {
      type = lib.types.package;
      default = npPkgs.nixpilot-mapd-static;
      description = "Static aarch64 mapd binary built for upstream commaai/msgq (NUM_READERS=25).";
    };

    region = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "southern-california";
      description = "Optional named offline OSM region bundled into /nix/store (null uses runtime /data storage unless `tiles` or `osmData` is set).";
    };

    tiles = lib.mkOption {
      type = lib.types.nullOr (lib.types.attrsOf lib.types.str);
      default = null;
      example = {
        "36/-124" = "sha256-...";
      };
      description = "Optional attrset mapping 2-degree `<lat>/<lon>` tile coordinates to SRI hashes from map-data.pfeifer.dev.";
    };

    osmData = lib.mkOption {
      type = lib.types.nullOr lib.types.package;
      default = null;
      description = "Optional custom offline OSM tile directory containing offline/<lat>/<lon>/<cell>.";
    };

    settings = {
      visionCurveSpeedControl = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Enable vision-based curve speed control (V-TSC).";
      };
      mapCurveSpeedControl = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Enable OSM map-based curve speed control (M-TSC).";
      };
      speedLimitControl = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Enable OSM speed-limit control (SLC).";
      };
      externalSpeedLimitControl = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Enable external speed-limit input.";
      };
      conditionalSpeedLimitControl = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Enable conditional OSM speed limits.";
      };
      speedLimitPriority = lib.mkOption {
        type = lib.types.enum [
          "map"
          "dashboard"
          "highest"
          "lowest"
        ];
        default = "map";
        description = "Speed-limit source priority.";
      };
      speedLimitChangeRequiresAccept = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Require driver confirmation before adopting a new speed limit.";
      };
      holdSpeedLimitWhileChangingSetSpeed = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Hold active speed-limit cap while adjusting cruise set speed.";
      };
      speedLimitOffset = lib.mkOption {
        type = lib.types.number;
        default = 0;
        description = "Speed-limit offset in m/s.";
      };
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
            vision_curve_speed_control_enabled = s.visionCurveSpeedControl;
            map_curve_speed_control_enabled = s.mapCurveSpeedControl;
            speed_limit_control_enabled = s.speedLimitControl;
            external_speed_limit_control_enabled = s.externalSpeedLimitControl;
            conditional_speed_limit_control_enabled = s.conditionalSpeedLimitControl;
            speed_limit = {
              speed_limit_priority = s.speedLimitPriority;
              speed_limit_change_requires_accept = s.speedLimitChangeRequiresAccept;
              hold_speed_limit_while_changing_set_speed = s.holdSpeedLimitWhileChangingSetSpeed;
              speed_limit_offset = s.speedLimitOffset;
            };
          }
        );
      in
      {
        description = "OSM speed-limit and curve-speed daemon (mapd)";
        after = [
          "boot.service"
          "comma.service"
        ];
        partOf = [ "comma.service" ];
        wantedBy = [ "multi-user.target" ];
        environment = {
          USE_MSGQ_PREFIX = "true";
          MAPD_DEFAULTS_PATH = "${defaultSettings}";
          GOMAXPROCS = "2";
          GOMEMLIMIT = "64MiB";
        }
        // lib.optionalAttrs (resolvedOsmData != null) {
          MAPD_BASE_PATH = "${resolvedOsmData}";
        };
        serviceConfig = {
          User = "comma";
          Nice = 10;
          ExecStart = "${cfg.package}/bin/mapd";
          Restart = "always";
          RestartSec = "2s";
        }
        // lib.optionalAttrs ((config.nixpilot.kernel or "agnos") != "agnos") {
          NoNewPrivileges = true;
          CapabilityBoundingSet = "";
          ProtectSystem = "strict";
          ReadWritePaths = [
            "/data"
            "/dev/shm"
          ];
          ProtectHome = true;
          PrivateTmp = true;
          PrivateDevices = true;
          ProtectClock = true;
          ProtectHostname = true;
          ProtectKernelLogs = true;
          ProtectKernelTunables = true;
          ProtectKernelModules = true;
          ProtectControlGroups = true;
          RestrictNamespaces = true;
          RestrictRealtime = true;
          RestrictSUIDSGID = true;
          LockPersonality = true;
          SystemCallArchitectures = "native";
          RestrictAddressFamilies = [
            "AF_UNIX"
            "AF_INET"
            "AF_INET6"
            "AF_NETLINK"
          ];
        };
      };
  };
}
