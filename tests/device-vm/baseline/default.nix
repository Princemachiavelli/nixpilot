# The NixOS image against AGNOS: both boot on the AGNOS 4.9 kernel in the same KVM machine (kvm.nix: 8 CPUs as the
# SDM845, 4 GiB), with the same disks (the system image and the data partitions of boot.sh on SCSI, as stock-vm.nix)
# and the command line of their own boot.img (isolcpus=6,7; NixOS: irqaffinity=0-1, AGNOS sets the IRQs in its init).
# The same script (baseline/base.sh, on a virtio disk) measures in each: the end of the boot, memory and processes
# after it, the CPU placement of the processes, the CPU use when idle, and the wake-up latency of SCHED_FIFO threads on
# CPUs 4, 6, 7 (rtlat) without and with a load in a background service. baseline/compare.py writes report.md and
# fails when NixOS is worse than AGNOS by more than its limits. No openpilot: comma.service has no /data/continue.sh
# and runs the setup, which fails without the display, in both images.
# KVM only: TCG timing is not the device's.
{
  lib,
  runCommand,
  qemu,
  dtc,
  android-tools,
  e2fsprogs,
  util-linux,
  python3,
  agnosKernel,
  agnosSystemImg,
  kernel,
  systemImg,
  rtlat,
  version,
}:
let
  kvm = import ../kvm.nix { inherit lib; } {
    smp = 8;
    memory = 4096;
  };
  cmdline =
    extra:
    lib.concatStringsSep " " (
      [
        "root=/dev/sda"
        "rootwait"
        "console=ttyAMA0"
        "loglevel=4"
        "printk.devkmsg=on"
        "isolcpus=6,7"
        "androidboot.serialno=0nixpilotvm"
        "androidboot.slot_suffix=_a"
        # the tools disk by its virtio serial in sysfs (no udev by-id link needed). dmesg -n 8 and the kmsg output: the
        # errors of the wrapper and of base.sh on the serial console (AGNOS lowers the console log level). The command is
        # an ExecStart=: $$ for the shell's $, no % (systemd expands both)
        # the measurements run as a transient service: the boot ends (systemd.run= alone makes the check part of it).
        # systemd.run= makes kernel-command-line.target the default target of AGNOS: start the normal one too
        "systemd.run=\"/bin/sh -c 'PATH=/run/current-system/sw/bin:/usr/sbin:/usr/bin:/sbin:/bin; export PATH; dmesg -n 8; systemctl start --no-block multi-user.target; until d=$$(grep -l nixpilot-base /sys/block/vd*/serial); do sleep 1; done; mkdir -p /run/base; mount -o ro /dev/$$(basename $$(dirname $$d)) /run/base 2> /dev/kmsg; ls /run/base > /dev/kmsg; exec systemd-run -q --unit=nixpilot-base -E PATH -p StandardOutput=kmsg -p StandardError=kmsg bash /run/base/base.sh'\""
        # the default success action (exit) would end the VM when the wrapper returns: base.sh powers off at its end
        "systemd.run_success_action=none"
        "systemd.run_failure_action=poweroff"
        "systemd.wants=kernel-command-line.service"
      ]
      ++ extra
    );
  run = name: k: system: append: ''
    echo "== ${name}"
    cp --sparse=always data.img data-${name}.img
    timeout 1500 qemu-system-aarch64 ${kvm.args} -nographic -no-reboot \
      -kernel ${k}/Image -append ${lib.escapeShellArg append} \
      -device virtio-scsi-device,id=scsi \
      -drive file=${system},if=none,id=system,format=raw,snapshot=on -device scsi-hd,drive=system,bus=scsi.0,scsi-id=0,lun=0 \
      -drive file=data-${name}.img,if=none,id=data,format=raw -device scsi-hd,drive=data,bus=scsi.0,scsi-id=1,lun=0 \
      -drive file=tools.img,if=none,id=tools,format=raw,readonly=on -device virtio-blk-device,drive=tools,serial=nixpilot-base \
      -device virtio-rng-device -serial mon:stdio < /dev/null > console-${name}.log 2>&1 || true
    grep -a "nixpilot-base" console-${name}.log || true
    grep -aq "nixpilot-base: done" console-${name}.log || { echo "== ${name}: no end, the console tail:"; tr -d '\r' < console-${name}.log | grep -av RMNET | tail -n 60; }
  '';
in
runCommand "agnos-baseline-kvm-${version}"
  (
    {
      nativeBuildInputs = [
        qemu
        dtc
        android-tools
        e2fsprogs
        util-linux
        python3
      ];
    }
    // kvm.attrs
  )
  ''
    ${kvm.setup}
    simg2img ${agnosSystemImg} agnos-system.img

    mkdir tools
    cp ${./base.sh} tools/base.sh
    cp ${rtlat}/bin/rtlat tools/rtlat
    mkfs.ext4 -q -d tools tools.img 32M

    # the partitions of boot.sh (stock-vm.nix): /data with room for the write of the load
    mkfs.ext4 -q -E root_owner=1000:1000 userdata.img 1024M
    for p in cache persist dsp_a modem_a; do mkfs.ext4 -q $p.img 64M; done
    truncate -s $(( 1024 + 4 * 64 + 4 ))M data.img
    sfdisk -q data.img <<EOT
    label: gpt
    start=1MiB, size=1024MiB, name=userdata
    size=64MiB, name=cache
    size=64MiB, name=persist
    size=64MiB, name=dsp_a
    size=64MiB, name=modem_a
    EOT
    start=1
    for p in userdata:1024 cache:64 persist:64 dsp_a:64 modem_a:64; do
      dd if=''${p%%:*}.img of=data.img bs=1M seek=$start conv=notrunc,sparse status=none
      start=$(( start + ''${p##*:} ))
    done

    ${run "agnos" agnosKernel "agnos-system.img" (cmdline [ "ro" ])}
    ${run "nixos" kernel systemImg (cmdline [
      "rw"
      "init=/sbin/init"
      "irqaffinity=0-1"
    ])}

    mkdir $out
    cp console-agnos.log console-nixos.log $out/
    python3 ${./compare.py} console-agnos.log console-nixos.log $out
  ''
