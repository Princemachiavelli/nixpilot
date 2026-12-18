#!/usr/bin/env bash
# Install static aarch64 Nix onto a comma device running stock AGNOS over SSH.
#
# Usage: nix run .#bootstrap-nix -- <ssh-destination> [extra ssh args...]
#   e.g. nix run .#bootstrap-nix -- comma@192.168.4.26
set -euo pipefail

nix_bin=$1
bootstrap_script=$2
shift 2

if [ $# -lt 1 ]; then
  echo "usage: bootstrap-nix <ssh-destination> [extra ssh args...]" >&2
  exit 1
fi

device=$1
shift
ssh_opts=("$@")

local_sha=$(sha256sum "$nix_bin" | awk '{print $1}')
remote_sha=$(ssh "${ssh_opts[@]}" "$device" 'sha256sum /data/nix/bin/nix 2>/dev/null | awk "{print \$1}"' || true)

if [ "$local_sha" != "$remote_sha" ]; then
  echo "uploading static aarch64 nix to $device..."
  ssh "${ssh_opts[@]}" "$device" 'cat > /tmp/nixpilot-nix && chmod 755 /tmp/nixpilot-nix' <"$nix_bin"
  ssh "${ssh_opts[@]}" "$device" 'bash -s -- --from /tmp/nixpilot-nix && rm -f /tmp/nixpilot-nix' <"$bootstrap_script"
else
  echo "static nix already up to date on $device, verifying mount and symlinks..."
  ssh "${ssh_opts[@]}" "$device" 'bash -s' <"$bootstrap_script"
fi

echo "verifying nix over non-interactive SSH:"
ssh "${ssh_opts[@]}" "$device" 'nix --version && nix-store --version && mountpoint /nix'
