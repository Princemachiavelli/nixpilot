# Migrate saved Wi-Fi client profiles from NetworkManager (/data/etc/NetworkManager/system-connections)
# and stock AGNOS netplan (/data/etc/netplan) into /data/etc/wpa_supplicant/wpa_supplicant-wlan0.conf
# (plus per-SSID metered flags into /data/etc/wifi_metered.json) so saved networks connect
# automatically on first boot after switching from NetworkManager to systemd-networkd + wpa_supplicant.
import configparser
import json
import os
import pathlib
import pwd
import re

WPA_DIR = pathlib.Path("/data/etc/wpa_supplicant")
WPA_CONF = WPA_DIR / "wpa_supplicant-wlan0.conf"
NM_DIR = pathlib.Path("/data/etc/NetworkManager/system-connections")
NETPLAN_DIR = pathlib.Path("/data/etc/netplan")
METERED_FILE = pathlib.Path("/data/etc/wifi_metered.json")
TETHERING_FILE = pathlib.Path("/data/etc/wifi_tethering.json")

HEADER = (
  "ctrl_interface=DIR=/run/wpa_supplicant GROUP=netdev\n"
  "update_config=1\n"
  "country=US\n"
  "p2p_disabled=1\n"
  "sae_pwe=2\n"
  "autoscan=exponential:3:30\n"
  "disable_scan_offload=1\n"
  "scan_res_valid_for_connect=15\n"
)

REQUIRED_GLOBALS = (
  ("p2p_disabled", "p2p_disabled=1"),
  ("sae_pwe", "sae_pwe=2"),
  ("autoscan", "autoscan=exponential:3:30"),
  ("disable_scan_offload", "disable_scan_offload=1"),
  ("scan_res_valid_for_connect", "scan_res_valid_for_connect=15"),
)


def ensure_globals(content: str) -> tuple[str, bool]:
  """Idempotently inject required global directives before the first network={} block."""
  missing = [
    line
    for key, line in REQUIRED_GLOBALS
    if not re.search(rf"^\s*{re.escape(key)}=", content, re.MULTILINE)
  ]
  if not missing:
    return content, False
  block = "\n".join(missing) + "\n"
  m = re.search(r"^\s*network\s*=", content, re.MULTILINE)
  if m:
    idx = m.start()
    prefix = content[:idx]
    if prefix and not prefix.endswith("\n"):
      prefix += "\n"
    return prefix + block + "\n" + content[idx:].lstrip("\n"), True
  sep = "" if (not content or content.endswith("\n")) else "\n"
  return content + sep + block, True


def decode_nm_ssid(raw: str) -> bytes:
  raw = raw.strip()
  if raw and re.fullmatch(r"(?:\d+;)+", raw):
    return bytes(int(tok) for tok in raw.split(";") if tok)
  return raw.encode("utf-8")


def parse_existing_ssids(text: str) -> set[bytes]:
  ssids: set[bytes] = set()
  for m in re.finditer(r"^\s*ssid=(.+)$", text, re.MULTILINE):
    val = m.group(1).strip()
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
      ssids.add(val[1:-1].encode("utf-8", "surrogateescape"))
    elif re.fullmatch(r"[0-9a-fA-F]+", val) and len(val) % 2 == 0:
      ssids.add(bytes.fromhex(val))
  return ssids


def quote_wpa_psk(psk: str) -> str:
  if re.fullmatch(r"[0-9a-fA-F]{64}", psk):
    return psk
  escaped = psk.replace("\\", "\\\\").replace('"', '\\"')
  return f'"{escaped}"'


def format_network_block(
  ssid_bytes: bytes,
  psk: str | None,
  hidden: bool = False,
  disabled: bool = False,
  metered: int = 0,
) -> str:
  lines = ["\nnetwork={", f"\tssid={ssid_bytes.hex()}"]
  if hidden:
    lines.append("\tscan_ssid=1")
  if disabled:
    lines.append("\tdisabled=1")
  if metered in (1, 2):
    lines.append(f'\tid_str="{metered}"')
  if psk:
    lines.append(f"\tpsk={quote_wpa_psk(psk)}")
    lines.append("\tkey_mgmt=WPA-PSK SAE")
    lines.append("\tieee80211w=1")
  else:
    lines.append("\tkey_mgmt=NONE")
  lines.append("}\n")
  return "\n".join(lines)


def collect_nm_profiles() -> tuple[list[tuple[bytes, str | None, bool, bool]], dict[str, int]]:
  profiles: list[tuple[bytes, str | None, bool, bool]] = []
  metered_map: dict[str, int] = {}
  if not NM_DIR.is_dir():
    return profiles, metered_map

  for path in sorted(NM_DIR.glob("*.nmconnection")):
    cp = configparser.ConfigParser(interpolation=None)
    try:
      cp.read_string(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, configparser.Error):
      continue
    if cp.get("connection", "type", fallback="").strip() not in ("wifi", "802-11-wireless"):
      continue
    wifi_sec = "wifi" if cp.has_section("wifi") else "802-11-wireless"
    if not cp.has_section(wifi_sec):
      continue
    if cp.get(wifi_sec, "mode", fallback="infrastructure").strip() == "ap":
      continue
    raw_ssid = cp.get(wifi_sec, "ssid", fallback="")
    if not raw_ssid:
      continue
    ssid_bytes = decode_nm_ssid(raw_ssid)
    hidden = cp.get(wifi_sec, "hidden", fallback="false").strip().lower() == "true"
    disabled = cp.get("connection", "autoconnect", fallback="true").strip().lower() == "false"

    sec_name = "wifi-security" if cp.has_section("wifi-security") else "802-11-wireless-security"
    psk = None
    if cp.has_section(sec_name):
      psk = cp.get(sec_name, "psk", fallback="").strip() or None

    profiles.append((ssid_bytes, psk, hidden, disabled))

    metered = cp.getint("connection", "metered", fallback=0)
    if metered in (1, 2):
      metered_map[ssid_bytes.decode("utf-8", "replace")] = metered

  return profiles, metered_map


def collect_netplan_profiles() -> list[tuple[bytes, str | None, bool, bool]]:
  profiles: list[tuple[bytes, str | None, bool, bool]] = []
  if not NETPLAN_DIR.is_dir():
    return profiles

  def unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
      return v[1:-1]
    return v

  for yf in sorted(NETPLAN_DIR.glob("*.yaml")):
    try:
      lines = yf.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
      continue
    in_ap = False
    ap_indent = None
    ssid = None
    mode = "infrastructure"
    key_mgmt = None
    psk = None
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
    if not ssid or mode == "ap":
      continue
    profiles.append((ssid.encode("utf-8"), psk if key_mgmt == "psk" and psk else None, False, False))

  return profiles


def main() -> None:
  WPA_DIR.mkdir(parents=True, exist_ok=True)
  os.chmod(WPA_DIR, 0o750)

  globals_changed = False
  if WPA_CONF.exists():
    content = WPA_CONF.read_text(encoding="utf-8", errors="replace")
    if "ctrl_interface=" not in content:
      content = HEADER + "\n" + content
      globals_changed = True
    else:
      content, globals_changed = ensure_globals(content)
  else:
    content = HEADER

  existing = parse_existing_ssids(content)
  nm_profiles, nm_metered = collect_nm_profiles()
  all_profiles = nm_profiles + collect_netplan_profiles()

  added = []
  for ssid_bytes, psk, hidden, disabled in all_profiles:
    if not ssid_bytes or ssid_bytes in existing:
      continue
    existing.add(ssid_bytes)
    metered = nm_metered.get(ssid_bytes.decode("utf-8", "replace"), 0)
    added.append(format_network_block(ssid_bytes, psk, hidden, disabled, metered))

  if added or globals_changed or not WPA_CONF.exists():
    WPA_CONF.write_text(content + "".join(added), encoding="utf-8")
    os.chmod(WPA_CONF, 0o600)

  if nm_metered:
    current: dict[str, int] = {}
    if METERED_FILE.exists():
      try:
        current = json.loads(METERED_FILE.read_text(encoding="utf-8"))
      except (OSError, json.JSONDecodeError):
        current = {}
    changed = False
    for ssid, val in nm_metered.items():
      if ssid not in current:
        current[ssid] = val
        changed = True
    if changed:
      METERED_FILE.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")

  # Ensure metered and tethering JSON files exist and are writable by user comma (zero sudo in WifiManager).
  try:
    comma_pw = pwd.getpwnam("comma")
    comma_ids = (comma_pw.pw_uid, comma_pw.pw_gid)
  except KeyError:
    comma_ids = None
  for path, mode in ((METERED_FILE, 0o664), (TETHERING_FILE, 0o600)):
    if not path.exists():
      path.write_text("{}\n", encoding="utf-8")
    os.chmod(path, mode)
    if comma_ids is not None:
      os.chown(path, *comma_ids)


if __name__ == "__main__":
  main()
