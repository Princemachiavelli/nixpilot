#!/usr/bin/env python3
"""
Patch unsigned Qualcomm SDM845 xbl_a (comma four / mici) so EnvDxe honors
/dev/disk/by-partlabel/splash whenever EnableSecurityHoleForSplashPartition=0x1,
with fallback to embedded logo1.bmp if the splash partition is blank/invalid.

Changes inside EnvDxe.efi (FV+0x131c9c, PE CheckSum=0, FFS fixed checksum=0xAA):
  - 0x5690: b.ne 0x56f4  (21 03 00 54) -> nop            (1f 20 03 d5)
      Removes the hardcoded (PlatformInfo.platform & ~1) == 0x20 gate.
  - 0x56c8: cbnz x0, 0x58c8 (00 10 00 b5) -> cbnz x0, 0x56f4 (60 01 00 b5)
      Falls back to logo1.bmp if SplashImageStorageInfo is missing.

Updates outer FFS size/1-byte header checksum in PT[11] and the single
32-byte SHA-256 hash for PT[11] in PT[1] (MBNv5 unsigned hash table).
"""

import argparse
import gzip
import hashlib
import os
import re
import stat
import struct
import sys
import zlib
from pathlib import Path

EXPECTED_GATE_OFFSET = 0x5684
EXPECTED_GATE_PREFIX = bytes.fromhex("e92340b928791f121f810071")
EXPECTED_GATE_BRANCH = bytes.fromhex("21030054")  # b.ne 0x56f4
PATCH_NOP = bytes.fromhex("1f2003d5")  # nop

EXPECTED_FALLBACK_OFFSET = 0x56C8
EXPECTED_FALLBACK_BYTES = bytes.fromhex("001000b5")  # cbnz x0, 0x58c8
PATCH_FALLBACK_BYTES = bytes.fromhex("600100b5")  # cbnz x0, 0x56f4

# EnvDxe ReadBlocks LBA extraction (offset 0x59c8):
#   stock:   lsr x2, x1, #32  (22 fc 60 d3) -> reads LBA 4 (0x4000) from SplashImageStorageInfo
#   slot _b: mov x2, #0x84    (82 10 80 d2) -> reads LBA 132 (0x84000, +512 KiB) for slot _b splash
EXPECTED_LBA_OFFSET = 0x59C8
EXPECTED_LBA_BYTES = bytes.fromhex("22fc60d3")
PATCH_SLOT_B_LBA_BYTES = bytes.fromhex("821080d2")  # mov x2, #0x84 (LBA 132 = 0x84000)

# DisplayDxe DWO OLED <DSIInitSequence> initial brightness (stock 0xD0 = 208/255 = 81.6%)
BL_SEQ_RE = re.compile(
    rb"39 C2 03\n FF 0A\n 05 11 00\n FF 64\n 05 29 00\n FF 78\n (39 51 [0-9A-Fa-f]{2} [0-9A-Fa-f]{2})\n FF 78"
)


def ffs_header_checksum(hdr24: bytes) -> int:
    """UEFI PI Spec EFI_FFS_FILE_HEADER Header checksum (excludes bytes 16, 17, 23)."""
    s = (sum(hdr24[0:16]) + sum(hdr24[18:23])) & 0xFF
    return (-s) & 0xFF


def verify_xbl(data: bytes, label: str = "xbl") -> dict:
    if data[:4] != b"\x7fELF" or data[4] != 2:
        raise ValueError(f"{label}: not an ELF64 image")
    e_phoff, _, _, _, e_phentsize, e_phnum = struct.unpack_from("<QQIHHH", data, 32)
    if e_phnum < 12 or e_phentsize < 56:
        raise ValueError(
            f"{label}: unexpected ELF program header table (phnum={e_phnum}, entsize={e_phentsize})"
        )
    phdrs = [
        struct.unpack_from("<IIQQQQQQ", data, e_phoff + i * e_phentsize)
        for i in range(e_phnum)
    ]

    mbn_off = phdrs[1][2]
    mbn_hdr = struct.unpack_from("<10I", data, mbn_off)
    ver, _, _, _, _code_sz, _, _, sig_sz, _, cert_sz = mbn_hdr
    if ver != 5 or sig_sz != 0 or cert_sz != 0:
        raise ValueError(
            f"{label}: expected unsigned MBNv5 (ver={ver}, sig={sig_sz}, cert={cert_sz})"
        )

    hashes_off = mbn_off + 40
    for i, (_, _, p_off, _, _, p_fsz, _, _) in enumerate(phdrs):
        stored = data[hashes_off + i * 32 : hashes_off + (i + 1) * 32]
        expected = (
            b"\x00" * 32
            if (p_fsz == 0 or i == 1)
            else hashlib.sha256(data[p_off : p_off + p_fsz]).digest()
        )
        if stored != expected:
            raise ValueError(f"{label}: PT[{i}] SHA-256 mismatch")

    pt11_off, pt11_sz = phdrs[11][2], phdrs[11][5]
    pt11 = data[pt11_off : pt11_off + pt11_sz]
    gz_rel = pt11.find(b"\x1f\x8b\x08")
    if gz_rel < 48:
        raise ValueError(f"{label}: gzip FV not found in PT[11]")

    ffs_off = gz_rel - 48
    sec_off = gz_rel - 24
    ffs_hdr = pt11[ffs_off : ffs_off + 24]
    hdr_ck, data_ck, _ftype, attrs = struct.unpack_from("<BBBB", ffs_hdr, 16)
    ffs_sz = int.from_bytes(ffs_hdr[20:23], "little")
    if data_ck != 0xAA or attrs != 0x00:
        raise ValueError(
            f"{label}: unexpected outer FFS attrs=0x{attrs:02x} data_ck=0x{data_ck:02x}"
        )
    if hdr_ck != ffs_header_checksum(ffs_hdr):
        raise ValueError(
            f"{label}: outer FFS header checksum mismatch (0x{hdr_ck:02x} != 0x{ffs_header_checksum(ffs_hdr):02x})"
        )

    sec_sz = int.from_bytes(pt11[sec_off : sec_off + 3], "little")
    sec_type = pt11[sec_off + 3]
    data_off = struct.unpack_from("<H", pt11, sec_off + 20)[0]
    if sec_type != 0x02 or data_off != 0x18:
        raise ValueError(
            f"{label}: unexpected GUID section type={sec_type} data_off={data_off}"
        )

    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    fv = d.decompress(pt11[gz_rel:])
    gz_len = len(pt11) - gz_rel - len(d.unused_data)
    if sec_sz != gz_len + 0x18 or ffs_sz != gz_len + 0x30:
        raise ValueError(
            f"{label}: length mismatch gz=0x{gz_len:x} sec=0x{sec_sz:x} ffs=0x{ffs_sz:x}"
        )

    tail = pt11[gz_rel + gz_len :]
    if any(b != 0xFF for b in tail):
        raise ValueError(f"{label}: non-0xFF bytes found in PT[11] trailing padding")

    return {
        "phdrs": phdrs,
        "hashes_off": hashes_off,
        "pt11_off": pt11_off,
        "pt11_sz": pt11_sz,
        "ffs_off": ffs_off,
        "sec_off": sec_off,
        "gz_rel": gz_rel,
        "gz_len": gz_len,
        "fv": fv,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("input", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument(
        "--slot",
        choices=["a", "b"],
        default="a",
        help="Target slot: 'a' reads splash @ 0x4000 (LBA 4), 'b' reads splash @ 0x84000 (LBA 132)",
    )
    ap.add_argument(
        "--brightness",
        type=lambda s: int(s, 0),
        default=0xA5,
        help="DWO panel initial DCS 0x51 brightness byte (0x00..0xFF; default 0xA5=165 matching magic.py 65%%, stock 0xD0=208)",
    )
    ap.add_argument(
        "--in-place-if-needed",
        action="store_true",
        help="Read input and write output (may be same block device) ONLY if patch is not already applied",
    )
    args = ap.parse_args()
    if not (0 <= args.brightness <= 0xFF):
        raise ValueError(f"--brightness out of range: {args.brightness}")

    orig = args.input.read_bytes()
    info = verify_xbl(orig, "input")
    fv = bytearray(info["fv"])

    # Locate EnvDxe.efi inside FV via its unique EnableSecurityHoleForSplashPartition + RenderSplashScreen
    marker = b"EnableSecurityHoleForSplashPartition\x00logo1.bmp\x00RenderSplashScreen:"
    mpos = fv.find(marker)
    if mpos == -1:
        raise RuntimeError("Could not locate EnvDxe marker in inner FV")
    env_off = fv.rfind(b"MZ\x00\x00", 0, mpos)
    if env_off == -1:
        raise RuntimeError("Could not locate EnvDxe MZ header")

    # Verify EnvDxe PE CheckSum == 0 and inner FFS fixed checksum == 0xAA
    pe_off = struct.unpack_from("<I", fv, env_off + 0x3C)[0]
    pe_cksum = struct.unpack_from("<I", fv, env_off + pe_off + 24 + 64)[0]
    if pe_cksum != 0:
        raise RuntimeError(f"Unexpected non-zero EnvDxe PE CheckSum: 0x{pe_cksum:08x}")

    gate_pos = env_off + EXPECTED_GATE_OFFSET
    if bytes(fv[gate_pos : gate_pos + 12]) != EXPECTED_GATE_PREFIX:
        raise RuntimeError(
            "EnvDxe platform gate prefix did not match expected sequence"
        )
    cur_gate_br = bytes(fv[gate_pos + 12 : gate_pos + 16])
    if cur_gate_br not in (EXPECTED_GATE_BRANCH, PATCH_NOP):
        raise RuntimeError(
            f"Unexpected EnvDxe platform gate branch: {cur_gate_br.hex()}"
        )

    fb_pos = env_off + EXPECTED_FALLBACK_OFFSET
    cur_fb = bytes(fv[fb_pos : fb_pos + 4])
    if cur_fb not in (EXPECTED_FALLBACK_BYTES, PATCH_FALLBACK_BYTES):
        raise RuntimeError(f"Unexpected EnvDxe fallback branch: {cur_fb.hex()}")

    lba_pos = env_off + EXPECTED_LBA_OFFSET
    cur_lba = bytes(fv[lba_pos : lba_pos + 4])
    want_lba = PATCH_SLOT_B_LBA_BYTES if args.slot == "b" else EXPECTED_LBA_BYTES
    if cur_lba not in (EXPECTED_LBA_BYTES, PATCH_SLOT_B_LBA_BYTES):
        raise RuntimeError(
            f"Unexpected EnvDxe ReadBlocks LBA instruction: {cur_lba.hex()}"
        )

    bl_matches = list(BL_SEQ_RE.finditer(fv))
    if len(bl_matches) != 1:
        raise RuntimeError(
            f"Expected unique DisplayDxe DWO brightness sequence in FV, found {len(bl_matches)}"
        )
    bl_pos = bl_matches[0].start(1)
    cur_bl_seq = bytes(fv[bl_pos : bl_pos + 11])
    new_bl_seq = f"39 51 {args.brightness:02X} {args.brightness:02X}".encode("ascii")

    already_patched = (
        cur_gate_br == PATCH_NOP
        and cur_fb == PATCH_FALLBACK_BYTES
        and cur_lba == want_lba
        and cur_bl_seq == new_bl_seq
    )
    if already_patched and args.in_place_if_needed:
        print(
            f"{args.input} (slot _{args.slot}, {new_bl_seq.decode()}): already up to date, skipping write"
        )
        return 0

    # Apply EnvDxe + DisplayDxe patches
    fv[gate_pos + 12 : gate_pos + 16] = PATCH_NOP
    fv[fb_pos : fb_pos + 4] = PATCH_FALLBACK_BYTES
    fv[lba_pos : lba_pos + 4] = want_lba
    fv[bl_pos : bl_pos + len(new_bl_seq)] = new_bl_seq

    # Re-compress FV with standard gzip matching stock 10-byte header (XFL=0x00, OS=0x03)
    new_gz = bytearray(gzip.compress(bytes(fv), compresslevel=9, mtime=0))
    new_gz[8] = 0x00
    new_gz[9] = 0x03
    new_gz = bytes(new_gz)
    max_gz = info["pt11_sz"] - info["gz_rel"]
    if len(new_gz) > max_gz:
        raise RuntimeError(
            f"Recompressed FV ({len(new_gz)}) exceeds PT[11] space ({max_gz})"
        )

    # Rebuild PT[11]
    pt11 = bytearray(orig[info["pt11_off"] : info["pt11_off"] + info["pt11_sz"]])
    new_ffs_sz = len(new_gz) + 0x30
    new_sec_sz = len(new_gz) + 0x18

    pt11[info["ffs_off"] + 20 : info["ffs_off"] + 23] = new_ffs_sz.to_bytes(3, "little")
    pt11[info["ffs_off"] + 16] = ffs_header_checksum(
        bytes(pt11[info["ffs_off"] : info["ffs_off"] + 24])
    )
    pt11[info["sec_off"] : info["sec_off"] + 3] = new_sec_sz.to_bytes(3, "little")
    pt11[info["gz_rel"] : info["gz_rel"] + len(new_gz)] = new_gz
    pt11[info["gz_rel"] + len(new_gz) :] = b"\xff" * (
        len(pt11) - info["gz_rel"] - len(new_gz)
    )

    # Rebuild full image and update PT[11] SHA-256 in PT[1]
    out = bytearray(orig)
    out[info["pt11_off"] : info["pt11_off"] + info["pt11_sz"]] = pt11
    pt11_hash = hashlib.sha256(bytes(pt11)).digest()
    out[info["hashes_off"] + 11 * 32 : info["hashes_off"] + 12 * 32] = pt11_hash

    # Full round-trip self-verification
    out_bytes = bytes(out)
    vinfo = verify_xbl(out_bytes, "output")
    diffs = [i for i, (a, b) in enumerate(zip(info["fv"], vinfo["fv"])) if a != b]
    max_diffs = (12 if args.slot == "b" else 8) + 4
    if len(vinfo["fv"]) != len(info["fv"]) or len(diffs) > max_diffs:
        raise RuntimeError(f"Unexpected FV diff count: {len(diffs)}")

    flags = os.O_WRONLY | os.O_CREAT
    try:
        st_out = os.stat(args.output)
        if stat.S_ISREG(st_out.st_mode):
            flags |= os.O_TRUNC
    except FileNotFoundError:
        flags |= os.O_TRUNC

    want_hash = hashlib.sha256(out_bytes).digest()
    fd = os.open(args.output, flags, 0o644)
    try:
        view = memoryview(out_bytes)
        written = 0
        while written < len(out_bytes):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise OSError(
                    f"Short write to {args.output} at offset {written}/{len(out_bytes)}"
                )
            written += n
        os.fsync(fd)
    finally:
        os.close(fd)

    # Read-back verification of the written image / block partition
    rfd = os.open(args.output, os.O_RDONLY)
    try:
        rb = hashlib.sha256()
        remaining = len(out_bytes)
        while remaining > 0:
            chunk = os.read(rfd, min(1048576, remaining))
            if not chunk:
                raise RuntimeError(
                    f"Unexpected EOF during read-back verification of {args.output}"
                )
            rb.update(chunk)
            remaining -= len(chunk)
    finally:
        os.close(rfd)
    if rb.digest() != want_hash:
        raise RuntimeError(
            f"Read-back SHA-256 mismatch on {args.output}: {rb.hexdigest()} != {want_hash.hex()}"
        )

    print(f"Patched {args.input} -> {args.output} ({len(out_bytes)} bytes)")
    print(
        f"  EnvDxe @ FV+0x{env_off:06x}, DisplayDxe BL @ FV+0x{bl_pos:06x} ({new_bl_seq.decode()}): {len(diffs)} bytes modified"
    )
    print(
        f"  gzip FV: 0x{info['gz_len']:x} -> 0x{len(new_gz):x} (free tail: {(max_gz - len(new_gz)) // 1024} KiB)"
    )
    print(f"  PT[11] SHA-256: {pt11_hash.hex()}")
    print(
        f"  Self-verification: {len(info['phdrs'])}/{len(info['phdrs'])} MBNv5 hashes OK, "
        f"outer FFS checksum OK, FV round-trip OK, read-back SHA-256 OK!"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
