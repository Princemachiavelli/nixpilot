#!/usr/bin/env bash
# Route the board with freerouting (see route_board.py). Options go to route_board.py.
# Usage: route_board.sh [--passes N] [--layout FILE]
set -euo pipefail
here="$(dirname "$(readlink -f "$0")")"
# --inputs-from: the nixpkgs version of this repository (flake.lock)
repo="$(readlink -f "$here/../../../../..")"
kicad="$(nix build --inputs-from "$repo" --no-link --print-out-paths nixpkgs#kicad-small.base)"
site=("$kicad"/lib/python3.*/site-packages)
version="$(basename "$(dirname "${site[0]}")")" # python3.14
export PYTHONPATH="${site[0]}" PYTHONDONTWRITEBYTECODE=1
exec nix shell --inputs-from "$repo" "nixpkgs#${version//./}" nixpkgs#freerouting -c "$version" "$here/route_board.py" "$@"
