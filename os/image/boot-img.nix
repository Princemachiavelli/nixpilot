# Android boot image for the Qualcomm ABL, as agnos-builder build_kernel.sh makes it: the kernel with the
# appended device trees, no ramdisk, the AGNOS kernel command line, signed with the Qualcomm test key
# (vble-qti.key, public in agnos-builder) that ABL checks.
# vamOS (vamos = true): its build_kernel.sh, Image.gz with the comma four and 3X device trees appended, its command
# line without firmware_class.path (NixOS sets the firmware path), the same key.
{
  runCommand,
  android-tools,
  openssl,
  kernel,
  agnos-builder,
  vamos ? false,
}:
let
  vamosCmdline = "console=ttyMSM0,115200n8 isolcpus=6,7 irqaffinity=0-1 earlycon=msm_geni_serial,0xA84000 androidboot.hardware=qcom androidboot.console=ttyMSM0 ehci-hcd.park=3 lpm_levels.sleep_disabled=1 service_locator.enable=1 androidboot.selinux=permissive net.ifnames=0";
  # build_kernel.sh. ABL adds the root partition of the active slot.
  cmdline =
    if vamos then
      vamosCmdline
    else
      ''console=ttyMSM0,115200n8 isolcpus=6,7 irqaffinity=0-1 quiet loglevel=3 earlycon=msm_geni_serial,0xA84000 androidboot.hardware=qcom androidboot.console=ttyMSM0 ehci-hcd.park=3 lpm_levels.sleep_disabled=1 service_locator.enable=1 androidboot.selinux=permissive firmware_class.path=/firmware/image net.ifnames=0 dyndbg=\"\"'';
in
runCommand "${if vamos then "vamos" else "agnos"}-boot.img"
  {
    nativeBuildInputs = [
      android-tools
      openssl
    ];
    passthru = { inherit cmdline kernel; };
  }
  ''
    ${
      if vamos then
        ''
          gzip -9n < ${kernel}/Image > Image.gz-dtb
          cat ${kernel}/dtbs/qcom/sdm845-comma-mici.dtb ${kernel}/dtbs/qcom/sdm845-comma-tizi.dtb >> Image.gz-dtb
        ''
      else
        ''
          ln -s ${kernel}/Image-dtb Image.gz-dtb
        ''
    }
    mkbootimg \
      --kernel Image.gz-dtb \
      --ramdisk /dev/null \
      --cmdline "${cmdline}" \
      --pagesize 4096 \
      --base 0x80000000 \
      --kernel_offset 0x8000 \
      --ramdisk_offset 0x8000 \
      --tags_offset 0x100 \
      --output boot.img.nonsecure
    openssl dgst -sha256 -binary boot.img.nonsecure > boot.img.sha256
    openssl pkeyutl -sign -in boot.img.sha256 -inkey ${agnos-builder}/vble-qti.key -out boot.img.sig \
      -pkeyopt digest:sha256 -pkeyopt rsa_padding_mode:pkcs1
    dd if=/dev/zero of=boot.img.sig.padded bs=2048 count=1 status=none
    dd if=boot.img.sig of=boot.img.sig.padded conv=notrunc status=none
    cat boot.img.nonsecure boot.img.sig.padded > $out
  ''
