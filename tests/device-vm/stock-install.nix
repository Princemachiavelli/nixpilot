# Install method (1) on stock AGNOS without a device: comma's AGNOS system image (reference.nix, the release that
# the openpilot pin requests) on the 4.9 kernel in QEMU's virt machine (aarch64, TCG), with the nix branch of a
# patchset installed as the installer does it (a branch in /data/openpilot, /data/continue.sh).
#
# Disks, SCSI as the UFS of the device (boot.sh finds partitions by PARTNAME in /sys/class/block/sd*):
#   sda  the stock system image (simg2img), root (ABL passes root= on the device)
#   sdb  GPT with the partitions that boot.sh mounts: userdata (the branch, the binary cache file:///data/nix-cache
#        and continue.sh), cache, persist, dsp_a, modem_a (empty)
# Then stock AGNOS boots by its own units: boot.service mounts /data, comma.service runs continue.sh, which runs
# the branch's launch_openpilot.sh: setup.sh makes /nix on the read-only root, copies the closure from the cache
# into /data/nix, and starts manager.py with the Nix Python. Kernel: the one of the device (with the virt
# drivers), firmware: TF-A (tfa.nix).
#
# accel = "kvm": the same test on an aarch64-linux builder with KVM, without TF-A, 8 CPUs as the SDM845 (kvm.nix)
#
# The check script (systemd.run=, kernel-command-line.service of stock systemd) waits for manager.py and prints to
# the kernel log (the serial getty's vhangup ends writes to ttyAMA0), with a progress line every 30 s. The units
# that need the hardware (the modem, the cameras, the display) fail here.
{
  lib,
  runCommand,
  qemu,
  android-tools,
  e2fsprogs,
  util-linux,
  closureInfo,
  mkBinaryCache,
  dtc,
  tfa,
  branch,
  kernel,
  systemImg,
  accel ? "tcg",
}:
let
  kvm =
    if accel == "kvm" then
      import ./kvm.nix { inherit lib; } {
        smp = 8;
        memory = 4096;
      }
    else
      null;
  qemuStart =
    if kvm == null then
      "cp ${tfa}/bl1.bin ${tfa}/bl2.bin ${tfa}/bl31.bin .\n# the device tree with the model of the comma 4 (openpilot's device type)\ntimeout 3600 qemu-system-aarch64 ${lib.escapeShellArgs (tfa.qemuArgs kernel)} -smp 4 -m 4096 -nographic -no-reboot \\\n  -dtb ${tfa.deviceDtb { }}"
    # KVM: no timing jitter for the entropy of the 4.9 kernel, systemd-random-seed waits for ever without virtio-rng
    else
      "${kvm.setup}timeout 3600 qemu-system-aarch64 ${kvm.args} -device virtio-rng-device -nographic -no-reboot";
  cache = mkBinaryCache { rootPaths = [ branch.runtime ]; };
  closure = closureInfo { rootPaths = [ branch.runtime ]; };

  check = ''
    #!/bin/bash
    # level 3: the console shows it; one write per line
    dmesg -n 8
    say() { echo "<3>nixpilot-stock: $*" > /dev/kmsg; }
    lines() { while IFS= read -r l; do echo "<3>$1$l" > /dev/kmsg; done; }
    exec 2> >(lines nixpilot-stock-err: )
    say kernel $(uname -r) agnos $(cat /VERSION) $(systemctl --version | head -1)
    # systemd.run= makes kernel-command-line.target the default target, in place of multi-user.target (which wants
    # comma.service): start the normal boot target (without waiting, it does not wait for this unit)
    systemctl start --no-block multi-user.target
    progress() {
      say "t=$SECONDS comma=$(systemctl is-active comma) data-nix=$(du -sm /data/nix 2> /dev/null | cut -f1)M" \
        "top=$(ps -eo pcpu=,comm= --sort=-pcpu | head -2 | tr -s ' ' | tr '\n' ,)" \
        "log=$(journalctl -u comma --no-pager -n 1 -o cat 2> /dev/null | cut -c1-150)"
    }
    for i in $(seq 80); do pgrep -f manager.py > /dev/null && break; progress; sleep 30; done
    pid=$(pgrep -f manager.py | head -1)
    say manager ''${pid:-none} after $SECONDS s
    for i in 1 2 3 4; do progress; sleep 30; done
    say manager-exe $(readlink /proc/$pid/exe)
    say nix-bind $([ "$(stat -c %d:%i /nix)" = "$(stat -c %d:%i /data/nix)" ] && echo yes || echo no)
    say gcroot $(readlink /nix/var/nix/gcroots/nixpilot)
    say root-ro $(touch /rw-test 2> /dev/null && echo no || echo yes)
    # the processes of manager.py (comma.service runs the launcher in tmux: its output is not in the journal). The
    # first manager.py is the launcher's wrapper, the manager is its child: the children of all of them, without them
    mgr=$(pgrep -d, -f manager.py)
    ps -o comm=,args= --ppid $mgr | grep -v manager.py | cut -c1-160 | lines nixpilot-stock-proc:
    say children $(ps -o args= --ppid $mgr | grep -vc manager.py)
    # what manager.py prints (the tmux pane of comma.service) and the process tree
    runuser -u comma -- tmux capture-pane -p -J -S -80 -t comma 2>&1 | grep -v '^$' | cut -c1-200 | lines nixpilot-stock-tmux:
    ps -eo pid=,ppid=,stat=,comm=,args= --forest | grep -v ' \[' | tail -60 | cut -c1-200 | lines nixpilot-stock-tree:
    journalctl -u comma --no-pager -n 60 -o cat | cut -c1-200 | lines nixpilot-stock-log:
    say done
  '';
  cmdline = lib.concatStringsSep " " [
    "root=/dev/sda"
    "rootwait"
    "ro"
    "console=ttyAMA0"
    "loglevel=4"
    "printk.devkmsg=on"
    # what ABL adds on the device: openpilot reads the serial (manager.py), abctl the slot
    "androidboot.serialno=0nixpilotvm"
    "androidboot.slot_suffix=_a"
    # /data is mounted by boot.service, later than this unit starts
    "systemd.run=\"/bin/bash -c 'until [ -e /data/nixpilot-check.sh ]; do sleep 1; done; exec /bin/bash /data/nixpilot-check.sh'\""
    "systemd.run_success_action=poweroff"
    "systemd.run_failure_action=poweroff"
  ];
in
runCommand "agnos-stock-vm-test-${branch.name}${lib.optionalString (kvm != null) "-kvm"}"
  (
    {
      nativeBuildInputs = [
        qemu
        android-tools
        e2fsprogs
        util-linux
      ]
      ++ lib.optional (kvm != null) dtc;
      passthru = { inherit cache; };
    }
    // lib.optionalAttrs (kvm != null) kvm.attrs
  )
  ''
    simg2img ${systemImg} system.img

    mkdir -p data
    cp -r ${branch} data/openpilot
    chmod -R u+w data/openpilot
    cp -r ${cache} data/nix-cache
    # as openpilot's installer writes it
    printf '#!/usr/bin/env bash\n\ncd /data/openpilot\nexec ./launch_openpilot.sh\n' > data/continue.sh
    chmod 755 data/continue.sh
    cp ${builtins.toFile "nixpilot-check.sh" check} data/nixpilot-check.sh
    # room for the copy of the closure into /data/nix, the cache and the branch, and openpilot's files
    store=$(xargs du -sm --total < ${closure}/store-paths | tail -1 | cut -f1)
    size=$(( $(du -sm data | cut -f1) + store + 4096 ))
    # owner 1000: the comma user of AGNOS, also the build user here (the files keep its uid)
    mkfs.ext4 -q -E root_owner=1000:1000 -d data userdata.img ''${size}M
    for p in cache persist dsp_a modem_a; do mkfs.ext4 -q $p.img 64M; done

    # the GPT: 1 MiB aligned, in this order
    truncate -s $(( size + 4 * 64 + 4 ))M data.img
    sfdisk -q data.img <<EOT
    label: gpt
    start=1MiB, size=''${size}MiB, name=userdata
    size=64MiB, name=cache
    size=64MiB, name=persist
    size=64MiB, name=dsp_a
    size=64MiB, name=modem_a
    EOT
    start=1
    for p in userdata:$size cache:64 persist:64 dsp_a:64 modem_a:64; do
      dd if=''${p%%:*}.img of=data.img bs=1M seek=$start conv=notrunc status=none
      start=$(( start + ''${p##*:} ))
    done

    ${qemuStart} \
      -kernel ${kernel}/Image -append ${lib.escapeShellArg cmdline} \
      -device virtio-scsi-device,id=scsi \
      -drive file=system.img,if=none,id=system,format=raw -device scsi-hd,drive=system,bus=scsi.0,scsi-id=0,lun=0 \
      -drive file=data.img,if=none,id=data,format=raw -device scsi-hd,drive=data,bus=scsi.0,scsi-id=1,lun=0 \
      -serial mon:stdio < /dev/null | tee console.log || true

    grep -a nixpilot-stock console.log
    check() { grep -aq "$1" console.log || { echo "check failed: $1" >&2; exit 1; }; }
    check "nixpilot-stock: kernel 4.9.103"
    check "nixpilot-stock: manager-exe /nix/store/.*python3"
    check "nixpilot-stock: nix-bind yes"
    check "nixpilot-stock: gcroot ${branch.runtime}"
    check "nixpilot-stock: root-ro yes"
    # manager.py starts its processes (the hardware ones exit again without the device)
    children=$(grep -ao "nixpilot-stock: children [0-9]*" console.log | tail -1 | grep -o "[0-9]*$")
    [ "''${children:-0}" -ge 5 ] || { echo "check failed: manager.py has ''${children:-0} processes" >&2; exit 1; }
    check "nixpilot-stock: done"
    mkdir $out
    cp console.log $out/
  ''
