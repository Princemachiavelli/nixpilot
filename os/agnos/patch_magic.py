#!/usr/bin/env python3
"""Patch AGNOS magic.py for NixOS boot splash labeling and optional systemd sd_notify/watchdog.

Usage:
  patch_magic.py <path/to/magic.py> [--notify]

Changes:
- Always: adds `_nixpilot_boot_label()` to `show_background()` so the boot splash displays
  `NixOS  slot _a (ok)` (or `_b`, or `(tries:N)` before boot confirmation).
- With `--notify` (mainline): emits `READY=1` once the DRM socket is listening and throttled
  `WATCHDOG=1` every 10 s from the accept loop (zero external dependencies).
"""

import argparse
import pathlib
import py_compile

OLD_SHOW_BACKGROUND = """\
def show_background(tex, pos):
  rl.begin_drawing()
  rl.draw_texture(tex, int(pos.x), int(pos.y), rl.WHITE)
  rl.end_drawing()
  power_screen()"""

NEW_SHOW_BACKGROUND = r'''def _nixpilot_shutdown_mode():
  import subprocess
  for cmd in ("/run/current-system/sw/bin/systemctl", "systemctl"):
    try:
      out = subprocess.check_output(
        [cmd, "list-jobs", "--no-legend"],
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=0.3,
      )
      if "kexec.target" in out:
        return "Kexec..."
      if "reboot.target" in out:
        return "Restarting..."
      if "poweroff.target" in out or "halt.target" in out:
        return "Shutting down..."
      return None
    except Exception:
      continue
  return None

def _nixpilot_slot_info():
  slot = "?"
  try:
    for tok in open("/proc/cmdline").read().split():
      if tok.startswith("androidboot.slot_suffix="):
        slot = tok.split("=", 1)[1]
        break
  except Exception:
    pass
  status = ""
  try:
    import fcntl
    with open("/dev/sde", "rb", buffering=0) as f:
      sec = struct.unpack("I", fcntl.ioctl(f, 0x1268, bytes(4)))[0]
      hdr = os.pread(f.fileno(), sec, sec)
      if hdr[:8] == b"EFI PART":
        start, count, esize = struct.unpack_from("<QII", hdr, 72)
        entries = os.pread(f.fileno(), count * esize, start * sec)
        want = f"boot{slot}"
        for off in range(0, len(entries), esize):
          e = entries[off:off + esize]
          if e[:16] == bytes(16):
            continue
          name = e[56:128].decode("utf-16le", errors="ignore").split("\0", 1)[0]
          if name == want:
            flags = struct.unpack_from("<Q", e, 48)[0]
            if flags & (1 << 54):
              status = "(ok)"
            else:
              tries = (flags >> 51) & 0x7
              status = f"(tries:{tries})"
            break
  except Exception:
    pass
  return slot, status

def show_background(tex, pos, shutdown_check=False):
  rl.begin_drawing()
  rl.clear_background(rl.BLACK)
  rl.draw_texture(tex, int(pos.x), int(pos.y), rl.WHITE)
  try:
    w, h = rl.get_screen_width(), rl.get_screen_height()
    slot, status = _nixpilot_slot_info()
    color = rl.RED if slot == "_b" else rl.SKYBLUE
    fs = 20
    pad = 14
    # Right side (pure black margin beside logo): slot name on line 1, status on line 2
    slot_txt = f"slot {slot}"
    stw = rl.measure_text(slot_txt, fs)
    y1 = (h // 2) - fs - 2
    rl.draw_text(slot_txt, w - stw - pad, y1, fs, color)
    if status:
      ttw = rl.measure_text(status, fs)
      rl.draw_text(status, w - ttw - pad, (h // 2) + 4, fs, color)
    # Left side (pure black margin beside logo): shutdown / restart / kexec state
    if shutdown_check:
      mode = _nixpilot_shutdown_mode()
      if mode:
        rl.draw_text(mode, pad, (h - fs) // 2, fs, rl.RAYWHITE)
  except Exception:
    pass
  rl.end_drawing()
  power_screen()'''

OLD_LISTEN = "  server.listen(1)"
NEW_LISTEN = r"""  server.listen(1)
  def _sd_notify(msg):
    ns = os.getenv('NOTIFY_SOCKET')
    if not ns:
      return
    try:
      addr = ('\0' + ns[1:]) if ns.startswith('@') else ns
      with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.sendto(msg, addr)
    except OSError:
      pass
  _sd_notify(b'READY=1')
  _last_wd = time.monotonic()"""

OLD_ACCEPT_LOOP = "  while True:\n    dead = [t for t in list(clients) if not t.is_alive()]"
NEW_ACCEPT_LOOP = (
    "  while True:\n"
    "    if time.monotonic() - _last_wd >= 10.0:\n"
    "      _sd_notify(b'WATCHDOG=1')\n"
    "      _last_wd = time.monotonic()\n"
    "    dead = [t for t in list(clients) if not t.is_alive()]"
)

OLD_REDRAW = "      show_background(tex, pos)"
NEW_REDRAW = "      show_background(tex, pos, shutdown_check=True)"

OLD_HANDOFF = '    client.sendmsg([b"x"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array("i", [drm_master_dup]).tobytes())])'
NEW_HANDOFF = (
    '    client.sendmsg([b"x"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array("i", [drm_master_dup]).tobytes())])\n'
    '    print("DRM handoff to client", flush=True)'
)


def main() -> None:
  ap = argparse.ArgumentParser()
  ap.add_argument("path", type=pathlib.Path)
  ap.add_argument("--notify", action="store_true", help="Add sd_notify READY=1 and WATCHDOG=1")
  args = ap.parse_args()

  src = args.path.read_text()
  assert OLD_SHOW_BACKGROUND in src, f"magic.py show_background block not found in {args.path}"
  src = src.replace(OLD_SHOW_BACKGROUND, NEW_SHOW_BACKGROUND, 1)
  if OLD_REDRAW in src:
    src = src.replace(OLD_REDRAW, NEW_REDRAW, 1)

  if args.notify:
    assert OLD_LISTEN in src, f"magic.py server.listen(1) not found in {args.path}"
    src = src.replace(OLD_LISTEN, NEW_LISTEN, 1)
    assert OLD_ACCEPT_LOOP in src, f"magic.py accept loop not found in {args.path}"
    src = src.replace(OLD_ACCEPT_LOOP, NEW_ACCEPT_LOOP, 1)
    assert OLD_HANDOFF in src, f"magic.py handle_client sendmsg not found in {args.path}"
    src = src.replace(OLD_HANDOFF, NEW_HANDOFF, 1)

  args.path.write_text(src)
  py_compile.compile(str(args.path), doraise=True)


if __name__ == "__main__":
  main()
