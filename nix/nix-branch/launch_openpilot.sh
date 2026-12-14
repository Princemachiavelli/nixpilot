#!/usr/bin/env bash
# nixpilot: openpilot built by Nix, on stock AGNOS. The branch is the prebuilt tree (like comma's release
# branches); its programs use the Nix glibc, Python and libraries from /nix (.nixpilot/setup.sh). Then the normal
# start: launch_chffrplus.sh (OS update check, overlay update, manager.py), with the Nix Python first in PATH.
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# the first start copies the closure: wait for the network
until "$DIR/.nixpilot/setup.sh"; do
  echo "nixpilot: setup failed, retrying in 10 s"
  sleep 10
done

root=$(< "$DIR/.nixpilot/root")
export PATH="$root/bin:$PATH"
# the libraries that tinygrad loads with ctypes: the Nix ones, not the Ubuntu ones
set -a
# shellcheck source=/dev/null
source "$root/env"
set +a
exec "$DIR/launch_chffrplus.sh"
