# The device system image on the 4.9 kernel without a device: QEMU's virt machine (aarch64, TCG on the PC) boots
# the AGNOS kernel of boot.img (it also has the virt drivers) with the system partition image of the flash
# (system-img) as the virtio disk, without initrd, as ABL does: the kernel mounts root and starts /sbin/init.
#
# Firmware: TF-A as EL3 (tfa.nix).
#
# The checks run in the booted system (systemd.run=, systemd's kernel-command-line.service) and print to the
# serial console: the systemd version of the image on 4.9, cgroup2 (not hybrid), the v1 cpusets with PID 1 in the background group.
# The units that need the hardware (boot.service mounts the partitions, the modem, the cameras) fail here.
{ lib, runCommand, qemu, tfa, kernel, systemImg, version, systemdVersion }:
let
  checks = lib.concatStringsSep "; " [
    "echo nixpilot-vm: kernel $(uname -r)"
    "echo nixpilot-vm: $(systemctl --version | head -1)"
    "echo nixpilot-vm: cgroup $(stat -fc %T /sys/fs/cgroup) unified-dir $(test -e /sys/fs/cgroup/unified && echo yes || echo no)"
    "echo nixpilot-vm: cpusets $(stat -fc %T /dev/cpusets) cpus $(cat /dev/cpusets/background/cpuset.cpus) pid1 $(grep -cx 1 /dev/cpusets/background/cgroup.procs)"
    "echo nixpilot-vm: version $(cat /VERSION)"
    # boot done: no running start job but this unit's own. multi-user.target (it wants this unit, systemd.wants) and
    # the units after it wait for this unit: is-system-running --wait would wait for ever
    "for i in $(seq 60); do [ $(systemctl list-jobs --no-legend | grep -v kernel-command-line | grep -c running) = 0 ] && break; sleep 5; done"
    "systemctl list-jobs --no-legend | grep -v kernel-command-line | sed s/^/nixpilot-vm-job:/"
    "echo nixpilot-vm: jobs-running $(systemctl list-jobs --no-legend | grep -v kernel-command-line | grep -c running)"
    "systemctl --failed --no-legend --plain | sed s/^/nixpilot-vm-failed:/"
    "echo nixpilot-vm: done"
  ];
  hardwareUnits = [ "boot" "comma" "lte" "wifi" "agnos-debug" "adb-param-watcher" "ssh-param-watcher" ];
  cmdline = lib.concatStringsSep " " [
    "root=/dev/vda" "rootfstype=ext4" "rw" "console=ttyAMA0" "init=/sbin/init" "loglevel=5"
    # to a file, then to the kernel log: serial-getty@ttyAMA0 starts when the boot ends, and after its vhangup() writes
    # to ttyAMA0 do not arrive. sed -u: one write per line (one record, default level 4); dmesg -n 8: the console
    # shows it (NixOS sets kernel.printk to boot.consoleLogLevel 4); devkmsg=on: no rate limit for these writes
    "printk.devkmsg=on"
    # a generated unit has systemd's default PATH (/usr/bin, /bin): on NixOS only /bin/sh is there
    "systemd.run=\"/bin/sh -c 'export PATH=/run/current-system/sw/bin; (${checks}) > /run/nixpilot-vm.log 2>&1; dmesg -n 8; sed -u -n p /run/nixpilot-vm.log > /dev/kmsg'\"" "systemd.run_success_action=poweroff"
    "systemd.run_failure_action=poweroff"
    # the run generator links default.target to kernel-command-line.target in /run/systemd/generator, but the
    # default.target of NixOS in /etc has priority: pull the unit into the normal boot target instead
    "systemd.wants=kernel-command-line.service"
  ];
in
runCommand "agnos-vm-test-systemd${lib.versions.major systemdVersion}" { nativeBuildInputs = [ qemu ]; passthru = { inherit tfa cmdline hardwareUnits; }; } ''
  # BL1 loads BL2 and BL31 from the current directory (semihosting)
  cp ${tfa}/bl1.bin ${tfa}/bl2.bin ${tfa}/bl31.bin .
  timeout 3000 qemu-system-aarch64 ${lib.escapeShellArgs (tfa.qemuArgs kernel)} -smp 4 -m 3072 -nographic -no-reboot \
    -dtb ${tfa.deviceDtb { memory = 3072; }} -kernel ${kernel}/Image -append ${lib.escapeShellArg cmdline} \
    -drive file=${systemImg},if=none,id=root,format=raw,snapshot=on,readonly=off -device virtio-blk-device,drive=root \
    -serial mon:stdio < /dev/null | tee console.log || true
  grep -a "nixpilot-vm" console.log
  check() { grep -aq "$1" console.log || { echo "check failed: $1" >&2; exit 1; }; }
  check "nixpilot-vm: kernel 4.9.103"
  check "nixpilot-vm: systemd ${lib.versions.major systemdVersion} "
  check "nixpilot-vm: cgroup cgroup2fs unified-dir no"
  check "nixpilot-vm: cpusets cgroupfs cpus 0-1 pid1 1"
  check "nixpilot-vm: jobs-running 0"
  # failed units: only those that need the device (partitions, modem, the params of boot.service)
  unexpected=$(grep -a "nixpilot-vm-failed:" console.log | grep -avE "failed:(${lib.concatStringsSep "|" hardwareUnits})\.service " || true)
  [ -z "$unexpected" ] || { echo "unexpected failed units: $unexpected" >&2; exit 1; }
  check "nixpilot-vm: version ${version}"
  check "nixpilot-vm: done"
  mkdir $out
  cp console.log $out/
''
