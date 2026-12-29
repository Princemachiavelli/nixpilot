# Evaluated typed vehicle modules and reusable evaluator for overrides/tests.
{ lib }:
let
  evalVehicleRaw =
    modules:
    lib.evalModules {
      modules = [ ./module.nix ] ++ lib.toList modules;
    };

  evalVehicle =
    modules:
    let
      evaluated = evalVehicleRaw modules;
      failed = map (a: a.message) (lib.filter (a: !a.assertion) evaluated.config.assertions);
    in
    assert lib.assertMsg (failed == [ ])
      "invalid vehicle configuration:\n${lib.concatMapStringsSep "\n" (m: "  - ${m}") failed}";
    evaluated.config.vehicle;
in
{
  inherit evalVehicle evalVehicleRaw;
  inherit (evalVehicle ./toyota-rav4-2023) patchesIn;

  ascent-2023 = evalVehicle ./ascent-2023;
  toyota-rav4-2023 = evalVehicle ./toyota-rav4-2023;
  hyundai-ioniq5 = evalVehicle ./hyundai-ioniq5;
}
