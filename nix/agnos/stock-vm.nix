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
# The check script (systemd.run=, kernel-command-line.service of stock systemd) waits for manager.py and prints to
# the serial console. The units that need the hardware (the modem, the cameras, the display) fail here. Slow:
# TCG emulates every instruction, the closure copy takes a long time.
{ lib, runCommand, qemu, android-tools, e2fsprogs, util-linux, closureInfo, mkBinaryCache, tfa, branch, kernel, systemImg }:
let
  cache = mkBinaryCache { rootPaths = [ branch.runtime ]; };
  closure = closureInfo { rootPaths = [ branch.runtime ]; };

  check = ''
    #!/bin/bash
    exec > /dev/ttyAMA0 2>&1
    say() { echo "nixpilot-stock: $*"; }
    say kernel $(uname -r) agnos $(cat /VERSION) $(systemctl --version | head -1)
    # the closure copy under TCG: up to 3 h
    for i in $(seq 1080); do pgrep -f manager.py > /dev/null && break; sleep 10; done
    pid=$(pgrep -f manager.py | head -1)
    say manager ''${pid:-none} after $SECONDS s
    sleep 120
    say manager-exe $(readlink /proc/$pid/exe)
    say nix-bind $([ "$(stat -c %d:%i /nix)" = "$(stat -c %d:%i /data/nix)" ] && echo yes || echo no)
    say gcroot $(readlink /nix/var/nix/gcroots/nixpilot)
    say root-ro $(touch /rw-test 2> /dev/null && echo no || echo yes)
    ps -eo args | grep -E '^(openpilot|\./manager|.*python.* -m openpilot|.*/(pandad|camerad|loggerd|modeld))' | sed 's/^/nixpilot-stock-proc: /'
    journalctl -u comma --no-pager -n 60 | sed 's/^/nixpilot-stock-log: /'
    say done
  '';
  cmdline = lib.concatStringsSep " " [
    "root=/dev/sda" "rootwait" "ro" "console=ttyAMA0" "loglevel=4"
    # /data is mounted by boot.service, later than this unit starts
    "systemd.run=\"/bin/bash -c 'until [ -e /data/nixpilot-check.sh ]; do sleep 1; done; exec /bin/bash /data/nixpilot-check.sh'\""
    "systemd.run_success_action=poweroff" "systemd.run_failure_action=poweroff"
  ];
in
runCommand "agnos-stock-vm-test-${branch.name}" {
  nativeBuildInputs = [ qemu android-tools e2fsprogs util-linux ];
  passthru = { inherit cache; };
} ''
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

  cp ${tfa}/bl1.bin ${tfa}/bl2.bin ${tfa}/bl31.bin .
  timeout 10800 qemu-system-aarch64 ${lib.escapeShellArgs (tfa.qemuArgs kernel)} -smp 4 -m 4096 -nographic -no-reboot \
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
  check "nixpilot-stock: done"
  mkdir $out
  cp console.log $out/
''
