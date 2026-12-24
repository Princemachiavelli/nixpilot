#!/usr/bin/env python3
"""Build a Qualcomm SDM845 `splash` partition image (`DDPH` v1 + 24-bit BMP at 0x4000).

Verified against comma four (`mici`) `/dev/disk/by-partlabel/splash` (`/dev/sde42`):
- 0x0000..0x3FFF: Qualcomm Display Driver Persistent Header v1 (`b"DDPH\\x01"` + zero pad)
- 0x4000..      : Standard uncompressed 24-bit bottom-up Windows BMP
"""

from __future__ import annotations

import argparse
import io
import pathlib
import struct

from PIL import Image, ImageDraw, ImageFont

DDPH_HEADER_SIZE = 0x4000
DDPH_MAGIC = b"DDPH\x01"
SLOT_B_OFFSET = (
    0x84000  # LBA 132 (4 KiB UFS sectors): 512 KiB after slot A BMP at 0x4000
)
DEFAULT_PANEL_W = 236
DEFAULT_PANEL_H = 532
RAYLIB_SKYBLUE = (102, 191, 255)
RAYLIB_RED = (230, 41, 55)


def _render_panel_bmp(
    src_png: pathlib.Path,
    panel_w: int,
    panel_h: int,
    rotate: str,
    margin_frac: float,
    label: str | None = None,
    label_color: tuple[int, int, int] = RAYLIB_SKYBLUE,
    preview_png: pathlib.Path | None = None,
) -> bytes:
    """Render `src_png` (+ optional right-margin label) onto black and return 24bpp Windows BMP."""
    if rotate in ("90ccw", "90cw"):
        logical_w, logical_h = panel_h, panel_w
    else:
        logical_w, logical_h = panel_w, panel_h

    img = Image.open(src_png).convert("RGBA")
    bbox = img.getbbox()
    if bbox is not None:
        img = img.crop(bbox)

    avail_w = max(1, round(logical_w * (1.0 - 2.0 * margin_frac)))
    avail_h = max(1, round(logical_h * (1.0 - 2.0 * margin_frac)))
    scale = min(avail_w / img.width, avail_h / img.height)
    new_w = max(1, round(img.width * scale))
    new_h = max(1, round(img.height * scale))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    canvas = Image.new("RGB", (logical_w, logical_h), (0, 0, 0))
    off_x = (logical_w - new_w) // 2
    off_y = (logical_h - new_h) // 2
    canvas.paste(resized, (off_x, off_y), resized)

    if label:
        draw = ImageDraw.Draw(canvas)
        fs = 20
        pad = 14
        try:
            font = ImageFont.load_default(size=fs)
        except TypeError:
            font = ImageFont.load_default()
        tb = draw.textbbox((0, 0), label, font=font)
        tw = tb[2] - tb[0]
        # Place slot label on the pure-black right margin (zero overlap with centered logo)
        lx = logical_w - tw - pad - tb[0]
        ly = (logical_h // 2) - fs - 2 - tb[1]
        draw.text((lx, ly), label, font=font, fill=label_color)

    if preview_png is not None:
        canvas.save(preview_png)

    if rotate == "90ccw":
        panel = canvas.transpose(Image.Transpose.ROTATE_90)
    elif rotate == "90cw":
        panel = canvas.transpose(Image.Transpose.ROTATE_270)
    elif rotate == "180":
        panel = canvas.transpose(Image.Transpose.ROTATE_180)
    elif rotate == "none":
        panel = canvas
    else:
        raise ValueError(f"unsupported --rotate {rotate!r}")

    if panel.size != (panel_w, panel_h):
        raise ValueError(f"expected {(panel_w, panel_h)}, got {panel.size}")

    buf = io.BytesIO()
    panel.save(buf, format="BMP")
    bmp_bytes = bytearray(buf.getvalue())
    struct.pack_into("<III", bmp_bytes, 34, 0, 0, 0)
    bmp_bytes = bytes(bmp_bytes)

    if bmp_bytes[:2] != b"BM":
        raise ValueError(f"unexpected BMP magic: {bmp_bytes[:2]!r}")
    bf_size, _, bf_off = struct.unpack_from("<III", bmp_bytes, 2)
    bi_w, bi_h, _, bi_bpp, bi_comp = struct.unpack_from("<iiHHI", bmp_bytes, 18)
    if (bi_w, bi_h, bi_bpp, bi_comp) != (panel_w, panel_h, 24, 0):
        raise ValueError(f"unexpected BMP header: {(bi_w, bi_h, bi_bpp, bi_comp)}")
    if bf_size != len(bmp_bytes) or bf_off != 54:
        raise ValueError(
            f"unexpected BMP size/offset: bf_size={bf_size} len={len(bmp_bytes)} bf_off={bf_off}"
        )
    return bmp_bytes


def build_splash_img(
    src_png: pathlib.Path,
    out_img: pathlib.Path,
    panel_w: int = DEFAULT_PANEL_W,
    panel_h: int = DEFAULT_PANEL_H,
    rotate: str = "90ccw",
    margin_frac: float = 0.06,
    label_a: str | None = None,
    label_b: str | None = None,
    preview_png: pathlib.Path | None = None,
) -> tuple[int, int]:
    """Render `src_png` onto black, rotate into `panel_w x panel_h`, write DDPH+BMP(s)."""
    bmp_a = _render_panel_bmp(
        src_png,
        panel_w,
        panel_h,
        rotate,
        margin_frac,
        label=label_a,
        label_color=RAYLIB_SKYBLUE,
        preview_png=preview_png,
    )

    # DDPH v1 header (16 KiB) + Slot A BMP at 0x4000
    header = DDPH_MAGIC + b"\x00" * (DDPH_HEADER_SIZE - len(DDPH_MAGIC))
    raw = bytearray(header + bmp_a)
    if label_b is not None:
        if len(raw) > SLOT_B_OFFSET:
            raise ValueError(
                f"Slot A image ({len(raw)} bytes) exceeds SLOT_B_OFFSET ({SLOT_B_OFFSET})"
            )
        raw.extend(b"\x00" * (SLOT_B_OFFSET - len(raw)))
        bmp_b = _render_panel_bmp(
            src_png,
            panel_w,
            panel_h,
            rotate,
            margin_frac,
            label=label_b,
            label_color=RAYLIB_RED,
        )
        raw.extend(bmp_b)

    pad = (-len(raw)) % 4096
    raw.extend(b"\x00" * pad)

    out_img.parent.mkdir(parents=True, exist_ok=True)
    out_img.write_bytes(bytes(raw))
    return len(bmp_a), len(raw)


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Generate Qualcomm DDPH+BMP splash partition image"
    )
    ap.add_argument("src_png", type=pathlib.Path)
    ap.add_argument("out_img", type=pathlib.Path)
    ap.add_argument(
        "--width",
        type=int,
        default=DEFAULT_PANEL_W,
        help=f"BMP width <= panel width (default: {DEFAULT_PANEL_W} for mici 240px)",
    )
    ap.add_argument(
        "--height",
        type=int,
        default=DEFAULT_PANEL_H,
        help=f"BMP height <= panel height (default: {DEFAULT_PANEL_H} for mici 536px)",
    )
    ap.add_argument(
        "--rotate", choices=["90ccw", "90cw", "180", "none"], default="90ccw"
    )
    ap.add_argument(
        "--margin",
        type=float,
        default=0.06,
        help="Border margin fraction (default: 0.06)",
    )
    ap.add_argument(
        "--label-a",
        default=None,
        help="Optional right-margin label baked into slot A BMP at 0x4000 (e.g. 'NixOS  slot _a')",
    )
    ap.add_argument(
        "--label-b",
        default=None,
        help="Optional right-margin label baked into slot B BMP at 0x84000 (e.g. 'NixOS  slot _b')",
    )
    ap.add_argument(
        "--preview",
        type=pathlib.Path,
        default=None,
        help="Optional logical preview PNG path",
    )
    args = ap.parse_args()

    bmp_sz, total_sz = build_splash_img(
        args.src_png,
        args.out_img,
        panel_w=args.width,
        panel_h=args.height,
        rotate=args.rotate,
        margin_frac=args.margin,
        label_a=args.label_a,
        label_b=args.label_b,
        preview_png=args.preview,
    )
    print(
        f"wrote {args.out_img}: {args.width}x{args.height} 24bpp BMP ({bmp_sz} bytes), "
        f"total {total_sz} bytes ({total_sz / 1024:.1f} KiB)"
    )


if __name__ == "__main__":
    main()
