# Self-contained nixpilot package scope (`lib.makeScope pkgs.newScope`), replacing global
# nixpkgs overlays. Instantiable on both native `pkgs` and cross `pkgs.pkgsCross.aarch64-multiplatform`
# without re-evaluating nixpkgs or mutating top-level packages; customizable via `.overrideScope`.
{
  agnos-kernel,
  agnos-builder-mainline,
  crane,
  nixpkgs-systemd257,
  nixpkgs-systemd258,
  starpilot,
  starpilot-dsp,
  vamos,
  vamos-spectra,
  vamos-camss,
}:
pkgs:
let
  inherit (pkgs) lib;
  # Evaluate a (final: prev:) package set against (pkgs // self) inside the scope only.
  fromExt = ext: self: ext (pkgs // self) pkgs;
  osmLib = pkgs.buildPackages.callPackage ./mapd/osm-data.nix { };
in
lib.makeScope pkgs.newScope (
  self:
  (fromExt (import ./systemd { inherit nixpkgs-systemd257 nixpkgs-systemd258; }) self)
  // (fromExt (import ./kernels {
    inherit
      agnos-kernel
      agnos-builder-mainline
      vamos
      vamos-spectra
      vamos-camss
      ;
  }) self)
  // (fromExt (import ./overrides.nix) self)
  // {
    # Openpilot Python 3.12 with comma-deps-* wheel shims and pinned uv.lock packages.
    # Scoped via `.override { packageOverrides = ...; }` (propagates to pythonOnBuildForHost
    # during cross-compilation) rather than mutating global `pkgs.pythonPackagesExtensions`.
    python312 = pkgs.python312.override {
      self = self.python312;
      packageOverrides =
        pyFinal: pyPrev:
        import ./comma-deps.nix {
          inherit lib;
          inherit (pyFinal) pkgs;
          python = pyFinal;
        }
        // import ./python {
          inherit lib pyFinal pyPrev;
          inherit (pyFinal) pkgs;
        }
        // {
          scons = pyFinal.toPythonModule (pyFinal.pkgs.scons.override { python3Packages = pyFinal; });
        };
    };

    # Minimal alsa-utils (amixer only) without PulseAudio/PipeWire/GStreamer bloat.
    alsa-utils-minimal = pkgs.alsa-utils.override {
      alsa-plugins = pkgs.runCommand "empty-alsa-plugins" { } "mkdir -p $out/lib/alsa-lib";
      withPipewireLib = false;
    };

    nixpilot-mapd = self.callPackage ./mapd { src = starpilot; };
    nixpilot-mapd-static = pkgs.pkgsStatic.callPackage ./mapd { src = starpilot; };
    qcom-fastrpc = self.callPackage ./fastrpc { };
    nixpilot-dsp-vision-agnos = self.callPackage ./dsp-vision {
      inherit starpilot-dsp;
      fastrpcMode = "agnos";
    };
    nixpilot-dsp-vision-mainline = self.callPackage ./dsp-vision {
      inherit starpilot-dsp;
      fastrpcMode = "mainline";
    };
    qcom-snpe-agnos = self.callPackage ./snpe { fastrpcMode = "agnos"; };
    qcom-snpe-mainline = self.callPackage ./snpe { fastrpcMode = "mainline"; };
    qcom-snpe-host = self.callPackage ./snpe { fastrpcMode = "mainline"; };
    nixpilot-dm-dsp = self.callPackage ./dm-dsp { qcom-snpe = null; };
    nixpilot-dm-dsp-agnos = self.callPackage ./dm-dsp {
      qcom-snpe = self.qcom-snpe-agnos;
      qcom-fastrpc = null;
    };
    nixpilot-dm-dsp-mainline = self.callPackage ./dm-dsp {
      qcom-snpe = self.qcom-snpe-mainline;
    };
    osmData = osmLib.forRegion;
    osmTiles = osmLib.mkOsmTiles;
    subarulink = self.callPackage ./subarulink.nix { };
    qcom-dcache-flush = self.callPackage ./qcom-dcache-flush.nix { };
    nixpilot-powersave = self.callPackage ./nixpilot-powersave { };
    inherit crane;
  }
)
