#!/usr/bin/env python3
"""Unit tests for os/image/bootctl.py (GPT flags, boot-gate counter, auto-rollback, one-shot mode)."""

import json
import os
import struct
import subprocess
import sys
import tempfile
import uuid
import zlib
from pathlib import Path

BOOTCTL = (
    Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "bootctl.py"
)
SECTOR = 4096
ACTIVE = 1 << 50
PRIORITY = 3 << 48
RETRIES_MASK = 7 << 51
RETRIES_3 = 3 << 51
SUCCESS = 1 << 54
UNBOOTABLE = 1 << 55


def make_fake_gpt(path: Path, boot_a_flags: int, boot_b_flags: int) -> None:
    total_sectors = 64
    disk = bytearray(total_sectors * SECTOR)
    entry_size = 128
    entry_count = 128
    entries = bytearray(entry_size * entry_count)

    def add_part(
        idx: int, name: str, first_lba: int, last_lba: int, flags: int
    ) -> None:
        off = idx * entry_size
        entries[off : off + 16] = uuid.UUID(
            "20117f86-e985-4357-b9ee-374bc1d8487d"
        ).bytes_le
        entries[off + 16 : off + 32] = uuid.uuid4().bytes_le
        struct.pack_into("<QQQ", entries, off + 32, first_lba, last_lba, flags)
        encoded = name.encode("utf-16le")
        entries[off + 56 : off + 56 + len(encoded)] = encoded

    add_part(0, "boot_a", 10, 19, boot_a_flags)
    add_part(1, "boot_b", 20, 29, boot_b_flags)

    entries_crc = zlib.crc32(entries)
    array_blocks = len(entries) // SECTOR
    first_usable = 2 + array_blocks
    last_usable = total_sectors - 1 - array_blocks - 1

    def build_header(current: int, alternate: int, entries_lba: int) -> bytearray:
        hdr = bytearray(SECTOR)
        hdr[0:8] = b"EFI PART"
        struct.pack_into("<II", hdr, 8, 0x10000, 92)
        struct.pack_into(
            "<QQQQ", hdr, 24, current, alternate, first_usable, last_usable
        )
        hdr[56:72] = uuid.uuid4().bytes_le
        struct.pack_into(
            "<QIII", hdr, 72, entries_lba, entry_count, entry_size, entries_crc
        )
        struct.pack_into("<I", hdr, 16, zlib.crc32(hdr[:92]))
        return hdr

    primary_hdr = build_header(1, total_sectors - 1, 2)
    backup_entries_lba = total_sectors - 1 - array_blocks
    backup_hdr = build_header(total_sectors - 1, 1, backup_entries_lba)

    disk[1 * SECTOR : 2 * SECTOR] = primary_hdr
    disk[2 * SECTOR : (2 + array_blocks) * SECTOR] = entries
    disk[backup_entries_lba * SECTOR : (backup_entries_lba + array_blocks) * SECTOR] = (
        entries
    )
    disk[(total_sectors - 1) * SECTOR : total_sectors * SECTOR] = backup_hdr
    path.write_bytes(disk)


def read_boot_a_flags(disk_path: Path) -> tuple[int, int]:
    data = disk_path.read_bytes()
    total_sectors = len(data) // SECTOR
    primary_flags = struct.unpack_from("<Q", data, 2 * SECTOR + 48)[0]
    backup_entries_lba = total_sectors - 1 - (128 * 128 // SECTOR)
    backup_flags = struct.unpack_from("<Q", data, backup_entries_lba * SECTOR + 48)[0]
    return primary_flags, backup_flags


def make_toplevel(
    root: Path, name: str, kernel: str, camera: str, payload: bytes
) -> Path:
    tl = root / name
    tl.mkdir(parents=True)
    init_f = tl / "init"
    init_f.write_text("#!/bin/sh\n")
    boot_img = tl / f"{name}-boot.img"
    boot_img.write_bytes(payload)
    (tl / "nixpilot-boot.img").symlink_to(boot_img)
    (tl / "nixpilot-meta").write_text(
        f"kernel={kernel}\ncamera={camera}\ndevice=mici\nprofile={name}\nboot_img={boot_img}\n"
    )
    return tl


def run_bootctl(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(BOOTCTL), *args],
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        gpt_disk = tmp / "sde.img"
        boot_part = tmp / "boot_a.img"
        init_link = tmp / "sbin" / "init"
        trial_file = tmp / "etc" / "nixpilot-boot-trial"
        rollback_file = tmp / "etc" / "nixpilot-last-rollback"
        run_state_file = tmp / "run" / "nixpilot-trial-state"
        base_file = tmp / "etc" / "nixpilot-base-system"

        boot_49 = b"BOOT49" * 2048
        boot_73 = b"BOOT73" * 3072
        boot_part.write_bytes(b"\x00" * (64 * 1024))
        make_fake_gpt(
            gpt_disk, ACTIVE | PRIORITY | SUCCESS | RETRIES_3, (1 << 48) | SUCCESS
        )

        tl_base = make_toplevel(tmp, "base", "agnos", "spectra", boot_49)
        tl_pix = make_toplevel(
            tmp, "mainline-pix", "agnos-mainline", "camss-pix", boot_73
        )
        base_file.parent.mkdir(parents=True, exist_ok=True)
        base_file.write_text(str(tl_base))
        init_link.parent.mkdir(parents=True, exist_ok=True)
        init_link.symlink_to(tl_base / "init")

        env = {
            **os.environ,
            "NIXPILOT_SLOT": "a",
            "NIXPILOT_BOOT_PART": str(boot_part),
            "NIXPILOT_GPT_DISK": str(gpt_disk),
            "NIXPILOT_GPT_SECTOR_SIZE": str(SECTOR),
            "NIXPILOT_TRIAL_FILE": str(trial_file),
            "NIXPILOT_ROLLBACK_FILE": str(rollback_file),
            "NIXPILOT_RUN_STATE_FILE": str(run_state_file),
            "NIXPILOT_INIT_PATH": str(init_link),
            "NIXPILOT_BASE_SYSTEM_FILE": str(base_file),
            "NIXPILOT_NO_REBOOT": "1",
        }

        # 1. Persistent 2-try trial: arm -> 2 boots -> 3rd boot triggers automatic rollback to 4.9
        run_bootctl(env, "arm", str(tl_pix), str(tl_base), "--no-reboot")
        assert boot_part.read_bytes()[: len(boot_73)] == boot_73
        assert os.readlink(init_link) == f"{tl_pix}/init"
        p_flags, b_flags = read_boot_a_flags(gpt_disk)
        assert p_flags == b_flags
        assert not (p_flags & SUCCESS)
        assert ((p_flags & RETRIES_MASK) >> 51) == 3
        assert json.loads(trial_file.read_text())["tries_left"] == 2

        run_bootctl(env, "boot-gate")
        assert json.loads(trial_file.read_text())["tries_left"] == 1
        assert os.readlink(init_link) == f"{tl_pix}/init"

        run_bootctl(env, "boot-gate")
        assert json.loads(trial_file.read_text())["tries_left"] == 0
        assert os.readlink(init_link) == f"{tl_pix}/init"

        # Boot #3: exhausted -> automatic slot-local rollback!
        run_bootctl(env, "boot-gate")
        assert not trial_file.exists()
        assert boot_part.read_bytes()[: len(boot_49)] == boot_49
        assert os.readlink(init_link) == f"{tl_base}/init"
        p_flags, b_flags = read_boot_a_flags(gpt_disk)
        assert p_flags == b_flags and (p_flags & SUCCESS) and not (p_flags & UNBOOTABLE)
        rb = json.loads(rollback_file.read_text())
        assert rb["reason"] == "tries_exhausted"
        assert rb["restored_profile"] == "base"

        # 2. Healthy confirmation path: arm -> boot-gate -> confirm
        run_bootctl(env, "arm", str(tl_pix), str(tl_base), "--no-reboot")
        run_bootctl(env, "boot-gate")
        run_bootctl(env, "confirm")
        assert not trial_file.exists()
        assert boot_part.read_bytes()[: len(boot_73)] == boot_73
        assert os.readlink(init_link) == f"{tl_pix}/init"
        p_flags, b_flags = read_boot_a_flags(gpt_disk)
        assert p_flags == b_flags and (p_flags & SUCCESS)

        # 3. One-shot mode: arm --once -> boot-gate immediately restores 4.9 for next reboot
        run_bootctl(env, "arm", str(tl_pix), str(tl_base), "--once", "--no-reboot")
        assert boot_part.read_bytes()[: len(boot_73)] == boot_73
        assert os.readlink(init_link) == f"{tl_pix}/init"
        run_bootctl(env, "boot-gate")
        assert not trial_file.exists()
        assert boot_part.read_bytes()[: len(boot_49)] == boot_49
        assert os.readlink(init_link) == f"{tl_base}/init"
        p_flags, b_flags = read_boot_a_flags(gpt_disk)
        assert p_flags == b_flags and (p_flags & SUCCESS)
        assert "once" in run_state_file.read_text()

        # 4. Watchdog rollback on final try
        run_bootctl(
            env, "arm", str(tl_pix), str(tl_base), "--tries", "1", "--no-reboot"
        )
        run_bootctl(env, "boot-gate")
        assert json.loads(trial_file.read_text())["tries_left"] == 0
        run_bootctl(env, "watchdog", "--timeout", "0")
        assert not trial_file.exists()
        assert boot_part.read_bytes()[: len(boot_49)] == boot_49
        assert os.readlink(init_link) == f"{tl_base}/init"
        assert json.loads(rollback_file.read_text())["reason"] == "watchdog_timeout"

        print(
            "OK boot-rollback-test: trial rollback, confirm, once, and watchdog all passed"
        )


if __name__ == "__main__":
    main()
