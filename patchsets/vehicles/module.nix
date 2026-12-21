# Typed, brand-agnostic Nix eval-time vehicle module schema.
#
# Vehicle submodules under `patchsets/vehicles/<car>/default.nix` (or in downstream flakes)
# declare a validated single source of truth for:
#   - Identity (`name`, `brand`, `platform`)
#   - Physics / CarSpecs overrides (`geometry`: wheelbase, steerRatio, slipFactor, mass, etc.)
#   - Lateral & longitudinal tuning (`lateral`, `longitudinal`)
#   - Extra ECU fingerprints & safety parameters (`fingerprint`, `safety`)
#   - MADS takeover/resume thresholds (`mads`)
#   - Composable feature flags (`features`) and default NixOS device modules (`os`)
#   - Optional component patches (`patches`, `postPatch`)
#
# Vehicles supported by upstream opendbc need zero `.patch` files (see toyota-rav4-2023 and
# hyundai-ioniq5). Custom car ports (such as ascent-2023) can layer patches alongside typed options.
{ config, lib, ... }:
let
  inherit (lib) mkOption types;
  cfg = config.vehicle;
  fmtFloat = builtins.toJSON;
  fmtInt = builtins.toString;
  hasAny = attrs: lib.any (v: v != null) (lib.attrValues attrs);
in
{
  options = {
    vehicle = {
      name = mkOption {
        type = types.str;
        description = "Short vehicle identifier (e.g. toyota-rav4-2023, hyundai-ioniq5, ascent-2023).";
      };

      platform = mkOption {
        type = types.str;
        description = "opendbc CAR platform symbol (e.g. TOYOTA_RAV4_TSS2_2023, HYUNDAI_IONIQ_5, SUBARU_ASCENT_2023).";
      };

      brand = mkOption {
        type = types.enum [
          "body"
          "byd"
          "chrysler"
          "ford"
          "gm"
          "honda"
          "hyundai"
          "mazda"
          "mg"
          "nissan"
          "psa"
          "rivian"
          "subaru"
          "tesla"
          "toyota"
          "volkswagen"
        ];
        description = "Vehicle brand in opendbc.";
      };

      geometry = mkOption {
        default = { };
        description = "Optional vehicle physics / CarSpecs overrides (null leaves upstream opendbc defaults intact).";
        type = types.submodule {
          options = {
            wheelbase = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Wheelbase in meters.";
            };
            steerRatio = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Empirical steering ratio.";
            };
            slipFactor = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "VehicleModel calc_slip_factor(VM) constant for panda angle safety.";
            };
            mass = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Curb mass in kg.";
            };
            centerToFront = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Ratio of distance from center of gravity to front axle over wheelbase.";
            };
            tireStiffnessFactor = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Tire stiffness scaling factor.";
            };
            minSteerSpeed = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Minimum lateral control speed in m/s.";
            };
            minEnableSpeed = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Minimum engagement speed in m/s.";
            };
          };
        };
      };

      lateral = mkOption {
        default = { };
        description = "Optional lateral controller tuning overrides.";
        type = types.submodule {
          options = {
            controller = mkOption {
              type = types.enum [
                "upstream"
                "torque"
                "pid"
                "angle"
              ];
              default = "upstream";
              description = "Lateral control architecture override (`upstream` keeps opendbc default).";
            };
            steerActuatorDelay = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Steering actuator delay in seconds.";
            };
            steerLimitTimer = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Time in seconds before steering-limit alert triggers.";
            };
            maxLateralAccel = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Maximum lateral acceleration (m/s^2) for torque controllers.";
            };
            friction = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Steering friction compensation coefficient.";
            };
            latAccelFactor = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Lateral acceleration torque scale factor.";
            };
            deadzone = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Lateral acceleration deadzone (m/s^2).";
            };
          };
        };
      };

      longitudinal = mkOption {
        default = { };
        description = "Optional longitudinal control behavior and tuning overrides.";
        type = types.submodule {
          options = {
            mode = mkOption {
              type = types.enum [
                "upstream"
                "stock"
                "stock-sng"
                "openpilot"
              ];
              default = "upstream";
              description = "Longitudinal control mode (`upstream` keeps opendbc default).";
            };
            stopAccel = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Hold deceleration at standstill (m/s^2).";
            };
            stoppingDecelRate = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Deceleration ramp rate approaching a stop (m/s^3).";
            };
            vEgoStopping = mkOption {
              type = types.nullOr types.float;
              default = null;
              description = "Speed threshold (m/s) for entering stopping state.";
            };
            autoResumeSng = mkOption {
              type = types.nullOr types.bool;
              default = null;
              description = "Automatically resume from standstill in stop-and-go traffic.";
            };
          };
        };
      };

      fingerprint = mkOption {
        default = { };
        description = "Optional ECU fingerprint additions or overrides.";
        type = types.submodule {
          options = {
            extraFwVersions = mkOption {
              type = types.attrsOf (types.listOf types.str);
              default = { };
              example = {
                abs = [ "00000000" ];
              };
              description = "Additional expected firmware strings keyed by opendbc Ecu name.";
            };
          };
        };
      };

      safety = mkOption {
        default = { };
        description = "Optional panda safety configuration metadata.";
        type = types.submodule {
          options = {
            param = mkOption {
              type = types.nullOr types.int;
              default = null;
              description = "Optional safetyParam bitmask override.";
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

      features = mkOption {
        default = { };
        description = "Declarative composable feature toggles for this vehicle.";
        type = types.submodule {
          options = {
            mads = mkOption {
              type = types.bool;
              default = false;
              description = "Enable Always-On Lateral (MADS).";
            };
            sng = mkOption {
              type = types.bool;
              default = false;
              description = "Enable Stop-and-Go auto-resume.";
            };
            blendful = mkOption {
              type = types.bool;
              default = false;
              description = "Enable Blendful lane-center curvature blending.";
            };
            earlyE2e = mkOption {
              type = types.bool;
              default = false;
              description = "Enable Early E2E navigation-assisted maneuvers.";
            };
            mapd = mkOption {
              type = types.bool;
              default = false;
              description = "Enable OSM speed-limit and curve-speed control (mapd).";
            };
            profilesUi = mkOption {
              type = types.bool;
              default = false;
              description = "Enable on-device NixOS profile switcher UI.";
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
              description = "Enable mapd service.";
            };
            mapdRegion = mkOption {
              type = types.nullOr types.str;
              default = null;
              description = "Optional pre-fetched offline mapd OSM region (null uses runtime /data downloads).";
            };
            qcomBuilder = mkOption {
              type = types.bool;
              default = false;
              description = "Enable on-device qcom-builder worker (requires nixpilot.qcomBuilder.hub).";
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

      overrideJson = mkOption {
        type = types.str;
        readOnly = true;
        description = "Serialized JSON manifest of all typed vehicle overrides (installed alongside opendbc/NixOS config).";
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
        assertion = cfg.geometry.wheelbase == null || cfg.geometry.wheelbase > 0.0;
        message = "vehicle.${cfg.name}.geometry.wheelbase must be positive";
      }
      {
        assertion = cfg.geometry.steerRatio == null || cfg.geometry.steerRatio > 0.0;
        message = "vehicle.${cfg.name}.geometry.steerRatio must be positive";
      }
      {
        assertion = cfg.geometry.mass == null || cfg.geometry.mass > 0.0;
        message = "vehicle.${cfg.name}.geometry.mass must be positive";
      }
      {
        assertion =
          cfg.geometry.centerToFront == null
          || (cfg.geometry.centerToFront > 0.0 && cfg.geometry.centerToFront < 1.0);
        message = "vehicle.${cfg.name}.geometry.centerToFront must be in (0, 1)";
      }
      {
        assertion = cfg.geometry.tireStiffnessFactor == null || cfg.geometry.tireStiffnessFactor > 0.0;
        message = "vehicle.${cfg.name}.geometry.tireStiffnessFactor must be positive";
      }
      {
        assertion = cfg.lateral.steerActuatorDelay == null || cfg.lateral.steerActuatorDelay >= 0.0;
        message = "vehicle.${cfg.name}.lateral.steerActuatorDelay must be non-negative";
      }
      {
        assertion = cfg.lateral.maxLateralAccel == null || cfg.lateral.maxLateralAccel > 0.0;
        message = "vehicle.${cfg.name}.lateral.maxLateralAccel must be positive";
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

    vehicle.overrideJson = builtins.toJSON {
      inherit (cfg)
        name
        brand
        platform
        geometry
        lateral
        longitudinal
        fingerprint
        safety
        mads
        features
        ;
    };

    # Stamp typed vehicle constants into patched sources:
    # - For SUBARU_ASCENT_2023 (custom angle-LKAS port), update both Python CarSpecs and C panda safety
    #   in lockstep so C and Python never drift.
    # - For all vehicles with geometry/lateral/longitudinal overrides, emit a machine-readable manifest
    #   at `opendbc/car/nixpilot_vehicle.json` for brand-agnostic inspection and tooling.
    vehicle.postPatch = {
      opendbc =
        lib.optionalString
          (
            cfg.platform == "SUBARU_ASCENT_2023"
            && cfg.geometry.wheelbase != null
            && cfg.geometry.steerRatio != null
            && cfg.geometry.slipFactor != null
          )
          ''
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
          ''
        +
          lib.optionalString
            (
              cfg.platform != "SUBARU_ASCENT_2023"
              && (hasAny cfg.geometry || hasAny cfg.lateral || hasAny cfg.longitudinal)
            )
            ''
              cat > opendbc/car/nixpilot_vehicle.json <<'EOF'
              ${cfg.overrideJson}
              EOF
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
