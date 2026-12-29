#!/usr/bin/env python3
"""Pack an AArch64 UEFI PE/COFF binary into a Qualcomm SDM845 unsigned ABL ELF/FV image.

Matches the exact SDM845 abl_a container layout observed on comma four:
  - ELF32 (EM_ARM, little-endian, entry 0x9fa00000, 3 program headers):
    * PHDR 0 (NULL): ELF32 header + 3 phdrs (0x0000..0x0094)
    * PHDR 1 (NULL): Qualcomm MBN v5 SHA-256 hash segment (0x1000..0x2988)
    * PHDR 2 (LOAD): 256 KiB outer UEFI FV at 0x3000 -> vaddr 0x9fa00000
      - FFS (FIRMWARE_VOLUME_IMAGE, guid 9e21fd93-9c72-4c15-8c4b-e77f1db2d792)
        - GUID_DEFINED LZMA section (ee4e5898-3914-4259-9d6e-dc7bd79403cf)
          - Inner UEFI FV (ExtHeader 046fae99-cf2e-49ed-a6a8-a1488b7e80d3)
            - FFS APPLICATION (guid f536d559-459f-48fa-8bbc-43b554ecae8d)
              - SEC USER_INTERFACE: "LinuxLoader" (UTF-16LE)
              - SEC PE32: AArch64 PE/COFF binary
"""

import hashlib
import lzma
import pathlib
import struct
import sys
import uuid

FV_FS2_GUID = uuid.UUID("8c8ce578-8a3d-4f1c-9935-896185c32dd3").bytes_le
OUTER_FFS_GUID = uuid.UUID("9e21fd93-9c72-4c15-8c4b-e77f1db2d792").bytes_le
LZMA_SECTION_GUID = uuid.UUID("ee4e5898-3914-4259-9d6e-dc7bd79403cf").bytes_le
INNER_EXT_GUID = uuid.UUID("046fae99-cf2e-49ed-a6a8-a1488b7e80d3").bytes_le
LINUXLOADER_GUID = uuid.UUID("f536d559-459f-48fa-8bbc-43b554ecae8d").bytes_le

FV_ATTRS = 0x0003FEFF
OUTER_FV_SIZE = 0x40000  # 256 KiB, matching stock SDM845 ABL LOAD segment
ABL_LOAD_ADDR = 0x9FA00000
ABL_HASH_ADDR = 0x9FA40000


def align_up(n: int, align: int) -> int:
    return (n + align - 1) & ~(align - 1)


def u8_checksum(data: bytes) -> int:
    return (-sum(data)) & 0xFF


def u16_checksum(data: bytes) -> int:
    words = struct.unpack(f"<{len(data) // 2}H", data)
    return (-sum(words)) & 0xFFFF


def make_section(sec_type: int, payload: bytes) -> bytes:
    size = 4 + len(payload)
    assert size < (1 << 24), f"section too large: {size}"
    return size.to_bytes(3, "little") + bytes([sec_type]) + payload


def make_ffs(
    file_guid_le: bytes, file_type: int, body: bytes, attrs: int = 0x00
) -> bytes:
    total_size = 24 + len(body)
    assert total_size < (1 << 24), f"FFS too large: {total_size}"
    # EFI_FFS_FILE_HEADER: 16B Name, 1B HeaderChk, 1B FileChk, 1B Type, 1B Attrs, 3B Size, 1B State
    hdr_no_chk = bytearray(
        file_guid_le
        + b"\x00\x00"
        + bytes([file_type, attrs])
        + total_size.to_bytes(3, "little")
        + b"\xf8"
    )
    # Header checksum excludes IntegrityCheck (bytes 16..17) and State (byte 23)
    hdr_chk = u8_checksum(bytes(hdr_no_chk[:16]) + bytes(hdr_no_chk[18:23]))
    # File checksum is 0xAA when FFS_ATTRIB_CHECKSUM (0x40) is not set
    file_chk = u8_checksum(body) if (attrs & 0x40) else 0xAA
    hdr_no_chk[16] = hdr_chk
    hdr_no_chk[17] = file_chk
    return bytes(hdr_no_chk) + body


def make_fv_header(
    fv_len: int, ext_header_offset: int = 0, block_size: int = 0x200
) -> bytes:
    # EFI_FIRMWARE_VOLUME_HEADER (56B) + 2 block map entries (16B) = 72B (0x48)
    assert fv_len % block_size == 0
    num_blocks = fv_len // block_size
    hdr = bytearray(
        b"\x00" * 16
        + FV_FS2_GUID
        + struct.pack(
            "<Q4sIHHHBB",
            fv_len,
            b"_FVH",
            FV_ATTRS,
            0x48,  # HeaderLength
            0,  # Checksum (filled below)
            ext_header_offset,
            0,  # Reserved
            2,  # Revision
        )
        + struct.pack("<IIII", num_blocks, block_size, 0, 0)
    )
    assert len(hdr) == 0x48
    chk = u16_checksum(bytes(hdr))
    struct.pack_into("<H", hdr, 0x32, chk)
    return bytes(hdr)


def build_inner_fv(pe_bytes: bytes) -> bytes:
    # Build LinuxLoader APPLICATION FFS: USER_INTERFACE + PE32
    ui_sec = make_section(0x15, "LinuxLoader\x00".encode("utf-16le"))
    ui_sec += b"\x00" * (align_up(len(ui_sec), 4) - len(ui_sec))
    pe_sec = make_section(0x10, pe_bytes)
    app_ffs = make_ffs(LINUXLOADER_GUID, 0x09, ui_sec + pe_sec)

    # Pad file (0x48..0x60) + ExtHeader at 0x60 (20B) + 4B pad -> FFS starts at 0x78
    ext_hdr = INNER_EXT_GUID + struct.pack("<I", 0x14)
    # Pad FFS covering bytes 0x48..0x74 (size 0x2c, 8-byte aligned to 0x78) with ExtHeader at 0x60
    pad_ffs = make_ffs(b"\xff" * 16, 0xF0, ext_hdr)
    assert (
        len(pad_ffs) == 0x2C
    )  # 0x48 + 0x2c = 0x74; 4 bytes of 0xff align next FFS to 0x78

    fv_len = align_up(0x78 + len(app_ffs), 0x1000)
    fv_hdr = make_fv_header(fv_len, ext_header_offset=0x60)
    fv = bytearray(b"\xff" * fv_len)
    fv[0:0x48] = fv_hdr
    fv[0x48:0x74] = pad_ffs
    fv[0x78 : 0x78 + len(app_ffs)] = app_ffs
    return bytes(fv)


def build_outer_fv(pe_bytes: bytes) -> bytes:
    inner_fv = build_inner_fv(pe_bytes)
    # Match stock ABL inner decompressed structure: 4B RAW section + FIRMWARE_VOLUME_IMAGE section
    raw_sec = make_section(0x19, b"")
    fv_sec = make_section(0x17, inner_fv)
    uncompressed = raw_sec + fv_sec

    compressed = bytearray(lzma.compress(uncompressed, format=lzma.FORMAT_ALONE))
    # EDK2 LzmaUefiDecompressGetInfo() requires the exact 8-byte uncompressed size in the LZMA header
    # (bytes 5..13); Python's FORMAT_ALONE writes 0xFFFFFFFFFFFFFFFF (unknown), which EDK2 rejects!
    struct.pack_into("<Q", compressed, 5, len(uncompressed))
    compressed = bytes(compressed)
    # EFI_GUID_DEFINED_SECTION: 4B common header + 16B GUID + 2B DataOffset (24) + 2B Attrs (0x0001)
    guid_sec_payload = LZMA_SECTION_GUID + struct.pack("<HH", 24, 0x0001) + compressed
    guid_sec = make_section(0x02, guid_sec_payload)
    outer_ffs = make_ffs(OUTER_FFS_GUID, 0x0B, guid_sec)

    assert 0x48 + len(outer_ffs) <= OUTER_FV_SIZE, (
        f"Outer FFS ({0x48 + len(outer_ffs)} B) exceeds 256 KiB FV"
    )
    fv = bytearray(b"\xff" * OUTER_FV_SIZE)
    fv[0:0x48] = make_fv_header(OUTER_FV_SIZE, ext_header_offset=0)
    fv[0x48 : 0x48 + len(outer_ffs)] = outer_ffs
    return bytes(fv)


def build_abl_elf(pe_bytes: bytes) -> bytes:
    outer_fv = build_outer_fv(pe_bytes)

    # ELF32 header (52B) + 3 Phdrs (3 * 32B = 96B) = 148B (0x94)
    ehdr = struct.pack(
        "<16sHHIIIIIHHHHHH",
        b"\x7fELF\x01\x01\x01" + b"\x00" * 9,
        2,  # ET_EXEC
        40,  # EM_ARM
        1,  # EV_CURRENT
        ABL_LOAD_ADDR,  # e_entry
        52,  # e_phoff
        0,  # e_shoff
        0,  # e_flags
        52,  # e_ehsize
        32,  # e_phentsize
        3,  # e_phnum
        0,  # e_shentsize
        0,  # e_shnum
        0,  # e_shstrndx
    )

    hash_seg_size = (
        40 + 96
    )  # MBN v5 header (40B) + 3 * SHA-256 hashes (96B), unsigned (sig_size=0, cert=0)
    phdr0 = struct.pack(
        "<IIIIIIII", 0, 0x0000, 0x00000000, 0x00000000, 0x0094, 0x00000, 0x07000000, 0
    )
    phdr1 = struct.pack(
        "<IIIIIIII",
        0,
        0x1000,
        ABL_HASH_ADDR,
        ABL_HASH_ADDR,
        hash_seg_size,
        0x02000,
        0x02200000,
        0x1000,
    )
    phdr2 = struct.pack(
        "<IIIIIIII",
        1,
        0x3000,
        ABL_LOAD_ADDR,
        ABL_LOAD_ADDR,
        OUTER_FV_SIZE,
        OUTER_FV_SIZE,
        7,
        0x1000,
    )

    elf_hdr_block = ehdr + phdr0 + phdr1 + phdr2
    assert len(elf_hdr_block) == 0x94

    # Qualcomm MBN v5 hash segment (unsigned: valid SHA-256 table, sig_size=0, cert_chain_size=0)
    h0 = hashlib.sha256(elf_hdr_block).digest()
    h1 = b"\x00" * 32
    h2 = hashlib.sha256(outer_fv).digest()
    mbn_hdr = struct.pack(
        "<10I",
        0,  # image_id
        5,  # version = 5
        0,  # qti_sig_size
        0,  # qti_cert_chain_size
        0x60,  # image_size (hash_table only)
        0x60,  # code_size (3 * 32B SHA-256 hashes)
        0xFFFFFFFF,  # sig_ptr
        0,  # sig_size
        0xFFFFFFFF,  # cert_chain_ptr
        0,  # cert_chain_size
    )
    hash_seg = mbn_hdr + h0 + h1 + h2
    assert len(hash_seg) == hash_seg_size

    out = bytearray(0x3000 + OUTER_FV_SIZE)
    out[0x0000:0x0094] = elf_hdr_block
    out[0x1000 : 0x1000 + hash_seg_size] = hash_seg
    out[0x3000 : 0x3000 + OUTER_FV_SIZE] = outer_fv
    return bytes(out)


def verify_abl_elf(elf_bytes: bytes, orig_pe: bytes) -> None:
    assert elf_bytes[:4] == b"\x7fELF"
    h0 = hashlib.sha256(elf_bytes[0:0x94]).digest()
    h2 = hashlib.sha256(elf_bytes[0x3000 : 0x3000 + OUTER_FV_SIZE]).digest()
    mbn = elf_bytes[0x1000 : 0x1000 + 136]
    assert mbn[40:72] == h0, "MBN hash0 mismatch"
    assert mbn[104:136] == h2, "MBN hash2 mismatch"

    fv = elf_bytes[0x3000 : 0x3000 + OUTER_FV_SIZE]
    assert fv[0x28:0x2C] == b"_FVH"
    assert u16_checksum(fv[:0x48]) == 0, "Outer FV checksum mismatch"
    sec_sz = int.from_bytes(fv[0x60:0x63], "little")
    data_off = struct.unpack_from("<H", fv, 0x60 + 20)[0]
    lzma_blob = fv[0x60 + data_off : 0x60 + sec_sz]
    declared_sz = struct.unpack_from("<Q", lzma_blob, 5)[0]
    assert declared_sz != 0xFFFFFFFFFFFFFFFF, (
        "LZMA header has unknown size (EDK2 will reject)"
    )
    inner = lzma.decompress(lzma_blob)
    assert declared_sz == len(inner), (
        f"LZMA declared size {declared_sz} != {len(inner)}"
    )
    ifv = inner[8:]
    assert ifv[0x28:0x2C] == b"_FVH"
    assert u16_checksum(ifv[:0x48]) == 0, "Inner FV checksum mismatch"
    assert b"L\x00i\x00n\x00u\x00x\x00L\x00o\x00a\x00d\x00e\x00r\x00" in ifv
    assert orig_pe in ifv, "PE/COFF binary not found verbatim inside inner FV"


def main() -> None:
    if len(sys.argv) != 3:
        print(
            f"usage: {sys.argv[0]} <LinuxLoader.efi> <abl-uefi-chainloader.img>",
            file=sys.stderr,
        )
        sys.exit(2)
    pe = pathlib.Path(sys.argv[1]).read_bytes()
    assert pe[:2] == b"MZ", "input is not a PE/COFF EFI binary"
    elf = build_abl_elf(pe)
    verify_abl_elf(elf, pe)
    out = pathlib.Path(sys.argv[2])
    out.write_bytes(elf)
    print(f"Wrote {out} ({len(elf)} bytes, PE={len(pe)} bytes, MBN+FV verified OK)")


if __name__ == "__main__":
    main()
