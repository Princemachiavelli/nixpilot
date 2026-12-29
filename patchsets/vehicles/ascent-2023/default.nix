# Typed vehicle submodule for Subaru Ascent 2023 (Global Gen2, 3-camera EyeSight, angle LKAS).
# The car port is in Princemachiavelli/opendbc `nixpilot-main`, with these values in its source.
# This module is the reference for overrides (vehicle-override-propagation in flake/checks.nix).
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
  };
}
