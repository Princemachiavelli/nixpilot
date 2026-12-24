#!/usr/bin/env bash
# Install static aarch64 Nix onto a comma device running stock AGNOS over SSH.
#
# Usage: nix run .#bootstrap-nix -- <ssh-destination> [extra ssh args...]
#   e.g. nix run .#bootstrap-nix -- comma@<device-ip>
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

uploaded_nix=""
cleanup() {
  if [ -n "$uploaded_nix" ]; then
    # shellcheck disable=SC2029
    ssh "${ssh_opts[@]}" "$device" "rm -f $(printf '%q' "$uploaded_nix")" 2>/dev/null || true
  fi
}
trap cleanup EXIT

local_sha=$(sha256sum "$nix_bin" | awk '{print $1}')
remote_sha=$(ssh "${ssh_opts[@]}" "$device" 'sha256sum /data/nix/bin/nix 2>/dev/null | awk "{print \$1}"' || true)

if [ "$local_sha" != "$remote_sha" ]; then
  echo "uploading static aarch64 nix to $device..."
  uploaded_nix=$(ssh "${ssh_opts[@]}" "$device" 'tmp=$(mktemp /tmp/nixpilot-nix.XXXXXX) && cat > "$tmp" && chmod 755 "$tmp" && printf "%s\n" "$tmp"' <"$nix_bin")
  q_nix=$(printf '%q' "$uploaded_nix")
  # shellcheck disable=SC2029
  ssh "${ssh_opts[@]}" "$device" "f=$q_nix; trap 'rm -f \"\$f\"' EXIT; bash -s -- --from \"\$f\"" <"$bootstrap_script"
  uploaded_nix=""
else
  echo "static nix already up to date on $device, verifying mount and symlinks..."
  ssh "${ssh_opts[@]}" "$device" 'bash -s' <"$bootstrap_script"
fi

echo "verifying nix over non-interactive SSH:"
ssh "${ssh_opts[@]}" "$device" 'nix --version && nix-store --version && mountpoint /nix'
