# U-Boot firmware update test in QEMU (aarch64, UFS with 6 LUNs): the capsule path of pkgs/xbl-uboot.
#
# QEMU has no SDM845, so this builds the same U-Boot source for the QEMU board, with the production
# ubdiag.c (ubguard, ubcap) and the Qualcomm capsule target data. It checks these cases:
#   1. A capsule with a new image: U-Boot saves the installed image as the fallback, writes the new one
#      to xbl_b, resets, and starts a trial. Without a confirmation from Linux, the fourth start restores
#      the saved image. The restored U-Boot does not restore again.
#   2. A capsule with the installed image: U-Boot removes it and does not write xbl_b.
#   3. A capsule while a trial is open: the older fallback stays.
#   4. No space to save the fallback: U-Boot removes the capsule and does not write xbl_b.
#   5. A capsule with a damaged image: U-Boot removes it and does not write xbl_b.
#   6. The active boot LUN is xbl_a: U-Boot updates, saves and restores xbl_a, and does not touch xbl_b.
#      QEMU always reports boot LUN 0, so the file /LUN1 on the ESP selects xbl_a in this test.
#   7. After a warm reset, U-Boot saves the kernel console (ramoops) to the ESP. After a hard reset, or
#      without a console, it does not. QEMU has no PMIC, so the file /WARM selects the warm reset.
{
  runCommand,
  pkgsCross,
  qemu,
  dosfstools,
  mtools,
  jq,
  util-linux,
  python3,
  ubootTools,
  dtc,
  xbl-uboot,
}:
let
  src = ../../pkgs/xbl-uboot;
  uboot =
    (pkgsCross.aarch64-multiplatform.buildUBoot {
      defconfig = "qemu_arm64_defconfig";
      extraMeta.platforms = [ "aarch64-linux" ];
      filesToInstall = [ "u-boot.bin" ];
      extraConfig = ''
        CONFIG_UFS=y
        CONFIG_UFS_PCI=y
        CONFIG_CMD_UFS=y
        CONFIG_CMD_SCSI=y
        CONFIG_CMD_FAT=y
        CONFIG_FAT_WRITE=y
        CONFIG_BOOTDELAY=-2
        CONFIG_EFI_CAPSULE_ON_DISK=y
        CONFIG_EFI_CAPSULE_ON_DISK_EARLY=n
        CONFIG_EFI_IGNORE_OSINDICATIONS=y
        CONFIG_EFI_CAPSULE_FIRMWARE_RAW=y
        CONFIG_EFI_CAPSULE_FIRMWARE_FIT=n
        CONFIG_DFU=y
        CONFIG_DFU_SCSI=y
        # The QEMU board would replace the target with its NOR flash
        CONFIG_SET_DFU_ALT_INFO=n
        # As on Snapdragon boards
        CONFIG_SYS_DFU_DATA_BUF_SIZE=0x200000
        CONFIG_SYS_MALLOC_LEN=0x10000000
        CONFIG_USE_BOOTCOMMAND=y
        CONFIG_USE_PREBOOT=n
        CONFIG_BOOTCOMMAND="setenv loadaddr 0xa0000000; ufs init; scsi scan; if test -e scsi 0:b /LUN1; then setenv testlun 1; fi; if test -e scsi 0:b /WARM; then setenv testwarm 1; fi; ubguard; ubcap; bootefi bootmgr; echo NO-LINUX; sleep 6; reset"
      '';
    }).overrideAttrs
      (old: {
        inherit (xbl-uboot) src;
        postPatch = (old.postPatch or "") + ''
          sed -e 's/0x17980000UL/0x7f001000UL/' -e '/^EVENT_SPY_SIMPLE/d' \
            -e 's/return lun == 1 || lun == 2 ? lun : 0;/return lun ? 0 : env_get_ulong("testlun", 10, 2);/' \
            -e 's/return (ubguard_pon.*;/return env_get_ulong("testwarm", 10, 0);/' \
            ${src}/ubdiag.c > cmd/ubdiag.c
          grep -q testlun cmd/ubdiag.c
          grep -q testwarm cmd/ubdiag.c
          echo 'static int guard_early(void) __attribute__((unused)); void ubcache_enable(void) {}' >> cmd/ubdiag.c
          sed -e 's/#include "qcom-priv.h"/enum { QCOM_BOOT_SOURCE_ANDROID = 1, QCOM_BOOT_SOURCE_XBL }; static int qcom_boot_source = QCOM_BOOT_SOURCE_XBL;/' \
            arch/arm/mach-snapdragon/capsule_update.c > cmd/capsule_update.c
          echo 'obj-y += ubdiag.o capsule_update.o' >> cmd/Makefile
          sed -i '/^#ifdef CONFIG_ARM64$/,/^#endif .* EFI_HAVE_CAPSULE_SUPPORT/s/#if IS_ENABLED(CONFIG_EFI_HAVE_CAPSULE_SUPPORT)/#if 0/' \
            board/emulation/qemu-arm/qemu-arm.c
        '';
      });
in
runCommand "xbl-uboot-capsule-test"
  {
    nativeBuildInputs = [
      qemu
      dosfstools
      mtools
      jq
      util-linux
      python3
      ubootTools
      dtc
    ];
    passthru = { inherit uboot; };
  }
  ''
    # EL2: ubguard uses SMC calls
    machine=(-M virt,virtualization=on -cpu cortex-a72 -m 3G)
    qemu-system-aarch64 "''${machine[@]}" -machine dumpdtb=virt.dtb 2>/dev/null
    guid=$(mkeficapsule guidgen virt.dtb UBOOT_XBL_PARTITION | grep -oiE '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}' | tail -n 1)
    python3 - <<'E'
    import hashlib, random, struct, zlib
    def img(seed):
        # Same layout as the XBL: 16 segments, SHA-256 table at 0x1028 (zeros for PHDR[1] and empty ones)
        d = bytearray(random.Random(seed).randbytes(3670016))
        step = (len(d) - 0x2000) // 13 & ~0xfff
        seg = [(0, 0x3c0), (0x1000, 0x228)] + [(0x2000 + i * step, step) for i in range(13)] + [(0, 0)]
        d[:64] = b"\x7fELF\x02\x01\x01".ljust(16, b"\0") + struct.pack("<HHIQQQIHHHHHH", 2, 183, 1, 0, 64, 0, 0, 64, 56, 16, 0, 0, 0)
        for i, (off, size) in enumerate(seg):
            d[64 + i * 56 : 120 + i * 56] = struct.pack("<IIQQQQQQ", 1, 0, off, 0, 0, size, size, 4096)
        for i, (off, size) in enumerate(seg):
            h = hashlib.sha256(d[off : off + size]).digest() if size and i != 1 else bytes(32)
            d[0x1028 + i * 32 : 0x1048 + i * 32] = h
        return bytes(d)
    old, new, good = (img(seed) for seed in (1, 2, 3))
    open("old", "wb").write(old); open("new", "wb").write(new); open("good", "wb").write(good)
    crc = lambda name, d: open(name, "wb").write(struct.pack("<I", zlib.crc32(d)))
    crc("good.crc", good); crc("old.crc", old)
    # One cluster of the ESP was not written
    open("bad", "wb").write(new[:0x200000] + bytes(4096) + new[0x201000:])
    open("lun1", "wb").write(b"1")
    # A console that filled the ring buffer one time
    size = 0x40000 - 12
    open("console", "wb").write(b"DBGC" + struct.pack("<II", 100, size) + random.Random(4).randbytes(size))
    open("noconsole", "wb").write(random.Random(5).randbytes(0x40000))
    open("trial", "wb").write(b"UBTR" + struct.pack("<I", 1) + bytes(56))
    E
    mkeficapsule --index 1 --guid "$guid" new new.cap
    mkeficapsule --index 1 --guid "$guid" bad bad.cap
    capsule=new.cap other= ram=()

    # setup <installed image> [<file> <name on the ESP>]...: $other is the image in xbl_b, if different
    setup() {
      local installed=$1; shift
      rm -f lun*.img
      truncate -s 160M lun0.img
      { echo 'label: gpt'; for i in 1 2 3 4 5 6 7 8 9 10; do echo 'size=1M'; done; echo 'size=128M, name=cache, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B'; } \
        | sfdisk -q --sector-size 4096 lun0.img
      esp=$(sfdisk --sector-size 4096 -J lun0.img | jq '.partitiontable.partitions[10].start')
      rm -f esp.img; truncate -s 128M esp.img; mkfs.vfat -F 16 -S 4096 -s 1 -n ESP esp.img >/dev/null
      mmd -i esp.img ::/EFI ::/EFI/UpdateCapsule
      while [ $# -gt 0 ]; do mcopy -i esp.img "$1" "::/$2"; shift 2; done
      mcopy -i esp.img $capsule ::/EFI/UpdateCapsule/xbl-uboot.cap
      dd if=esp.img of=lun0.img bs=4096 seek=$esp conv=notrunc status=none
      for l in 3 4 5; do truncate -s 4M lun$l.img; done
      # As on the device: both slots, only xbl_b has the "active" flag (GPT attribute 50)
      for l in 1:xbl_a: 2:xbl_b:,attrs=GUID:50; do
        IFS=: read -r n name attrs <<<"$l"
        truncate -s 4M lun$n.img
        printf 'label: gpt\nfirst-lba: 6\nstart=6, size=896, name=%s%s\n' "$name" "$attrs" | sfdisk -q --sector-size 4096 lun$n.img
        [ $name != xbl_b ] || installed=''${other:-$installed}
        dd if=$installed of=lun$n.img bs=4096 seek=6 conv=notrunc status=none
      done
    }
    # boot <log> <pattern> <count>: run until the pattern is in the log <count> times
    boot() {
      local a=() l q
      for l in 0 1 2 3 4 5; do a+=(-drive if=none,id=d$l,format=raw,file=lun$l.img -device ufs-lu,drive=d$l,bus=ufs0,lun=$l); done
      qemu-system-aarch64 "''${machine[@]}" -nographic -bios ${uboot}/u-boot.bin -device ufs,id=ufs0 "''${a[@]}" "''${ram[@]}" -serial file:$1 -monitor none >/dev/null 2>&1 &
      q=$!
      for _ in $(seq 240); do [ -e $1 ] && [ "$(grep -ca "$2" $1)" -ge $3 ] && break; sleep 0.5; done
      sleep 1; kill $q; wait $q 2>/dev/null || true
      log=$1; echo "== $1"; grep -aE 'ubguard|ubcap|apsule|Reboot|NO-LINUX' $1 || true
      [ "$(grep -ca "$2" $1)" -ge $3 ] || { tail -c 3000 $1; echo "FAIL: '$2' not $3 times in $1"; exit 1; }
      dd if=lun0.img of=esp.img bs=4096 skip=$esp count=32768 status=none
      dd if=lun1.img of=slot_a bs=4096 skip=6 count=896 status=none
      dd if=lun2.img of=slot_b bs=4096 skip=6 count=896 status=none
    }
    same() {
      cmp "$1" "$2" && return
      # Name the known image (or capsule) that each 4096-byte block comes from
      python3 - "$1" <<'E'
    import itertools, sys
    known = {k: open(k, "rb").read() for k in ("old", "new", "good", "new.cap")}
    got = open(sys.argv[1], "rb").read()
    def source(i):
        b = got[i : i + 4096]
        return next((f"{k} at {p - i:+}" for k, d in known.items() if (p := d.find(b)) >= 0), "unknown " + b[:8].hex())
    for k, g in itertools.groupby(range(0, len(got), 4096), source):
        g = list(g); print(f"blocks {g[0] // 4096}-{g[-1] // 4096}: {k}")
    E
      sed -n '/ubcap: install/,/Reboot after/p' "$log"
      echo "FAIL: $3"; exit 1
    }
    # fallback <image> <crc file>: the fallback on the ESP
    fallback() {
      mcopy -n -o -i esp.img ::/XBLREST.IMG fb.img; mcopy -n -o -i esp.img ::/XBLREST.CRC fb.crc
      same fb.img $1 "wrong fallback image"; cmp fb.crc $2
    }
    absent() { ! mdir -b -i esp.img "::$1" >/dev/null 2>&1 || { echo "FAIL: $1 is still on the ESP"; exit 1; }; }

    setup old
    boot install.log NO-LINUX 1
    same slot_b new "the capsule was not written to xbl_b"
    same slot_a old "xbl_a changed"
    fallback old old.crc
    absent /EFI/UpdateCapsule/xbl-uboot.cap
    mdir -b -i esp.img ::/UBTRIAL.BIN
    boot unconfirmed.log 'trial boot 0' 2
    [ "$(grep -ca 'restore result' unconfirmed.log)" = 1 ] || { echo "FAIL: not one restore"; exit 1; }
    same slot_b old "the last working image was not restored"
    absent /UBTRIAL.BIN

    setup new good XBLREST.IMG good.crc XBLREST.CRC
    boot same.log NO-LINUX 1
    grep -aq 'ubcap: capsule removed: already installed' same.log
    same slot_b new "xbl_b changed"
    fallback good good.crc
    absent /EFI/UpdateCapsule/xbl-uboot.cap
    absent /UBTRIAL.BIN

    setup old good XBLREST.IMG good.crc XBLREST.CRC trial UBTRIAL.BIN
    boot opentrial.log NO-LINUX 1
    same slot_b new "the capsule was not written to xbl_b"
    fallback good good.crc

    truncate -s 124M fill
    setup old fill FILL.BIN
    boot nospace.log NO-LINUX 1
    grep -aq 'ubcap: capsule removed: no good fallback image' nospace.log
    same slot_b old "xbl_b changed without a fallback"
    absent /EFI/UpdateCapsule/xbl-uboot.cap
    absent /UBTRIAL.BIN

    capsule=bad.cap
    setup old
    boot damaged.log NO-LINUX 1
    grep -aq 'ubcap: capsule removed: damaged image' damaged.log
    same slot_b old "a damaged image was written to xbl_b"
    absent /EFI/UpdateCapsule/xbl-uboot.cap
    absent /UBTRIAL.BIN

    # xbl_b is broken, and the "active" flag of the partition table is on it
    capsule=new.cap other=bad
    setup old lun1 LUN1
    boot slot-a.log NO-LINUX 1
    same slot_a new "the capsule was not written to xbl_a"
    same slot_b bad "xbl_b changed"
    fallback old old.crc
    boot slot-a-unconfirmed.log 'trial boot 0' 2
    same slot_a old "the last working image was not restored to xbl_a"
    same slot_b bad "xbl_b changed"
    absent /UBTRIAL.BIN

    # xbl_b already has the image of the capsule: no update in these cases
    other=
    ram=(-device loader,file=console,addr=0xb017eff8,force-raw=on)
    setup new lun1 WARM
    boot warm.log NO-LINUX 1
    mcopy -n -o -i esp.img ::/RAMOOPS.LOG saved
    cmp saved console || { echo "FAIL: wrong kernel console"; exit 1; }
    setup new
    boot hard.log NO-LINUX 1
    absent /RAMOOPS.LOG
    ram=(-device loader,file=noconsole,addr=0xb017eff8,force-raw=on)
    setup new lun1 WARM
    boot no-console.log NO-LINUX 1
    absent /RAMOOPS.LOG

    mkdir $out; cp *.log $out/
  ''
