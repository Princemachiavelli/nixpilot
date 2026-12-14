#!/usr/bin/env bash
# Install the NixOS image to the inactive A/B slot of a comma device over ssh, for development (GOAL.md, (2)
# method b). The device's own openpilot updater code does the work: this script serves the agnos-manifest files
# from this PC and runs `agnos.py --swap` on the device (flash the inactive slot, verify, set it active). The
# active slot stays as it is until the reboot; if the new slot does not boot, ABL goes back to the old one.
#
# Usage: nix run .#flash-<patchset> -- <device> [--reboot]
#   <device>   ssh destination, for example comma@192.168.1.20
#
# The device needs openpilot in /data/openpilot (agnos.py) and must reach this PC on port 8099.
set -euo pipefail

manifest_dir=$1
shift
device=${1:?usage: flash-<patchset> <device> [--reboot]}
reboot=${2:-}
port=8099

slot=$(ssh "$device" abctl --boot_slot)
echo "device boots slot $slot, installing to the other slot"

# the address of this PC as the device sees it
pc=$(ssh "$device" 'echo "${SSH_CLIENT%% *}"')
echo "serving $manifest_dir on $pc:$port"
python3 -m http.server --bind 0.0.0.0 --directory "$manifest_dir" "$port" > /dev/null 2>&1 &
server=$!
trap 'kill $server' EXIT

# the URLs of the manifest point to the release; here: this PC
jq --arg base "http://$pc:$port" '
  map(if .name == "boot" or .name == "system" then .url = "\($base)/\(.url | split("/") | last)" else . end)
' "$manifest_dir/agnos.json" | ssh "$device" 'cat > /tmp/nixpilot-agnos.json'

ssh "$device" 'cd /data/openpilot && python3 openpilot/common/hardware/comma/agnos.py --swap /tmp/nixpilot-agnos.json'
echo "the NixOS image $(< "$manifest_dir/VERSION") is on the inactive slot, active after the next reboot"
echo "back to AGNOS: ssh $device sudo abctl --set_active <old slot number>, or install a stock branch"
if [ "$reboot" = "--reboot" ]; then
  ssh "$device" sudo reboot || true
fi
