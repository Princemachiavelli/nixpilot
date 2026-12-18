#!/usr/bin/env bash
# Fast incremental NixOS update for a running Native NixOS comma device (seconds instead of a full
# A/B ext4 image flash). Streams only the missing /nix/store paths, updates /sbin/init, and runs
# switch-to-configuration detached under systemd-run so a network reload can never SIGHUP it mid-switch.
#
# Usage: nix run .#switch-with-models-<patchset> -- <ssh destination> [--boot]
#   --boot   update /sbin/init for next reboot without running switch-to-configuration live
set -euo pipefail

toplevel=$1
shift
device=${1:?usage: switch-<patchset> <ssh destination> [--boot]}
mode=${2:-switch}

# shellcheck disable=SC2086,SC2029
run_ssh() { ssh ${SSH_OPTS:-} "$device" "$@"; }

if ! run_ssh 'test -e /etc/NIXOS'; then
  echo "error: $device is not running Native NixOS (use flash-<patchset> from stock AGNOS)" >&2
  exit 1
fi

tmpdir=$(mktemp -d)
trap 'rm -rf "$tmpdir"' EXIT

run_ssh 'ls -1 /nix/store' | sort >"$tmpdir/remote.txt"
nix-store -qR "$toplevel" | sed 's|^/nix/store/||' | sort >"$tmpdir/local.txt"
comm -23 "$tmpdir/local.txt" "$tmpdir/remote.txt" >"$tmpdir/delta.txt"

count=$(wc -l <"$tmpdir/delta.txt")
if [ "$count" -gt 0 ]; then
  echo "streaming $count new store paths to $device..."
  run_ssh 'sudo mount -o bind,remount,rw /nix/store'
  trap 'run_ssh "sudo mount -o bind,remount,ro /nix/store" 2>/dev/null || true; rm -rf "$tmpdir"' EXIT
  # shellcheck disable=SC2046
  tar -C /nix/store -cf - $(cat "$tmpdir/delta.txt") | gzip -1 |
    run_ssh 'sudo tar -xzf - -C /nix/store && sudo mount -o bind,remount,ro /nix/store'
  trap 'rm -rf "$tmpdir"' EXIT
else
  echo "store already up to date (0 new paths)"
fi

target_kernel=$(sed -n 's/^kernel=//p' "$toplevel/nixpilot-meta" 2>/dev/null | head -n 1 || true)
remote_kernel=$(run_ssh "sed -n 's/^kernel=//p' /run/current-system/nixpilot-meta /BUILD 2>/dev/null | head -n 1" || true)

if [ -n "$target_kernel" ] && [ -n "$remote_kernel" ] && [ "$target_kernel" != "$remote_kernel" ]; then
  echo "cross-kernel update ($remote_kernel -> $target_kernel): arming via nixpilot-bootctl..."
  arm_flag=""
  [ "$mode" = "--boot" ] && arm_flag="--no-reboot"
  run_ssh "sudo /run/current-system/sw/bin/nixpilot-bootctl arm '$toplevel' /run/current-system $arm_flag"
  exit 0
fi

run_ssh "sudo ln -sfn '$toplevel/init' /sbin/init"
echo "updated /sbin/init -> $toplevel/init"

if [ "$mode" = "--boot" ]; then
  echo "boot-only mode: reboot $device to activate"
  exit 0
fi

echo "running switch-to-configuration detached via systemd-run..."
run_ssh "sudo systemctl reset-failed nixpilot-switch.service 2>/dev/null || true; sudo systemd-run --collect --unit=nixpilot-switch --wait --pipe '$toplevel/bin/switch-to-configuration' switch"
echo "live switch complete: $(run_ssh cat /VERSION)"
