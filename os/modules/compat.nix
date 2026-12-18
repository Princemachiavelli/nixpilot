# Kernel / camera / device compatibility table, imported by os/modules/hardware.nix,
# patchsets/default.nix, flake/vms.nix, and flake/checks.nix.
#
# Each kernel lineage defines:
#   cameras  allowed nixpilot.camera values
#   default  default nixpilot.camera when unset
#   devices  supported comma board types (nixpilot.device)
{
  agnos = {
    cameras = [ "spectra" ];
    default = "spectra";
    devices = [
      "tizi"
      "mici"
    ];
  };
  vamos = {
    cameras = [
      "none"
      "spectra"
      "camss"
    ];
    default = "none";
    devices = [
      "tizi"
      "mici"
    ];
  };
  agnos-mainline = {
    cameras = [
      "none"
      "camss-pix"
    ];
    default = "none";
    devices = [ "mici" ];
  };
}
