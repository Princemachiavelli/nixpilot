# Opt-in Blendful lane-center curvature blending & optional camera offset shear for modeld.
#
# Ported from sunnypilot's Blendful + CameraOffsetHelper:
# - Blendful adds a jerk-limited curvature correction in modeld that gently pulls the laneless
#   neural policy toward the variance-weighted lane center (canceling static LHD left-bias and
#   resisting inside-apex cutting on curves/ramps while yielding to obstacle avoidance, E2E
#   turns, and lane changes).
# - cameraOffset applies a horizon-anchored perspective horizontal shear to the model warp
#   matrices (0.0 m by default = complete no-op; positive shifts car left / compensates for a
#   camera mounted right of center, negative shifts car right / compensates for a camera
#   mounted left of center).
{
  config,
  lib,
  ...
}:
let
  cfg = config.nixpilot.blendful;
  fmt = toString;
in
{
  options.nixpilot.blendful = {
    enable = lib.mkEnableOption "Blendful lane-center curvature blending in modeld";

    lookaheadTime = lib.mkOption {
      type = lib.types.float;
      default = 1.5;
      description = "Lookahead horizon in seconds (clamped below by minLookahead).";
    };

    minLookahead = lib.mkOption {
      type = lib.types.float;
      default = 10.0;
      description = "Minimum lookahead distance in meters.";
    };

    minSpeed = lib.mkOption {
      type = lib.types.float;
      default = 5.0;
      description = "Minimum ego speed (m/s) below which Blendful fades smoothly to zero.";
    };

    laneWidthDefault = lib.mkOption {
      type = lib.types.float;
      default = 3.6;
      description = "Initial assumed lane width in meters before two-line estimation converges.";
    };

    laneWidthMin = lib.mkOption {
      type = lib.types.float;
      default = 2.8;
      description = "Lower clamp for estimated lane width in meters.";
    };

    laneWidthMax = lib.mkOption {
      type = lib.types.float;
      default = 4.5;
      description = "Upper clamp for estimated lane width in meters.";
    };

    lineStdMin = lib.mkOption {
      type = lib.types.float;
      default = 0.2;
      description = "Lane-line std (m) at or below which line confidence is 1.0.";
    };

    lineStdMax = lib.mkOption {
      type = lib.types.float;
      default = 0.6;
      description = "Lane-line std (m) at or above which line confidence drops to 0.0.";
    };

    pointStd = lib.mkOption {
      type = lib.types.float;
      default = 0.1;
      description = "Floor std (m) added to per-point lane-center variance weights.";
    };

    yieldMin = lib.mkOption {
      type = lib.types.float;
      default = 0.2;
      description = "Lateral swerve threshold (m) where Blendful begins yielding to obstacle avoidance.";
    };

    yieldMax = lib.mkOption {
      type = lib.types.float;
      default = 0.45;
      description = "Lateral swerve threshold (m) where Blendful fully yields to pure laneless.";
    };

    buildRate = lib.mkOption {
      type = lib.types.float;
      default = 0.5;
      description = "Maximum lateral-acceleration build rate (m/s^2 per s) for Blendful correction.";
    };

    releaseRate = lib.mkOption {
      type = lib.types.float;
      default = 2.0;
      description = "Maximum lateral-acceleration release rate (m/s^2 per s) when Blendful backs off.";
    };

    cameraOffset = lib.mkOption {
      type = lib.types.float;
      default = 0.0;
      description = "Optional static camera horizontal offset in meters ([-0.35, 0.35]; 0.0 = disabled; positive shifts car left, negative shifts car right).";
    };
  };

  config = {
    nixpilot.extraEnv = lib.mkMerge [
      (lib.mkIf cfg.enable {
        NIXPILOT_BLENDFUL = "1";
        NIXPILOT_BLENDFUL_LOOKAHEAD_TIME = fmt cfg.lookaheadTime;
        NIXPILOT_BLENDFUL_MIN_LOOKAHEAD = fmt cfg.minLookahead;
        NIXPILOT_BLENDFUL_MIN_SPEED = fmt cfg.minSpeed;
        NIXPILOT_BLENDFUL_LANE_WIDTH_DEFAULT = fmt cfg.laneWidthDefault;
        NIXPILOT_BLENDFUL_LANE_WIDTH_MIN = fmt cfg.laneWidthMin;
        NIXPILOT_BLENDFUL_LANE_WIDTH_MAX = fmt cfg.laneWidthMax;
        NIXPILOT_BLENDFUL_LINE_STD_MIN = fmt cfg.lineStdMin;
        NIXPILOT_BLENDFUL_LINE_STD_MAX = fmt cfg.lineStdMax;
        NIXPILOT_BLENDFUL_POINT_STD = fmt cfg.pointStd;
        NIXPILOT_BLENDFUL_YIELD_MIN = fmt cfg.yieldMin;
        NIXPILOT_BLENDFUL_YIELD_MAX = fmt cfg.yieldMax;
        NIXPILOT_BLENDFUL_BUILD_RATE = fmt cfg.buildRate;
        NIXPILOT_BLENDFUL_RELEASE_RATE = fmt cfg.releaseRate;
      })
      (lib.mkIf (cfg.cameraOffset != 0.0) {
        NIXPILOT_CAMERA_OFFSET = fmt cfg.cameraOffset;
      })
    ];
  };
}
