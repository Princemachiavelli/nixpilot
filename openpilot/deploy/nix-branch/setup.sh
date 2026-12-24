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
is_nixos=0
if [ -e /etc/NIXOS ]; then
  # the NixOS image (agnos-manifest): /nix is the system store, with its own nix
  is_nixos=1
  nix=(nix)
else
  if [ ! -d /nix ]; then
    echo "nixpilot: making /nix on the read-only root"
    sudo mount -o remount,rw /
    trap 'sudo mount -o remount,ro / 2>/dev/null || true' EXIT
    sudo mkdir /nix
    sudo mount -o remount,ro /
    trap - EXIT
  fi
  owner=$(id -un)
  group=$(id -gn)
  sudo mkdir -p /data/nix/store /data/nix/var/nix/gcroots
  if [ "$(stat -c %U /data/nix)" != "$owner" ] || [ "$(stat -c %U /data/nix/var/nix/db 2>/dev/null || echo "$owner")" != "$owner" ]; then
    sudo chown -R "$owner:$group" /data/nix
  else
    sudo chown "$owner:$group" /data/nix /data/nix/store /data/nix/var /data/nix/var/nix /data/nix/var/nix/gcroots
  fi
  mountpoint -q /nix || sudo mount --bind /data/nix /nix
fi

if [ ! -e "$root" ]; then
  echo "nixpilot: copying $root from $cache"
  if [ -f "$here/public-key" ]; then
    sigs=(--option trusted-public-keys "$(<"$here/public-key")")
  elif [[ $cache == file://* ]] || [ "${NIXPILOT_ALLOW_UNSIGNED_CACHE:-0}" = "1" ]; then
    echo "nixpilot: warning: no .nixpilot/public-key configured for $cache; using --no-check-sigs" >&2
    sigs=(--no-check-sigs)
  else
    echo "nixpilot: error: refusing unsigned copy from remote cache $cache without .nixpilot/public-key (set NIXPILOT_ALLOW_UNSIGNED_CACHE=1 to override)" >&2
    exit 1
  fi
  # Stock AGNOS uses a single-user store in /data/nix owned by $owner (matching bootstrap-nix.sh);
  # NixOS uses the system store via sudo. The home directory on AGNOS is on the read-only root,
  # so keep nix's cache directory in /tmp.
  copy_cmd=(env XDG_CACHE_HOME=/tmp/nixpilot-cache "${nix[@]}" --extra-experimental-features nix-command
    --option build-users-group ""
    copy "${sigs[@]}" --from "$cache" "$root")
  if [ "$is_nixos" = 1 ]; then
    sudo "${copy_cmd[@]}"
  else
    "${copy_cmd[@]}"
  fi
fi
# keep the current closure; `nix store gc` removes the closures of older branches
if [ "$is_nixos" = 1 ]; then
  sudo mkdir -p /nix/var/nix/gcroots
  sudo ln -sfn "$root" /nix/var/nix/gcroots/nixpilot
else
  mkdir -p /nix/var/nix/gcroots
  ln -sfn "$root" /nix/var/nix/gcroots/nixpilot
fi
