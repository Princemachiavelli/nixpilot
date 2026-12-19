# Typed vehicle submodule for Subaru Ascent 2023 (Global Gen2, 3-camera EyeSight, angle LKAS).
{ lib, ... }:
let
  patchesIn =
    dir:
    map (n: dir + "/${n}") (
      lib.sort lib.lessThan (lib.filter (lib.hasSuffix ".patch") (lib.attrNames (builtins.readDir dir)))
    );
in
{
  vehicle = {
    name = "ascent-2023";
    platform = "SUBARU_ASCENT_2023";
    brand = "subaru";

    # Measured across routes 00000005-00000037 (15-75 mph highway & ramps, 2-90 deg).
    geometry = {
      wheelbase = 2.89;
      steerRatio = 16.5;
      slipFactor = -0.0005803744645408156;
    };

    # Backtested across all 43 segments of route 00000037:
    # - Normal freeway & brake+merge lane changes: <= 5.3 deg (no blinker) / <= 14.0 deg (blinker).
    # - Ramp & residential driver-vs-EPS fights: 19.7-112.9 deg opposing with 183-266 torque.
    mads = {
      lowSpeedBlinkerMph = 20.0;
      overrideTorque = 150.0;
      overrideAngleDeg = 10.0;
      overrideBlinkerAngleDeg = 16.0;
      overrideFrames = 15;
      maxAnglePauseDeg = 180.0;
      resumeMaxAngleDeg = 60.0;
      resumeMaxRateDeg = 40.0;
      resumeFrames = 50;
    };

    os = {
      mapd = true;
      mapdRegion = "southern-california";
      subarulink = true;
      qcomBuilder = true;
    };

    patches = {
      openpilot = patchesIn ./openpilot;
      opendbc = patchesIn ./opendbc/local;
    };
  };
}
