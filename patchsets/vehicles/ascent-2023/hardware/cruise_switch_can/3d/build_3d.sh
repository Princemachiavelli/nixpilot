#!/usr/bin/env bash
# Build the 3D files of the board: cruise_interposer_3d.html (viewer with labels, for a browser),
# cruise_interposer_3d.stl (GitHub shows it in 3D) and, in OUTDIR, the STEP and GLB files.
# Run build.sh first.
# Usage: build_3d.sh [OUTDIR]     (default: a temporary directory; only the HTML and STL files stay)
set -euo pipefail
here="$(dirname "$(readlink -f "$0")")"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
out="${1:-$work}"
mkdir -p "$out" "$work/node_modules/three"
out="$(readlink -f "$out")"

# --inputs-from: the nixpkgs version of this repository (flake.lock)
repo="$(readlink -f "$here/../../../../../..")"
KICAD10_3DMODEL_DIR="$(nix build --inputs-from "$repo" --no-link --print-out-paths nixpkgs#kicad.libraries.packages3d)/share/kicad/3dmodels"
# shellcheck disable=SC2016
three="$(nix build --no-link --print-out-paths --impure --expr '
  (builtins.getFlake "nixpkgs").legacyPackages.${builtins.currentSystem}.fetchurl {
    url = "https://registry.npmjs.org/three/-/three-0.170.0.tgz";
    hash = "sha256-SmCKNV3KunLg5Tg83IFDA/W2BgtDwjjN9pMtzraZI40=";
  }')"
export KICAD10_3DMODEL_DIR
tar xzf "$three" -C "$work/node_modules/three" --strip-components=1
cp "$here/viewer.js" "$work/"

cd "$work"
# shellcheck disable=SC2016
nix shell --inputs-from "$repo" nixpkgs#kicad-small nixpkgs#python3 nixpkgs#esbuild -c bash -euo pipefail -c '
  pcb="$1/../cruise_switch_can.kicad_pcb"
  kicad-cli pcb export glb --include-tracks --include-zones --include-pads --include-silkscreen \
    --include-soldermask -f -o "$2/cruise_interposer_3d.glb" "$pcb"
  kicad-cli pcb export step --include-pads --include-silkscreen -f \
    -o "$2/cruise_interposer_3d.step" "$pcb"
  kicad-cli pcb export stl -f -o ascii.stl "$pcb"
  python3 "$1/binary_stl.py" ascii.stl "$1/cruise_interposer_3d.stl"
  esbuild viewer.js --bundle --minify --format=iife --legal-comments=inline --outfile=bundle.js
  PYTHONDONTWRITEBYTECODE=1 python3 "$1/make_viewer.py" bundle.js "$2/cruise_interposer_3d.glb" "$1/cruise_interposer_3d.html"
' _ "$here" "$out"
