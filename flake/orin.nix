# Jetson Orin NX Android Auto + CV sidecar NixOS configuration (JetPack 7 mainline BYOK).
{ inputs, ... }:
let
  orinNxAa = inputs.nixpkgs.lib.nixosSystem {
    modules = [
      inputs.jetpack-nixos.nixosModules.default
      ../os/orin-nx/default.nix
      {
        nixpkgs = {
          buildPlatform.system = "aarch64-linux";
          hostPlatform.system = "aarch64-linux";
        };
      }
    ];
  };
in
{
  flake = {
    nixosModules.android-auto-gadget = ../os/modules/android-auto-gadget.nix;
    nixosConfigurations.orin-nx-aa = orinNxAa;
  };

  perSystem =
    { system, ... }:
    {
      packages =
        if system == "x86_64-linux" then
          {
            flash-orin-nx-aa = orinNxAa.config.system.build.flashScript;
          }
        else
          { };
    };
}
