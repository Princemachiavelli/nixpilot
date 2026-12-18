#!/usr/bin/env bash
# Bootstrap a persistent single-user Nix installation in /data/nix bind-mounted to /nix
# on stock AGNOS (read-only root). Safe to re-run on every boot and after AGNOS updates.
#
# Usage: bootstrap-nix.sh [--from /path/to/static-nix]
set -euo pipefail

# NixOS already has /nix and nix on the system root.
if [ -e /etc/NIXOS ]; then
  exit 0
fi

nix_src=""
while [ $# -gt 0 ]; do
  case "$1" in
  --from)
    nix_src=$2
    shift
    ;;
  *)
    echo "unknown option: $1" >&2
    exit 1
    ;;
  esac
  shift
done

applets=(
  nix
  nix-build
  nix-channel
  nix-collect-garbage
  nix-copy-closure
  nix-daemon
  nix-env
  nix-hash
  nix-instantiate
  nix-prefetch-url
  nix-shell
  nix-store
)

owner=$(id -un)
group=$(id -gn)

sudo mkdir -p /data/nix/bin /data/nix/store /data/nix/var/nix/gcroots
sudo chown "$owner:$group" /data/nix /data/nix/bin /data/nix/store /data/nix/var /data/nix/var/nix /data/nix/var/nix/gcroots

if [ -n "$nix_src" ] && [ -f "$nix_src" ]; then
  if [ ! -x /data/nix/bin/nix ] || ! cmp -s "$nix_src" /data/nix/bin/nix; then
    echo "nixpilot: installing static nix to /data/nix/bin/nix"
    install -m 755 "$nix_src" /data/nix/bin/nix.tmp
    mv -f /data/nix/bin/nix.tmp /data/nix/bin/nix
  fi
fi

if [ -x /data/nix/bin/nix ]; then
  for cmd in "${applets[@]}"; do
    [ "$cmd" = "nix" ] && continue
    ln -sfn nix "/data/nix/bin/$cmd"
  done
fi

needs_root_setup=0
if [ ! -d /nix ] || [ ! -f /etc/nix/nix.conf ] || ! grep -q "qcom-gpu" /etc/nix/nix.conf; then
  needs_root_setup=1
elif [ -x /data/nix/bin/nix ]; then
  for cmd in "${applets[@]}"; do
    if [ ! -L "/usr/local/bin/$cmd" ]; then
      needs_root_setup=1
      break
    fi
  done
fi

if [ "$needs_root_setup" = 1 ]; then
  echo "nixpilot: setting up /nix, /etc/nix/nix.conf, and /usr/local/bin/nix* on read-only root"
  sudo mount -o remount,rw /
  trap 'sudo mount -o remount,ro / || true' EXIT
  sudo mkdir -p /nix /etc/nix /usr/local/bin
  sudo tee /etc/nix/nix.conf >/dev/null <<'EOF'
experimental-features = nix-command flakes
build-users-group =
sandbox = false
trusted-users = root comma
system-features = nixos-test benchmark big-parallel kvm qcom-gpu
EOF
  if [ -x /data/nix/bin/nix ]; then
    for cmd in "${applets[@]}"; do
      sudo ln -sfn "/data/nix/bin/$cmd" "/usr/local/bin/$cmd"
    done
  fi
  sudo mount -o remount,ro /
  trap - EXIT
fi

mountpoint -q /nix || sudo mount --bind /data/nix /nix
