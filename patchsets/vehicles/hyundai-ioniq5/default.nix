# Reference zero-patch typed vehicle submodule for Hyundai IONIQ 5 (HDA2 / CAN-FD).
#
# Demonstrates declarative vehicle configuration for an upstream-supported CAN-FD car
# with zero `.patch` files required.
{
  vehicle = {
    name = "hyundai-ioniq5";
    platform = "HYUNDAI_IONIQ_5";
    brand = "hyundai";

    geometry = {
      wheelbase = 3.0;
      steerRatio = 14.26;
    };

    lateral = {
      controller = "torque";
      steerActuatorDelay = 0.1;
    };

    longitudinal = {
      mode = "stock";
    };

    features = {
      blendful = true;
      mapd = true;
    };

    os = {
      mapd = true;
    };
  };
}
