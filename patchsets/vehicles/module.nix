# Typed Nix eval-time vehicle module schema.
#
# Each vehicle submodule (e.g. patchsets/vehicles/ascent-2023/default.nix) declares a single
# source of truth for empirical vehicle geometry (used in both opendbc Python and STM32H7
# panda safety C), MADS lateral takeover tuning, OS defaults, and vehicle-specific patches.
{ config, lib, ... }:
let
  inherit (lib) mkOption types;
  cfg = config.vehicle;
  fmtFloat = builtins.toJSON;
  fmtInt = builtins.toString;
in
{
  options = {
    vehicle = {
      name = mkOption {
        type = types.str;
        description = "Short vehicle identifier (e.g. ascent-2023).";
      };

      platform = mkOption {
        type = types.str;
        description = "opendbc CAR platform symbol (e.g. SUBARU_ASCENT_2023).";
      };

      brand = mkOption {
        type = types.str;
        description = "Vehicle brand in opendbc (e.g. subaru).";
      };

      geometry = mkOption {
        description = "Empirical vehicle geometry shared by opendbc CarSpecs and panda angle safety.";
        type = types.submodule {
          options = {
            wheelbase = mkOption {
              type = types.float;
              description = "Wheelbase in meters.";
            };
            steerRatio = mkOption {
              type = types.float;
              description = "Empirical steering ratio.";
            };
            slipFactor = mkOption {
              type = types.float;
              description = "VehicleModel calc_slip_factor(VM) constant for panda angle safety.";
            };
          };
        };
      };

      mads = mkOption {
        default = { };
        description = "Always-on lateral (MADS) pause, opposing-torque takeover, and resume thresholds.";
        type = types.submodule {
          options = {
            lowSpeedBlinkerMph = mkOption {
              type = types.float;
              default = 20.0;
              description = "Pause MADS when a turn signal is active below this speed (mph).";
            };
            overrideTorque = mkOption {
              type = types.float;
              default = 150.0;
              description = "Opposing driver steering torque threshold for angle takeover pause.";
            };
            overrideAngleDeg = mkOption {
              type = types.float;
              default = 10.0;
              description = "Angle divergence (deg) from commanded EPS angle for opposing takeover pause.";
            };
            overrideBlinkerAngleDeg = mkOption {
              type = types.float;
              default = 16.0;
              description = "Wider angle divergence (deg) while blinking so brake+merge lane changes stay active.";
            };
            overrideFrames = mkOption {
              type = types.ints.positive;
              default = 15;
              description = "Consecutive 100 Hz frames of opposing override before latching MADS pause.";
            };
            maxAnglePauseDeg = mkOption {
              type = types.float;
              default = 180.0;
              description = "Steering angle (deg) above which MADS pauses to avoid sharp-turn unwind faults.";
            };
            resumeMaxAngleDeg = mkOption {
              type = types.float;
              default = 60.0;
              description = "Maximum steering angle (deg) allowed to resume from MADS pause.";
            };
            resumeMaxRateDeg = mkOption {
              type = types.float;
              default = 40.0;
              description = "Maximum steering rate (deg/s) allowed to resume from MADS pause.";
            };
            resumeFrames = mkOption {
              type = types.ints.positive;
              default = 50;
              description = "Consecutive 100 Hz clean frames required before resuming from MADS pause.";
            };
          };
        };
      };

      os = mkOption {
        default = { };
        description = "Default NixOS device service toggles for this vehicle.";
        type = types.submodule {
          options = {
            mapd = mkOption {
              type = types.bool;
              default = false;
              description = "Enable offline mapd service.";
            };
            mapdRegion = mkOption {
              type = types.str;
              default = "southern-california";
              description = "Offline mapd OSM region.";
            };
            subarulink = mkOption {
              type = types.bool;
              default = false;
              description = "Install subarulink CLI.";
            };
            qcomBuilder = mkOption {
              type = types.bool;
              default = false;
              description = "Enable on-device qcom-builder worker.";
            };
          };
        };
      };

      patches = mkOption {
        default = { };
        description = "Vehicle-specific patch lists per openpilot component.";
        type = types.submodule {
          options = {
            openpilot = mkOption {
              type = types.listOf types.path;
              default = [ ];
              description = "Vehicle-specific openpilot patches.";
            };
            opendbc = mkOption {
              type = types.listOf types.path;
              default = [ ];
              description = "Vehicle-specific opendbc patches.";
            };
            panda = mkOption {
              type = types.listOf types.path;
              default = [ ];
              description = "Vehicle-specific panda patches.";
            };
          };
        };
      };

      postPatch = mkOption {
        default = { };
        description = "Build-time source substitutions generated from typed vehicle constants.";
        type = types.submodule {
          options = {
            openpilot = mkOption {
              type = types.lines;
              default = "";
              description = "postPatch shell hook applied to openpilot source.";
            };
            opendbc = mkOption {
              type = types.lines;
              default = "";
              description = "postPatch shell hook applied to opendbc source.";
            };
            panda = mkOption {
              type = types.lines;
              default = "";
              description = "postPatch shell hook applied to panda source.";
            };
          };
        };
      };
    };

    assertions = mkOption {
      type = types.listOf (
        types.submodule {
          options = {
            assertion = mkOption { type = types.bool; };
            message = mkOption { type = types.str; };
          };
        }
      );
      default = [ ];
      description = "Eval-time invariants checked when evaluating a vehicle module.";
    };
  };

  config = {
    assertions = [
      {
        assertion = cfg.geometry.wheelbase > 0.0;
        message = "vehicle.${cfg.name}.geometry.wheelbase must be positive";
      }
      {
        assertion = cfg.geometry.steerRatio > 0.0;
        message = "vehicle.${cfg.name}.geometry.steerRatio must be positive";
      }
      {
        assertion = cfg.mads.lowSpeedBlinkerMph >= 0.0;
        message = "vehicle.${cfg.name}.mads.lowSpeedBlinkerMph must be non-negative";
      }
      {
        assertion = cfg.mads.overrideTorque > 0.0;
        message = "vehicle.${cfg.name}.mads.overrideTorque must be positive";
      }
      {
        assertion = cfg.mads.overrideAngleDeg > 0.0;
        message = "vehicle.${cfg.name}.mads.overrideAngleDeg must be positive";
      }
      {
        assertion = cfg.mads.overrideBlinkerAngleDeg >= cfg.mads.overrideAngleDeg;
        message = "vehicle.${cfg.name}.mads.overrideBlinkerAngleDeg must be >= overrideAngleDeg";
      }
      {
        assertion =
          cfg.mads.resumeMaxAngleDeg > 0.0 && cfg.mads.resumeMaxAngleDeg < cfg.mads.maxAnglePauseDeg;
        message = "vehicle.${cfg.name}.mads.resumeMaxAngleDeg must be in (0, maxAnglePauseDeg)";
      }
      {
        assertion = cfg.mads.resumeMaxRateDeg > 0.0;
        message = "vehicle.${cfg.name}.mads.resumeMaxRateDeg must be positive";
      }
    ];

    # Stamp typed vehicle constants into patched sources so Python CarSpecs, C panda safety,
    # and controlsd MADS parameters share one Nix-evaluated source of truth.
    vehicle.postPatch = {
      opendbc = lib.mkIf (cfg.brand == "subaru") ''
        substituteInPlace opendbc/car/subaru/values.py \
          --replace-fail 'CarSpecs(wheelbase=2.89, steerRatio=16.5)' \
            'CarSpecs(wheelbase=${fmtFloat cfg.geometry.wheelbase}, steerRatio=${fmtFloat cfg.geometry.steerRatio})'
        substituteInPlace opendbc/safety/modes/subaru.h \
          --replace-fail '.slip_factor = -0.0005803744645408156,' \
            '.slip_factor = ${fmtFloat cfg.geometry.slipFactor},' \
          --replace-fail '.steer_ratio = 16.5,' \
            '.steer_ratio = ${fmtFloat cfg.geometry.steerRatio},' \
          --replace-fail '.wheelbase = 2.89,' \
            '.wheelbase = ${fmtFloat cfg.geometry.wheelbase},'
      '';

      openpilot = ''
        if grep -q 'MADS_OVERRIDE_TORQUE' openpilot/selfdrive/controls/controlsd.py; then
          substituteInPlace openpilot/selfdrive/controls/controlsd.py \
            --replace-fail 'MADS_LOW_SPEED_BLINKER_MPH = 20.0' 'MADS_LOW_SPEED_BLINKER_MPH = ${fmtFloat cfg.mads.lowSpeedBlinkerMph}' \
            --replace-fail 'MADS_OVERRIDE_TORQUE = 150.0' 'MADS_OVERRIDE_TORQUE = ${fmtFloat cfg.mads.overrideTorque}' \
            --replace-fail 'MADS_OVERRIDE_ANGLE_DEG = 10.0' 'MADS_OVERRIDE_ANGLE_DEG = ${fmtFloat cfg.mads.overrideAngleDeg}' \
            --replace-fail 'MADS_OVERRIDE_BLINKER_ANGLE_DEG = 16.0' 'MADS_OVERRIDE_BLINKER_ANGLE_DEG = ${fmtFloat cfg.mads.overrideBlinkerAngleDeg}' \
            --replace-fail 'MADS_OVERRIDE_FRAMES = 15' 'MADS_OVERRIDE_FRAMES = ${fmtInt cfg.mads.overrideFrames}' \
            --replace-fail 'MADS_MAX_ANGLE_PAUSE_DEG = 180.0' 'MADS_MAX_ANGLE_PAUSE_DEG = ${fmtFloat cfg.mads.maxAnglePauseDeg}' \
            --replace-fail 'MADS_RESUME_MAX_ANGLE_DEG = 60.0' 'MADS_RESUME_MAX_ANGLE_DEG = ${fmtFloat cfg.mads.resumeMaxAngleDeg}' \
            --replace-fail 'MADS_RESUME_MAX_RATE_DEG = 40.0' 'MADS_RESUME_MAX_RATE_DEG = ${fmtFloat cfg.mads.resumeMaxRateDeg}' \
            --replace-fail 'MADS_RESUME_FRAMES = 50' 'MADS_RESUME_FRAMES = ${fmtInt cfg.mads.resumeFrames}'
        fi
      '';
    };
  };
}
