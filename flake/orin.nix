# Jetson Orin NX Android Auto + CV sidecar NixOS modules, library builder, and example host configs.
{ inputs, ... }:
let
  mkOrinSystem =
    {
      modules ? [ ],
      buildPlatform ? "aarch64-linux",
    }:
    inputs.nixpkgs.lib.nixosSystem {
      modules = [
        inputs.jetpack-nixos.nixosModules.default
        ../os/orin-nx/default.nix
        {
          nixpkgs = {
            buildPlatform.system = buildPlatform;
            hostPlatform.system = "aarch64-linux";
          };
        }
      ]
      ++ modules;
    };

  exampleOrinNxAa = mkOrinSystem {
    modules = [ ../examples/orin-nx-starlink/default.nix ];
  };

  exampleOrinNxAaInstaller = inputs.nixpkgs.lib.nixosSystem {
    modules = [
      "${inputs.nixpkgs}/nixos/modules/installer/cd-dvd/installation-cd-minimal.nix"
      (import ../examples/orin-nx-starlink/installer.nix {
        orinSystem = exampleOrinNxAa;
        authorizedKeys =
          exampleOrinNxAa.config.users.users.${exampleOrinNxAa.config.nixpilot.orinAndroidAuto.desktopUser}.openssh.authorizedKeys.keys;
      })
    ];
  };
in
{
  flake = {
    lib.mkOrinSystem = mkOrinSystem;

    nixosModules = {
      orin-nx = ../os/orin-nx/default.nix;
      orin-nx-seeed-j4012 = ../os/orin-nx/seeed-j4012.nix;
      android-auto-gadget = ../os/modules/android-auto-gadget.nix;
      dashcam = ../os/modules/dashcam.nix;
    };

    nixosConfigurations = {
      example-orin-nx-aa = exampleOrinNxAa;
      example-orin-nx-aa-installer = exampleOrinNxAaInstaller;
    };
  };

  perSystem =
    { system, ... }:
    {
      packages =
        if system == "x86_64-linux" then
          {
            example-flash-orin-nx-aa = exampleOrinNxAa.config.system.build.flashScript;
            example-orin-nx-aa-installer-iso = exampleOrinNxAaInstaller.config.system.build.isoImage;
          }
        else
          { };
    };
}
