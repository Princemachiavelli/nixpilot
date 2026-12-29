#!/usr/bin/env bash
# os/modules/hardware/scripts/mount-generator.c with a fake /proc/cmdline and /sys/class/block.
set -euo pipefail
src=$(realpath "$1")
work=$(mktemp -d)
cd "$work"
${CC:-cc} -O2 -Wall -Wextra -Werror -DCMDLINE='"cmdline"' -DSYS_BLOCK='"block"' "$src" -o generator

fail() {
  echo "FAIL: $1" >&2
  find out -type f -exec tail -n +1 {} + >&2 || true
  exit 1
}
disk() { # device=label ...
  rm -rf block && mkdir block
  for part; do
    mkdir "block/${part%%=*}"
    printf 'MAJOR=8\nDEVTYPE=partition\nPARTN=1\nPARTNAME=%s\n' "${part#*=}" >"block/${part%%=*}/uevent"
  done
}
run() { # command line
  rm -rf out && mkdir -p out/normal out/early out/late
  echo "$1" >cmdline
  ./generator out/normal out/early out/late || fail "exit code"
  rmdir out/normal out/late || fail "only the early directory gets units"
}
device() { readlink "out/early/nixpilot-dev/$1" || true; }
expect() { [ "$1" = "$2" ] || fail "$3: '$1' is not '$2'"; }

all=(sda1=persist sda12=userdata sde4=modem_a sde40=modem_b sde5=dsp_a sde50=dsp_b sda6=system_a)

disk "${all[@]}"
run "root=/dev/sda6 androidboot.slot_suffix=_b quiet"
expect "$(device data)" /dev/sda12 "/data"
expect "$(device persist)" /dev/sda1 "/persist"
expect "$(device firmware)" /dev/sde40 "/firmware on slot b"
expect "$(device dsp)" /dev/sde50 "/dsp on slot b"
for unit in data firmware dsp persist; do
  grep -qx "What=out/early/nixpilot-dev/$unit" "out/early/$unit.mount" || fail "What= of $unit"
  grep -qx "Where=/$unit" "out/early/$unit.mount" || fail "Where= of $unit"
  grep -qx "DefaultDependencies=no" "out/early/$unit.mount" || fail "dependencies of $unit"
  [ -e "out/early/local-fs.target.wants/$unit.mount" ] || fail "local-fs.target does not want $unit"
done
grep -qx "Options=nosuid,nodev,noatime,nodiratime,discard" out/early/data.mount || fail "options of /data"

for cmdline in "quiet" "androidboot.slot_suffix=_c" "androidboot.slot_suffix=" "androidboot.slot_suffix=_abc"; do
  run "$cmdline"
  expect "$(device firmware)" /dev/sde4 "slot a is the default ($cmdline)"
done

# A USB disk with the same labels is not the internal disk.
disk "${all[@]}" sdg1=userdata sdg2=modem_a loop0=persist
run "androidboot.slot_suffix=_a"
expect "$(device data)" /dev/sda12 "/data with a USB disk"
expect "$(device firmware)" /dev/sde4 "/firmware with a USB disk"
disk sdg1=userdata sdg2=modem_a
run "androidboot.slot_suffix=_a"
expect "$(device data)" "" "/data only on a USB disk"

# Not found: fstab has /data and /persist. /firmware and /dsp wait for udev, but not for ever.
[ ! -e out/early/data.mount ] || fail "a unit for /data hides the fstab entry"
[ ! -e out/early/persist.mount ] || fail "a unit for /persist hides the fstab entry"
grep -qx "What=/dev/disk/by-partlabel/modem_a" out/early/firmware.mount || fail "fallback of /firmware"
grep -qx "What=/dev/disk/by-partlabel/dsp_a" out/early/dsp.mount || fail "fallback of /dsp"
grep -qx "JobRunningTimeoutSec=5s" 'out/early/dev-disk-by\x2dpartlabel-modem_a.device.d/50-device-timeout.conf' ||
  fail "timeout of the fallback"
echo "mount-generator: ok"
