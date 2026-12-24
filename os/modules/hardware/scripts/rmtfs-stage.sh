# shellcheck shell=bash
# Stage compact 2 MiB read-only copies of factory UFS EFS partitions in /run/rmtfs (tmpfs)
# before QRTR daemons start (resolving GPT PARTNAME directly from sysfs so staging runs
# immediately at early boot without waiting for udev coldplug symlinks).
# On comma four LUN5, fsc spans the rest of the LUN (~1.53 GiB), causing upstream `rmtfs -P -r`
# to allocate 1.53 GiB in RAM and OOM. Staging 2 MiB per partition keeps rmtfs at ~2 MiB RSS
# while leaving the persistent factory UFS EFS partitions untouched.
set -euo pipefail

mkdir -p /run/rmtfs

declare -A part_dev=()
for uevent_file in /sys/class/block/sd[a-f][0-9]*/uevent; do
  [ -r "$uevent_file" ] || continue
  dev="${uevent_file#/sys/class/block/}"
  dev="${dev%/uevent}"
  while IFS='=' read -r k v; do
    if [ "$k" = "PARTNAME" ] && [ -n "$v" ]; then
      part_dev["$v"]="/dev/$dev"
      break
    fi
  done <"$uevent_file"
done

stage_efs() {
  local src="${part_dev[$1]:-/dev/disk/by-partlabel/$1}" dst="/run/rmtfs/$2" tmp="/run/rmtfs/.$2.tmp.$$"
  if [ ! -f "$dst" ]; then
    if [ -e "$src" ]; then
      rm -f "$tmp"
      if ! dd if="$src" of="$tmp" bs=1M count=2 status=none; then
        rm -f "$tmp"
        return 1
      fi
      mv -f "$tmp" "$dst"
    else
      echo "nixpilot-rmtfs-stage: missing EFS partition $1 ($src)" >&2
      return 1
    fi
  fi
}
stage_efs modemst1 modem_fs1
stage_efs modemst2 modem_fs2
stage_efs fsg modem_fsg
stage_efs fsc modem_fsc
