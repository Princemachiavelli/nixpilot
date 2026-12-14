#!/usr/bin/env bash
# nix run .#gpu-vm-test: the GPU in a KVM guest (vm.nix). Arguments: the vm script, the PCI functions.
set -euo pipefail
vm=$1; shift
fail() { echo "gpu-vm-test: $*" >&2; exit 1; }

# the host's switch without a password (gpu-vfio, sudo rule of the host config), when the GPU is on another driver
driver() { basename "$(readlink "/sys/bus/pci/devices/$1/driver" 2> /dev/null)" 2> /dev/null || true; }
if [ "$(driver "$1")" != vfio-pci ] && command -v gpu-vfio > /dev/null; then gpu-vfio; fi

group=
for f in "$@"; do
  d=/sys/bus/pci/devices/$f
  [ -e "$d" ] || fail "$f: no such PCI device"
  driver=$(driver "$f")
  [ "$driver" = vfio-pci ] || fail "$f: driver '${driver:-none}', not vfio-pci (nix run .#gpu-driver -- vfio)"
  g=$(basename "$(readlink "$d/iommu_group")")
  [ -z "$group" ] || [ "$group" = "$g" ] || fail "the functions are in different IOMMU groups"
  group=$g
done
# all devices of the group go to the guest
for d in /sys/kernel/iommu_groups/"$group"/devices/*; do
  printf '%s\n' "$@" | grep -qx "$(basename "$d")" || fail "IOMMU group $group also has $(basename "$d")"
done
[ -r /dev/vfio/"$group" ] && [ -w /dev/vfio/"$group" ] || fail "no access to /dev/vfio/$group (owner: $(stat -c %U:%G /dev/vfio/"$group"))"
# VFIO pins the guest RAM
need=$(grep -o -- '-m [0-9]*' "$vm" | head -1 | cut -d' ' -f2)
limit=$(ulimit -l)
[ "$limit" = unlimited ] || [ "$limit" -ge $(( (${need:-0} + 512) * 1024 )) ] \
  || fail "memlock limit ${limit} KiB: too small for the guest RAM (needs unlimited or the guest size + I/O)"

log=$(mktemp -t gpu-vm-test.XXXXXX)
echo "gpu-vm-test: group $group ($*), log $log"
timeout 2400 "$vm" < /dev/null 2>&1 | tee "$log" || true
grep -a "nixpilot-gpu:" "$log" || true
grep -aq "nixpilot-gpu: smi .*NVIDIA" "$log" || fail "nvidia-smi does not show the GPU"
grep -aq "nixpilot-gpu: saxpy .*Max error: 0.000000" "$log" || fail "the CUDA kernel did not run"
if grep -aq "nixpilot-gpu: model-start" "$log"; then
  grep -a "nixpilot-gpu-model:" "$log" | grep -a -E "seed|ms/frame|error|Error|Traceback" || true
  grep -aq "nixpilot-gpu: model-exit 0" "$log" || fail "the model test failed"
fi
grep -aq "nixpilot-gpu: done" "$log" || fail "no end"
echo "gpu-vm-test: ok"
