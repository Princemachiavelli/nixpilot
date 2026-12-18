# Pre-fetched offline OSM Cap'n Proto map tiles for pfeiferj/mapd.
# Each 2-degree group tarball unpacks into $out/offline/<lat>/<lon>/<cell>,
# which mapd reads directly via MAPD_BASE_PATH=$out.
{
  lib,
  fetchurl,
  runCommand,
  region ? "southern-california",
}:
let
  # 2-degree grid tiles from https://map-data.pfeifer.dev/offline/<lat>/<lon>.tar.gz
  tileHashes = {
    # Southern California: Long Beach, LA, OC, San Diego, Inland Empire, Ventura, Santa Barbara, Mojave (~102 MB)
    "32/-120" = "sha256-vZjgTaciEqL+pWODum9XeSSeQFJdTSWTBdkBTJ9xrk0=";
    "32/-118" = "sha256-KBXLZ7HqK4WDHJor+JoiWQcem+kEDEakVdvUh7OCsAw=";
    "32/-116" = "sha256-XSGEPddYIGw8/rrnMDI4J7JoLXy/uBLaV3Ez6QEKxpA=";
    "34/-120" = "sha256-aAyCDqtTW3rAvooioXMtYg2Nw4emfyCjFN278xdrEdA=";
    "34/-118" = "sha256-R7zTL0e2BJEQX0082s2zJT+FxcFmbc0FOWh87Sy8/5M=";
    "34/-116" = "sha256-rQpt1Yrbu6LFbVlNzLpQh/YsCDS27T3BOW5lJpPJTE0=";
  };

  regions = {
    southern-california = [
      "32/-120"
      "32/-118"
      "32/-116"
      "34/-120"
      "34/-118"
      "34/-116"
    ];
  };

  selected =
    regions.${region}
      or (throw "unknown nixpilot.mapd.region '${region}' (available: ${lib.concatStringsSep ", " (lib.attrNames regions)})");

  fetchTile =
    coord:
    let
      parts = lib.splitString "/" coord;
      lat = builtins.elemAt parts 0;
      lon = builtins.elemAt parts 1;
    in
    fetchurl {
      name = "osm-tile-${lat}_${lon}.tar.gz";
      url = "https://map-data.pfeifer.dev/offline/${lat}/${lon}.tar.gz";
      hash = tileHashes.${coord};
    };

  tarballs = map fetchTile selected;
in
runCommand "nixpilot-osm-data-${region}" { } ''
  mkdir -p $out
  for tb in ${lib.concatStringsSep " " tarballs}; do
    tar -xzf "$tb" -C $out
  done
  test -d $out/offline
''
