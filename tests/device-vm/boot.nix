# The device system image on the 4.9 kernel without a device: QEMU's virt machine (aarch64, TCG on the PC) boots
# the AGNOS kernel of boot.img (it also has the virt drivers) with the system partition image of the flash
# (system-img) as the virtio disk, without initrd, as ABL does: the kernel mounts root and starts /sbin/init.
#
# Firmware: TF-A as EL3 (tfa.nix).
#
# The checks run in the booted system (systemd.run=, systemd's kernel-command-line.service) and print to the
# serial console. The script is on a small virtio disk (serial nixpilot-check), not on the command line: that has
# 2048 bytes (COMMAND_LINE_SIZE), the kernel cuts the rest (and with it the poweroff of systemd.run_success_action).
# It checks: the systemd version of the image, cgroup2 (not hybrid), and the CPU and I/O placement of AGNOS
# (isolation.nix): PID 1 and the services on CPUs 0,1 with nice 10, idle I/O and no RT priority, the IRQs on CPUs
# 0,1, the settings of the app units. On the vamOS mainline kernel (mainline = true) also the CPUs of system.slice.
# accel = "kvm": the same test on an aarch64-linux builder with KVM, without TF-A, 8 CPUs as the SDM845 (kvm.nix)
# The units that need the hardware (boot.service mounts the partitions, the modem, the cameras) fail here.
{
  lib,
  runCommand,
  writeText,
  qemu,
  dtc,
  dosfstools,
  e2fsprogs,
  mtools,
  squashfsTools,
  util-linux,
  tfa,
  kernel,
  kernelType ? "agnos",
  camera ? "spectra",
  systemImg,
  version,
  systemdVersion,
  mainline ? false,
  # also attach a disk with the GPT partitions of the device, and check nixos-init as PID 1 (hardware/init.nix)
  nixosInit ? false,
  # the slot in androidboot.slot_suffix= (ABL), or null for the slot of the system (U-Boot)
  slot ? null,
  accel ? "tcg",
}:
let
  vmLib = import ./lib.nix { inherit lib; };
  kvm =
    if accel == "kvm" then
      import ./kvm.nix { inherit lib; } {
        smp = 8;
        memory = 4096;
      }
    else
      null;
  qemuSetup =
    if kvm == null then
      "# BL1 loads BL2 and BL31 from the current directory (semihosting)\ncp ${tfa}/bl1.bin ${tfa}/bl2.bin ${tfa}/bl31.bin ."
    else
      kvm.setup;
  qemuMachine =
    if kvm == null then
      "qemu-system-aarch64 ${lib.escapeShellArgs (tfa.qemuArgs kernel)} -smp 4 -m 3072 -nographic -no-reboot \\\n  -dtb ${
        tfa.deviceDtb { memory = 3072; }
      }"
    else
      "qemu-system-aarch64 ${kvm.args} -nographic -no-reboot";
  # Camera kernel modules expected to be present or absent for this (kernelType, camera) pair
  expectedMods =
    if kernelType == "vamos" && camera == "spectra" then
      [ "spectra_camera" ]
    else if kernelType == "vamos" && camera == "camss" then
      [
        "qcom-camss"
        "ox03c10"
        "os04c10"
      ]
    else if kernelType == "agnos-mainline" && camera == "camss-pix" then
      [
        "qcom-camss"
        "cam-comma-sensor"
        "i2c-qcom-cci"
      ]
    else
      [ ];
  forbiddenMods =
    if kernelType == "vamos" && camera == "none" then
      [
        "spectra_camera"
        "qcom-camss"
      ]
    else if kernelType == "agnos-mainline" && camera == "none" then
      [
        "qcom-camss"
        "cam-comma-sensor"
      ]
    else
      [ ];
  expectedUdevPatterns =
    if kernelType == "vamos" && camera == "spectra" then
      [
        "cam-req-mgr"
        "dma_heap"
      ]
    else if kernelType == "agnos-mainline" && camera == "camss-pix" then
      [
        "dma_heap"
        "video4linux"
        "media"
      ]
    else
      [ ];
  cameraChecks =
    (map (
      m:
      "echo nixpilot-vm: mod-${m} $(find -L /run/booted-system/kernel-modules/lib/modules -name '${m}.ko*' 2>/dev/null | grep -q . && echo present || echo absent)"
    ) (expectedMods ++ forbiddenMods))
    ++ (map (
      p:
      "echo nixpilot-vm: udev-${p} $(grep -rq '${p}' /etc/udev/rules.d 2>/dev/null && echo ok || echo missing)"
    ) expectedUdevPatterns)
    ++
      lib.optional (camera != "none")
        "if [ -x /etc/openpilot/openpilot/system/camerad/camerad ]; then LD_LIBRARY_PATH=/run/opengl-driver/lib timeout 5 /etc/openpilot/openpilot/system/camerad/camerad >/run/camerad.log 2>&1; rc=$?; if [ \"$rc\" = \"127\" ] || [ \"$rc\" = \"139\" ] || grep -q \"error while loading shared libraries\" /run/camerad.log; then echo \"nixpilot-vm: camerad bad-exit $rc $(head -n 3 /run/camerad.log | tr '\\n' ' ')\"; else echo \"nixpilot-vm: camerad no-hw-ok rc=$rc\"; fi; fi";

  # What PID 1 and the early units of init.nix must do. The unit after local-fs.target sees what magic sees.
  initChecks = [
    "echo nixpilot-vm: init-log $(dmesg | grep -c 'nixos-init: Starting /nix/store/') errors $(dmesg --level=err,warn | grep -c nixos-init:) end"
    "echo nixpilot-vm: init-store $(stat -c %a:%u:%g /nix/store) $(findmnt -no OPTIONS /nix/store | cut -d, -f1) end"
    "echo nixpilot-vm: init-etc $(findmnt -no FSTYPE /etc) $(readlink /bin) $(test -x /usr/bin/env && test -x /bin/sh && echo ok) end"
    "for m in data firmware dsp persist; do echo nixpilot-vm: init-mount $m $(findmnt -no FSTYPE /$m) $(systemctl show -P ActiveState -P FragmentPath $m.mount | tr '\\n' ' ')end; done"
    "echo nixpilot-vm: init-journal $(findmnt -no FSTYPE /var/log/journal) shm $(findmnt -no OPTIONS /dev/shm | grep -o nr_inodes=[0-9]*) end"
    "echo nixpilot-vm: init-build $(grep -cx system=$(readlink -f /run/booted-system) /BUILD) links $(readlink /VERSION /BUILD | tr '\\n' ' ')firmware $(ls /lib/firmware/ | grep -c .) path $(cat /sys/module/firmware_class/parameters/path) end"
    "echo nixpilot-vm: init-rate-limit $(grep -c MOUNT_RATE_LIMIT_BURST=1000 /etc/systemd/system.conf) end"
    "echo nixpilot-vm: init-times $(systemctl show -P UserspaceTimestampMonotonic) $(systemctl show -P ActiveEnterTimestampMonotonic data.mount local-fs.target sysinit.target | tr '\\n' ' ')"
    "echo nixpilot-vm: init-slot $(for m in firmware dsp; do sed -n s/^PARTNAME=//p /sys/class/block/$(basename $(findmnt -no SOURCE /$m))/uevent; done | tr '\\n' ' ')end"
    # PID 1 mounted them before systemd, so systemd has no job for them
    "echo nixpilot-vm: init-mount-jobs $(journalctl -b -o cat _PID=1 | grep -cE '^Mount(ing|ed) /(data|firmware|dsp|persist|tmp|run/wrappers|var/log/journal)') end"
  ];

  # The partitions of the device with their real file systems (before the root disk: the root disk must be vda)
  partitionDisk = ''
    mkdir -p part/data/log/journal part/data/tribuchet/agents part/persist/comma
    echo test > part/persist/comma/test
    mkfs.ext4 -q -d part/data data.img 64M
    mkfs.ext4 -q dsp.img 16M
    truncate -s 16M modem.img; mkfs.vfat modem.img > /dev/null; mmd -i modem.img ::image
    mksquashfs part/persist persist.img -quiet -no-progress
    truncate -s 160M parts.img
    printf 'label: gpt\nstart=1MiB, size=64MiB, name=userdata\nsize=16MiB, name=modem_a\nsize=16MiB, name=dsp_a\nsize=16MiB, name=persist\nsize=16MiB, name=modem_b\nsize=16MiB, name=dsp_b\n' | sfdisk -q parts.img
    dd if=data.img of=parts.img bs=1M seek=1 conv=notrunc status=none
    dd if=modem.img of=parts.img bs=1M seek=65 conv=notrunc status=none
    dd if=dsp.img of=parts.img bs=1M seek=81 conv=notrunc status=none
    dd if=persist.img of=parts.img bs=1M seek=97 conv=notrunc status=none
    dd if=modem.img of=parts.img bs=1M seek=113 conv=notrunc status=none
    dd if=dsp.img of=parts.img bs=1M seek=129 conv=notrunc status=none
  '';
  partChecks =
    let
      bootSlot = if slot == null then "_a" else slot;
      mount =
        name: type:
        ''check "nixpilot-vm: init-mount ${name} ${type} active /run/systemd/generator/${name}.mount end"'';
    in
    lib.concatMapStrings (c: "\n    " + c) [
      ''check "nixpilot-vm: init-log 1 errors 0 end"''
      ''check "nixpilot-vm: init-store 1775:0:30000 ro end"''
      ''check "nixpilot-vm: init-etc overlay usr/bin ok end"''
      (mount "data" "ext4")
      (mount "firmware" "vfat")
      (mount "dsp" "ext4")
      (mount "persist" "squashfs")
      ''check "nixpilot-vm: init-journal ext4 shm nr_inodes=1048576 end"''
      ''check "nixpilot-vm: init-build 1 links /run/nixpilot-version /run/nixpilot-build firmware [1-9][0-9]* path /firmware/image end"''
      ''check "nixpilot-vm: init-rate-limit 1 end"''
      ''check "nixpilot-vm: init-slot modem${bootSlot} dsp${bootSlot} end"''
      ''check "nixpilot-vm: init-mount-jobs 0 end"''
      ''check "nixpilot-vm: init-base ok end"''
    ];
  partitionDrive = lib.optionalString nixosInit " -drive file=parts.img,if=none,id=parts,format=raw,cache=unsafe -device virtio-blk-device,drive=parts";

  # a transient service with the drop-ins of all services; no default dependencies: the boot transaction still
  # runs (the check unit is part of it), a unit after basic.target would wait for it
  run = "systemd-run -q --wait -P -E PATH -p DefaultDependencies=no";
  checks = lib.concatStringsSep "; " (
    lib.filter (c: c != "") (
      [
        "echo nixpilot-vm: kernel $(uname -r)"
        "echo nixpilot-vm: $(systemctl --version | head -1)"
        "echo nixpilot-vm: cgroup $(stat -fc %T /sys/fs/cgroup) unified-dir $(test -e /sys/fs/cgroup/unified && echo yes || echo no)"
        (lib.optionalString mainline "echo nixpilot-vm: system-slice cpus $(cat /sys/fs/cgroup/system.slice/cpuset.cpus.effective)")
        # the placement of AGNOS' background group: PID 1, and a service (a transient one: the drop-in for all services)
        "echo nixpilot-vm: pid1-cpus $(grep Cpus_allowed_list /proc/1/status | cut -f2)"
        "echo nixpilot-vm: background cpus $(${run} grep Cpus_allowed_list /proc/self/status | cut -f2) nice $(${run} nice) io $(${run} ionice) rtprio $(${run} prlimit --rtprio --noheadings -o SOFT) end"
        "echo nixpilot-vm: irq-default $(cat /proc/irq/default_smp_affinity) end"
        # the app group (run_in_app_group.sh in AGNOS): comma.service needs the device, so its settings, not its process
        "echo nixpilot-vm: app $(systemctl show -p CPUAffinity -p Nice -p IOSchedulingClass -p IOSchedulingPriority -p Slice comma.service | sort) end"
        "echo nixpilot-vm: version $(cat /VERSION)"
      ]
      ++ cameraChecks
      ++ lib.optionals nixosInit initChecks
      ++ [
        # boot done: no running start job but this unit's own. multi-user.target (it wants this unit, systemd.wants) and
        # the units after it wait for this unit: is-system-running --wait would wait for ever. Three samples in a row
        # without a running job (a job can start between two calls), the report from one list. A hung job keeps its ID,
        # a restart of a unit without its device (magic.service) is a new job: only the running jobs that are still
        # there 5 s later count. "none": grep -c prints nothing with an empty pattern file
        "for i in $(seq 150); do if [ $(systemctl list-jobs --no-legend | grep -v kernel-command-line | grep -c running) = 0 ]; then echo >> /run/nixpilot-vm-idle; else rm -f /run/nixpilot-vm-idle; fi; [ $(cat /run/nixpilot-vm-idle 2>/dev/null | wc -l) -ge 3 ] && break; sleep 2; done"
        "systemctl list-jobs --no-legend | grep -v kernel-command-line > /run/nixpilot-vm-jobs"
        "sed s/^/nixpilot-vm-job:/ /run/nixpilot-vm-jobs"
        "sleep 5; (echo none; systemctl list-jobs --no-legend | grep -v kernel-command-line | grep running | sed s/[[:space:]].*//) > /run/nixpilot-vm-jobs-later"
        (lib.optionalString nixosInit "echo nixpilot-vm: init-base $(test $(cat /etc/nixpilot-base-system) = $(readlink -f /run/booted-system) && echo ok) end")
        "echo nixpilot-vm: jobs-running $(grep running /run/nixpilot-vm-jobs | sed s/[[:space:]].*// | grep -cxFf /run/nixpilot-vm-jobs-later)"
        "systemctl --failed --no-legend --plain | sed s/^/nixpilot-vm-failed:/"
        "echo nixpilot-vm: done"
      ]
    )
  );
  # padded with newlines to whole 512 byte sectors (the disk)
  checkScript = writeText "nixpilot-vm-check.sh" ''
    export PATH=/run/current-system/sw/bin
    (${checks}) > /run/nixpilot-vm.log 2>&1
    dmesg -n 8
    sed -u -n p /run/nixpilot-vm.log > /dev/kmsg
  '';
  checkDisk = ''
    cp ${checkScript} check.img
    chmod u+w check.img
    while [ $(( $(stat -c %s check.img) % 512 )) != 0 ]; do echo >> check.img; done
  '';
  # before the root disk: the last virtio-mmio device of the command line is vda (root=/dev/vda)
  checkDrive = "-drive file=check.img,if=none,id=check,format=raw,readonly=on -device virtio-blk-device,drive=check,serial=nixpilot-check";
  hardwareUnits = [
    "boot"
    "comma"
    "lte"
    "wifi"
    "agnos-debug"
    "adb-param-watcher"
    "ssh-param-watcher"
    # the backlight, the u-blox GNSS receiver, the LTE modem
    "brightnessd"
    "nixpilot-gnss-timesync"
    "modem"
    # exits 1 when comma.service (it needs the device) is not active
    "nixpilot-boot-confirm"
  ];
  cmdline = lib.concatStringsSep " " (
    [
      "root=/dev/vda"
      "rootfstype=ext4"
      "rw"
      "console=ttyAMA0"
      "init=/sbin/init"
      "loglevel=5"
      # to a file, then to the kernel log: serial-getty@ttyAMA0 starts when the boot ends, and after its vhangup() writes
      # to ttyAMA0 do not arrive. sed -u: one write per line (one record, default level 4); dmesg -n 8: the console
      # shows it (NixOS sets kernel.printk to boot.consoleLogLevel 4); devkmsg=on: no rate limit for these writes
      "printk.devkmsg=on"
      # boot-img.nix: the IRQs on CPUs 0,1 (AGNOS: /usr/comma/init)
      "irqaffinity=0-1"
      # a generated unit has systemd's default PATH (/usr/bin, /bin): on NixOS only /bin/sh is there
      # the check disk by its virtio serial in sysfs: the image has no udev by-id links for [sv]d[a-f]
      # (59-nixpilot-skip-blkid.rules)
      "systemd.run=\"/bin/sh -c 'PATH=/run/current-system/sw/bin:\$PATH; cd /sys/block; until f=$(grep -lx nixpilot-check */serial 2>/dev/null); do sleep 1; done; exec /bin/sh /dev/$(dirname $f)'\""
      "systemd.run_success_action=poweroff"
      "systemd.run_failure_action=poweroff"
      # the run generator links default.target to kernel-command-line.target in /run/systemd/generator, but the
      # default.target of NixOS in /etc has priority: pull the unit into the normal boot target instead
      "systemd.wants=kernel-command-line.service"
    ]
    ++ lib.optional (slot != null) "androidboot.slot_suffix=${slot}"
    # no LTE modem and no Wi-Fi in the VM: their start jobs only wait and time out, and can still run at the check
    ++ map (u: "systemd.mask=${u}.service") [
      "lte"
      "lte-reset"
      "modem"
      "wifi"
      "rmtfs"
      "wpa_supplicant-wlan0"
    ]
    # with /data, these start: without keys or a display they restart for ever, and a start job is always running
    ++ lib.optionals nixosInit (
      map (unit: "systemd.mask=${unit}.service") [
        "nixpilot-ui"
        "tribuchet-worker"
      ]
    )
  );
in
runCommand
  "agnos-vm-test-${kernelType}-${camera}-systemd${lib.versions.major systemdVersion}${
    lib.optionalString nixosInit "-nixos-init"
    + lib.optionalString (slot != null) "-slot${slot}"
    + lib.optionalString (kvm != null) "-kvm"
  }"
  (
    {
      nativeBuildInputs = [
        qemu
      ]
      ++ lib.optional (kvm != null) dtc
      ++ lib.optionals nixosInit [
        dosfstools
        e2fsprogs
        mtools
        squashfsTools
        util-linux
      ];
      passthru = {
        inherit
          cmdline
          hardwareUnits
          checkDisk
          checkDrive
          ;
      }
      // lib.optionalAttrs (kvm == null) { inherit tfa; };
    }
    // lib.optionalAttrs (kvm != null) kvm.attrs
  )
  ''
    ${checkDisk}${lib.optionalString nixosInit partitionDisk}
    ${qemuSetup}
    # fail fast: a passing boot powers off after about 320 s (the checks wait for the boot jobs). Stop when PID 1
    # freezes or the kernel panics, or after 25 min (a hung boot, or a unit in a restart loop)
    ${vmLib.runQemuFailFast {
      qemuCmd = ''
        ${qemuMachine} -kernel ${kernel}/Image -append ${lib.escapeShellArg cmdline} \
          ${checkDrive}${partitionDrive} \
          -drive file=${systemImg},if=none,id=root,format=raw,snapshot=on,readonly=off -device virtio-blk-device,drive=root \
          -device virtio-rng-device -serial mon:stdio
      '';
      logFile = "console.log";
      timeoutSec = 1500;
      streamOutput = true;
    }}
    grep -a "nixpilot-vm" console.log || { tail -n 80 console.log >&2; exit 1; }
    check() { grep -aq "$1" console.log || { echo "check failed: $1" >&2; exit 1; }; }
    check "nixpilot-vm: kernel ${kernel.modDirVersion}"
    check "nixpilot-vm: systemd ${lib.versions.major systemdVersion} "
    check "nixpilot-vm: cgroup cgroup2fs unified-dir no"
    ${lib.optionalString mainline ''check "nixpilot-vm: system-slice cpus 0-1"''}
    # mainline: PID 1 has no CPUAffinity= (isolation.nix: the big cores in early boot), system.slice has the limit.
    # All CPUs of the VM: 4 (TCG) or 8 (KVM)
    check "nixpilot-vm: pid1-cpus ${if mainline then "0-[37]" else "0-1"}"
    check "nixpilot-vm: background cpus 0-1 nice 10 io idle rtprio 0 end"
    check "nixpilot-vm: irq-default 0*3 end"
    check "nixpilot-vm: app CPUAffinity=0-7 IOSchedulingClass=2 IOSchedulingPriority=4 Nice=0 Slice=app.slice end"
    check "nixpilot-vm: jobs-running 0"
    # failed units: only those that need the device (partitions, modem, the params of boot.service)
    unexpected=$(grep -a "nixpilot-vm-failed:" console.log | grep -avE "failed:(${lib.concatStringsSep "|" hardwareUnits})\.service " || true)
    [ -z "$unexpected" ] || { echo "unexpected failed units: $unexpected" >&2; exit 1; }
    check "nixpilot-vm: version ${version}"${lib.optionalString nixosInit partChecks}
    ${lib.concatMapStringsSep "\n    " (m: ''check "nixpilot-vm: mod-${m} present"'') expectedMods}
    ${lib.concatMapStringsSep "\n    " (m: ''check "nixpilot-vm: mod-${m} absent"'') forbiddenMods}
    ${lib.concatMapStringsSep "\n    " (p: ''check "nixpilot-vm: udev-${p} ok"'') expectedUdevPatterns}
    ${lib.optionalString (camera != "none") ''check "nixpilot-vm: camerad no-hw-ok"''}
    check "nixpilot-vm: done"
    mkdir $out
    cp console.log $out/
  ''
