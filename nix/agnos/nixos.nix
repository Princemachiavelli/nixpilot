# NixOS in place of AGNOS on the comma device: the comma system (system.nix) on the device (hardware.nix).
# Proof of concept: built and compared with AGNOS (agnos-compare), not booted yet. nix/sim runs system.nix in a
# container on the PC.
{ modulesPath, ... }:
{
  imports = [ "${modulesPath}/profiles/minimal.nix" ./system.nix ./hardware.nix ];
  system.stateVersion = "26.11";
}
