# Pre-fetched offline OSM Cap'n Proto map tiles for pfeiferj/mapd.
#
# Each 2-degree grid tarball from `baseUrl/<lat>/<lon>.tar.gz` unpacks into
# `$out/offline/<lat>/<lon>/<cell>`, which mapd reads directly via MAPD_BASE_PATH=$out.
#
# Usage:
#   - Arbitrary user tiles: `pkgs.nixpilotOsmTiles { name = "bay-area"; tiles = { "36/-124" = "sha256-..."; ... }; }`
#   - Built-in example region: `pkgs.nixpilotOsmData "southern-california"`
{
  lib,
  fetchurl,
  runCommand,
}:
let
  mkOsmTiles =
    {
      name ? "custom",
      tiles,
      baseUrl ? "https://map-data.pfeifer.dev/offline",
    }:
    let
      fetchTile =
        coord: hash:
        let
          parts = lib.splitString "/" coord;
          lat = builtins.elemAt parts 0;
          lon = builtins.elemAt parts 1;
        in
        fetchurl {
          name = "osm-tile-${lat}_${lon}.tar.gz";
          url = "${baseUrl}/${lat}/${lon}.tar.gz";
          inherit hash;
        };
      tarballs = lib.mapAttrsToList fetchTile tiles;
    in
    runCommand "nixpilot-osm-data-${name}" { } ''
      mkdir -p $out
      for tb in ${lib.concatStringsSep " " tarballs}; do
        tar -xzf "$tb" -C $out
      done
      test -d $out/offline
    '';

  # Example named regions (users can pass any custom attrset of 2-degree tiles to mkOsmTiles)
  regions = {
    southern-california = {
      # Long Beach, LA, OC, San Diego, Inland Empire, Ventura, Santa Barbara, Mojave (~102 MB)
      "32/-120" = "sha256-vZjgTaciEqL+pWODum9XeSSeQFJdTSWTBdkBTJ9xrk0=";
      "32/-118" = "sha256-KBXLZ7HqK4WDHJor+JoiWQcem+kEDEakVdvUh7OCsAw=";
      "32/-116" = "sha256-XSGEPddYIGw8/rrnMDI4J7JoLXy/uBLaV3Ez6QEKxpA=";
      "34/-120" = "sha256-aAyCDqtTW3rAvooioXMtYg2Nw4emfyCjFN278xdrEdA=";
      "34/-118" = "sha256-R7zTL0e2BJEQX0082s2zJT+FxcFmbc0FOWh87Sy8/5M=";
      "34/-116" = "sha256-rQpt1Yrbu6LFbVlNzLpQh/YsCDS27T3BOW5lJpPJTE0=";
    };
  };

  forRegion =
    region:
    let
      tiles =
        regions.${region}
          or (throw "unknown nixpilot.mapd.region '${region}' (available: ${lib.concatStringsSep ", " (lib.attrNames regions)}; or set nixpilot.mapd.tiles / nixpilot.mapd.osmData)");
    in
    mkOsmTiles {
      name = region;
      inherit tiles;
    };
in
{
  inherit mkOsmTiles forRegion regions;
}
