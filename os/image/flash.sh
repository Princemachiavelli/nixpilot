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
if [ -n "$reboot" ] && [ "$reboot" != "--reboot" ]; then
  echo "error: unknown flag '$reboot' (expected --reboot)" >&2
  exit 2
fi
if [ $# -gt 2 ]; then
  echo "error: unexpected extra arguments" >&2
  exit 2
fi
port=8099

# shellcheck disable=SC2086,SC2029
run_ssh() { ssh ${SSH_OPTS:-} "$device" "$@"; }

slot=$(run_ssh sudo abctl --boot_slot | tr -d '\r\n')
case "$slot" in
_a) target_slot="b" ;;
_b) target_slot="a" ;;
*)
  echo "error: unexpected boot slot '$slot' (expected _a or _b)" >&2
  exit 1
  ;;
esac
echo "device boots slot $slot, installing to slot _$target_slot"

# Serve the manifest on localhost only and tunnel it to the device via SSH reverse port forwarding
# so flashing works regardless of host firewall rules (both LAN and Tailscale).
echo "serving $manifest_dir on 127.0.0.1:$port (tunneled to device over SSH)"
python3 -m http.server --bind 127.0.0.1 --directory "$manifest_dir" "$port" >/dev/null 2>&1 &
server=$!
cleanup() {
  kill "$server" 2>/dev/null || true
  run_ssh 'rm -f /tmp/nixpilot-agnos.json' >/dev/null 2>&1 || true
}
trap cleanup EXIT

# Wait for the local HTTP server to begin accepting connections (fail fast if bind failed).
python3 - "$port" "$server" <<'PY'
import os, socket, sys, time
port, pid = int(sys.argv[1]), int(sys.argv[2])
deadline = time.monotonic() + 5.0
while time.monotonic() < deadline:
  try:
    os.kill(pid, 0)
  except ProcessLookupError:
    sys.exit(f"error: local HTTP server on 127.0.0.1:{port} exited early")
  try:
    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
      sys.exit(0)
  except OSError:
    time.sleep(0.05)
sys.exit(f"error: local HTTP server on 127.0.0.1:{port} did not become ready")
PY

# the URLs of the manifest point to the release; here: tunneled localhost on the device
jq --arg base "http://127.0.0.1:$port" '
  map(if .name == "boot" or .name == "system" then .url = "\($base)/\(.url | split("/") | last)" else . end)
' "$manifest_dir/agnos.json" | run_ssh 'cat > /tmp/nixpilot-agnos.json'

# shellcheck disable=SC2016,SC2086,SC2029
ssh ${SSH_OPTS:-} -R "127.0.0.1:$port:127.0.0.1:$port" "$device" \
  'op=/data/openpilot; [ -f "$op/openpilot/common/hardware/comma/agnos.py" ] || op=/etc/openpilot; cd "$op" && py=$(command -v nixpilot-python || echo /usr/local/venv/bin/python3); [ -x "$py" ] || py=python3; sudo PYTHONPATH="$op" "$py" openpilot/common/hardware/comma/agnos.py --swap /tmp/nixpilot-agnos.json'

run_ssh 'rm -f /tmp/nixpilot-agnos.json'

# Cap A/B boot retries on the newly activated slot to 3 (instead of stock 7) so rollback is fast.
run_ssh sudo python3 - "$target_slot" <<'PY'
import fcntl, os, pathlib, struct, sys, zlib

slot = sys.argv[1]
if slot not in ("a", "b"):
  raise SystemExit(f"invalid target slot: {slot!r}")
want = f"boot_{slot}"

def find_disk(partname: str) -> pathlib.Path:
  sys_block = pathlib.Path("/sys/class/block")
  if sys_block.is_dir():
    for entry in sorted(sys_block.iterdir()):
      uevent = entry / "uevent"
      if not uevent.is_file():
        continue
      try:
        text = uevent.read_text()
      except OSError:
        continue
      for line in text.splitlines():
        if line == f"PARTNAME={partname}":
          disk = pathlib.Path("/dev") / entry.resolve().parent.name
          if disk.exists():
            return disk
  by_label = pathlib.Path("/dev/disk/by-partlabel") / partname
  if by_label.exists():
    part_real = by_label.resolve()
    disk_name = part_real.name.rstrip("0123456789")
    if disk_name.endswith("p") and len(disk_name) > 1 and disk_name[-2].isdigit():
      disk_name = disk_name[:-1]
    disk = pathlib.Path("/dev") / disk_name
    if disk.exists():
      return disk
  raise RuntimeError(f"could not locate parent disk for partition {partname}")

def read_and_verify(fd: int, sec: int, lba: int) -> tuple[bytearray, bytes]:
  hdr = bytearray(os.pread(fd, sec, lba * sec))
  if len(hdr) != sec or hdr[:8] != b"EFI PART":
    raise ValueError(f"LBA {lba}: missing GPT signature")
  rev, hlen, hcrc = struct.unpack_from("<III", hdr, 8)
  if rev != 0x10000 or not 92 <= hlen <= sec:
    raise ValueError(f"LBA {lba}: invalid GPT header size/revision")
  chk = bytearray(hdr[:hlen])
  struct.pack_into("<I", chk, 16, 0)
  if (zlib.crc32(chk) & 0xFFFFFFFF) != hcrc:
    raise ValueError(f"LBA {lba}: invalid GPT header CRC")
  start, count, esize, ecrc = struct.unpack_from("<QIII", hdr, 72)
  entries = os.pread(fd, count * esize, start * sec)
  if len(entries) != count * esize or (zlib.crc32(entries) & 0xFFFFFFFF) != ecrc:
    raise ValueError(f"LBA {lba}: invalid GPT entries CRC")
  return hdr, entries

def write_and_verify(fd: int, sec: int, lba: int, hdr: bytearray, entries: bytes) -> None:
  hlen = struct.unpack_from("<I", hdr, 12)[0]
  start = struct.unpack_from("<Q", hdr, 72)[0]
  ecrc = zlib.crc32(entries) & 0xFFFFFFFF
  struct.pack_into("<I", hdr, 88, ecrc)
  struct.pack_into("<I", hdr, 16, 0)
  struct.pack_into("<I", hdr, 16, zlib.crc32(hdr[:hlen]) & 0xFFFFFFFF)
  if os.pwrite(fd, entries, start * sec) != len(entries):
    raise OSError(f"LBA {lba}: short write on GPT entries")
  os.fsync(fd)
  if os.pwrite(fd, hdr, lba * sec) != len(hdr):
    raise OSError(f"LBA {lba}: short write on GPT header")
  os.fsync(fd)
  _, got_entries = read_and_verify(fd, sec, lba)
  if got_entries != entries:
    raise OSError(f"LBA {lba}: GPT readback mismatch")

disk = find_disk(want)
with open(disk, "r+b", buffering=0) as f:
  fcntl.flock(f, fcntl.LOCK_EX)
  fd = f.fileno()
  sec = struct.unpack("I", fcntl.ioctl(f, 0x1268, bytes(4)))[0]
  disk_bytes = struct.unpack("Q", fcntl.ioctl(f, 0x80081272, bytes(8)))[0]
  if sec not in (512, 4096) or disk_bytes % sec != 0:
    raise ValueError(f"{disk}: invalid geometry (sector={sec}, bytes={disk_bytes})")
  last_lba = disk_bytes // sec - 1

  hdr, raw_entries = read_and_verify(fd, sec, 1)
  bhdr, _ = read_and_verify(fd, sec, last_lba)
  esize = struct.unpack_from("<I", hdr, 84)[0]
  entries = bytearray(raw_entries)
  for off in range(0, len(entries), esize):
    name = entries[off + 56:off + 128].decode("utf-16le", errors="ignore").split("\0", 1)[0]
    if name == want:
      flags = struct.unpack_from("<Q", entries, off + 48)[0]
      flags = (flags & ~(7 << 51)) | (3 << 51)
      struct.pack_into("<Q", entries, off + 48, flags)
      break
  else:
    raise RuntimeError(f"partition {want} not found on {disk}")

  # Write backup GPT first, then primary GPT, verifying both on readback.
  write_and_verify(fd, sec, last_lba, bhdr, bytes(entries))
  write_and_verify(fd, sec, 1, hdr, bytes(entries))
print(f"set {want} A/B retries to 3 on {disk}")
PY

echo "the NixOS image $(<"$manifest_dir/VERSION") is on the inactive slot, active after the next reboot"
echo "back to AGNOS: ssh $device sudo abctl --set_active <old slot number>, or install a stock branch"
if [ "$reboot" = "--reboot" ]; then
  run_ssh sudo reboot || true
fi
