# Import Wi-Fi client profiles saved by Ubuntu netplan on stock AGNOS (/data/etc/netplan/*.yaml)
# into /data/etc/NetworkManager/system-connections so Wi-Fi connects automatically on first NixOS boot.
import os
import pathlib
import re
import uuid

netplan_dir = pathlib.Path("/data/etc/netplan")
nm_dir = pathlib.Path("/data/etc/NetworkManager/system-connections")
if not netplan_dir.is_dir():
  raise SystemExit(0)
nm_dir.mkdir(parents=True, exist_ok=True)
os.chmod(nm_dir, 0o700)

existing_uuids = set()
for p in nm_dir.glob("*.nmconnection"):
  try:
    m = re.search(r"^uuid=(.+)$", p.read_text(), re.MULTILINE)
    if m:
      existing_uuids.add(m.group(1).strip())
  except OSError:
    pass


def unquote(v: str) -> str:
  v = v.strip()
  if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
    return v[1:-1]
  return v


for yf in sorted(netplan_dir.glob("*.yaml")):
  try:
    lines = yf.read_text().splitlines()
  except OSError:
    continue
  # Parse simple 90-NM-*.yaml Wi-Fi profiles (access-points -> "<ssid>" -> auth/mode/networkmanager)
  in_ap = False
  ap_indent = None
  ssid = None
  mode = "infrastructure"
  key_mgmt = None
  psk = None
  conn_uuid = None
  conn_name = None
  for line in lines:
    if not line.strip() or line.lstrip().startswith("#"):
      continue
    indent = len(line) - len(line.lstrip())
    s = line.strip()
    if s == "access-points:":
      in_ap = True
      ap_indent = indent
      continue
    if in_ap and indent <= ap_indent:
      in_ap = False
    if in_ap and ssid is None and indent > ap_indent and s.endswith(":"):
      ssid = unquote(s[:-1])
      continue
    if ":" in s:
      k, v = s.split(":", 1)
      k, v = k.strip(), unquote(v)
      if k == "mode" and in_ap:
        mode = v
      elif k == "key-management" and in_ap:
        key_mgmt = v
      elif k == "password" and in_ap:
        psk = v
      elif k == "uuid" and conn_uuid is None:
        conn_uuid = v
      elif k == "name" and conn_name is None and v != "wlan0":
        conn_name = v
  if not ssid or mode == "ap":
    continue
  conn_uuid = conn_uuid or str(uuid.uuid5(uuid.NAMESPACE_DNS, f"nixpilot-wifi-{ssid}"))
  if conn_uuid in existing_uuids:
    continue
  conn_name = conn_name or f"openpilot connection {ssid}"
  out = nm_dir / f"netplan-{conn_uuid}.nmconnection"
  sec = ""
  if key_mgmt == "psk" and psk:
    sec = f"\n[wifi-security]\nauth-alg=open\nkey-mgmt=wpa-psk\npsk={psk}\n"
  content = (
    f"[connection]\n"
    f"id={conn_name}\n"
    f"uuid={conn_uuid}\n"
    f"type=wifi\n"
    f"interface-name=wlan0\n"
    f"autoconnect=true\n"
    f"autoconnect-retries=0\n"
    f"\n[wifi]\n"
    f"mode=infrastructure\n"
    f"ssid={ssid}\n"
    f"{sec}"
    f"\n[ipv4]\n"
    f"method=auto\n"
    f"\n[ipv6]\n"
    f"addr-gen-mode=default\n"
    f"method=auto\n"
  )
  out.write_text(content)
  os.chmod(out, 0o600)
