#!/usr/bin/env python3
"""Patch Python daemon scripts with zero-dependency systemd sd_notify READY=1 + WATCHDOG=1.

Usage:
  patch_sd_notify.py <script1.py> [<script2.py> ...]

Expects each script to import `os` and have a `if __name__ == "__main__":` block containing
a top-level `  while True:` main loop (e.g. AGNOS brightnessd.py and power_monitor.py).
"""

import pathlib
import py_compile
import sys

HELPER = r'''
def _sd_notify(msg: bytes):
  import socket as _sock
  ns = os.getenv("NOTIFY_SOCKET")
  if not ns:
    return
  try:
    addr = ("\0" + ns[1:]) if ns.startswith("@") else ns
    with _sock.socket(_sock.AF_UNIX, _sock.SOCK_DGRAM) as s:
      s.sendto(msg, addr)
  except OSError:
    pass
'''

MARKER = 'if __name__ == "__main__":'


def main() -> None:
  if len(sys.argv) < 2:
    raise SystemExit(f"usage: {sys.argv[0]} <script.py> [...]")

  for path_str in sys.argv[1:]:
    p = pathlib.Path(path_str)
    src = p.read_text()
    assert MARKER in src, f"main guard not found in {p}"
    head, tail = src.split(MARKER, 1)
    assert "  while True:" in tail, f"main while True not found in {p}"
    tail = tail.replace(
        "  while True:",
        "  _sd_notify(b'READY=1')\n  while True:\n    _sd_notify(b'WATCHDOG=1')",
        1,
    )
    p.write_text(head + HELPER + "\n" + MARKER + tail)
    py_compile.compile(str(p), doraise=True)


if __name__ == "__main__":
  main()
