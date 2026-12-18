#!/usr/bin/env python3
"""Compute a content-addressed panda GITVERSION from firmware C/build inputs.

Hashes only the files that actually compile into the STM32H7 panda firmware:
  - panda/SConscript and panda/board/** (excluding board/obj/ and __pycache__/)
  - opendbc/**/*.h (excluding tests/ and __pycache__/, covering opendbc/safety/
    plus fork-specific safety headers like StarPilot's bluepilot_lateral/safety/)

By excluding patchset names, openpilot code, opendbc/car Python code, DBCs, and
safety unit tests, any build whose compiled panda C sources are unchanged yields
the exact same GITVERSION, binary, and RSA-1024 signature. Upstream pandad.py
still verifies the live STM32 flash signature via Panda.up_to_date() on every
boot and falls back to full DFU recovery on any mismatch, while avoiding
spurious STM32H7 NOR Flash erase/program cycles.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path


def _hash_files(root: Path, files: list[Path]) -> str:
    if not files:
        raise ValueError(f"no firmware input files found under {root}")
    h = hashlib.sha256()
    for path in sorted(files, key=lambda p: p.relative_to(root).as_posix()):
        rel = path.relative_to(root).as_posix().encode("utf-8")
        data = path.read_bytes()
        h.update(rel)
        h.update(b"\0")
        h.update(str(len(data)).encode("ascii"))
        h.update(b"\0")
        h.update(data)
    return h.hexdigest()


def _collect_panda_files(panda_dir: Path) -> list[Path]:
    files: list[Path] = []
    sconscript = panda_dir / "SConscript"
    if sconscript.is_file():
        files.append(sconscript)
    board_dir = panda_dir / "board"
    if not board_dir.is_dir():
        raise FileNotFoundError(f"missing panda board directory: {board_dir}")
    for path in board_dir.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(board_dir).parts
        if "obj" in rel_parts or "__pycache__" in rel_parts:
            continue
        files.append(path)
    return files


def _collect_safety_files(opendbc_dir: Path) -> list[Path]:
    pkg_dir = opendbc_dir / "opendbc"
    if not pkg_dir.is_dir():
        raise FileNotFoundError(f"missing opendbc directory: {pkg_dir}")
    files: list[Path] = []
    for path in pkg_dir.rglob("*.h"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(pkg_dir).parts
        if "tests" in rel_parts or "__pycache__" in rel_parts:
            continue
        files.append(path)
    return files


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"usage: {argv[0]} <panda-dir> <opendbc-dir>", file=sys.stderr)
        return 2
    panda_dir = Path(argv[1]).resolve()
    opendbc_dir = Path(argv[2]).resolve()

    panda_hash = _hash_files(panda_dir, _collect_panda_files(panda_dir))
    safety_hash = _hash_files(opendbc_dir, _collect_safety_files(opendbc_dir))
    print(f"p{panda_hash[:8]}-s{safety_hash[:8]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
