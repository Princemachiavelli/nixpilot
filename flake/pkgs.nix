# Core package sets, overlay export, and shared per-system evaluation of patchsets, stacks, OS, and test harnesses.
{
  inputs,
  lib,
  withSystem,
  ...
}:
{
  options.flake.lib = lib.mkOption {
    type = lib.types.lazyAttrsOf lib.types.raw;
    default = { };
    description = "Reusable nixpilot library functions and evaluated metadata.";
  };

  config =
    let
      scopeInputs = {
        inherit (inputs)
          agnos-kernel
          agnos-builder-mainline
          crane
          nixpkgs-systemd257
          nixpkgs-systemd258
          starpilot
          starpilot-dsp
          vamos
          vamos-spectra
          vamos-camss
          ;
      };
      mkNixpilotPkgs = import ../pkgs/scope.nix scopeInputs;
    in
    {
      flake = {
        # Ad-hoc/reference overlay exposing the scope under `pkgs.nixpilot` without mutating
        # any top-level nixpkgs packages. Nixpilot itself never adds this to `nixpkgs.overlays`.
        overlays.default = import ../overlays scopeInputs;

        lib = {
          inherit mkNixpilotPkgs;
          compat = import ../os/modules/compat.nix;
          patchsets = withSystem "x86_64-linux" ({ patchsets, ... }: patchsets);
          vehicles = withSystem "x86_64-linux" ({ vehicles, ... }: vehicles);
          evalVehicle = withSystem "x86_64-linux" ({ vehicles, ... }: vehicles.evalVehicle);
          evalVehicleRaw = withSystem "x86_64-linux" ({ vehicles, ... }: vehicles.evalVehicleRaw);
          mkStack = withSystem "x86_64-linux" ({ stackLib, ... }: stackLib.mkStack);
          mkCommaSystem = withSystem "x86_64-linux" ({ mkCommaSystem, ... }: mkCommaSystem);
        };

        templates.default = {
          path = ../templates/default;
          description = "Starter flake consuming nixpilot to build a custom comma device NixOS image";
        };
      };

      perSystem =
        { system, ... }:
        let
          # Vanilla nixpkgs with zero global overlays; all nixpilot packages live in `npPkgs` / `npPkgsDevice`.
          pkgs = import inputs.nixpkgs {
            inherit system;
            # only the Qualcomm blobs of AGNOS (os/agnos/vendor.nix)
            config.allowUnfreePredicate = p: lib.getName p == "agnos-vendor";
          };

          # comma device: aarch64-linux, always cross-compiled from x86_64-linux
          pkgsDevice = pkgs.pkgsCross.aarch64-multiplatform;

          # Isolated nixpilot package scopes (`lib.makeScope`) for host and cross-compiled device targets
          npPkgs = mkNixpilotPkgs pkgs;
          npPkgsDevice = mkNixpilotPkgs pkgsDevice;

          # aarch64-linux package set solely for running KVM VM test harnesses on an arm64 builder
          # (device images themselves stay cross-compiled from x86_64-linux)
          pkgsKvm = import inputs.nixpkgs { system = "aarch64-linux"; };

          # opendbc requires Python < 3.13 (pycapnp)
          python = npPkgs.python312.withPackages (
            ps: with ps; [
              cffi
              numpy
              pycapnp
              pycryptodome
              tqdm
              zstandard
            ]
          );

          components = import ../openpilot/components.nix;
          opPackages = import ../openpilot/python-env.nix;
          nixpilotRev = inputs.self.shortRev or inputs.self.dirtyShortRev or "dirty";
          stackLib = import ../openpilot/stack.nix {
            inherit
              pkgs
              pkgsDevice
              npPkgs
              npPkgsDevice
              lib
              python
              components
              opPackages
              nixpilotRev
              ;
          };
          vehicles = import ../patchsets/vehicles { inherit lib; };
          patchsets = import ../patchsets {
            inherit
              inputs
              lib
              pkgs
              components
              vehicles
              ;
          };

          # One attrset of openpilot build derivations per patchset
          stacks = lib.mapAttrs (
            name: ps:
            stackLib.mkStack name ps (
              lib.optionalAttrs (ps.baseDevicePatchset != null) {
                baseDevice = stacks.${ps.baseDevicePatchset}.openpilot-device;
                basePatchset = patchsets.${ps.baseDevicePatchset};
              }
            )
          ) patchsets;

          # Native NixOS OS layer per patchset (uses the patchset's agnos.json, kernel, and camera)
          osFor = lib.mapAttrs (
            name: b:
            import ../os {
              inherit
                pkgs
                pkgsDevice
                npPkgsDevice
                lib
                opPackages
                ;
              inherit (inputs)
                nixpkgs
                agnos-builder
                agnos-builder-mainline
                agnos-kernel
                tribuchet
                ;
              openpilotSrc = b.openpilot-src;
              inherit (patchsets.${name})
                agnosManifest
                osCamera
                osDevice
                osMapd
                osMapdRegion
                osQcomBuilder
                ;
              osKernel = patchsets.${name}.deviceKernel;
              inherit nixpilotRev;
            }
          ) stacks;

          exampleAscent = import ../examples/ascent-2023 { inherit lib; };

          # Example personal NixOS overlay modules (kept in examples/ascent-2023/)
          extraModulesFor =
            b: withModels:
            if b.name == "example-ascent-2023" then
              [ (exampleAscent.mkNixosModule { inherit stacks withModels; }) ]
            else if lib.hasPrefix "example-ascent-2023-" b.name then
              [ exampleAscent.baseNixosModule ]
            else
              [ ];

          nixosFor =
            b:
            if b.name == "example-ascent-2023" then
              osFor.example-ascent-2023-mainline-pix-sng.nixosWith
                stacks.example-ascent-2023-mainline-pix-sng.openpilot-device
                (extraModulesFor b false)
            else
              osFor.${b.name}.nixosWith b.openpilot-device (extraModulesFor b false);
          nixosWithModelsFor =
            b:
            if b.name == "example-ascent-2023" then
              osFor.example-ascent-2023-mainline-pix-sng.nixosWith
                stacks.example-ascent-2023-mainline-pix-sng.openpilot-device-with-models
                (extraModulesFor b true)
            else
              osFor.${b.name}.nixosWith (b.openpilot-device-with-models or b.openpilot-device) (
                extraModulesFor b true
              );

          # Public helper for downstream flakes: build a Native NixOS comma system from any patchset + custom NixOS modules.
          mkCommaSystem =
            {
              patchset ? "upstream",
              withModels ? false,
              modules ? [ ],
            }:
            let
              b = stacks.${patchset};
              op =
                if withModels then (b.openpilot-device-with-models or b.openpilot-device) else b.openpilot-device;
            in
            osFor.${patchset}.nixosWith op modules;

          manifestWith =
            b: sys:
            let
              owner = patchsets.${b.name}.fork;
              baseUrl =
                if owner != null then
                  "https://github.com/${owner}/openpilot/releases/download/${sys.config.nixpilot.version}"
                else
                  "https://example.invalid/nixpilot/releases/download/${sys.config.nixpilot.version}";
            in
            osFor.${b.name}.manifest {
              system = sys;
              inherit baseUrl;
            };

          # OTA update manifest for a patchset's NixOS image; .img.xz files go to a GitHub release of the fork
          manifestFor = b: manifestWith b (nixosFor b);
          manifestWithModelsFor = b: manifestWith b (nixosWithModelsFor b);

          # Method (2) installable branch with NixOS agnos.json and AGNOS_VERSION
          osBranchWith =
            b: branch: manifest:
            pkgs.callPackage ../openpilot/deploy/os-branch.nix {
              inherit (b) name;
              inherit branch manifest;
            };
          osBranchFor = b: osBranchWith b b.nix-branch (manifestFor b);
          osBranchWithModelsFor = b: osBranchWith b b.nix-branch-with-models (manifestWithModelsFor b);

          # Type 1: aarch64 QEMU/KVM device VM harnesses per patchset
          deviceVmsFor = lib.mapAttrs (
            _name: os:
            import ../tests/device-vm {
              inherit
                pkgs
                pkgsDevice
                npPkgsDevice
                pkgsKvm
                os
                ;
            }
          ) osFor;

          # Type 3: systemd-nspawn container simulation per patchset
          simFor = lib.mapAttrs (
            name: b:
            import ../tests/sim-container {
              inherit pkgs npPkgs lib;
              os = osFor.${name};
              stack = b;
            }
          ) stacks;

          # Type 5: STM32H7 panda firmware emulation in Renode
          pandaRenodeTest =
            b:
            npPkgs.callPackage ../tests/panda-renode {
              inherit (b) name;
              pandaFw = b.panda-fw;
              pandaSrc = b.panda-src;
              opendbcSrc = b.opendbc-src;
            };

          # Flatten a per-patchset selector to "<attr>-<patchset>"
          flatten =
            sel:
            lib.concatMapAttrs (
              psName: b: lib.mapAttrs' (n: v: lib.nameValuePair "${n}-${psName}" v) (sel b)
            ) stacks;
        in
        {
          legacyPackages = {
            nixpilotPkgs = npPkgs;
            nixpilotPkgsDevice = npPkgsDevice;
          };
          _module.args = {
            inherit
              pkgs
              pkgsDevice
              npPkgs
              npPkgsDevice
              python
              opPackages
              stackLib
              vehicles
              patchsets
              stacks
              osFor
              mkCommaSystem
              nixosFor
              nixosWithModelsFor
              manifestFor
              manifestWithModelsFor
              osBranchWith
              osBranchFor
              osBranchWithModelsFor
              deviceVmsFor
              simFor
              pandaRenodeTest
              flatten
              ;
          };
        };
    };
}
