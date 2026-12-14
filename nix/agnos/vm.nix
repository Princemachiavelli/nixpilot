# The device system image on the 4.9 kernel without a device: QEMU's virt machine (aarch64, TCG on the PC) boots
# the AGNOS kernel of boot.img (it also has the virt drivers) with the system partition image of the flash
# (system-img) as the virtio disk, without initrd, as ABL does: the kernel mounts root and starts /sbin/init.
#
# Firmware: TF-A as EL3 (tfa.nix).
#
# The checks run in the booted system (systemd.run=, systemd's kernel-command-line.service) and print to the
# serial console: systemd 257 on 4.9, cgroup2 (not hybrid), the v1 cpusets with PID 1 in the background group.
# The units that need the hardware (boot.service mounts the partitions, the modem, the cameras) fail here.
{ lib, runCommand, qemu, tfa, kernel, systemImg, version }:
let
  checks = lib.concatStringsSep "; " [
    "echo nixpilot-vm: kernel $(uname -r)"
    "echo nixpilot-vm: $(systemctl --version | head -1)"
    "echo nixpilot-vm: cgroup $(stat -fc %T /sys/fs/cgroup) unified-dir $(test -e /sys/fs/cgroup/unified && echo yes || echo no)"
    "echo nixpilot-vm: cpusets $(stat -fc %T /dev/cpusets) cpus $(cat /dev/cpusets/background/cpuset.cpus) pid1 $(grep -cx 1 /dev/cpusets/background/cgroup.procs)"
    "echo nixpilot-vm: version $(cat /VERSION)"
    "echo nixpilot-vm: state $(timeout 600 systemctl is-system-running --wait)"
    "systemctl --failed --no-legend --plain | sed s/^/nixpilot-vm-failed:/"
    "echo nixpilot-vm: done"
  ];
  cmdline = lib.concatStringsSep " " [
    "root=/dev/vda" "rootfstype=ext4" "rw" "console=ttyAMA0" "init=/sbin/init" "loglevel=4"
    "systemd.run=\"/bin/sh -c '(${checks}) > /dev/ttyAMA0 2>&1'\"" "systemd.run_success_action=poweroff"
    "systemd.run_failure_action=poweroff"
  ];
in
runCommand "agnos-vm-test" { nativeBuildInputs = [ qemu ]; passthru = { inherit tfa; }; } ''
  # BL1 loads BL2 and BL31 from the current directory (semihosting)
  cp ${tfa}/bl1.bin ${tfa}/bl2.bin ${tfa}/bl31.bin .
  timeout 3000 qemu-system-aarch64 ${lib.escapeShellArgs (tfa.qemuArgs kernel)} -smp 4 -m 3072 -nographic -no-reboot \
    -kernel ${kernel}/Image -append ${lib.escapeShellArg cmdline} \
    -drive file=${systemImg},if=none,id=root,format=raw,snapshot=on,readonly=off -device virtio-blk-device,drive=root \
    -serial mon:stdio < /dev/null | tee console.log || true
  grep -a "nixpilot-vm" console.log
  check() { grep -aq "$1" console.log || { echo "check failed: $1" >&2; exit 1; }; }
  check "nixpilot-vm: kernel 4.9.103"
  check "nixpilot-vm: systemd 257 "
  check "nixpilot-vm: cgroup cgroup2fs unified-dir no"
  check "nixpilot-vm: cpusets cgroup cpus 0-1 pid1 1"
  check "nixpilot-vm: version ${version}"
  check "nixpilot-vm: done"
  mkdir $out
  cp console.log $out/
''
