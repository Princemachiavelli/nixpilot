# NixOS in place of AGNOS on the comma device: the comma system (system.nix) on the device (hardware.nix).
# Proof of concept: built and compared with AGNOS (agnos-compare), not booted yet. nix/sim runs system.nix in a
# container on the PC.
{ modulesPath, ... }:
{
  # systemd257.nix: the AGNOS kernel is Linux 4.9; systemd 258 runs on it with fallback patches, newer versions do not
  imports = [ "${modulesPath}/profiles/minimal.nix" ./system.nix ./hardware.nix ./systemd257.nix ];
  system.stateVersion = "26.11";
}
