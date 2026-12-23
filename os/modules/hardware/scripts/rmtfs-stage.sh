# Stage compact 2 MiB read-only copies of factory UFS EFS partitions in /run/rmtfs (tmpfs)
# before QRTR daemons start (ordered via systemd .device units; zero polling/sleeps).
# On comma four LUN5, fsc spans the rest of the LUN (~1.53 GiB), causing upstream `rmtfs -P -r`
# to allocate 1.53 GiB in RAM and OOM. Staging 2 MiB per partition keeps rmtfs at ~2 MiB RSS
# while leaving the persistent factory UFS EFS partitions untouched.
set -euo pipefail

mkdir -p /run/rmtfs
stage_efs() {
  local src="/dev/disk/by-partlabel/$1" dst="/run/rmtfs/$2"
  if [ ! -f "$dst" ] && [ -e "$src" ]; then
    dd if="$src" of="$dst" bs=1M count=2 status=none
  fi
}
stage_efs modemst1 modem_fs1
stage_efs modemst2 modem_fs2
stage_efs fsg modem_fsg
stage_efs fsc modem_fsc
