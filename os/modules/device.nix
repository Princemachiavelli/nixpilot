# Native NixOS for the comma device: the shared comma system (comma-system.nix) on device hardware
# (hardware.nix), with Linux 4.9 systemd compatibility (systemd-legacy.nix).
# tests/sim-container runs comma-system.nix alone in a container on the PC.
{ modulesPath, ... }:
{
  imports = [
    "${modulesPath}/profiles/minimal.nix"
    ./blendful.nix
    ./capabilities.nix
    ./comma-system.nix
    ./dsp.nix
    ./hardware
    ./jetlink.nix
    ./live-switch.nix
    ./low-latency-controls.nix
    ./mapd.nix
    ./nav-bridge.nix
    ./open-wifi.nix
    ./profiles.nix
    ./qcom-builder.nix
    ./r2-sync.nix
    ./rust-ui.nix
    ./subaru-auto-lock.nix
    ./systemd-legacy.nix
    ./uefi-boot.nix
    ./usb-gadget.nix
    ./vasm.nix
    ./vision-signs.nix
    ./wifi-ap.nix
    ./wifi-fallback.nix
  ];
  system.stateVersion = "26.05";
}
