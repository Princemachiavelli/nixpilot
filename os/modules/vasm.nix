# Standalone StarPilot V-ASM (Visual Adjacent-Spot Monitoring) service on Qualcomm Hexagon v65 CDSP.
#
# Runs as an opt-in, Linux 4.9 + Linux 7.3 compatible systemd service (`nixpilot-vasm.service`)
# consuming `camerad`'s existing cabin VisionIPC stream (never starts a camera), executing
# StarPilot's QAT ShuffleNetV2 batch-2 DLC at 10 Hz exclusively on the CDSP via SNPE 1.61,
# and publishing advisory visual blind-spot warnings to:
#   - cereal `nixpilotVasmState` (when openpilot is built with `patchsets/features/dsp-vision`), and
#   - `/run/nixpilot/vasm.json` (always, even on unpatched stock openpilot).
#
# Window polygons can be declared in NixOS (`leftPolygon`/`rightPolygon`) and/or overridden
# at runtime via `/data/params/d/NixpilotVasmConfig` without rebuilding NixOS.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.vasm;
  np = config.nixpilot;
  dsp = config.nixpilot.dsp;

  openpilotPythonPath = lib.concatStringsSep ":" [
    "${dsp.package}"
    "${dsp.opencvPackage}/${pkgs.python312.sitePackages}"
    "${np.openpilot}"
    "${np.openpilot}/msgq_repo"
    "${np.openpilot}/opendbc_repo"
    "${np.openpilot}/rednose_repo"
    "${np.openpilot}/teleoprtc_repo"
    "${np.openpilot}/tinygrad_repo"
  ];

  vasmConfigFile = pkgs.writeText "nixpilot-vasm-config.json" (
    builtins.toJSON (
      {
        inherit (cfg) confidence;
        inherit (cfg) confirmSeconds;
        inherit (cfg) intervalMs;
        inherit (cfg) requireOnroad;
        inherit (cfg) requireForwardGear;
      }
      // lib.optionalAttrs (cfg.leftPolygon != [ ] || cfg.rightPolygon != [ ]) {
        annotation = {
          version = 1;
          inherit (cfg) frameWidth;
          inherit (cfg) frameHeight;
        }
        // lib.optionalAttrs (cfg.leftPolygon != [ ]) { left = cfg.leftPolygon; }
        // lib.optionalAttrs (cfg.rightPolygon != [ ]) { right = cfg.rightPolygon; };
      }
    )
  );

  vasmScript = pkgs.writeScript "nixpilot-vasm-daemon" ''
    #!${np.python}/bin/python3
    ${builtins.readFile ../../pkgs/nixpilot-vasm/vasm_daemon.py}
  '';
in
{
  options.nixpilot.vasm = {
    enable = lib.mkEnableOption "StarPilot V-ASM (Visual Adjacent-Spot Monitoring) on Hexagon v65 CDSP";

    confidence = lib.mkOption {
      type = lib.types.float;
      default = 0.85;
      description = "F0.5 trigger confidence threshold in [0.8, 1.0] (release threshold is half).";
    };

    confirmSeconds = lib.mkOption {
      type = lib.types.float;
      default = 0.30;
      description = "Duration in seconds the smoothed score must stay above `confidence` before activating warning ([0.01, 0.5]).";
    };

    intervalMs = lib.mkOption {
      type = lib.types.int;
      default = 100;
      description = "Target DSP inference period in milliseconds (default 100 ms = 10 Hz).";
    };

    frameWidth = lib.mkOption {
      type = lib.types.int;
      default = 1344;
      description = "Reference cabin camera width in pixels for configured window polygons (1344 for comma four, 1928 for comma 3X).";
    };

    frameHeight = lib.mkOption {
      type = lib.types.int;
      default = 760;
      description = "Reference cabin camera height in pixels for configured window polygons (760 for comma four, 1208 for comma 3X).";
    };

    leftPolygon = lib.mkOption {
      type = lib.types.listOf (lib.types.listOf lib.types.number);
      default = [ ];
      example = [
        [
          40
          200
        ]
        [
          320
          200
        ]
        [
          320
          520
        ]
        [
          40
          520
        ]
      ];
      description = "Camera-left window polygon vertices [[x, y], ...] (maps to display-right warning). Can also be set at runtime in /data/params/d/NixpilotVasmConfig.";
    };

    rightPolygon = lib.mkOption {
      type = lib.types.listOf (lib.types.listOf lib.types.number);
      default = [ ];
      example = [
        [
          1020
          200
        ]
        [
          1300
          200
        ]
        [
          1300
          520
        ]
        [
          1020
          520
        ]
      ];
      description = "Camera-right window polygon vertices [[x, y], ...] (maps to display-left warning). Can also be set at runtime in /data/params/d/NixpilotVasmConfig.";
    };

    requireOnroad = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Only run DSP inference while deviceState.started is true.";
    };

    requireForwardGear = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Pause V-ASM while carState.gearShifter is Park or Reverse.";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.etc."nixpilot/vasm.json".source = vasmConfigFile;

    # Linux 4.9 + Linux 7.3 compatible unit (no systemd 5.x sandboxing directives)
    systemd.services.nixpilot-vasm = {
      description = "StarPilot V-ASM (Visual Adjacent-Spot Monitoring) on Hexagon v65 CDSP";
      after = [
        "boot.service"
        "comma.service"
      ]
      ++ lib.optional np.isMainline "cdsprpcd.service";
      partOf = [ "comma.service" ];
      wantedBy = [ "multi-user.target" ];
      environment = {
        PYTHONDONTWRITEBYTECODE = "1";
        PYTHONPATH = openpilotPythonPath;
        ADSP_LIBRARY_PATH = "${dsp.package}/starpilot/assets/vision_models/vasm;${dsp.package}/starpilot/assets/vision_models;/dsp/cdsp;/usr/lib/dsp";
        DSP_LIBRARY_PATH = "${dsp.package}/starpilot/assets/vision_models/vasm;${dsp.package}/starpilot/assets/vision_models;/dsp/cdsp;/usr/lib/dsp";
      };
      serviceConfig = {
        User = "comma";
        Group = "gpu";
        Nice = 10;
        ExecStart = "${vasmScript} --config /etc/nixpilot/vasm.json --model ${dsp.package}/starpilot/assets/vision_models/vasm/vasm.dlc --status-file /run/nixpilot/vasm.json";
        Restart = "always";
        RestartSec = "3s";
      }
      // lib.optionalAttrs np.isMainline {
        Type = "notify";
        WatchdogSec = "60s";
        NoNewPrivileges = true;
        CapabilityBoundingSet = "";
        ProtectSystem = "strict";
        ReadWritePaths = [
          "/data"
          "/dev/shm"
          "/run/nixpilot"
          "/tmp"
        ];
        ProtectHome = true;
        # VisionIPC sockets live at /tmp/visionipc_camerad (msgq/visionipc/visionipc_server.cc).
        PrivateTmp = false;
        PrivateNetwork = true;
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
        RestrictAddressFamilies = [ "AF_UNIX" ];
      };
    };
  };
}
