#!/usr/bin/env python3
"""Patch AGNOS modem.py to support Quectel EG25-G USB CDC-ECM mode (MODEM_DATA_MODE=ecm).

In ECM mode:
- Ensures the EG25-G is configured for CDC-ECM (`AT+QCFG="usbnet",1`) once on init.
- Starts/stops data calls via `AT+QNETDEVCTL=1,1,1` / `0,1,0` instead of serial `pppd`.
- Locates the Quectel `cdc_ether` netdev dynamically (never collides with ConfigFS gadget usb0).
- Lets NetworkManager manage DHCP, DNS, and low route-metric (1000) while modem.py retains
  AT telemetry, `/dev/shm/modem`, and `/dev/shm/modem.lock` coexistence with `lpa` & `qcomgpsd`.
"""

import pathlib
import py_compile
import sys

p = pathlib.Path(sys.argv[1])
src = p.read_text()

old_cfg = """    for c in cmds:
      self._at(c)"""
new_cfg = """    for c in cmds:
      self._at(c)
    if os.environ.get("MODEM_DATA_MODE") == "ecm":
      usbnet = self._atv('AT+QCFG="usbnet"', "+QCFG:") or ""
      if not usbnet.endswith(",1"):
        logging.info(f"switching Quectel EG25-G to CDC-ECM mode (was {usbnet!r})")
        self._at('AT+QCFG="usbnet",1')
        self._at("AT+CFUN=1,1")
        time.sleep(5)
        return False
    return True"""
assert old_cfg in src, "modem.py _configure_modem tail not found"
src = src.replace(old_cfg, new_cfg, 1)

old_call = '    self._configure_modem(identity["modem_version"])'
new_call = """    if self._configure_modem(identity["modem_version"]) is False:
      return State.INITIALIZING"""
assert old_call in src, "modem.py _configure_modem call not found"
src = src.replace(old_call, new_call, 1)

old_cls = "class Modem:"
ecm_helper = '''def _find_ecm_iface() -> str | None:
  for dev in sorted(glob.glob("/sys/class/net/*")):
    drv = os.path.join(dev, "device", "driver")
    try:
      if os.path.basename(os.path.realpath(drv)) == "cdc_ether":
        return os.path.basename(dev)
    except OSError:
      continue
  return None


class ECMSession:
  """Manages Quectel EG25-G CDC-ECM data call (AT+QNETDEVCTL) while NM handles DHCP/routes."""
  MAX_FAILS = 3

  def __init__(self, at_fn):
    self._at = at_fn
    self._fails = 0
    self._active = False

  def start(self):
    self._at(f"AT+QNETDEVCTL=1,{DIAL_CID},1")
    self._active = True
    logging.info(f"ECM data call started on CID {DIAL_CID}")

  def kill(self):
    if self._active:
      self._at(f"AT+QNETDEVCTL=0,{DIAL_CID},0")
      self._active = False

  @staticmethod
  def reset_data_port():
    pass

  def has_exited(self) -> bool:
    return False

  def reset_fail_counter(self):
    self._fails = 0

  def record_fail(self) -> bool:
    self._fails += 1
    return self._fails >= self.MAX_FAILS

  @property
  def fails(self) -> int:
    return self._fails

  def maybe_install_routes(self, ip: str, peer: str) -> bool:
    return False

  def maybe_install_dns(self, dns_servers: list[str]) -> bool:
    return False

  @staticmethod
  def cleanup_routes():
    pass


class Modem:'''
assert old_cls in src, "modem.py class Modem not found"
src = src.replace(old_cls, ecm_helper, 1)

old_init = "    self._ppp = PPPSession()"
new_init = (
    '    self._ecm = os.environ.get("MODEM_DATA_MODE") == "ecm"\n'
    "    self._ppp = ECMSession(self._at) if self._ecm else PPPSession()"
)
assert old_init in src, "modem.py self._ppp init not found"
src = src.replace(old_init, new_init, 1)

old_poll_iface = """  def _poll_iface(self) -> dict:
    try:
      r = subprocess.run(["ip", "-4", "addr", "show", "ppp0"], capture_output=True, text=True, timeout=2)"""
new_poll_iface = """  def _read_cellular_ip(self) -> str:
    # Query the modem's real carrier PDP IPv4 address (instead of the ECM NAT LAN IP 192.168.10.2).
    v = self._atv(f"AT+CGPADDR={DIAL_CID}", "+CGPADDR:")
    if not v:
      return ""
    for field in v.split(",")[1:]:
      cand = field.strip().strip('"')
      try:
        addr = IPv4Address(cand)
        if not addr.is_unspecified:
          return str(addr)
      except (AddressValueError, ValueError):
        continue
    return ""

  def _poll_iface(self) -> dict:
    try:
      iface = _find_ecm_iface() if self._ecm else "ppp0"
      if not iface:
        return {"connected": False, "ip_address": ""} if self.S["connected"] else {}
      r = subprocess.run(["ip", "-4", "addr", "show", iface], capture_output=True, text=True, timeout=2)"""
assert old_poll_iface in src, "modem.py _poll_iface not found"
src = src.replace(old_poll_iface, new_poll_iface, 1)

old_ret_ip = '        return {"ip_address": ip, "connected": True}'
new_ret_ip = """        if self._ecm:
          wan_ip = self._read_cellular_ip()
          if wan_ip:
            ip = wan_ip
        return {"ip_address": ip, "connected": True}"""
assert old_ret_ip in src, "modem.py _poll_iface return not found"
src = src.replace(old_ret_ip, new_ret_ip, 1)

old_bytes = """  def _poll_byte_counters(self) -> dict:
    try:
      with open("/sys/class/net/ppp0/statistics/tx_bytes") as f:
        tx = int(f.read().strip())
      with open("/sys/class/net/ppp0/statistics/rx_bytes") as f:
        rx = int(f.read().strip())"""
new_bytes = """  def _poll_byte_counters(self) -> dict:
    try:
      iface = _find_ecm_iface() if self._ecm else "ppp0"
      if not iface:
        return {}
      with open(f"/sys/class/net/{iface}/statistics/tx_bytes") as f:
        tx = int(f.read().strip())
      with open(f"/sys/class/net/{iface}/statistics/rx_bytes") as f:
        rx = int(f.read().strip())"""
assert old_bytes in src, "modem.py _poll_byte_counters not found"
src = src.replace(old_bytes, new_bytes, 1)

old_sync = """  def _sync_ports(self) -> bool:
    \"\"\"The modem's nodes come up root only every time it enumerates, and their numbers
    move if something is holding the old ones. Ask them which are AT ports and link those.\"\"\"
    ttys = sorted(glob.glob("/dev/ttyUSB*"), key=lambda p: int(p.removeprefix("/dev/ttyUSB")), reverse=True)
    subprocess.run(["sudo", "chgrp", "dialout", *ttys], capture_output=True)
    subprocess.run(["sudo", "chmod", "660", *ttys], capture_output=True)"""
new_sync = """  def _sync_ports(self) -> bool:
    \"\"\"The modem's nodes come up root only every time it enumerates, and their numbers
    move if something is holding the old ones. Ask them which are AT ports and link those.\"\"\"
    if os.path.exists(AT_PORT) and os.access(AT_PORT, os.R_OK | os.W_OK):
      fd = os.open(AT_LOCK, os.O_CREAT | os.O_RDWR, 0o666)
      try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
      except OSError:
        os.close(fd)
        return False
      try:
        if _answers_at(AT_PORT):
          logging.info(f"using udev-managed AT port {AT_PORT} -> {os.path.realpath(AT_PORT)}")
          return True
      finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    ttys = sorted(glob.glob("/dev/ttyUSB*"), key=lambda p: int(p.removeprefix("/dev/ttyUSB")), reverse=True)
    if not all(os.access(t, os.R_OK | os.W_OK) for t in ttys):
      subprocess.run(["sudo", "chgrp", "dialout", *ttys], capture_output=True)
      subprocess.run(["sudo", "chmod", "660", *ttys], capture_output=True)"""
assert old_sync in src, "modem.py _sync_ports not found"
src = src.replace(old_sync, new_sync, 1)

# Emit systemd sd_notify READY=1 on startup and WATCHDOG=1 on every main-loop tick (zero deps).
old_run = """  def run(self):
    logging.info("starting")
    self._publish_state(state=State.INITIALIZING.value)"""
new_run = """  @staticmethod
  def _sd_notify(msg: bytes):
    sock_path = os.getenv("NOTIFY_SOCKET")
    if not sock_path:
      return
    try:
      import socket as _sock
      addr = ("\\0" + sock_path[1:]) if sock_path.startswith("@") else sock_path
      with _sock.socket(_sock.AF_UNIX, _sock.SOCK_DGRAM) as s:
        s.sendto(msg, addr)
    except OSError:
      pass

  def run(self):
    logging.info("starting")
    self._publish_state(state=State.INITIALIZING.value)
    self._sd_notify(b"READY=1")"""
assert old_run in src, "modem.py run() header not found"
src = src.replace(old_run, new_run, 1)

old_loop = """    while self.running:
      try:"""
new_loop = """    while self.running:
      self._sd_notify(b"WATCHDOG=1")
      try:"""
assert old_loop in src, "modem.py run() loop not found"
src = src.replace(old_loop, new_loop, 1)

p.write_text(src)
py_compile.compile(str(p), doraise=True)
