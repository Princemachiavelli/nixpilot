# Device kernels and kernel uapi headers: AGNOS 4.9 (downstream Qualcomm SDM845), vamOS mainline (Linux 7.3),
# and agnos-mainline (commaai/agnos-builder#779, Linux 7.3 for comma four).
{
  agnos-kernel,
  agnos-builder-mainline,
  vamos,
  vamos-spectra,
  vamos-camss,
}:
final: prev:
prev.lib.composeManyExtensions [
  (import ./agnos.nix { inherit agnos-kernel; })
  (import ./vamos.nix { inherit vamos vamos-spectra vamos-camss; })
  (import ./agnos-mainline.nix { inherit agnos-builder-mainline; })
] final prev
