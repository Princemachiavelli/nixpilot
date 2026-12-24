#!/usr/bin/env bash
# Fast incremental NixOS update for a running Native NixOS comma device through nix-daemon
# (never remounting /nix/store RW or bypassing the Nix SQLite store database).
#
# Transfers only missing store paths via `nix copy --to ssh-ng://` (or zstd-compressed
# `nix-store --export | nix-store --import`), checks `boot_img` hash (arming `nixpilot-bootctl`
# whenever kernel/DTB/cmdline changed without overwriting `/nix/var/nix/profiles/system` until
# confirmed), and runs `switch-to-configuration` detached under `systemd-run`.
#
# Usage: nix run .#switch-with-models-<patchset> -- <ssh destination> [--boot]
#   --boot   stage /sbin/init (or boot_img rollback trial) for next reboot without switching live
set -euo pipefail

toplevel=$1
shift
device=${1:?usage: switch-<patchset> <ssh destination> [--boot]}
mode=${2:-switch}
case "$mode" in
switch | --boot) ;;
*)
  echo "error: unknown mode '$mode' (expected --boot or omit for live switch)" >&2
  exit 2
  ;;
esac
if [ $# -gt 2 ]; then
  echo "error: unexpected extra arguments" >&2
  exit 2
fi

# shellcheck disable=SC2086,SC2029
run_ssh() { ssh ${SSH_OPTS:-} "$device" "$@"; }

if ! run_ssh 'test -e /etc/NIXOS'; then
  echo "error: $device is not running Native NixOS (use flash-<patchset> from stock AGNOS)" >&2
  exit 1
fi

tmpdir=$(mktemp -d)
trap 'rm -rf "$tmpdir"' EXIT

if run_ssh "grep -Eq '^trusted-users = .*\bcomma\b' /etc/nix/nix.conf" 2>/dev/null; then
  echo "copying closure to $device via nix copy --to ssh-ng://$device?compress=true..."
  NIX_SSHOPTS="${SSH_OPTS:-}" \
    nix --extra-experimental-features nix-command copy --no-check-sigs --to "ssh-ng://$device?compress=true" "$toplevel"
else
  nix-store -qR "$toplevel" >"$tmpdir/need.txt"
  run_ssh 'xargs -r nix-store --check-validity --print-invalid' <"$tmpdir/need.txt" >"$tmpdir/delta.txt"
  count=$(wc -l <"$tmpdir/delta.txt")
  if [ "$count" -gt 0 ]; then
    echo "streaming $count missing store paths to $device via nix-daemon..."
    mapfile -t delta <"$tmpdir/delta.txt"
    nix-store --export "${delta[@]}" | zstd -T0 -3 |
      run_ssh 'zstd -d | sudo NIX_REMOTE=daemon nix-store --import >/dev/null'
  else
    echo "store already up to date (0 new paths)"
  fi
fi

cur_spec=$(run_ssh 'readlink -f /run/current-system')
cur_boot=$(run_ssh "sed -n 's/^boot_img=//p' '$cur_spec/nixpilot-meta' 2>/dev/null | head -n 1" || true)
new_boot=$(sed -n 's/^boot_img=//p' "$toplevel/nixpilot-meta" 2>/dev/null | head -n 1 || true)
target_kernel=$(sed -n 's/^kernel=//p' "$toplevel/nixpilot-meta" 2>/dev/null | head -n 1 || true)
remote_kernel=$(run_ssh "sed -n 's/^kernel=//p' '$cur_spec/nixpilot-meta' /BUILD 2>/dev/null | head -n 1" || true)

if { [ -n "$cur_boot" ] && [ -n "$new_boot" ] && [ "$cur_boot" != "$new_boot" ]; } ||
  { [ -n "$target_kernel" ] && [ -n "$remote_kernel" ] && [ "$target_kernel" != "$remote_kernel" ]; }; then
  echo "boot image/kernel changed ($remote_kernel/$cur_boot -> $target_kernel/$new_boot): arming via nixpilot-bootctl..."
  # Pin a temporary trial GC root without overwriting /nix/var/nix/profiles/system;
  # nixpilot-boot-confirm promotes the system profile only after the new kernel boots cleanly.
  run_ssh "sudo mkdir -p /nix/var/nix/gcroots && tmp=/nix/var/nix/gcroots/.nixpilot-boot-trial.tmp.\$\$ && sudo rm -f \"\$tmp\" && sudo ln -s '$toplevel' \"\$tmp\" && sudo mv -Tf \"\$tmp\" /nix/var/nix/gcroots/nixpilot-boot-trial"
  arm_flag=""
  [ "$mode" = "--boot" ] && arm_flag="--no-reboot"
  run_ssh "sudo /run/current-system/sw/bin/nixpilot-bootctl arm '$toplevel' '$cur_spec' $arm_flag"
  exit 0
fi

# Register in the standard NixOS system profile so nix-store --gc preserves this closure
run_ssh "sudo NIX_REMOTE=daemon nix-env -p /nix/var/nix/profiles/system --set '$toplevel'"

# Atomically replace /sbin/init so a mid-update power loss never leaves /sbin/init missing
run_ssh "tmp=/sbin/.init.tmp.\$\$ && sudo rm -f \"\$tmp\" && sudo ln -s '$toplevel/init' \"\$tmp\" && sudo mv -Tf \"\$tmp\" /sbin/init && sync"
echo "updated /sbin/init -> $toplevel/init"

if [ "$mode" = "--boot" ]; then
  echo "boot-only mode: reboot $device to activate"
  exit 0
fi

echo "running switch-to-configuration detached via systemd-run..."
run_ssh "sudo systemctl reset-failed nixpilot-switch.service 2>/dev/null || true; sudo systemd-run --collect --unit=nixpilot-switch --wait '$toplevel/bin/switch-to-configuration' switch"
echo "live switch complete: $(run_ssh cat /VERSION)"
