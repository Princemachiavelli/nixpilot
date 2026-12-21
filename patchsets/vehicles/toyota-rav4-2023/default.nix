# Reference zero-patch typed vehicle submodule for Toyota RAV4 2023 (TSS2).
#
# Demonstrates declarative vehicle tuning + composable features on an upstream-supported car
# with zero `.patch` files required.
{
  vehicle = {
    name = "toyota-rav4-2023";
    platform = "TOYOTA_RAV4_TSS2_2023";
    brand = "toyota";

    # Leave geometry fields unset (null) to inherit upstream opendbc CarSpecs directly,
    # or override individual empirical measurements as needed.
    geometry = {
      wheelbase = 2.68986;
      steerRatio = 14.3;
    };

    lateral = {
      controller = "torque";
      steerActuatorDelay = 0.12;
      maxLateralAccel = 2.5;
    };

    longitudinal = {
      mode = "openpilot";
      autoResumeSng = true;
    };

    features = {
      blendful = true;
      mapd = true;
      profilesUi = true;
    };

    os = {
      mapd = true;
    };
  };
}
