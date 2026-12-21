# Core package sets, overlay export, and shared per-system evaluation of patchsets, stacks, OS, and test harnesses.
{
  config,
  inputs,
  lib,
  withSystem,
  ...
}:
{
  flake = {
    # Package changes against nixpkgs, also usable by downstream flakes.
    overlays.default = import ../overlays {
      inherit (inputs)
        agnos-kernel
        agnos-builder-mainline
        nixpkgs-systemd257
        nixpkgs-systemd258
        starpilot
        vamos
        vamos-spectra
        vamos-camss
        ;
    };

    lib = {
      patchsets = withSystem "x86_64-linux" ({ patchsets, ... }: patchsets);
      vehicles = withSystem "x86_64-linux" ({ vehicles, ... }: vehicles);
    };
  };

  perSystem =
    { system, ... }:
    let
      pkgs = import inputs.nixpkgs {
        inherit system;
        overlays = [ config.flake.overlays.default ];
        # only the Qualcomm blobs of AGNOS (os/agnos/vendor.nix)
        config.allowUnfreePredicate = p: lib.getName p == "agnos-vendor";
      };

      # comma device: aarch64-linux, always cross-compiled from x86_64-linux
      pkgsDevice = pkgs.pkgsCross.aarch64-multiplatform;

      # aarch64-linux package set solely for running KVM VM test harnesses on an arm64 builder
      # (device images themselves stay cross-compiled from x86_64-linux)
      pkgsKvm = import inputs.nixpkgs { system = "aarch64-linux"; };

      # opendbc requires Python < 3.13 (pycapnp)
      python = pkgs.python312.withPackages (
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
          lib
          python
          components
          opPackages
          nixpilotRev
          ;
        pkgsArm64 = pkgsKvm;
        agnosVendor = osFor.upstream.vendor;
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
          overlay = config.flake.overlays.default;
          openpilotSrc = b.openpilot-src;
          inherit (patchsets.${name})
            agnosManifest
            osCamera
            osDevice
            osMapd
            osMapdRegion
            osSubarulink
            osQcomBuilder
            ;
          osKernel = patchsets.${name}.deviceKernel;
          inherit nixpilotRev;
        }
      ) stacks;

      # Multi-profile NixOS specialisations bundled into one closure:
      # - Same-kernel (AGNOS 4.9): `base`, `sng`, `long` live-switch in ~7s via `sudo nixpilot-profile <name> [--boot]`
      # - Cross-kernel (Linux 7.3.7): `mainline-pix` flashes `boot_<slot>` + arms NixOS 2-try rollback + reboots
      specialisationsFor =
        b: withModels:
        let
          opOf =
            s:
            if withModels then (s.openpilot-device-with-models or s.openpilot-device) else s.openpilot-device;
        in
        lib.optional (b.name == "ascent-2023") {
          nixpilot.experimentalLongitudinal = false;
          nixpilot.earlyE2e = false;
          specialisation = {
            sng.configuration = {
              nixpilot = {
                openpilot = lib.mkForce (opOf stacks.ascent-2023-sng);
                profile = lib.mkForce "sng";
                isSpecialisation = lib.mkForce true;
                experimentalLongitudinal = lib.mkForce false;
                earlyE2e = lib.mkForce false;
                blendful.enable = lib.mkForce true;
              };
            };
            long.configuration = {
              nixpilot = {
                openpilot = lib.mkForce (opOf stacks.ascent-2023-long);
                profile = lib.mkForce "long";
                isSpecialisation = lib.mkForce true;
                experimentalLongitudinal = lib.mkForce true;
                earlyE2e = lib.mkForce false;
              };
            };
            mainline-pix.configuration = {
              nixpilot = {
                kernel = lib.mkForce "agnos-mainline";
                camera = lib.mkForce "camss-pix";
                openpilot = lib.mkForce (opOf stacks.ascent-2023-mainline-pix);
                profile = lib.mkForce "mainline-pix";
                isSpecialisation = lib.mkForce true;
                experimentalLongitudinal = lib.mkForce false;
                earlyE2e = lib.mkForce false;
              };
            };
            mainline-pix-sng.configuration = {
              nixpilot = {
                kernel = lib.mkForce "agnos-mainline";
                camera = lib.mkForce "camss-pix";
                openpilot = lib.mkForce (opOf stacks.ascent-2023-mainline-pix-sng);
                profile = lib.mkForce "mainline-pix-sng";
                isSpecialisation = lib.mkForce true;
                experimentalLongitudinal = lib.mkForce false;
                earlyE2e = lib.mkForce false;
                blendful.enable = lib.mkForce true;
              };
            };
            mainline-pix-sng-e2e.configuration = {
              nixpilot = {
                kernel = lib.mkForce "agnos-mainline";
                camera = lib.mkForce "camss-pix";
                openpilot = lib.mkForce (opOf stacks.ascent-2023-mainline-pix-sng);
                profile = lib.mkForce "mainline-pix-sng-e2e";
                isSpecialisation = lib.mkForce true;
                experimentalLongitudinal = lib.mkForce false;
                navigationEnabled = lib.mkForce true;
                earlyE2e = lib.mkForce true;
                navBridge.enable = lib.mkForce true;
                wifiAp.enable = lib.mkForce false;
                blendful.enable = lib.mkForce true;
              };
            };
            mainline-pix-long.configuration = {
              nixpilot = {
                kernel = lib.mkForce "agnos-mainline";
                camera = lib.mkForce "camss-pix";
                openpilot = lib.mkForce (opOf stacks.ascent-2023-mainline-pix-long);
                profile = lib.mkForce "mainline-pix-long";
                isSpecialisation = lib.mkForce true;
                experimentalLongitudinal = lib.mkForce true;
                earlyE2e = lib.mkForce false;
              };
            };
          };
        };

      nixosFor = b: osFor.${b.name}.nixosWith b.openpilot-device (specialisationsFor b false);
      nixosWithModelsFor =
        b:
        osFor.${b.name}.nixosWith (b.openpilot-device-with-models or b.openpilot-device) (
          specialisationsFor b true
        );

      manifestWith =
        b: sys:
        let
          owner = patchsets.${b.name}.fork;
          ownerStr = if owner != null then owner else "commaai";
        in
        osFor.${b.name}.manifest {
          system = sys;
          baseUrl = "https://github.com/${ownerStr}/openpilot/releases/download/${sys.config.nixpilot.version}";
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

      # Type 1: aarch64 QEMU/KVM device VM harnesses per patchset
      deviceVmsFor = lib.mapAttrs (
        _name: os:
        import ../tests/device-vm {
          inherit
            pkgs
            pkgsDevice
            pkgsKvm
            os
            ;
        }
      ) osFor;

      # Type 3: systemd-nspawn container simulation per patchset
      simFor = lib.mapAttrs (
        name: b:
        import ../tests/sim-container {
          inherit pkgs lib;
          os = osFor.${name};
          stack = b;
        }
      ) stacks;

      # Type 5: STM32H7 panda firmware emulation in Renode
      pandaRenodeTest =
        b:
        pkgs.callPackage ../tests/panda-renode {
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
      _module.args = {
        inherit
          pkgs
          pkgsDevice
          pkgsKvm
          python
          components
          opPackages
          vehicles
          patchsets
          stacks
          osFor
          nixosFor
          nixosWithModelsFor
          manifestFor
          manifestWithModelsFor
          osBranchWith
          osBranchFor
          deviceVmsFor
          simFor
          pandaRenodeTest
          flatten
          ;
      };
    };
}
