#!/usr/bin/env python3
"""Fullscreen interactive touch-test & status dashboard inside headless cage + foot.

Uses standard SGR mouse tracking (1000h + 1006h), so Wayland zwlr_virtual_pointer_v1
clicks/drags injected from the Android Auto head unit touchscreen immediately move the
crosshair and press the on-screen buttons.
"""

from __future__ import annotations

import datetime
import os
import re
import select
import shutil
import socket
import sys
import termios
import tty

THEMES = [
    ("CYAN", "\x1b[48;5;17m", "\x1b[38;5;51m", "\x1b[48;5;24m"),
    ("EMERALD", "\x1b[48;5;22m", "\x1b[38;5;84m", "\x1b[48;5;29m"),
    ("AMBER", "\x1b[48;5;52m", "\x1b[38;5;220m", "\x1b[48;5;130m"),
]

SGR_RE = re.compile(r"\x1b\[<(\d+);(\d+);(\d+)([Mm])")


def get_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("1.1.1.1", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "offline"


def main() -> int:
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    tty.setraw(fd)
    # Hide cursor, enable SGR mouse tracking + drag tracking
    sys.stdout.write("\x1b[?25l\x1b[?1000h\x1b[?1002h\x1b[?1006h")
    sys.stdout.flush()

    taps = 0
    theme_idx = 0
    last_x, last_y, last_ev = -1, -1, "none"
    buf = ""

    try:
        while True:
            cols, rows = shutil.get_terminal_size((80, 24))
            tname, bg, fg, btn_bg = THEMES[theme_idx]
            now = datetime.datetime.now().strftime("%H:%M:%S")
            host = socket.gethostname()
            ip = get_ip()

            out = [f"{bg}\x1b[2J\x1b[H{fg}"]
            title = " NIXPILOT ORIN NX — ANDROID AUTO CAGE DEMO "
            out.append(
                f"\x1b[2;{max(1, (cols - len(title)) // 2)}H\x1b[1m{title}\x1b[0m{bg}{fg}"
            )

            info = f"Host: {host}   IP: {ip}   Time: {now}   Theme: {tname}"
            out.append(f"\x1b[4;{max(1, (cols - len(info)) // 2)}H{info}")

            stat = f"Touch Count: {taps}   Last Touch Cell: ({last_x}, {last_y}) [{last_ev}]"
            out.append(f"\x1b[6;{max(1, (cols - len(stat)) // 2)}H{stat}")

            # Draw two large clickable buttons
            btn_row = max(9, rows // 2)
            b1_col = max(4, cols // 4 - 8)
            b2_col = max(24, (3 * cols) // 4 - 8)
            for dy in range(3):
                label1 = "  [ TAP COUNTER ]  " if dy == 1 else "                   "
                label2 = "  [ SWITCH COLOR ] " if dy == 1 else "                   "
                out.append(
                    f"\x1b[{btn_row + dy};{b1_col}H{btn_bg}\x1b[97;1m{label1}\x1b[0m{bg}{fg}"
                )
                out.append(
                    f"\x1b[{btn_row + dy};{b2_col}H{btn_bg}\x1b[97;1m{label2}\x1b[0m{bg}{fg}"
                )

            # Draw crosshair at last touch position
            if 1 <= last_x <= cols and 1 <= last_y <= rows:
                out.append(f"\x1b[{last_y};{last_x}H\x1b[41;97;1m+\x1b[0m{bg}{fg}")

            hint = (
                "Tap anywhere on the car touchscreen to test Wayland pointer injection"
            )
            out.append(f"\x1b[{rows - 1};{max(1, (cols - len(hint)) // 2)}H{hint}")
            sys.stdout.write("".join(out))
            sys.stdout.flush()

            rlist, _, _ = select.select([fd], [], [], 0.5)
            if not rlist:
                continue
            chunk = os.read(fd, 1024).decode(errors="ignore")
            if "\x03" in chunk:
                break
            buf += chunk
            for m in SGR_RE.finditer(buf):
                btn, cx, cy, kind = (
                    int(m.group(1)),
                    int(m.group(2)),
                    int(m.group(3)),
                    m.group(4),
                )
                last_x, last_y = cx, cy
                if kind == "M" and (btn & 32) == 0:
                    taps += 1
                    last_ev = "PRESS"
                    if btn_row <= cy <= btn_row + 2 and b2_col <= cx <= b2_col + 19:
                        theme_idx = (theme_idx + 1) % len(THEMES)
                elif kind == "m":
                    last_ev = "RELEASE"
                else:
                    last_ev = "DRAG"
            buf = ""
    finally:
        sys.stdout.write(
            "\x1b[?1006l\x1b[?1002l\x1b[?1000l\x1b[?25h\x1b[0m\x1b[2J\x1b[H"
        )
        sys.stdout.flush()
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
