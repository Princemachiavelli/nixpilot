"""Write an Android sparse image with only RAW and FILL chunks.

Usage: sparse.py <raw image> <sparse image>

openpilot's agnos.py writes a DONT_CARE chunk as no bytes and does not seek, so the image must not have one
(img2simg makes one for each hole of the input file). Block size 4096; the raw size must be a multiple of it.
"""

import struct
import sys

BLOCK = 4096
# chunks of at most this many blocks
MAX_BLOCKS = 4096


def chunks(f, blocks):
    # (type, blocks, data): FILL for blocks that repeat one 4-byte word, RAW for the others
    run_type, run_data, run = None, None, []
    for _ in range(blocks):
        b = f.read(BLOCK)
        if len(b) != BLOCK:
            raise OSError(f"short read: expected {BLOCK} bytes, got {len(b)}")
        word = b[:4]
        if b == word * (BLOCK // 4):
            t, d = 0xCAC2, word
        else:
            t, d = 0xCAC1, b
        if run_type is not None and (
            t != run_type or (t == 0xCAC2 and d != run_data) or len(run) == MAX_BLOCKS
        ):
            yield run_type, run
            run = []
        run_type, run_data = t, d
        run.append(d)
    if run:
        yield run_type, run


def main():
    src, dst = sys.argv[1], sys.argv[2]
    with open(src, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        assert size % BLOCK == 0, f"{src}: size {size} is not a multiple of {BLOCK}"
        blocks = size // BLOCK
        f.seek(0)
        # two passes: count the chunks, then write (the header has the count)
        n = sum(1 for _ in chunks(f, blocks))
        f.seek(0)
        with open(dst, "wb") as out:
            out.write(
                struct.pack("<IHHHHIIII", 0xED26FF3A, 1, 0, 28, 12, BLOCK, blocks, n, 0)
            )
            for t, run in chunks(f, blocks):
                if t == 0xCAC1:
                    data = b"".join(run)
                    out.write(struct.pack("<HHII", t, 0, len(run), 12 + len(data)))
                    out.write(data)
                else:
                    out.write(struct.pack("<HHII", t, 0, len(run), 12 + 4))
                    out.write(run[0])


if __name__ == "__main__":
    main()
