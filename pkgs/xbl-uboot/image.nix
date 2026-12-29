# The complete `xbl_b` image with U-Boot, the UEFI capsule that installs it, and the fallback image.
#
# comma's stock XBL (agnosupdate, unsigned) supplies XBL_SC and the other segments. Only PHDR[11]
# (XBL_Core) and its hash change. U-Boot installs `xbl-uboot.cap` from `\EFI\UpdateCapsule` on the ESP
# with its own EFI capsule code. `XBLREST.IMG` + `XBLREST.CRC` are the image that `ubguard` restores.
{
  runCommand,
  fetchurl,
  xz,
  python3,
  ubootTools,
  xbl-uboot,
  # Size of the xbl_b partition: the capsule contains all of it, so U-Boot can compare the two
  partitionSize ? 3670016,
}:
let
  stockXbl = fetchurl {
    name = "agnos-xbl.img";
    url = "https://commadist.azureedge.net/agnosupdate/xbl-f289f018c2fd1437f8e530cd6b986850a14078ce110c6c7b2fc18e8e06103729.img.xz";
    sha256 = "f289f018c2fd1437f8e530cd6b986850a14078ce110c6c7b2fc18e8e06103729";
    downloadToTemp = true;
    postFetch = ''
      ${xz}/bin/xz -dc < "$downloadedFile" > $out
    '';
  };
in
runCommand "xbl-uboot-image"
  {
    nativeBuildInputs = [
      python3
      ubootTools
    ];
    passthru = { inherit stockXbl xbl-uboot; };
  }
  ''
    mkdir $out
    install -m 0644 ${stockXbl} $out/XBLREST.IMG
    truncate -s ${toString partitionSize} $out/XBLREST.IMG
    python3 -c 'import struct, sys, zlib; open(sys.argv[2], "wb").write(struct.pack("<I", zlib.crc32(open(sys.argv[1], "rb").read())))' \
      $out/XBLREST.IMG $out/XBLREST.CRC

    python3 ${./pack-xbl-uboot.py} $out/XBLREST.IMG ${xbl-uboot}/u-boot.bin $out/xbl_b.img
    test "$(stat -c %s $out/xbl_b.img)" = ${toString partitionSize}

    # The GUID that U-Boot makes from its board compatible and the partition type
    guid=$(mkeficapsule guidgen ${xbl-uboot}/u-boot.dtb UBOOT_XBL_PARTITION | grep -oiE '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}' | tail -n 1)
    test -n "$guid"
    mkeficapsule --index 1 --guid "$guid" $out/xbl_b.img $out/xbl-uboot.cap
    echo "$guid" > $out/guid
  ''
