# All package changes against nixpkgs, composed from domain-specific overlays.
# Default rule: use the nixpkgs version (also when it is newer) unless there is a reason to change it,
# and document the reason next to the change.
{
  agnos-kernel,
  agnos-builder-mainline,
  nixpkgs-systemd257,
  nixpkgs-systemd258,
  starpilot,
  starpilot-dsp,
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
        agnos-builder-mainline
        vamos
        vamos-spectra
        vamos-camss
        ;
    })
    (import ./packages.nix)
    (import ./python.nix)
    (
      f: _:
      let
        osmLib = f.callPackage ../pkgs/mapd/osm-data.nix { };
      in
      {
        nixpilot-mapd = f.callPackage ../pkgs/mapd { src = starpilot; };
        qcom-fastrpc = f.callPackage ../pkgs/fastrpc { };
        nixpilot-dsp-vision-agnos = f.callPackage ../pkgs/dsp-vision {
          inherit starpilot-dsp;
          fastrpcMode = "agnos";
        };
        nixpilot-dsp-vision-mainline = f.callPackage ../pkgs/dsp-vision {
          inherit starpilot-dsp;
          fastrpcMode = "mainline";
        };
        nixpilotOsmData = osmLib.forRegion;
        nixpilotOsmTiles = osmLib.mkOsmTiles;
        subarulink = f.callPackage ../pkgs/subarulink.nix { };
      }
    )
  ];
in
prev.lib.composeManyExtensions overlays final prev
