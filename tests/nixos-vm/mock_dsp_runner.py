#!/usr/bin/env python3
"""Protocol-accurate emulated SNPE V-ASM dsp_runner for NixOS VM end-to-end testing.

Implements the exact binary wire protocol of StarPilot's C++ `dsp_runner.cc` so the real
`nixpilot-vasm.service`, `DSPWorker`, `dsp.verify_runtime()`, sealed `memfd` DLC loading,
and compiled `libvasm_prep.so` run unmodified inside a QEMU/KVM VM without Hexagon silicon:
  - `--listener`: sleeps until SIGTERM, emulating `libcdsp_default_listener.so`
  - `<model_fd_path>`: verifies exact 3,113,721-byte `vasm.dlc` payload, reads the 256x3
    float32 normalization table from stdin, prints `147456 4 u8\n` on stdout, then reads
    consecutive (2, 128, 192, 3) uint8 NHWC batches and outputs (2, 2) float32 logits based
    on each crop's mean luminance (bright vehicle crop -> car logit, dark crop -> no-car).
"""

from __future__ import annotations

import math
import signal
import struct
import sys
import time
from pathlib import Path

EXPECTED_DLC_BYTES = 3_113_721
NORM_TABLE_BYTES = 256 * 3 * 4
BATCH_BYTES = 2 * 128 * 192 * 3
CROP_BYTES = 128 * 192 * 3
HANDSHAKE = b"147456 4 u8\n"


def _read_exact(stream, count: int) -> bytes | None:
    chunks = bytearray()
    while len(chunks) < count:
        chunk = stream.read(count - len(chunks))
        if not chunk:
            return None if not chunks else b""
        chunks.extend(chunk)
    return bytes(chunks)


def _crop_logits(crop: bytes) -> tuple[float, float]:
    # Bright painted vehicle inside the annotated window polygon -> high class-1 ("car") logit;
    # dark empty window -> high class-0 ("no car") logit.
    mean_luma = sum(crop) / len(crop)
    if mean_luma >= 40.0:
        return (-3.0, 4.0)
    return (4.0, -3.0)


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[1] == "--listener":
        stopping = False

        def _stop(_sig, _frame) -> None:
            nonlocal stopping
            stopping = True

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        while not stopping:
            time.sleep(0.1)
        return 0

    if len(argv) != 2:
        sys.stderr.write("usage: dsp_runner [--listener | model.dlc]\n")
        return 1

    model_bytes = Path(argv[1]).read_bytes()
    if len(model_bytes) != EXPECTED_DLC_BYTES:
        sys.stderr.write(f"invalid VASM model bytes: {len(model_bytes)}\n")
        return 1

    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer

    raw_table = _read_exact(stdin, NORM_TABLE_BYTES)
    if raw_table is None or len(raw_table) != NORM_TABLE_BYTES:
        sys.stderr.write("invalid normalization table\n")
        return 1
    table = struct.unpack("<768f", raw_table)
    if not all(math.isfinite(x) for x in table):
        sys.stderr.write("nonfinite normalization table\n")
        return 1

    stdout.write(HANDSHAKE)
    stdout.flush()

    while True:
        batch = _read_exact(stdin, BATCH_BYTES)
        if batch is None:
            return 0
        if len(batch) != BATCH_BYTES:
            return 1
        c0 = _crop_logits(batch[:CROP_BYTES])
        c1 = _crop_logits(batch[CROP_BYTES:])
        stdout.write(struct.pack("<4f", c0[0], c0[1], c1[0], c1[1]))
        stdout.flush()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
