# Openpilot & fork build outputs:
#   packages.<system>                 primary user-facing build targets (no `default`)
#   legacyPackages.<system>.stacks    full structured per-patchset tree (sources, builds, OS, tests)
#   legacyPackages.<system>.reports   static comparison & manifest verification reports
#   legacyPackages.<system>.agnos-reference  unpacked stock AGNOS releases per patchset
{ lib, ... }:
{
  perSystem =
    {
      npPkgsDevice,
      opPackages,
      stacks,
      osFor,
      nixosFor,
      nixosWithModelsFor,
      manifestFor,
      osBranchFor,
      pandaRenodeTest,
      flatten,
      ...
    }:
    {
      packages =
        flatten (
          b:
          {
            inherit (b) panda-fw openpilot-device nix-branch;
            openpilot-host-minimal = b.openpilot-host { };
            openpilot-host = b.openpilot-host { minimal = false; };
          }
          // lib.optionalAttrs (b ? qcom-models) {
            inherit (b) qcom-models openpilot-device-with-models nix-branch-with-models;
          }
          // lib.optionalAttrs (b ? mapd) {
            inherit (b) mapd;
          }
          // lib.optionalAttrs (b ? bundles) {
            inherit (b) bundles;
          }
        )
        // {
          # Runtime Python 3.12 environment for the comma device (aarch64, cross-compiled)
          openpilot-device-python = npPkgsDevice.python312.withPackages opPackages.run;
        };

      legacyPackages = {
        stacks = lib.mapAttrs (
          name: b:
          let
            os = osFor.${name};
            sys = nixosFor b;
            m = manifestFor b;
          in
          {
            inherit (b)
              opendbc-src
              panda-src
              openpilot-tree
              openpilot-src
              panda-fw
              openpilot-device
              nix-branch
              nix-branch-test
              ;
            host-minimal = b.openpilot-host { };
            host = b.openpilot-host { minimal = false; };
            panda-renode-test = pandaRenodeTest b;
            os-branch = osBranchFor b;
            os = {
              nixos = sys;
              toplevel = sys.config.system.build.toplevel;
              system-img = os.system-img sys;
              boot-img = os.bootImgFor sys;
              manifest = m;
            };
          }
          // lib.optionalAttrs (b ? qcom-models) (
            let
              sysM = nixosWithModelsFor b;
            in
            {
              inherit (b)
                qcom-models
                openpilot-device-with-models
                nix-branch-with-models
                ;
              osWithModels = {
                nixos = sysM;
                toplevel = sysM.config.system.build.toplevel;
              };
            }
          )
          // lib.optionalAttrs (b ? mapd) {
            inherit (b) mapd mapd-preflight;
          }
          // lib.optionalAttrs (b ? bundles) {
            inherit (b) bundles bundles-preflight;
          }
        ) stacks;

        reports = lib.mapAttrs (
          name: b:
          let
            os = osFor.${name};
          in
          {
            os-compare = os.compare (nixosFor b);
            os-manifest-check = os.manifest-check (manifestFor b);
          }
        ) stacks;

        agnos-reference = lib.mapAttrs (_: os: os.reference) osFor;
      };
    };
}
