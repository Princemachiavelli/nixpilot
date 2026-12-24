# shellcheck shell=bash
# SDM845 kexec final preparation (runs from prepare-kexec.service after rmtfs.service stops).
# Unbinds qcom_rmtfs_mem so TrustZone reclaims the rmtfs region back to HLOS, then loads
# the active NixOS specialisation kernel with the live FDT and cmdline if not already loaded.
set -euo pipefail

if [ -e /sys/bus/platform/drivers/qcom_rmtfs_mem/f0800000.rmtfs-region ]; then
  echo "prepare-kexec: unbinding qcom_rmtfs_mem/f0800000.rmtfs-region"
  echo f0800000.rmtfs-region >/sys/bus/platform/drivers/qcom_rmtfs_mem/unbind || true
fi

if [ "$(cat /sys/kernel/kexec_loaded 2>/dev/null || echo 0)" = "1" ]; then
  echo "prepare-kexec: kexec kernel already loaded"
  exit 0
fi

target=""
if [ -L /sbin/init ]; then
  target=$(dirname "$(readlink -f /sbin/init)")
fi
if [ -z "$target" ] || [ ! -f "$target/kernel" ]; then
  target=$(readlink -f /run/current-system)
fi
if [ ! -f "$target/kernel" ]; then
  echo "prepare-kexec: could not find kernel image in $target" >&2
  exit 1
fi

echo "prepare-kexec: loading $target/kernel (--dtb=/sys/firmware/fdt --reuse-cmdline)"
exec kexec -l "$target/kernel" --dtb=/sys/firmware/fdt --reuse-cmdline
