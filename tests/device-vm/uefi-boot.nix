# The UEFI boot chain of os/modules/uefi-boot.nix in QEMU (aarch64, TCG), from an empty ESP:
#   1. The kernel starts directly, and `switch-to-configuration boot` writes the ESP.
#   2. U-Boot (EFI) -> systemd-boot -> Linux from that ESP. systemd-boot counts the try, and the
#      upstream systemd-bless-boot marks the entry good. tmpfiles ends the firmware trial.
#   3. The same again: the entry has no counter now, and stays good. It then installs a second generation
#      with an openpilot that does not start.
#   4. The bad generation reboots until its tries end (nixpilot-healthy.service), and systemd-boot starts
#      the first generation again.
# The device tree is not on the ESP here (QEMU makes its own), and U-Boot is the QEMU build of nixpkgs.
{
  lib,
  runCommand,
  qemu,
  dosfstools,
  mtools,
  util-linux,
  jq,
  uboot,
  system, # nixosSystem with nixpilot.uefiBoot.enable
  systemImgFor,
}:
let
  vmLib = import ./lib.nix { inherit lib; };
  # The second generation: comma.service stops at once
  bad = system.extendModules {
    modules = [
      common
      (
        { lib, pkgs, ... }:
        {
          systemd.services.comma.serviceConfig.ExecStart = lib.mkOverride 30 [
            ""
            "${pkgs.coreutils}/bin/false"
          ];
          systemd.services.uefi-vm-test.enable = lib.mkForce false;
        }
      )
    ];
  };
  badToplevel = bad.config.system.build.toplevel;
  vm = system.extendModules {
    modules = [
      common
      { environment.etc."uefi-vm-bad".source = badToplevel; }
    ];
  };
  common = {
    imports = [
      (
        { config, pkgs, ... }:
        {
          nixpilot.uefiBoot.deviceTreeName = null;
          boot.kernelParams = lib.mkForce [
            "console=ttyAMA0"
            "loglevel=5"
            "printk.devkmsg=on"
          ];
          # The VM does not have the hardware that boot.service sets up
          systemd.services.boot.serviceConfig.ExecStart = lib.mkForce [
            ""
            "${pkgs.coreutils}/bin/true"
          ];
          nixpilot.uefiBoot.tries = 2;
          nixpilot.bootHealth.stableSec = 5;
          # They power the VM off: no battery sensor
          systemd.services.power_monitor.enable = lib.mkForce false;
          systemd.services.power_drop_monitor.enable = lib.mkForce false;
          # No userdata partition here
          systemd.services.comma.unitConfig.RequiresMountsFor = lib.mkForce [ ];
          systemd.services.comma.serviceConfig = {
            Type = lib.mkOverride 40 "simple";
            WatchdogSec = lib.mkForce 0;
            ExecStartPre = lib.mkForce [ "" ];
            ExecStart = lib.mkOverride 40 [
              ""
              "${pkgs.coreutils}/bin/sleep infinity"
            ];
            ExecStop = lib.mkForce [ "" ];
            Restart = lib.mkForce "no";
            RemainAfterExit = lib.mkForce false;
          };
          systemd.services.uefi-vm-test = {
            wantedBy = [ "multi-user.target" ];
            after = [ "boot.service" ];
            path = [
              config.nix.package
              config.systemd.package
              pkgs.util-linux
              pkgs.findutils
              pkgs.gnugrep
              pkgs.gnused
            ];
            # To the kernel log: serial-getty hangs up ttyAMA0, and later writes to it do not arrive.
            # <1>: the console log level of NixOS is 4. A line of more than about 1000 bytes is an error there.
            script = ''
              exec > >(while IFS= read -r line; do echo "<1>uefi-vm: $line" > /dev/kmsg; done) 2>&1
              say() { echo "$*"; }
              set +e
              trap 'say "exit $?"; sync; sleep 1; systemctl poweroff' EXIT
              say boot.mount "$(systemctl show -P ActiveState -P InactiveExitTimestampMonotonic -P ActiveEnterTimestampMonotonic boot.mount systemd-tmpfiles-setup.service systemd-udev-trigger.service | tr '\n' ' ')"
              ls /dev/disk/by-partlabel | sed 's/^/partlabel /'
              if [ ! -e /sys/firmware/efi/efivars/LoaderInfo-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f ]; then
                mkdir -p /nix/var/nix/profiles && cd /nix/var/nix/profiles
                ln -sfn "$(readlink -f /run/current-system)" system-1-link
                ln -sfn system-1-link system
                export NIXOS_INSTALL_BOOTLOADER=1
                if timeout 200 system/bin/switch-to-configuration boot; then
                  say install ok
                else
                  say install FAILED
                  systemctl status boot.mount boot.automount --no-pager
                  systemctl list-jobs --no-pager
                  journalctl -b --no-pager -n 30 -u boot.mount -u boot.automount
                fi
              else
                for _ in $(seq 60); do
                  systemctl is-active -q systemd-bless-boot.service && break
                  [ -e /sys/firmware/efi/efivars/LoaderBootCountPath-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f ] || break
                  sleep 1
                done
                say cmdline "$(cat /proc/cmdline)"
                say root "$(findmnt -no SOURCE,FSTYPE /)"
                say bless "$(systemctl show -p ActiveState --value systemd-bless-boot.service)" "$(/run/current-system/systemd/lib/systemd/systemd-bless-boot status 2>&1)"
                say comma "$(systemctl show -P ActiveState -P Result comma.service nixpilot-healthy.service boot-complete.target | tr '\n' ' ')"
                say failed "$(systemctl --failed --no-legend --plain | cut -d' ' -f1 | tr '\n' ' ')"
                say analyze "$(systemd-analyze 2>&1 | head -n 1)"
                if [ -e /var/uefi-vm-second ] && [ ! -e /nix/var/nix/profiles/system-2-link ]; then
                  ln -sfn "$(readlink -f /etc/uefi-vm-bad)" /nix/var/nix/profiles/system-2-link
                  ln -sfn system-2-link /nix/var/nix/profiles/system
                  timeout 200 /nix/var/nix/profiles/system/bin/switch-to-configuration boot && say install-bad ok
                fi
                touch /var/uefi-vm-second
              fi
              find /boot -type f -printf 'esp %P %s\n' | sort
            '';
          };
        }
      )
    ];
  };
  toplevel = vm.config.system.build.toplevel;
  kernel = vm.config.boot.kernelPackages.kernel;
  # virtualization=on: QEMU answers the smc calls of the Qualcomm drivers ("not supported")
  machine = "qemu-system-aarch64 -M virt,virtualization=on,gic-version=3 -cpu cortex-a72 -smp 4 -m 3072 -nographic -no-reboot -drive file=disk.img,if=none,id=disk,format=raw,cache=unsafe -device virtio-blk-device,drive=disk -device virtio-rng-device -serial mon:stdio";
in
runCommand "uefi-boot-vm-test"
  {
    nativeBuildInputs = [
      qemu
      dosfstools
      mtools
      util-linux
      jq
    ];
    passthru = { inherit vm uboot; };
  }
  ''
    root=${systemImgFor vm}
    truncate -s $(( ($(stat -L -c %s $root) >> 20) + 512 ))M disk.img
    printf 'label: gpt\nsize=128M, name=cache, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B\nname=system_a\n' | sfdisk -q disk.img
    start() { sfdisk -J disk.img | jq ".partitiontable.partitions[$1].start"; }
    dd if=$root of=disk.img bs=1M oflag=seek_bytes seek=$(( $(start 1) * 512 )) conv=notrunc,sparse status=none
    truncate -s 128M esp.img; mkfs.vfat -F 16 -n ESP esp.img >/dev/null
    putesp() { dd if=esp.img of=disk.img bs=1M oflag=seek_bytes seek=$(( $(start 0) * 512 )) conv=notrunc status=none; }
    getesp() { dd if=disk.img of=esp.img bs=1M iflag=skip_bytes skip=$(( $(start 0) * 512 )) count=128 status=none; }
    entries() { getesp; mdir -b -i esp.img ::/loader/entries; }
    check() { grep -aqE "$2" $1.log || { tr -d '\r' < $1.log | cat -v | tail -n 80; echo "FAIL ($1): $2" >&2; exit 1; }; }
    putesp

    ${vmLib.runQemuFailFast {
      qemuCmd = ''${machine} -kernel ${kernel}/Image -append "root=PARTLABEL=system_a rootwait rw init=${toplevel}/init console=ttyAMA0 earlycon loglevel=5 printk.devkmsg=on"'';
      logFile = "install.log";
      timeoutSec = 400;
    }}
    check install 'uefi-vm: install ok'
    entries | tee entries.txt
    grep -qE 'nixos-[0-9a-f]{64}\+2\.conf' entries.txt
    for f in EFI/BOOT/BOOTAA64.EFI EFI/systemd/systemd-bootaa64.efi EFI/UpdateCapsule/xbl-uboot.cap loader/loader.conf; do
      check install "uefi-vm: esp $f "
    done
    # A firmware trial, as U-Boot starts it before an update
    printf UBTR > trial; mcopy -i esp.img trial ::/UBTRIAL.BIN; putesp

    ${lib.concatMapStrings
      (n: ''
        ${vmLib.runQemuFailFast {
          qemuCmd = "${machine} -bios ${uboot}/u-boot.bin";
          logFile = "uefi${n}.log";
          timeoutSec = 400;
        }}
        check uefi${n} 'uefi-vm: root /dev/.* ext4'
        check uefi${n} 'uefi-vm: cmdline .*init=${toplevel}'
        entries > entries.txt; cat entries.txt
        # The entry that booted is good: no counter. The entries of the profiles still have theirs.
        grep -qE 'nixos-[0-9a-f]{64}\.conf' entries.txt || { echo "FAIL (${n}): the entry is not marked good" >&2; exit 1; }
        ! mdir -b -i esp.img ::/UBTRIAL.BIN 2>/dev/null || { echo "FAIL (${n}): the firmware trial did not end" >&2; exit 1; }
      '')
      [
        "1"
        "2"
      ]
    }
    check uefi1 'uefi-vm: bless active'
    check uefi2 'uefi-vm: install-bad ok'

    # nixpilot-healthy.service reboots the bad generation, and -no-reboot ends QEMU then
    ${lib.concatMapStrings
      (
        {
          name,
          entry,
          end ? "Restarting system",
        }:
        ''
          ${vmLib.runQemuFailFast {
            qemuCmd = "${machine} -bios ${uboot}/u-boot.bin";
            logFile = "${name}.log";
            timeoutSec = 400;
          }}
          check ${name} 'reboot: ${end}'
          entries > entries.txt; cat entries.txt
          grep -qE 'nixos-[0-9a-f]{64}${entry}\.conf' entries.txt || { echo "FAIL (${name}): no entry with ${entry}" >&2; exit 1; }
        ''
      )
      [
        {
          name = "bad1";
          entry = "\\+1-1";
        }
        {
          name = "bad2";
          entry = "\\+0-2";
        }
        {
          name = "fallback";
          entry = "";
          end = "Power down";
        }
      ]
    }
    check fallback 'uefi-vm: cmdline .*init=${toplevel}'
    mkdir $out; cp *.log entries.txt $out/
  ''
