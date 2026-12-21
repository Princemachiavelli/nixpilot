# Android boot image for the Qualcomm ABL, signed with the Qualcomm test key (vble-qti.key, public in agnos-builder)
# that ABL checks. No ramdisk; ABL appends the root partition of the active slot.
#
# kernelFormat:
#   "image-dtb"        use ${kernel}/Image-dtb directly (AGNOS 4.9, already has UNCOMPRESSED_IMG header + DTBs)
#   "gzip"             gzipped ${kernel}/Image with the specified DTBs appended (vamOS build_kernel.sh)
#   "uncompressed-img" Qualcomm UNCOMPRESSED_IMG header + raw ${kernel}/Image + DTBs (agnos-builder#779 build_kernel.sh)
{
  lib,
  runCommand,
  android-tools,
  dtc,
  openssl,
  python3,
  kernel,
  agnos-builder,
  name ? "agnos-boot.img",
  kernelFormat ? "image-dtb",
  dtbs ? [ ],
  enableCdsp ? false,
  cmdline,
}:
assert lib.elem kernelFormat [
  "image-dtb"
  "gzip"
  "uncompressed-img"
];
let
  dtbPaths = map (d: "${kernel}/dtbs/${d}") dtbs;
in
runCommand name
  {
    nativeBuildInputs = [
      android-tools
      openssl
    ]
    ++ lib.optional (kernelFormat == "uncompressed-img") python3
    ++ lib.optional (enableCdsp && dtbPaths != [ ]) dtc;
    passthru = {
      inherit
        cmdline
        kernel
        kernelFormat
        dtbs
        enableCdsp
        ;
    };
  }
  ''
    dtb_list=()
    for dtb in ${lib.escapeShellArgs dtbPaths}; do
      ${
        if enableCdsp then
          ''
            patched="patched-$(basename "$dtb")"
            cp "$dtb" "$patched"
            chmod u+w "$patched"
            fdtput -t s "$patched" /remoteproc-cdsp status okay
            fdtput -t s "$patched" /remoteproc-cdsp firmware-name cdsp.mdt
            test "$(fdtget "$patched" /remoteproc-cdsp status)" = "okay"
            test "$(fdtget "$patched" /remoteproc-cdsp firmware-name)" = "cdsp.mdt"
            dtb_list+=("$patched")
          ''
        else
          ''
            dtb_list+=("$dtb")
          ''
      }
    done
    ${
      if kernelFormat == "image-dtb" then
        ''
          ln -s ${kernel}/Image-dtb Image-dtb
        ''
      else if kernelFormat == "gzip" then
        ''
          gzip -9n < ${kernel}/Image > Image-dtb
          if [ "''${#dtb_list[@]}" -gt 0 ]; then
            cat "''${dtb_list[@]}" >> Image-dtb
          fi
        ''
      else
        ''
          python3 - ${kernel}/Image Image-dtb "''${dtb_list[@]}" <<'PY'
          import struct, sys
          from pathlib import Path
          img = Path(sys.argv[1]).read_bytes()
          out = bytearray(b"UNCOMPRESSED_IMG" + struct.pack("<I", len(img)))
          out += img
          for dtb in sys.argv[3:]:
            out += Path(dtb).read_bytes()
          Path(sys.argv[2]).write_bytes(out)
          PY
        ''
    }
    mkbootimg \
      --kernel Image-dtb \
      --ramdisk /dev/null \
      --cmdline ${lib.escapeShellArg cmdline} \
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
