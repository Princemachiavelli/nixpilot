#!/usr/bin/env bash
# nixpilot on stock AGNOS: make /nix and get the runtime closure (docs/architecture.md, Method 1). Runs from
# launch_openpilot.sh as the comma user (sudo without password, as on AGNOS).
#
# The store is in /data/nix (persistent, survives OS updates) and is bind-mounted to /nix, so the store paths stay
# /nix/store/... and binary caches work. The AGNOS root is read-only and has no /nix: make the mount point once
# (an OS update removes it, the next start makes it again).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root=$(<"$here/root")
cache=$(<"$here/cache")

nix=("$here/nix")
if [ -e /etc/NIXOS ]; then
  # the NixOS image (agnos-manifest): /nix is the system store, with its own nix
  nix=(nix)
else
  if [ ! -d /nix ]; then
    echo "nixpilot: making /nix on the read-only root"
    sudo mount -o remount,rw /
    sudo mkdir /nix
    sudo mount -o remount,ro /
  fi
  sudo mkdir -p /data/nix
  mountpoint -q /nix || sudo mount --bind /data/nix /nix
fi

if [ ! -e "$root" ]; then
  echo "nixpilot: copying $root from $cache"
  if [ -f "$here/public-key" ]; then
    sigs=(--option trusted-public-keys "$(<"$here/public-key")")
  else
    echo "nixpilot: warning: no .nixpilot/public-key configured for $cache; falling back to --no-check-sigs" >&2
    sigs=(--no-check-sigs)
  fi
  # as root, no builds: no build users (stock AGNOS: a single-user store in /data/nix)
  # the home directory is on the read-only root: the nix cache directory in /tmp
  sudo env XDG_CACHE_HOME=/tmp/nixpilot-cache "${nix[@]}" --extra-experimental-features nix-command \
    --option build-users-group "" \
    copy "${sigs[@]}" --from "$cache" "$root"
fi
# keep the current closure; `nix store gc` removes the closures of older branches
sudo mkdir -p /nix/var/nix/gcroots
sudo ln -sfn "$root" /nix/var/nix/gcroots/nixpilot
