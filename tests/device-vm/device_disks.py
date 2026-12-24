#!/usr/bin/env python3
"""The UFS disks of the device as sparse files, for the A/B update VM (ab-update.nix).

Usage: device_disks.py <out dir> <gpt_main_0.img> ... <gpt_main_5.img> -- <partition name>=<image> ...

Each gpt_main_<n>.img (all-partitions.json, flash.comma.ai) is the protective MBR, the GPT header and the entries
of LUN n (4096-byte sectors): lun<n>.img gets it at the start, the size of the disk that the header gives, and
the backup GPT at the end (the image files have only the main copy; abctl reads both). Each image goes into its
partition: raw, or Android sparse (simg2img on the PATH).
"""

import struct
import subprocess
import sys
import zlib
from pathlib import Path

SECTOR = 4096


def partitions(gpt: bytes) -> dict[str, tuple[int, int]]:
    hdr = gpt[SECTOR : SECTOR + 92]
    entries_lba, count, size = struct.unpack_from("<QII", hdr, 72)
    out = {}
    for i in range(count):
        e = gpt[entries_lba * SECTOR + i * size : entries_lba * SECTOR + (i + 1) * size]
        if e[:16] == bytes(16):
            continue
        first, last = struct.unpack_from("<QQ", e, 32)
        out[e[56:128].decode("utf-16le").rstrip("\0")] = (first, last)
    return out


def write_disk(path: Path, gpt: bytes) -> None:
    hdr = bytearray(gpt[SECTOR : SECTOR + 92])
    assert hdr[:8] == b"EFI PART", path
    current, backup = struct.unpack_from("<QQ", hdr, 24)
    entries_lba, count, size = struct.unpack_from("<QII", hdr, 72)
    entries = gpt[entries_lba * SECTOR : entries_lba * SECTOR + count * size]
    assert zlib.crc32(entries) == struct.unpack_from("<I", hdr, 88)[0], (
        f"{path}: entries CRC"
    )
    entry_sectors = -(-len(entries) // SECTOR)
    # the backup header: the other LBA fields, the entries just before it
    bak = bytearray(hdr)
    struct.pack_into("<QQ", bak, 24, backup, current)
    struct.pack_into("<Q", bak, 72, backup - entry_sectors)
    struct.pack_into("<I", bak, 16, 0)
    struct.pack_into("<I", bak, 16, zlib.crc32(bytes(bak)))
    with open(path, "wb") as f:
        f.truncate((backup + 1) * SECTOR)
        f.write(gpt)
        f.seek((backup - entry_sectors) * SECTOR)
        f.write(entries)
        f.seek(backup * SECTOR)
        f.write(bak)


def main() -> None:
    sep = sys.argv.index("--")
    out = Path(sys.argv[1])
    gpts = [Path(p).read_bytes() for p in sys.argv[2:sep]]
    images = dict(a.split("=", 1) for a in sys.argv[sep + 1 :])
    out.mkdir(parents=True, exist_ok=True)
    where = {}
    for n, gpt in enumerate(gpts):
        write_disk(out / f"lun{n}.img", gpt)
        for name, span in partitions(gpt).items():
            where[name] = (n, span)
    for name, image in images.items():
        n, (first, last) = where[name]
        room = (last - first + 1) * SECTOR
        src = Path(image)
        with open(src, "rb") as f:
            sparse = f.read(4) == b"\x3a\xff\x26\xed"
        if sparse:
            raw = out / f"{name}.raw"
            subprocess.run(["simg2img", str(src), str(raw)], check=True)
            src = raw
        size = src.stat().st_size
        assert size <= room, f"{name}: {size} > {room}"
        # sparse: the zero blocks stay holes (the system image is mostly empty)
        subprocess.run(
            [
                "dd",
                f"if={src}",
                f"of={out / f'lun{n}.img'}",
                f"bs={SECTOR}",
                f"seek={first}",
                "conv=notrunc,sparse",
                "status=none",
            ],
            check=True,
        )
        if sparse:
            src.unlink()
        print(f"{name}: lun{n} sector {first}, {size} of {room} bytes")


if __name__ == "__main__":
    main()
