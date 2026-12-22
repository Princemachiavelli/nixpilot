# Stage compact 2 MiB read-only copies of factory UFS EFS partitions in /run/rmtfs (tmpfs)
# before QRTR daemons start.
# On comma four LUN5, fsc spans the rest of the LUN (~1.53 GiB), causing upstream `rmtfs -P -r`
# to allocate 1.53 GiB in RAM and OOM. Staging 2 MiB per partition keeps rmtfs at ~2 MiB RSS
# while leaving the persistent factory UFS EFS partitions untouched.
set -euo pipefail
shopt -s nullglob

for mod in qrtr qrtr_smd qrtr_tun qcom_rmtfs_mem qcom_q6v5_pas; do
  modprobe -q "$mod" 2>/dev/null || true
done

start=$SECONDS
for p in modemst1 modemst2 fsc fsg; do
  until [ -e "/dev/disk/by-partlabel/$p" ]; do
    (( SECONDS - start >= 15 )) && { echo "rmtfs-stage: timed out waiting for $p" >&2; break; }
    sleep 0.1
  done
done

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

start=$SECONDS
while (( SECONDS - start < 10 )); do
  rps=(/sys/class/remoteproc/remoteproc*)
  if [ -e /dev/qcom_rmtfs_mem1 ] && (( ${#rps[@]} > 0 )); then
    break
  fi
  sleep 0.1
done
