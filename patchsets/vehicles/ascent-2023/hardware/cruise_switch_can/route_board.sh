#!/usr/bin/env bash
# Route the board with freerouting (see route_board.py). Options go to route_board.py.
# Usage: nix develop .#pcb -c route_board.sh [--passes N] [--layout FILE]
set -euo pipefail
here="$(dirname "$(readlink -f "$0")")"
# --inputs-from: the nixpkgs version of this repository (flake.lock)
repo="$(readlink -f "$here/../../../../..")"
exec nix shell --inputs-from "$repo" nixpkgs#freerouting -c python3 "$here/route_board.py" "$@"
