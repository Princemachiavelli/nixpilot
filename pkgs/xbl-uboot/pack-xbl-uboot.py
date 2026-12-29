#!/usr/bin/env python3
"""
Repack Qualcomm SDM845 xbl_b.img by replacing PHDR[11] (XBL_Core UEFI FD @ 0x9FC00000, 2 MiB)
with a mainline U-Boot u-boot.bin (qcom_defconfig + CONFIG_EFI_LOADER=y) and updating the
32-byte PHDR[11] SHA-256 entry in PHDR[1] (offset 0x1188).

Keeps XBL_SC (PHDR[0..10, 12..15] — LPDDR4X PHY training, PMIC/RPMh, AOP/TZ/HYP loader)
100% intact, and verifies all 16 PHDR SHA-256 hashes before writing output.
"""

import hashlib
import struct
import sys

XBL_CORE_PHDR_IDX = 11
XBL_CORE_PADDR = 0x9FC00000
XBL_CORE_SIZE = 0x200000  # 2 MiB
# U-Boot qcom_defconfig sets CONFIG_SYS_INIT_SP_BSS_OFFSET=0x180000 (initial SP @ 0x9FD80000)
MAX_UBOOT_SIZE = 0x180000
HASH_TABLE_OFF = 0x1028  # PHDR[1] (0x1000) + 40-byte MBN v5 header


def verify_all_hashes(buf: bytes) -> None:
    for i in range(16):
        _, _, p_off, _, _, p_filesz, _, _ = struct.unpack_from(
            "<IIQQQQQQ", buf, 0x40 + i * 56
        )
        stored = buf[HASH_TABLE_OFF + i * 32 : HASH_TABLE_OFF + (i + 1) * 32]
        if i == 1 or p_filesz == 0:
            expected = b"\x00" * 32
        else:
            expected = hashlib.sha256(buf[p_off : p_off + p_filesz]).digest()
        if stored != expected:
            raise SystemExit(
                f"ERROR: PHDR[{i}] SHA-256 mismatch: stored={stored.hex()} expected={expected.hex()}"
            )


def main() -> None:
    if len(sys.argv) != 4:
        print(
            f"usage: {sys.argv[0]} <stock-xbl.img> <u-boot.bin> <out-xbl-uboot.img>",
            file=sys.stderr,
        )
        sys.exit(2)

    stock_path, uboot_path, out_path = sys.argv[1], sys.argv[2], sys.argv[3]

    with open(stock_path, "rb") as f:
        xbl = bytearray(f.read())
    with open(uboot_path, "rb") as f:
        uboot = f.read()

    if xbl[:4] != b"\x7fELF" or xbl[4] != 2:
        raise SystemExit("ERROR: stock XBL is not an ELF64 image")

    # Verify stock XBL hashes before touching anything
    verify_all_hashes(bytes(xbl))

    _, _, p_off, _, p_paddr, p_filesz, _, _ = struct.unpack_from(
        "<IIQQQQQQ", xbl, 0x40 + XBL_CORE_PHDR_IDX * 56
    )
    if p_paddr != XBL_CORE_PADDR or p_filesz != XBL_CORE_SIZE:
        raise SystemExit(
            f"ERROR: unexpected PHDR[11] paddr=0x{p_paddr:x} filesz=0x{p_filesz:x} "
            f"(expected paddr=0x{XBL_CORE_PADDR:x} filesz=0x{XBL_CORE_SIZE:x})"
        )

    if len(uboot) < 64 or len(uboot) > MAX_UBOOT_SIZE:
        raise SystemExit(
            f"ERROR: u-boot.bin size {len(uboot)} bytes out of bounds "
            f"(must be <= 0x{MAX_UBOOT_SIZE:x} to stay below initial stack @ 0x9FD80000)"
        )

    w0 = struct.unpack_from("<I", uboot, 0)[0]
    if (w0 >> 26) != 0x5:
        raise SystemExit(
            f"ERROR: u-boot.bin word[0]=0x{w0:08x} is not an AArch64 B instruction"
        )

    # Build 2 MiB PHDR[11] payload padded with 0xFF
    payload = uboot + b"\xff" * (XBL_CORE_SIZE - len(uboot))
    xbl[p_off : p_off + XBL_CORE_SIZE] = payload

    # Update PHDR[11] SHA-256 hash at 0x1188
    h_off = HASH_TABLE_OFF + XBL_CORE_PHDR_IDX * 32
    new_hash = hashlib.sha256(payload).digest()
    xbl[h_off : h_off + 32] = new_hash

    verify_all_hashes(bytes(xbl))

    with open(out_path, "wb") as f:
        f.write(xbl)

    print(
        f"Packed {out_path} ({len(xbl)} bytes): "
        f"u-boot.bin={len(uboot)} bytes ({len(uboot) / 1024:.1f} KiB) at 0x{XBL_CORE_PADDR:x}, "
        f"entry B +0x{(w0 & 0x3FFFFFF) * 4:x}, PHDR[11] sha256={new_hash.hex()[:16]}..."
    )


if __name__ == "__main__":
    main()
