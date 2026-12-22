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
import fcntl, os, struct, sys, zlib

slot = sys.argv[1]
want = f"boot_{slot}"
with open("/dev/sde", "r+b", buffering=0) as f:
  sec = struct.unpack("I", fcntl.ioctl(f, 0x1268, bytes(4)))[0]
  hdr = bytearray(os.pread(f.fileno(), sec, sec))
  assert hdr[:8] == b"EFI PART", "missing primary GPT header"
  alt_lba = struct.unpack_from("<Q", hdr, 32)[0]
  start, count, esize = struct.unpack_from("<QII", hdr, 72)
  entries = bytearray(os.pread(f.fileno(), count * esize, start * sec))
  for off in range(0, len(entries), esize):
    name = entries[off + 56:off + 128].decode("utf-16le", errors="ignore").split("\0", 1)[0]
    if name == want:
      flags = struct.unpack_from("<Q", entries, off + 48)[0]
      flags = (flags & ~(7 << 51)) | (3 << 51)
      struct.pack_into("<Q", entries, off + 48, flags)
      break
  else:
    raise RuntimeError(f"partition {want} not found")
  ecrc = zlib.crc32(entries) & 0xFFFFFFFF
  struct.pack_into("<I", hdr, 88, ecrc)
  struct.pack_into("<I", hdr, 16, 0)
  struct.pack_into("<I", hdr, 16, zlib.crc32(hdr[:92]) & 0xFFFFFFFF)
  os.pwrite(f.fileno(), entries, start * sec)
  os.pwrite(f.fileno(), hdr, sec)
  bhdr = bytearray(os.pread(f.fileno(), sec, alt_lba * sec))
  if bhdr[:8] == b"EFI PART":
    bstart = struct.unpack_from("<Q", bhdr, 72)[0]
    struct.pack_into("<I", bhdr, 88, ecrc)
    struct.pack_into("<I", bhdr, 16, 0)
    struct.pack_into("<I", bhdr, 16, zlib.crc32(bhdr[:92]) & 0xFFFFFFFF)
    os.pwrite(f.fileno(), entries, bstart * sec)
    os.pwrite(f.fileno(), bhdr, alt_lba * sec)
  os.fsync(f.fileno())
print(f"set {want} A/B retries to 3")
PY

echo "the NixOS image $(<"$manifest_dir/VERSION") is on the inactive slot, active after the next reboot"
echo "back to AGNOS: ssh $device sudo abctl --set_active <old slot number>, or install a stock branch"
if [ "$reboot" = "--reboot" ]; then
  run_ssh sudo reboot || true
fi
