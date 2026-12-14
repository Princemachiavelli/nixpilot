#!/usr/bin/env bash
# nix run .#gpu-driver -- nvidia|vfio|status [PCI function of the GPU, default 0000:01:00.0]: the driver of the GPU.
# A PCI device has one driver: CUDA on the host and in the nspawn tests (sim-test, model-runner) needs nvidia, the
# VM tests (gpu-vm-test) need vfio-pci. Both functions (GPU, audio) move; nothing may use the device (no VM with it,
# no CUDA process). Needs root.
set -euo pipefail
mode=${1:-status}
gpu=${2:-0000:01:00.0}
audio=${gpu%.0}.1
fail() { echo "gpu-driver: $*" >&2; exit 1; }

driver() { basename "$(readlink "/sys/bus/pci/devices/$1/driver" 2> /dev/null)" 2> /dev/null || echo none; }
status() { for f in "$gpu" "$audio"; do [ -e "/sys/bus/pci/devices/$f" ] && echo "$f $(driver "$f")"; done; }
# the driver for a function: driver_override, then a probe (unbind first)
move() {
  local f=$1 to=$2 d=/sys/bus/pci/devices/$1
  [ -e "$d" ] || return 0
  [ "$(driver "$f")" = "$to" ] && return 0
  echo "$to" > "$d/driver_override"
  [ -e "$d/driver" ] && echo "$f" > "$d/driver/unbind"
  echo "$f" > /sys/bus/pci/drivers_probe
  echo > "$d/driver_override"
  [ "$(driver "$f")" = "$to" ] || fail "$f: driver $(driver "$f"), not $to"
}

# the host's commands (gpu-vfio, gpu-nvidia: a sudo rule without a password), else this script as root
if [ "$mode" != status ] && [ "$(id -u)" != 0 ] && command -v "gpu-$mode" > /dev/null; then
  "gpu-$mode"
  status
  [ "$(driver "$gpu")" = "$([ "$mode" = vfio ] && echo vfio-pci || echo nvidia)" ] || fail "gpu-$mode did not move the GPU"
  exit 0
fi

case $mode in
  status) status; exit 0 ;;
  vfio)
    [ "$(id -u)" = 0 ] || fail "needs root"
    # CUDA processes keep /dev/nvidia* open
    if [ "$(driver "$gpu")" = nvidia ] && fuser -s /dev/nvidia* 2> /dev/null; then fail "/dev/nvidia* in use: $(fuser /dev/nvidia* 2>&1)"; fi
    modprobe vfio-pci
    move "$gpu" vfio-pci
    move "$audio" vfio-pci
    # the next nvidia bind loads them again
    modprobe -r nvidia_uvm nvidia_drm nvidia_modeset nvidia 2> /dev/null || true
    ;;
  nvidia)
    [ "$(id -u)" = 0 ] || fail "needs root"
    group=$(basename "$(readlink "/sys/bus/pci/devices/$gpu/iommu_group")")
    # QEMU keeps the group open while a VM has the GPU
    if fuser -s /dev/vfio/"$group" 2> /dev/null; then fail "/dev/vfio/$group in use (a VM has the GPU)"; fi
    # free the functions first: nvidia.ko does not load while it finds no free GPU ("No NVIDIA devices probed")
    for f in "$gpu" "$audio"; do
      [ -e "/sys/bus/pci/devices/$f/driver" ] && echo "$f" > "/sys/bus/pci/devices/$f/driver/unbind"
    done
    modprobe snd_hda_intel
    modprobe nvidia
    modprobe nvidia_uvm
    move "$gpu" nvidia
    move "$audio" snd_hda_intel
    # the device nodes of CUDA (/dev/nvidia-uvm is made on first use otherwise)
    nvidia-modprobe -u -c 0 2> /dev/null || true
    ;;
  *) fail "usage: gpu-driver nvidia|vfio|status [PCI function]" ;;
esac
status
