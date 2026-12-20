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

  orinNxAaInstaller = inputs.nixpkgs.lib.nixosSystem {
    modules = [
      "${inputs.nixpkgs}/nixos/modules/installer/cd-dvd/installation-cd-minimal.nix"
      (
        { lib, pkgs, ... }:
        {
          nixpkgs = {
            buildPlatform.system = "aarch64-linux";
            hostPlatform.system = "aarch64-linux";
          };

          networking.hostName = "orin-nx-installer";

          # Include the pre-built orin-nx-aa system closure in the installer's Nix store
          # so it can be installed offline with:
          #   nixos-install --root /mnt --system $(readlink -f /etc/orin-nx-aa-toplevel) --no-root-passwd
          isoImage.storeContents = [ orinNxAa.config.system.build.toplevel ];
          isoImage.squashfsCompression = "zstd -Xcompression-level 3";
          environment.etc."orin-nx-aa-toplevel".source = orinNxAa.config.system.build.toplevel;

          # Enable SSH in the live installer with the personal key from os/orin-nx/default.nix
          services.openssh = {
            enable = true;
            settings = {
              PermitRootLogin = lib.mkForce "prohibit-password";
              PasswordAuthentication = lib.mkForce false;
            };
          };
          users.users.root.openssh.authorizedKeys.keys = [
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA0s7ucRRzdvbUnDCSq6SEfwwnugqFetMKaNOuZfjjmV personal"
          ];
          users.users.nixos.openssh.authorizedKeys.keys = [
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA0s7ucRRzdvbUnDCSq6SEfwwnugqFetMKaNOuZfjjmV personal"
          ];

          # Serial console (Orin NX UART) + display
          boot.kernelParams = [
            "console=ttyTCU0,115200"
            "console=tty0"
          ];

          environment.systemPackages = with pkgs; [
            parted
            gptfdisk
            nvme-cli
          ];
        }
      )
    ];
  };
in
{
  flake = {
    nixosModules.android-auto-gadget = ../os/modules/android-auto-gadget.nix;
    nixosConfigurations.orin-nx-aa = orinNxAa;
    nixosConfigurations.orin-nx-aa-installer = orinNxAaInstaller;
  };

  perSystem =
    { system, ... }:
    {
      packages =
        if system == "x86_64-linux" then
          {
            flash-orin-nx-aa = orinNxAa.config.system.build.flashScript;
            orin-nx-aa-installer-iso = orinNxAaInstaller.config.system.build.isoImage;
          }
        else
          { };
    };
}
