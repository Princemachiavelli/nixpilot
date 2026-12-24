# Install method (2) without a device: the NixOS image to the inactive A/B slot by openpilot's own OS update, then a
# boot of that slot. QEMU's virt machine (aarch64, TCG) with the UFS layout of the device: six SCSI LUNs (4096-byte
# sectors) with comma's GPTs (all-partitions.json, device_disks.py), as sda..sdf. Slot a: stock AGNOS (boot_a,
# system_a) and the stock firmware of the release in both slots (the manifest lists them with the same hashes:
# agnos.py skips them). userdata: the os branch (AGNOS_VERSION and agnos.json of the image, osBranch), the binary
# cache of nix-branch-vm, the .img.xz files of the manifest.
#
# Boot 1, stock AGNOS on slot a (androidboot.slot_suffix=_a, as ABL passes it): the installer's continue.sh starts
# the branch; launch_chffrplus.sh sees AGNOS_VERSION != /VERSION and starts the updater UI, which runs
# `agnos.py --swap <manifest>` and reboots. The VM has no display for the UI: the check script runs that command
# itself, as the comma user with the branch's environment, after the UI started. agnos.py downloads the images
# from an HTTP server in the guest (the URLs of the manifest), flashes boot_b and system_b, abctl --set_active 1.
#
# Then ABL's part on the host: the active slot from the slot attributes in the GPT of LUN 4 (abctl writes them),
# boot_b and system_b must hold the images, the kernel comes from the flashed boot_b (Android boot image v0).
# accel = "kvm": the same test on an aarch64-linux builder with KVM, without TF-A (kvm.nix)
# Boot 2: that kernel with root on system_b (sda7), androidboot.slot_suffix=_b; the checks of boot.nix.
{
  lib,
  runCommand,
  qemu,
  python3,
  android-tools,
  e2fsprogs,
  closureInfo,
  mkBinaryCache,
  tfa,
  reference,
  kernel,
  osBranch,
  manifest,
  nixosCmdline,
  hardwareUnits,
  checkDisk,
  checkDrive,
  version,
  systemdVersion,
  dtc,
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
  qemuSetup = if kvm == null then "cp ${tfa}/bl1.bin ${tfa}/bl2.bin ${tfa}/bl31.bin ." else kvm.setup;
  qemuMachine =
    kernelImage:
    if kvm == null then
      "${lib.escapeShellArgs (tfa.qemuArgs kernelImage)} -smp 8 -m 4096 -nographic -no-reboot \\\n  -dtb ${tfa.deviceDtb { smp = 8; }}"
    # KVM: no timing jitter for the entropy of the 4.9 kernel, systemd-random-seed waits for ever without virtio-rng
    else
      "${kvm.args} -device virtio-rng-device -nographic -no-reboot";
  cache = mkBinaryCache { rootPaths = [ osBranch.runtime ]; };
  closure = closureInfo { rootPaths = [ osBranch.runtime ]; };
  firmware = lib.filter (
    p:
    !(lib.elem p.name [
      "boot"
      "system"
    ])
  ) reference.manifest;
  port = 8000;

  check = ''
    #!/bin/bash
    # level 3: the console shows it; one write per line
    dmesg -n 8
    say() { echo "<3>nixpilot-ab: $*" > /dev/kmsg; }
    lines() { while IFS= read -r l; do echo "<3>$1$l" > /dev/kmsg; done; }
    exec 2> >(lines nixpilot-ab-err: )
    say kernel $(uname -r) agnos $(cat /VERSION) slot $(abctl --boot_slot)
    # the disks as the kernel named them (abctl expects LUN 1, 2 and 4 as sdb, sdc and sde)
    for d in /sys/class/block/sd?; do
      say disk $(basename $d) $(grep -h PARTNAME $d/sd*/uevent 2> /dev/null | cut -d= -f2 | head -3 | tr '\n' ' ')
    done
    # the VM has no UFS: abctl with the UFS boot LUN query emulated (abctl_vm.py), the stock code for the rest
    cp /usr/sbin/abctl /data/nixpilot-abctl-stock
    mount --bind /data/nixpilot-abctl-vm.py /usr/sbin/abctl
    # the hosting of the images (a GitHub release on the device)
    cd /data/os-update && /usr/bin/python3 -m http.server ${toString port} --bind 127.0.0.1 > /dev/null 2>&1 &
    # systemd.run= makes kernel-command-line.target the default target: the normal boot target (comma.service)
    systemctl start --no-block multi-user.target
    progress() {
      say "t=$SECONDS comma=$(systemctl is-active comma) data-nix=$(du -sm /data/nix 2> /dev/null | cut -f1)M" \
        "top=$(ps -eo pcpu=,comm= --sort=-pcpu | head -2 | tr -s ' ' | tr '\n' ,)"
      # the last lines of the launcher (the tmux pane of comma.service)
      runuser -u comma -- tmux capture-pane -p -J -S -200 -t comma 2> /dev/null | grep -v '^$' | tail -3 | cut -c1-200 \
        | lines nixpilot-ab-tmux:
    }
    # launch_chffrplus.sh: AGNOS_VERSION of the branch is not /VERSION, the updater UI starts: openpilot's binary
    # (common/hardware/comma/updater), or StarPilot's Python UI (python3 -m openpilot.system.ui.updater)
    updater='hardware/comma/updater|openpilot\.system\.ui\.updater'
    for i in $(seq 40); do pgrep -f "$updater" > /dev/null && break; progress; sleep 30; done
    say updater $(pgrep -f "$updater" > /dev/null && echo started || echo none) after $SECONDS s
    # the guest RAM as the kernel took it (not the secure RAM of QEMU: tfa.nix, deviceDtb)
    say iomem $(grep 'System RAM' /proc/iomem | tr -d ' ' | tr '\n' ' ')
    # the command of the UI (system/ui/tici_updater.py), with the environment of the launcher, as the comma user in
    # app.slice like the UI (comma.service). AGNOS gives every service MemoryMax=128M (service.d/background.conf)
    # but the app units, which mask it: on the device agnos.py runs under comma.service without a limit. The same
    # mask for this unit (a drop-in in /run comes before /usr/lib)
    mkdir -p /run/systemd/system/nixpilot-swap.service.d
    ln -s /dev/null /run/systemd/system/nixpilot-swap.service.d/background.conf
    systemctl daemon-reload
    root=$(< /data/openpilot/.nixpilot/root)
    systemd-run --quiet --wait --pipe --unit=nixpilot-swap --uid=comma --gid=comma --slice=app.slice \
      --working-directory=/data/openpilot \
      bash -c "export PATH=$root/bin:\$PATH; set -a; . $root/env; set +a
        exec openpilot/common/hardware/comma/agnos.py --swap openpilot/system/hardware/comma/agnos.json" 2>&1 \
      | cut -c1-200 | lines nixpilot-ab-agnos:
    say swap-exit ''${PIPESTATUS[0]} after $SECONDS s
    say ufs-boot-lun $(cat /data/nixpilot-ufs-boot-lun 2> /dev/null)
    [ "$(cat /sys/class/block/sdb/sdb1/uevent 2> /dev/null | grep PARTNAME)" = PARTNAME=xbl_a ] && say disk-order ok
    sync
    say done
  '';
  cmdline = lib.concatStringsSep " " [
    "root=/dev/sda6"
    "rootwait"
    "ro"
    "console=ttyAMA0"
    "loglevel=4"
    "printk.devkmsg=on"
    "androidboot.slot_suffix=_a"
    # ABL also adds the serial (manager.py reads it)
    "androidboot.serialno=0nixpilotvm"
    # /data is mounted by boot.service, later than this unit starts
    "systemd.run=\"/bin/bash -c 'until [ -e /data/nixpilot-check.sh ]; do sleep 1; done; exec /bin/bash /data/nixpilot-check.sh'\""
    "systemd.run_success_action=poweroff"
    "systemd.run_failure_action=poweroff"
  ];
  # boot 2: the NixOS checks of boot.nix, the root of slot b in place of the virtio disk
  cmdline2 =
    lib.replaceStrings
      [ "root=/dev/vda" ]
      [ "root=/dev/sda7 rootwait androidboot.slot_suffix=_b androidboot.serialno=0nixpilotvm" ]
      nixosCmdline;

  # one SCSI target per LUN of the device: the kernel scans the targets in order (LUN n is sd<a+n>, abctl uses sdb,
  # sdc, sde); the LUNs of one target came in reverse order
  qemuRun =
    kernelImage: append: logFile:
    vmLib.runQemuFailFast {
      qemuCmd = ''
        # the device tree with the model of the comma 4 (openpilot's device type). 8 CPUs as the SDM845: the forks pin
        # processes to fixed cores (StarPilot's UI to 0-2 and 7, without a fallback: EINVAL with 4 CPUs)
        qemu-system-aarch64 ${qemuMachine kernelImage} \
          -kernel ${kernelImage} -append ${lib.escapeShellArg append} \
          -device virtio-scsi-device,id=scsi \
          ${
            lib.concatMapStrings (
              n:
              "-drive file=disks/lun${toString n}.img,if=none,id=lun${toString n},format=raw -device scsi-hd,drive=lun${toString n},bus=scsi.0,channel=0,scsi-id=${toString n},lun=0,logical_block_size=4096,physical_block_size=4096 "
            ) (lib.range 0 5)
          } \
          ${checkDrive} -serial mon:stdio
      '';
      inherit logFile;
      timeoutSec = 3600;
      streamOutput = true;
    };
in
runCommand "agnos-ab-vm-test-${osBranch.name}${lib.optionalString (kvm != null) "-kvm"}"
  (
    {
      nativeBuildInputs = [
        qemu
        python3
        android-tools
        e2fsprogs
      ]
      ++ lib.optional (kvm != null) dtc;
      passthru = { inherit cache cmdline cmdline2; };
    }
    // lib.optionalAttrs (kvm != null) kvm.attrs
  )
  ''
    mkdir -p data/os-update
    cp -r ${osBranch} data/openpilot
    chmod -R u+w data/openpilot
    cp -r ${cache} data/nix-cache
    cp ${manifest}/*.img.xz data/os-update/
    # as openpilot's installer writes it
    printf '#!/usr/bin/env bash\n\ncd /data/openpilot\nexec ./launch_openpilot.sh\n' > data/continue.sh
    chmod 755 data/continue.sh
    cp ${builtins.toFile "nixpilot-check.sh" check} data/nixpilot-check.sh
    install -m 755 ${./abctl_vm.py} data/nixpilot-abctl-vm.py
    # room for the closure in /data/nix, the cache, the branch, the images and the downloads of agnos.py
    store=$(xargs du -sm --total < ${closure}/store-paths | tail -1 | cut -f1)
    size=$(( $(du -sm data | cut -f1) * 2 + store + 4096 ))
    # owner 1000: the comma user of AGNOS, also the build user here (the files keep its uid)
    mkfs.ext4 -q -E root_owner=1000:1000 -d data userdata.img ''${size}M
    # 4096-byte blocks: mkfs.ext4 takes 1 KiB blocks for small images, the 4096-byte sectors of the LUNs need 4 KiB
    mkfs.ext4 -q -b 4096 persist.img 32M
    mkfs.ext4 -q -b 4096 cache.img 128M
    mkfs.ext4 -q -b 4096 dsp_a.img 32M
    mkfs.ext4 -q -b 4096 modem_a.img 120M

    python3 ${./device_disks.py} disks ${
      lib.concatMapStringsSep " " (n: "${reference.gpt n}") (lib.range 0 5)
    } -- \
      system_a=${reference.system} boot_a=${reference.boot} \
      ${
        lib.concatMapStringsSep " " (
          p: "${p.name}_a=${reference.image p.name} ${p.name}_b=${reference.image p.name}"
        ) firmware
      } \
      userdata=userdata.img persist=persist.img cache=cache.img dsp_a=dsp_a.img modem_a=modem_a.img
    rm userdata.img

    ${qemuSetup}
    # the checks of boot 2 (boot.nix)
    ${checkDisk}
    echo "== boot 1: stock AGNOS, slot a"
    ${qemuRun "${kernel}/Image" cmdline "console1.log"}
    check() { grep -aq "$1" "$2" || { echo "check failed: $1" >&2; exit 1; }; }
    check "nixpilot-ab: kernel 4.9.103 agnos" console1.log
    check "nixpilot-ab: updater started" console1.log
    check "nixpilot-ab: swap-exit 0" console1.log
    check "nixpilot-ab: disk-order ok" console1.log
    check "nixpilot-ab: iomem 40000000-13fffffff:SystemRAM" console1.log
    # not the secure RAM (tfa.nix, deviceDtb)
    ! grep -aq "nixpilot-ab: iomem.*0e000000" console1.log || { echo "check failed: secure RAM in the kernel's RAM" >&2; exit 1; }
    check "nixpilot-ab: ufs-boot-lun 2" console1.log

    echo "== ABL: the active slot, the flashed partitions"
    python3 - disks ${manifest}/agnos.json > abl.txt <<'EOF'
    import hashlib, json, struct, sys
    disks, manifest = sys.argv[1], json.load(open(sys.argv[2]))
    S = 4096
    def parts(lun):
      d = open(f"{disks}/lun{lun}.img", "rb")
      d.seek(S); h = d.read(92)
      el, n, sz = struct.unpack_from("<QII", h, 72)
      d.seek(el * S); e = d.read(n * sz)
      out = {}
      for i in range(n):
        r = e[i * sz:(i + 1) * sz]
        if r[:16] == bytes(16): continue
        first, last, attr = struct.unpack_from("<QQQ", r, 32)
        out[r[56:128].decode("utf-16le").rstrip("\0")] = (lun, first, attr)
      return out
    p = {k: v for lun in range(6) for k, v in parts(lun).items()}
    # ABL's choice: of the slots that are not unbootable, the highest priority (abctl --set_active only lowers the
    # old slot's priority, both keep ACTIVE), ACTIVE on a tie
    attr = lambda s: p[f"boot_{s}"][2]
    key = lambda s: ((attr(s) >> 48) & 3, (attr(s) >> 50) & 1)
    bootable = [s for s in "ab" if not attr(s) & (1 << 55)]
    print("priority", " ".join(f"{s}={key(s)[0]}" for s in "ab"))
    print("active", max(bootable, key=key) if bootable else "none")
    for name in ("boot", "system"):
      m = next(x for x in manifest if x["name"] == name)
      lun, first, _ = p[f"{name}_b"]
      d = open(f"{disks}/lun{lun}.img", "rb"); d.seek(first * S)
      print(name + "_b", "ok" if hashlib.sha256(d.read(m["size"])).hexdigest() == m["hash_raw"] else "differs")
    # the kernel of boot_b (Android boot image v0: kernel_size at 8, page_size at 36, the kernel at one page). AGNOS's
    # Image-dtb is Qualcomm's UNCOMPRESSED_IMG: the magic, the size of the Image (u32), the Image, the device trees;
    # ABL starts the Image (the VM has QEMU's device tree)
    lun, first, _ = p["boot_b"]
    d = open(f"{disks}/lun{lun}.img", "rb"); d.seek(first * S); hdr = d.read(48)
    assert hdr[:8] == b"ANDROID!", hdr[:8]
    ksize, page = struct.unpack_from("<I", hdr, 8)[0], struct.unpack_from("<I", hdr, 36)[0]
    d.seek(first * S + page); k = d.read(ksize)
    if k[:16] == b"UNCOMPRESSED_IMG":
      k = k[20:20 + struct.unpack_from("<I", k, 16)[0]]
    assert k[56:60] == b"ARM\x64", "not an arm64 Image"
    open("boot_b-kernel", "wb").write(k)
    print("kernel", len(k))
    EOF
    cat abl.txt
    check "active b" abl.txt
    check "boot_b ok" abl.txt
    check "system_b ok" abl.txt

    echo "== boot 2: slot b"
    ${qemuRun "boot_b-kernel" cmdline2 "console2.log"}
    grep -a "nixpilot-vm" console2.log || true
    check "nixpilot-vm: kernel 4.9.103" console2.log
    check "nixpilot-vm: systemd ${lib.versions.major systemdVersion} " console2.log
    check "nixpilot-vm: cgroup cgroup2fs unified-dir no" console2.log
    check "nixpilot-vm: pid1-cpus 0-1" console2.log
    check "nixpilot-vm: background cpus 0-1 nice 10 io idle rtprio 0 end" console2.log
    check "nixpilot-vm: irq-default 0*3 end" console2.log
    check "nixpilot-vm: jobs-running 0" console2.log
    # failed units: only those that need the device (boot.nix)
    unexpected=$(grep -a "nixpilot-vm-failed:" console2.log | grep -avE "failed:(${lib.concatStringsSep "|" hardwareUnits})\.service " || true)
    [ -z "$unexpected" ] || { echo "unexpected failed units: $unexpected" >&2; exit 1; }
    check "nixpilot-vm: version ${version}" console2.log
    check "nixpilot-vm: done" console2.log
    mkdir $out
    cp console1.log console2.log abl.txt $out/
  ''
