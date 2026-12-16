# Sandboxed `nix flake check` gate (formatting check is added automatically by flake/formatting.nix).
{ lib, ... }:
{
  perSystem =
    {
      pandaRenodeTest,
      flatten,
      ...
    }:
    {
      checks = flatten (
        b:
        {
          inherit (b)
            opendbc-safety-tests
            opendbc-misra
            opendbc-car-tests
            panda-fw
            openpilot-src
            ;
          panda-renode-test = pandaRenodeTest b;
        }
        // lib.optionalAttrs (b ? mapd-preflight) {
          inherit (b) mapd-preflight;
        }
        // lib.optionalAttrs (b ? bundles-preflight) {
          inherit (b) bundles-preflight;
        }
      );
    };
}
