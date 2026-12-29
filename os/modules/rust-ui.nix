# Native Rust drop-in replacement for openpilot's `mici` (comma four) UI (`pkgs/nixpilot-ui`).
#
# Starts immediately after `magic.service` binds `/tmp/drmfd.sock` (DefaultDependencies=false),
# taking over the 240x536 DSI DRM dumb-buffer display with zero Python/raylib cold-start overhead
# while `comma.service` runs with `NIXPILOT_EXTERNAL_UI=1` so `manager.py` skips Python `ui.py`.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
  # Expose openpilot's UI assets under `/run/current-system/sw/share/nixpilot-ui/assets`
  # for ad-hoc CLI invocations without coupling the Rust `nixpilot-ui` build to `cfg.openpilot`.
  nixpilotUiAssets = pkgs.runCommand "nixpilot-ui-assets" { } ''
    mkdir -p $out/share/nixpilot-ui
    ln -s ${cfg.openpilot}/openpilot/selfdrive/assets $out/share/nixpilot-ui/assets
  '';
in
{
  options.nixpilot.rustUi = {
    enable = lib.mkOption {
      type = lib.types.bool;
      default =
        cfg.isMainline
        && (cfg.device or "mici") == "mici"
        && (cfg.openpilotProvides == null || lib.elem "external-ui" cfg.openpilotProvides);
      description = "Run the native Rust `nixpilot-ui` service in place of openpilot's Python/raylib `ui.py` on comma four (`mici`).";
    };
    package = lib.mkOption {
      type = lib.types.package;
      default = cfg.pkgs.callPackage ../../pkgs/nixpilot-ui {
        capnpSchemas = cfg.openpilot.capnpSchemas or null;
        openpilotSrc = if cfg.openpilot ? capnpSchemas then null else cfg.openpilot;
      };
      description = "The `nixpilot-ui` package compiled against the active openpilot Cereal Cap'n Proto schemas.";
    };
  };

  config = lib.mkIf cfg.rustUi.enable {
    systemd.services.nixpilot-ui = {
      description = "Native Rust openpilot mici UI (nixpilot-ui)";
      after = [
        "magic.service"
        "local-fs.target"
        "userborn.service"
      ];
      wants = [ "magic.service" ];
      before = [ "shutdown.target" ];
      conflicts = [ "shutdown.target" ];
      wantedBy = [ "multi-user.target" ];
      unitConfig = {
        DefaultDependencies = false;
        RequiresMountsFor = "/data";
      };
      serviceConfig = {
        Type = "notify";
        WatchdogSec = "30s";
        Restart = "always";
        RestartSec = "1s";
        User = "comma";
        Group = "comma";
        Slice = "app.slice";
        LimitRTPRIO = 100;
        LimitMEMLOCK = "infinity";
        OOMScoreAdjust = -400;
        Environment = [
          "NIXPILOT_UI_ASSETS=${cfg.openpilot}/openpilot/selfdrive/assets"
          "PARAMS_ROOT=/data/params/d"
        ]
        ++ lib.optional (cfg.lowLatency.rtMemlock or false) "NIXPILOT_RT_MEMLOCK=1";
        ExecStart = "${cfg.rustUi.package}/bin/nixpilot-ui";
      };
    };

    environment.systemPackages = [
      cfg.rustUi.package
      nixpilotUiAssets
    ];
  };
}
