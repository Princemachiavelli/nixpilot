# All package changes against nixpkgs, composed from domain-specific overlays.
# Default rule: use the nixpkgs version (also when it is newer) unless there is a reason to change it,
# and document the reason next to the change.
{
  agnos-kernel,
  nixpkgs-systemd257,
  nixpkgs-systemd258,
  vamos,
  vamos-spectra,
  vamos-camss,
}:
final: prev:
let
  overlays = [
    (import ./systemd { inherit nixpkgs-systemd257 nixpkgs-systemd258; })
    (import ./kernels {
      inherit
        agnos-kernel
        vamos
        vamos-spectra
        vamos-camss
        ;
    })
    (import ./packages.nix)
    (import ./python.nix)
  ];
in
prev.lib.composeManyExtensions overlays final prev
