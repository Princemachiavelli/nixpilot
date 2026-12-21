# Typed vehicle submodule for Subaru Ascent 2023 (Global Gen2, 3-camera EyeSight, angle LKAS).
# Personal regional/infrastructure settings (OSM region, subarulink, remote QCOM builder) live in
# examples/ascent-2023/default.nix rather than the generic vehicle module.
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

    # Measured empirically across 15-75 mph highway & ramp drives (2-90 deg).
    geometry = {
      wheelbase = 2.89;
      steerRatio = 16.5;
      slipFactor = -0.0005803744645408156;
    };

    lateral.controller = "angle";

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

    features = {
      mads = true;
      blendful = true;
      mapd = true;
      profilesUi = true;
    };

    os = {
      mapd = true;
    };

    patches = {
      openpilot = patchesIn ./openpilot;
      opendbc = patchesIn ./opendbc/local;
    };
  };
}
