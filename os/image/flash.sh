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

# shellcheck disable=SC2086,SC2029
run_ssh() { ssh ${SSH_OPTS:-} "$device" "$@"; }

slot=$(run_ssh sudo abctl --boot_slot)
echo "device boots slot $slot, installing to the other slot"

# Serve the manifest on localhost only and tunnel it to the device via SSH reverse port forwarding
# so flashing works regardless of host firewall rules (both LAN and Tailscale).
echo "serving $manifest_dir on 127.0.0.1:$port (tunneled to device over SSH)"
python3 -m http.server --bind 127.0.0.1 --directory "$manifest_dir" "$port" >/dev/null 2>&1 &
server=$!
trap 'kill $server' EXIT

# the URLs of the manifest point to the release; here: tunneled localhost on the device
jq --arg base "http://127.0.0.1:$port" '
  map(if .name == "boot" or .name == "system" then .url = "\($base)/\(.url | split("/") | last)" else . end)
' "$manifest_dir/agnos.json" | run_ssh 'cat > /tmp/nixpilot-agnos.json'

# shellcheck disable=SC2016,SC2086,SC2029
ssh ${SSH_OPTS:-} -R "127.0.0.1:$port:127.0.0.1:$port" "$device" \
  'op=/data/openpilot; [ -f "$op/openpilot/common/hardware/comma/agnos.py" ] || op=/etc/openpilot; cd "$op" && py=$(command -v nixpilot-python || echo /usr/local/venv/bin/python3); [ -x "$py" ] || py=python3; sudo PYTHONPATH="$op" "$py" openpilot/common/hardware/comma/agnos.py --swap /tmp/nixpilot-agnos.json'

# Cap A/B boot retries on the newly activated slot to 3 (instead of stock 7) so rollback is fast.
target_slot="a"
[ "$slot" = "_a" ] && target_slot="b"
run_ssh sudo python3 - "$target_slot" <<'PY' || true
import importlib.machinery, importlib.util, os, sys
from contextlib import ExitStack

slot = sys.argv[1]
abctl_path = next(p for p in ('/usr/sbin/abctl', '/run/current-system/sw/bin/abctl') if os.path.exists(p))
loader = importlib.machinery.SourceFileLoader('abctl', abctl_path)
spec = importlib.util.spec_from_loader('abctl', loader)
abctl = importlib.util.module_from_spec(spec)
loader.exec_module(abctl)
with ExitStack() as stack:
  gpt = abctl.GPT(stack, '/dev/sde', writable=True)
  gpt.update(f'boot_{slot}', 7 << 51, 3 << 51)
  gpt.write()
print(f'set boot_{slot} A/B retries to 3')
PY

echo "the NixOS image $(<"$manifest_dir/VERSION") is on the inactive slot, active after the next reboot"
echo "back to AGNOS: ssh $device sudo abctl --set_active <old slot number>, or install a stock branch"
if [ "$reboot" = "--reboot" ]; then
  run_ssh sudo reboot || true
fi
