# Device kernels and kernel uapi headers: AGNOS 4.9 (downstream Qualcomm SDM845) and vamOS mainline (Linux 7.3).
{
  agnos-kernel,
  vamos,
  vamos-spectra,
  vamos-camss,
}:
final: prev:
prev.lib.composeManyExtensions [
  (import ./agnos.nix { inherit agnos-kernel; })
  (import ./vamos.nix { inherit vamos vamos-spectra vamos-camss; })
] final prev
