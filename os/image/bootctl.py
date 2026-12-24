#!/usr/bin/env python3
"""NixOS cross-kernel boot counter & two-layer rollback manager for comma devices.

Layer 1 (pre-/sbin/init): clears GPT SUCCESS and sets RETRIES=3 on active boot_<slot>
when flashing a new kernel, so Qualcomm ABL falls back to the inactive A/B slot if the
kernel panics early.

Layer 2 (slot-local NixOS rollback): `boot-gate` runs in `boot.postBootCommands` before
systemd starts:
  - mode=once  : restores the previous known-good boot.img + /sbin/init + GPT SUCCESS
                 immediately while letting the new kernel (already in RAM) run once.
  - mode=trial : decrements tries_left (2 -> 1 -> 0); when exhausted (0), restores the
                 previous known-good boot.img + /sbin/init + GPT SUCCESS and reboots
                 slot _a directly back to the previous kernel.
"""

import argparse
import ctypes
import fcntl
import hashlib
import json
import os
import struct
import subprocess
import sys
import time
import zlib
from contextlib import ExitStack
from pathlib import Path

PRIORITY = 3 << 48
ACTIVE = 1 << 50
RETRIES_MASK = 7 << 51
RETRIES_3 = 3 << 51
SUCCESS = 1 << 54
UNBOOTABLE = 1 << 55
LINUX_REBOOT_CMD_RESTART = 0x01234567

TRIAL_FILE = Path(os.environ.get("NIXPILOT_TRIAL_FILE", "/etc/nixpilot-boot-trial"))
ROLLBACK_FILE = Path(
    os.environ.get("NIXPILOT_ROLLBACK_FILE", "/etc/nixpilot-last-rollback")
)
RUN_STATE_FILE = Path(
    os.environ.get("NIXPILOT_RUN_STATE_FILE", "/run/nixpilot-trial-state")
)
INIT_PATH = Path(os.environ.get("NIXPILOT_INIT_PATH", "/sbin/init"))
BASE_SYSTEM_FILE = Path(
    os.environ.get("NIXPILOT_BASE_SYSTEM_FILE", "/etc/nixpilot-base-system")
)
CMDLINE_FILE = Path(os.environ.get("NIXPILOT_CMDLINE_FILE", "/proc/cmdline"))
SYS_BLOCK_DIR = Path(os.environ.get("NIXPILOT_SYS_BLOCK_DIR", "/sys/class/block"))
DEV_DIR = Path(os.environ.get("NIXPILOT_DEV_DIR", "/dev"))
SYSTEMCTL_BIN = os.environ.get("NIXPILOT_SYSTEMCTL", "systemctl")
REBOOT_BIN = os.environ.get("NIXPILOT_REBOOT", "reboot")
LIBC_PATH = os.environ.get("NIXPILOT_LIBC", "libc.so.6")


def log(msg: str) -> None:
    line = f"nixpilot-bootctl: {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open("/dev/kmsg", "w") as f:
            f.write(f"<6>{line}\n")
    except OSError:
        pass


def read_kv_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for raw in path.read_text().splitlines():
            if "=" in raw:
                k, v = raw.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    with open(tmp, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    try:
        dfd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def atomic_symlink(target: str, link_path: Path) -> None:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = link_path.with_name(f".{link_path.name}.tmp.{os.getpid()}")
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    os.symlink(target, tmp)
    os.replace(tmp, link_path)
    try:
        dfd = os.open(link_path.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def get_boot_slot() -> str | None:
    env_slot = os.environ.get("NIXPILOT_SLOT")
    if env_slot in ("a", "b"):
        return env_slot
    try:
        for tok in CMDLINE_FILE.read_text().split():
            if tok in ("androidboot.slot_suffix=_a", "androidboot.slot_suffix=_b"):
                return tok[-1]
    except OSError:
        pass
    return None


def find_boot_devices(slot: str) -> tuple[Path, Path]:
    env_part = os.environ.get("NIXPILOT_BOOT_PART")
    env_disk = os.environ.get("NIXPILOT_GPT_DISK")
    if env_part and env_disk:
        return Path(env_part), Path(env_disk)
    want = f"boot_{slot}"
    if SYS_BLOCK_DIR.is_dir():
        for entry in sorted(SYS_BLOCK_DIR.iterdir()):
            uevent = entry / "uevent"
            if not uevent.is_file():
                continue
            kv = read_kv_file(uevent)
            if kv.get("PARTNAME") == want:
                part_dev = DEV_DIR / entry.name
                real = entry.resolve()
                parent_name = real.parent.name
                disk_dev = DEV_DIR / parent_name
                if part_dev.exists() and disk_dev.exists():
                    return part_dev, disk_dev
    by_label = DEV_DIR / "disk" / "by-partlabel" / want
    if by_label.exists():
        part_real = by_label.resolve()
        disk_name = part_real.name.rstrip("0123456789")
        if disk_name.endswith("p") and len(disk_name) > 1 and disk_name[-2].isdigit():
            disk_name = disk_name[:-1]
        return part_real, DEV_DIR / disk_name
    raise RuntimeError(f"could not locate block device for partition {want}")


class GPT:
    def __init__(
        self,
        stack: ExitStack,
        path: Path,
        writable: bool = False,
        sector_size: int | None = None,
    ):
        self.f = stack.enter_context(
            open(path, "r+b" if writable else "rb", buffering=0)  # noqa: SIM115
        )
        fcntl.flock(self.f, fcntl.LOCK_EX if writable else fcntl.LOCK_SH)
        st = os.fstat(self.f.fileno())
        if sector_size is None:
            try:
                sector_size = struct.unpack("I", fcntl.ioctl(self.f, 0x1268, bytes(4)))[
                    0
                ]
                size = struct.unpack("Q", fcntl.ioctl(self.f, 0x80081272, bytes(8)))[0]
            except OSError:
                sector_size = int(os.environ.get("NIXPILOT_GPT_SECTOR_SIZE", "4096"))
                size = st.st_size
        else:
            size = st.st_size
        self.sector = sector_size
        if sector_size not in (512, 4096) or size % sector_size:
            raise ValueError(f"{path}: invalid disk geometry")
        self.last = size // sector_size - 1
        self.headers: dict[int, bytearray] = {}
        arrays: dict[int, bytes] = {}
        for lba in (1, self.last):
            try:
                header, entries = self.read_table(lba)
                self.headers[lba] = header
                if entries is not None:
                    arrays[lba] = entries
            except ValueError:
                pass
        if not arrays:
            raise ValueError(f"{path}: neither GPT copy is valid")
        source = 1 if 1 in arrays else self.last
        template = self.headers[source]
        other = self.last if source == 1 else 1
        if other in self.headers and (
            self.headers[other][40:72] != template[40:72]
            or self.headers[other][80:88] != template[80:88]
        ):
            del self.headers[other]
            arrays.pop(other, None)
        self.valid_copies = set(arrays)
        self.arrays = arrays
        self.entries = bytearray(arrays[source])
        self.entry_size = struct.unpack_from("<I", template, 84)[0]
        for lba in (1, self.last):
            if lba not in self.headers:
                header = bytearray(template)
                blocks = (
                    max(len(self.entries), 16 * 1024) + self.sector - 1
                ) // self.sector
                struct.pack_into("<QQ", header, 24, lba, self.last if lba == 1 else 1)
                struct.pack_into(
                    "<Q", header, 72, 2 if lba == 1 else self.last - blocks
                )
                self.validate_geometry(header, lba)
                self.headers[lba] = header
        self.partitions: dict[str, int] = {}
        for offset in range(0, len(self.entries), self.entry_size):
            entry = self.entries[offset : offset + self.entry_size]
            if entry[:16] == bytes(16):
                continue
            name = entry[56:128].decode("utf-16le").split("\0", 1)[0]
            self.partitions[name] = offset

    def validate_geometry(self, header: bytearray, lba: int) -> None:
        current, alternate, first, last = struct.unpack_from("<QQQQ", header, 24)
        start, count, size = struct.unpack_from("<QII", header, 72)
        length = count * size
        end = start + (length + self.sector - 1) // self.sector
        valid_array = (
            2 <= start < end <= first if lba == 1 else last < start < end <= self.last
        )
        if (
            current != lba
            or alternate != (self.last if lba == 1 else 1)
            or not 2 < first <= last < self.last
            or not valid_array
            or size < 128
            or size % 128
            or not 0 < length <= 16 * 1024 * 1024
        ):
            raise ValueError("invalid GPT geometry")

    def read_table(self, lba: int) -> tuple[bytearray, bytes | None]:
        header = bytearray(os.pread(self.f.fileno(), self.sector, lba * self.sector))
        if len(header) != self.sector or header[:8] != b"EFI PART":
            raise ValueError("invalid GPT signature")
        revision, size, crc = struct.unpack_from("<III", header, 8)
        if revision != 0x10000 or not 92 <= size <= self.sector:
            raise ValueError("invalid GPT header size/revision")
        struct.pack_into("<I", header, 16, 0)
        if zlib.crc32(header[:size]) != crc:
            raise ValueError("invalid GPT header CRC")
        self.validate_geometry(header, lba)
        start, count, entry_size, crc = struct.unpack_from("<QIII", header, 72)
        entries = os.pread(self.f.fileno(), count * entry_size, start * self.sector)
        return header, entries if len(entries) == count * entry_size and zlib.crc32(
            entries
        ) == crc else None

    def get_flags(self, name: str) -> int:
        return struct.unpack_from("<Q", self.entries, self.partitions[name] + 48)[0]

    def update(self, name: str, clear: int = 0, set_bits: int = 0) -> None:
        offset = self.partitions[name]
        flags = struct.unpack_from("<Q", self.entries, offset + 48)[0]
        struct.pack_into("<Q", self.entries, offset + 48, (flags & ~clear) | set_bits)

    def write_copy(self, lba: int) -> None:
        header = bytearray(self.headers[lba])
        struct.pack_into("<I", header, 88, zlib.crc32(self.entries))
        struct.pack_into("<I", header, 16, 0)
        struct.pack_into(
            "<I",
            header,
            16,
            zlib.crc32(header[: struct.unpack_from("<I", header, 12)[0]]),
        )
        start = struct.unpack_from("<Q", header, 72)[0]
        for data, offset in (
            (self.entries, start * self.sector),
            (header, lba * self.sector),
        ):
            if os.pwrite(self.f.fileno(), data, offset) != len(data):
                raise OSError("short GPT write")
            os.fsync(self.f.fileno())
        _, entries = self.read_table(lba)
        if entries != self.entries:
            raise OSError("GPT write verification failed")

    def write(self) -> None:
        if self.valid_copies == {1, self.last} and all(
            a == self.entries for a in self.arrays.values()
        ):
            return
        order = (1, self.last) if 1 not in self.valid_copies else (self.last, 1)
        for lba in order:
            self.write_copy(lba)
            self.valid_copies.add(lba)


def set_gpt_boot_flags(disk_dev: Path, slot: str, *, success: bool) -> None:
    part_name = f"boot_{slot}"
    with ExitStack() as stack:
        gpt = GPT(stack, disk_dev, writable=True)
        if part_name not in gpt.partitions:
            raise ValueError(f"{disk_dev}: missing partition {part_name}")
        if success:
            gpt.update(
                part_name, clear=UNBOOTABLE | RETRIES_MASK, set_bits=SUCCESS | RETRIES_3
            )
        else:
            gpt.update(
                part_name, clear=SUCCESS | UNBOOTABLE | RETRIES_MASK, set_bits=RETRIES_3
            )
        gpt.write()


def partition_size(part_dev: Path) -> int:
    with open(part_dev, "rb", buffering=0) as f:
        try:
            return struct.unpack("Q", fcntl.ioctl(f, 0x80081272, bytes(8)))[0]
        except OSError:
            return os.fstat(f.fileno()).st_size


def flash_and_verify(boot_img: Path, part_dev: Path) -> str:
    src = boot_img.resolve()
    if not src.is_file():
        raise FileNotFoundError(f"boot image not found: {src}")
    img_size = src.stat().st_size
    if img_size <= 0:
        raise ValueError(f"boot image is empty: {src}")
    part_sz = partition_size(part_dev)
    if img_size > part_sz:
        raise ValueError(
            f"boot image ({img_size} bytes) exceeds partition {part_dev} ({part_sz} bytes)"
        )

    src_hash = hashlib.sha256()
    with open(src, "rb") as fin, open(part_dev, "r+b", buffering=0) as fout:
        offset = 0
        while True:
            chunk = fin.read(1024 * 1024)
            if not chunk:
                break
            src_hash.update(chunk)
            written = os.pwrite(fout.fileno(), chunk, offset)
            if written != len(chunk):
                raise OSError(f"short write to {part_dev} at offset {offset}")
            offset += written
        os.fsync(fout.fileno())

    verify_hash = hashlib.sha256()
    with open(part_dev, "rb", buffering=0) as fver:
        remaining = img_size
        offset = 0
        while remaining > 0:
            n = min(1024 * 1024, remaining)
            chunk = os.pread(fver.fileno(), n, offset)
            if len(chunk) != n:
                raise OSError(f"short readback from {part_dev} at offset {offset}")
            verify_hash.update(chunk)
            offset += n
            remaining -= n

    expected = src_hash.hexdigest()
    actual = verify_hash.hexdigest()
    if expected != actual:
        raise OSError(
            f"SHA-256 verification failed on {part_dev}: expected {expected}, got {actual}"
        )
    return expected


def trigger_reboot(*, immediate: bool = False) -> None:
    os.sync()
    if os.environ.get("NIXPILOT_NO_REBOOT") == "1":
        log("NIXPILOT_NO_REBOOT=1 set; skipping reboot")
        return
    if not immediate:
        rc = subprocess.run(
            [SYSTEMCTL_BIN, "--no-block", "reboot"], check=False
        ).returncode
        if rc == 0:
            return
    try:
        libc = ctypes.CDLL(LIBC_PATH)
        libc.reboot(LINUX_REBOOT_CMD_RESTART)
    except OSError as e:
        log(f"libc.reboot failed ({e}); falling back to {REBOOT_BIN}")
    subprocess.run([REBOOT_BIN, "-f"], check=False)


def do_restore(trial: dict, *, reason: str, immediate: bool, do_reboot: bool) -> None:
    slot = get_boot_slot()
    if slot is None:
        log("no androidboot.slot_suffix; skipping hardware rollback")
        return
    part_dev, disk_dev = find_boot_devices(slot)
    fallback_toplevel = Path(trial["fallback_toplevel"])
    fallback_boot = Path(trial["fallback_boot_img"])
    fallback_profile = trial.get("fallback_profile", "base")

    log(
        f"restoring {fallback_profile} ({fallback_boot}) -> {part_dev} (reason={reason})"
    )
    digest = flash_and_verify(fallback_boot, part_dev)
    atomic_symlink(f"{fallback_toplevel}/init", INIT_PATH)
    set_gpt_boot_flags(disk_dev, slot, success=True)
    record = {
        "timestamp": int(time.time()),
        "reason": reason,
        "slot": f"_{slot}",
        "restored_profile": fallback_profile,
        "restored_toplevel": str(fallback_toplevel),
        "restored_boot_sha256": digest,
        "failed_profile": trial.get("target_profile", "unknown"),
        "failed_toplevel": trial.get("target_toplevel", "unknown"),
    }
    atomic_write_text(ROLLBACK_FILE, json.dumps(record, indent=2) + "\n")
    try:
        TRIAL_FILE.unlink()
    except FileNotFoundError:
        pass
    os.sync()
    log(f"rollback prepared -> {fallback_profile} ({digest[:12]})")
    if do_reboot:
        trigger_reboot(immediate=immediate)


def cmd_boot_gate(_args: argparse.Namespace) -> int:
    if not TRIAL_FILE.is_file():
        return 0
    slot = get_boot_slot()
    if slot is None:
        return 0
    try:
        trial = json.loads(TRIAL_FILE.read_text())
    except (OSError, json.JSONDecodeError, ValueError) as e:
        log(f"corrupt {TRIAL_FILE} ({e}); leaving untouched")
        return 0

    mode = trial.get("mode", "trial")
    if mode == "once":
        part_dev, disk_dev = find_boot_devices(slot)
        fallback_toplevel = Path(trial["fallback_toplevel"])
        fallback_boot = Path(trial["fallback_boot_img"])
        fallback_profile = trial.get("fallback_profile", "base")
        log(
            f"one-shot boot active: restoring {fallback_profile} to {part_dev} + {INIT_PATH} for next reboot"
        )
        flash_and_verify(fallback_boot, part_dev)
        atomic_symlink(f"{fallback_toplevel}/init", INIT_PATH)
        set_gpt_boot_flags(disk_dev, slot, success=True)
        atomic_write_text(RUN_STATE_FILE, f"once (next reboot -> {fallback_profile})\n")
        try:
            TRIAL_FILE.unlink()
        except FileNotFoundError:
            pass
        os.sync()
        return 0

    tries_left = int(trial.get("tries_left", 0))
    if tries_left <= 0:
        do_restore(trial, reason="tries_exhausted", immediate=True, do_reboot=True)
        return 0

    trial["tries_left"] = tries_left - 1
    atomic_write_text(TRIAL_FILE, json.dumps(trial, indent=2) + "\n")
    atomic_write_text(
        RUN_STATE_FILE,
        f"trial ({trial['tries_left']} retries left before rollback -> {trial.get('fallback_profile', 'base')})\n",
    )
    log(
        f"trial boot started for {trial.get('target_profile', '?')} (tries_left={trial['tries_left']})"
    )
    return 0


def cmd_arm(args: argparse.Namespace) -> int:
    slot = get_boot_slot()
    if slot is None:
        print(
            "error: cannot arm cross-kernel boot without androidboot.slot_suffix (not comma hardware)",
            file=sys.stderr,
        )
        return 1

    target = Path(args.target).resolve()
    fallback = Path(args.fallback).resolve()
    tmeta = read_kv_file(target / "nixpilot-meta")
    fmeta = read_kv_file(fallback / "nixpilot-meta")
    tboot = Path(tmeta.get("boot_img", str(target / "nixpilot-boot.img"))).resolve()
    fboot = Path(fmeta.get("boot_img", str(fallback / "nixpilot-boot.img"))).resolve()
    if not tboot.is_file():
        print(f"error: target boot image missing: {tboot}", file=sys.stderr)
        return 1
    if not fboot.is_file():
        print(f"error: fallback boot image missing: {fboot}", file=sys.stderr)
        return 1

    part_dev, disk_dev = find_boot_devices(slot)
    mode = "once" if args.once else "trial"
    tries = 1 if args.once else args.tries
    trial = {
        "mode": mode,
        "tries_left": tries,
        "slot": f"_{slot}",
        "armed_at": int(time.time()),
        "target_toplevel": str(target),
        "target_boot_img": str(tboot),
        "target_profile": tmeta.get("profile", target.name),
        "target_kernel": tmeta.get("kernel", "unknown"),
        "fallback_toplevel": str(fallback),
        "fallback_boot_img": str(fboot),
        "fallback_profile": fmeta.get("profile", "base"),
        "fallback_kernel": fmeta.get("kernel", "unknown"),
    }

    atomic_write_text(TRIAL_FILE, json.dumps(trial, indent=2) + "\n")
    try:
        log(
            f"flashing {tboot} -> {part_dev} for profile {trial['target_profile']} ({mode}, tries={tries})"
        )
        # Clear GPT SUCCESS before flashing so a mid-write 12V drop still allows ABL retry fallback.
        set_gpt_boot_flags(disk_dev, slot, success=False)
        digest = flash_and_verify(tboot, part_dev)
        atomic_symlink(f"{target}/init", INIT_PATH)
        os.sync()
    except (OSError, ValueError, RuntimeError) as e:
        log(f"arm failed ({e}); restoring fallback {fboot} -> {part_dev}")
        try:
            flash_and_verify(fboot, part_dev)
            atomic_symlink(f"{fallback}/init", INIT_PATH)
            set_gpt_boot_flags(disk_dev, slot, success=True)
        except (OSError, ValueError, RuntimeError) as re_err:
            log(f"CRITICAL: fallback restore also failed: {re_err}")
        try:
            TRIAL_FILE.unlink()
        except FileNotFoundError:
            pass
        os.sync()
        return 1

    print(
        f"armed {trial['target_profile']} ({trial['target_kernel']}, sha256={digest[:12]}) on boot_{slot} "
        f"[mode={mode}, nix_tries={tries}, abl_retries=3]"
    )
    if not args.no_reboot:
        trigger_reboot(immediate=False)
    return 0


def cmd_confirm(_args: argparse.Namespace) -> int:
    slot = get_boot_slot()
    # Mark GPT SUCCESS before clearing TRIAL_FILE so a GPT write failure cannot leave a silent
    # unconfirmed slot after the watchdog exits.
    if slot is not None:
        _, disk_dev = find_boot_devices(slot)
        set_gpt_boot_flags(disk_dev, slot, success=True)
        log(f"marked boot_{slot} GPT SUCCESS")
    if TRIAL_FILE.is_file():
        try:
            TRIAL_FILE.unlink()
        except FileNotFoundError:
            pass
        atomic_write_text(RUN_STATE_FILE, "confirmed\n")
        os.sync()
        log("confirmed active NixOS boot trial")
    return 0


def cmd_rollback(args: argparse.Namespace) -> int:
    if TRIAL_FILE.is_file():
        trial = json.loads(TRIAL_FILE.read_text())
    else:
        if not BASE_SYSTEM_FILE.is_file():
            print(
                "error: no active trial and /etc/nixpilot-base-system missing",
                file=sys.stderr,
            )
            return 1
        base = Path(BASE_SYSTEM_FILE.read_text().strip()).resolve()
        bmeta = read_kv_file(base / "nixpilot-meta")
        trial = {
            "fallback_toplevel": str(base),
            "fallback_boot_img": bmeta.get("boot_img", str(base / "nixpilot-boot.img")),
            "fallback_profile": bmeta.get("profile", "base"),
            "target_profile": read_kv_file(Path("/BUILD")).get("profile", "unknown"),
            "target_toplevel": str(Path("/run/current-system").resolve()),
        }
    do_restore(trial, reason=args.reason, immediate=False, do_reboot=not args.no_reboot)
    return 0


def cmd_watchdog(args: argparse.Namespace) -> int:
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        if not TRIAL_FILE.is_file():
            log("trial confirmed before watchdog deadline")
            return 0
        time.sleep(5)
    if not TRIAL_FILE.is_file():
        return 0
    try:
        trial = json.loads(TRIAL_FILE.read_text())
    except (OSError, json.JSONDecodeError) as e:
        log(f"corrupt trial file in watchdog ({e}); skipping rollback")
        return 1
    tries_left = int(trial.get("tries_left", 0))
    if tries_left <= 0:
        log(
            f"trial unconfirmed after {args.timeout}s with 0 tries left; rolling back to {trial.get('fallback_profile')}"
        )
        do_restore(trial, reason="watchdog_timeout", immediate=False, do_reboot=True)
    else:
        log(
            f"trial unconfirmed after {args.timeout}s ({tries_left} tries left); rebooting to retry"
        )
        trigger_reboot(immediate=False)
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    slot = get_boot_slot()
    print(f"kernel_uname={os.uname().release}")
    if slot is not None:
        try:
            part_dev, disk_dev = find_boot_devices(slot)
            with ExitStack() as stack:
                gpt = GPT(stack, disk_dev, writable=False)
                flags = gpt.get_flags(f"boot_{slot}")
                succ = bool(flags & SUCCESS)
                tries = (flags & RETRIES_MASK) >> 51
                print(
                    f"slot=_{slot} part={part_dev} gpt_success={int(succ)} gpt_retries={tries}"
                )
        except (OSError, ValueError, KeyError, RuntimeError) as e:
            print(f"slot=_{slot} (gpt read error: {e})")
    else:
        print("slot=none (non-ABL / VM)")
    if TRIAL_FILE.is_file():
        print(f"trial={TRIAL_FILE.read_text().strip()}")
    elif RUN_STATE_FILE.is_file():
        print(f"trial_state={RUN_STATE_FILE.read_text().strip()}")
    else:
        print("trial_state=none")
    if ROLLBACK_FILE.is_file():
        print(f"last_rollback={ROLLBACK_FILE.read_text().strip()}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="NixOS cross-kernel boot counter & rollback manager"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("boot-gate").set_defaults(func=cmd_boot_gate)

    p_arm = sub.add_parser("arm")
    p_arm.add_argument("target")
    p_arm.add_argument("fallback")
    p_arm.add_argument("--once", action="store_true")
    p_arm.add_argument("--tries", type=int, default=2)
    p_arm.add_argument("--no-reboot", action="store_true")
    p_arm.set_defaults(func=cmd_arm)

    sub.add_parser("confirm").set_defaults(func=cmd_confirm)

    p_rb = sub.add_parser("rollback")
    p_rb.add_argument("--reason", default="manual")
    p_rb.add_argument("--no-reboot", action="store_true")
    p_rb.set_defaults(func=cmd_rollback)

    p_wd = sub.add_parser("watchdog")
    p_wd.add_argument("--timeout", type=int, default=210)
    p_wd.set_defaults(func=cmd_watchdog)

    sub.add_parser("status").set_defaults(func=cmd_status)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
