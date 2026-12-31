# Standalone StarPilot Vision Speed-Limit & STOP Sign detection service on Qualcomm Hexagon v65 CDSP.
#
# Runs as an opt-in, Linux 4.9 + Linux 7.3 compatible systemd service (`nixpilot-vision-signs.service`)
# consuming `camerad`'s existing road VisionIPC stream (never starts a camera), running StarPilot's
# quantized US sign detector, PAN96 proposals, face verifier, and multi-head digit readers on the
# SDM845 CDSP via SNPE 1.61, and publishing observations to:
#   - cereal `nixpilotVisionSigns` (when openpilot is built with the `dsp-vision` commit of the nixpilot openpilot fork), and
#   - `/run/nixpilot/vision-signs.json` (always, even on unpatched stock openpilot).
#
# Optionally enables vision speed-limit blending in `plannerd` via `NIXPILOT_VISION_SLC=1`
# (`slcBlend = true`, default false for HUD-only observation until verified on your roads).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.visionSigns;
  np = config.nixpilot;
  dsp = config.nixpilot.dsp;
  inherit (import ./lib/sandbox.nix { inherit lib; }) mkMainlineSandbox;

  python = (import ../../openpilot/python-tree.nix { inherit lib; }).withPaths {
    python = np.openpilotPython;
    name = "nixpilot-dsp";
    paths = [
      "${dsp.package}"
      "${dsp.opencvPackage}/${pkgs.python312.sitePackages}"
    ];
  };

  signsConfigFile = pkgs.writeText "nixpilot-vision-signs-config.json" (
    builtins.toJSON {
      speedLimitEnabled = cfg.speedLimit;
      stopSignEnabled = cfg.stopSign;
      inherit (cfg) isMetric;
      inherit (cfg) minSpeedConfidence;
      inherit (cfg) minStopConfidence;
      inherit (cfg) speedHoldSeconds;
      inherit (cfg) stopHoldSeconds;
      inherit (cfg) intervalSeconds;
      inherit (cfg) followupIntervalSeconds;
      inherit (cfg) requireOnroad;
      inherit (cfg) requireForwardGear;
      inherit (cfg) filterTruckSpeedSigns;
      inherit (cfg) higherSpeedWindowSeconds;
      inherit (cfg) blockStopOnMotorway;
      inherit (cfg) maxStopSpeedMph;
    }
  );

  signsScript = pkgs.writeScript "nixpilot-vision-signs-daemon" ''
    #!${python}/bin/python3
    ${builtins.readFile ../../pkgs/nixpilot-vision-signs/vision_signs_daemon.py}
  '';
in
{
  options.nixpilot.visionSigns = {
    enable = lib.mkEnableOption "StarPilot Vision Speed-Limit & STOP Sign detection on Hexagon v65 CDSP";

    speedLimit = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Enable US speed-limit sign detection and digit reading.";
    };

    stopSign = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Enable STOP sign detection.";
    };

    isMetric = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Set true for metric units (note: StarPilot's DSP sign suite targets US MPH signs and falls back to CPU when metric).";
    };

    useDsp = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Run sign detector/readers on Hexagon v65 CDSP via SNPE 1.61 (set false to force OpenCV CPU fallback).";
    };

    slcBlend = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Opt-in longitudinal speed-limit cap from fresh vision speed-limit signs in plannerd (NIXPILOT_VISION_SLC=1; default false = HUD-only).";
    };

    minSpeedConfidence = lib.mkOption {
      type = lib.types.float;
      default = 0.70;
      description = "Minimum classifier confidence required to publish a detected speed limit.";
    };

    minStopConfidence = lib.mkOption {
      type = lib.types.float;
      default = 0.65;
      description = "Minimum detector confidence required to publish a STOP sign warning.";
    };

    speedHoldSeconds = lib.mkOption {
      type = lib.types.float;
      default = 30.0;
      description = "How long a confirmed vision speed-limit reading stays valid before expiring.";
    };

    stopHoldSeconds = lib.mkOption {
      type = lib.types.float;
      default = 3.0;
      description = "How long a confirmed STOP sign warning stays active on the HUD.";
    };

    intervalSeconds = lib.mkOption {
      type = lib.types.float;
      default = 0.20;
      description = "Nominal sign-detection period in seconds (default 0.20 s = 5 Hz).";
    };

    followupIntervalSeconds = lib.mkOption {
      type = lib.types.float;
      default = 0.10;
      description = "Faster follow-up detection period in seconds after a candidate sign is spotted (default 0.10 s = 10 Hz).";
    };

    requireOnroad = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Only run sign inference while deviceState.started is true.";
    };

    requireForwardGear = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Pause sign inference while carState.gearShifter is Park or Reverse.";
    };

    filterTruckSpeedSigns = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Ignore 55 mph vision sign reads on 65+ mph highways or shortly after seeing a >55 mph speed limit (California truck/towing 55 MAXIMUM signs).";
    };

    higherSpeedWindowSeconds = lib.mkOption {
      type = lib.types.float;
      default = 180.0;
      description = "Window in seconds after seeing a >55 mph speed limit during which 55 mph vision reads are suppressed as likely truck/towing signs when mapd has no <=60 mph limit.";
    };

    blockStopOnMotorway = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Suppress STOP sign detections while mapd reports highwayClass == motorway.";
    };

    maxStopSpeedMph = lib.mkOption {
      type = lib.types.float;
      default = 55.0;
      description = "Suppress STOP sign detections while vehicle speed exceeds this threshold in mph (0 disables speed gating).";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.etc."nixpilot/vision-signs.json".source = signsConfigFile;

    nixpilot.extraEnv = lib.mkIf cfg.slcBlend {
      NIXPILOT_VISION_SLC = "1";
    };

    # Mainline systemd sandboxing is applied conditionally via mkMainlineSandbox (omitted on AGNOS 4.9).
    systemd.services.nixpilot-vision-signs = {
      description = "StarPilot Vision Speed-Limit & STOP Sign detection on Hexagon v65 CDSP";
      after = [
        "boot.service"
        "comma.service"
      ]
      ++ lib.optional np.isMainline "cdsprpcd.service";
      partOf = [ "comma.service" ];
      wantedBy = [ "multi-user.target" ];
      environment = {
        PYTHONDONTWRITEBYTECODE = "1";
        STARPILOT_SIGNS_DSP = if cfg.useDsp then "1" else "0";
        ADSP_LIBRARY_PATH = "${dsp.package}/starpilot/assets/vision_models;${dsp.package}/starpilot/assets/vision_models/vasm;/dsp/cdsp;/usr/lib/dsp";
        DSP_LIBRARY_PATH = "${dsp.package}/starpilot/assets/vision_models;${dsp.package}/starpilot/assets/vision_models/vasm;/dsp/cdsp;/usr/lib/dsp";
      };
      serviceConfig = {
        User = "comma";
        Group = "gpu";
        Nice = 10;
        ExecStart = "${signsScript} --config /etc/nixpilot/vision-signs.json --status-file /run/nixpilot/vision-signs.json";
        Restart = "always";
        RestartSec = "3s";
      }
      // lib.optionalAttrs np.isMainline {
        Type = "notify";
        WatchdogSec = "60s";
      }
      // mkMainlineSandbox {
        enable = np.isMainline;
        rwPaths = [
          "/data"
          "/dev/shm"
          "/run/nixpilot"
          "/tmp"
        ];
        # VisionIPC sockets live at /tmp/visionipc_camerad (msgq/visionipc/visionipc_server.cc).
        privateTmp = false;
        privateNetwork = true;
        addressFamilies = [ "AF_UNIX" ];
      };
    };
  };
}
