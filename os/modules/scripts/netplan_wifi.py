"""Shared Ubuntu netplan Wi-Fi YAML parser and atomic secret file writer.

Used by both migrate-netplan-wifi.py (NetworkManager backend) and
migrate-wifi-to-wpa.py (systemd-networkd + wpa_supplicant backend).
"""

import os
import pathlib
from dataclasses import dataclass


@dataclass
class NetplanWifiProfile:
    ssid: str
    psk: str | None = None
    uuid: str | None = None
    name: str | None = None


def unquote(val: str) -> str:
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1]
    return val


def write_secret_file(
    path: pathlib.Path,
    content: str,
    mode: int = 0o600,
    uid: int | None = None,
    gid: int | None = None,
) -> None:
    """Atomically write a file with restrictive permissions from creation (no world-readable window)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        if uid is not None and gid is not None:
            os.chown(tmp, uid, gid)
        os.replace(tmp, path)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def parse_netplan_yaml(text: str) -> list[NetplanWifiProfile]:
    """Parse all non-AP Wi-Fi entries from an Ubuntu/AGNOS netplan YAML file."""
    raw_aps: list[dict[str, str | None]] = []
    in_ap = False
    ap_indent: int | None = None
    ssid_indent: int | None = None
    current: dict[str, str | None] | None = None
    file_uuid: str | None = None
    file_name: str | None = None

    def flush_current() -> None:
        nonlocal current
        if current is not None:
            raw_aps.append(current)
            current = None

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())

        if stripped == "access-points:":
            flush_current()
            in_ap = True
            ap_indent = indent
            ssid_indent = None
            continue

        if in_ap and ap_indent is not None and indent <= ap_indent:
            flush_current()
            in_ap = False
            ap_indent = None
            ssid_indent = None

        if in_ap and ap_indent is not None and indent > ap_indent:
            if ssid_indent is None:
                ssid_indent = indent
            if indent == ssid_indent:
                flush_current()
                ssid = None
                if stripped.endswith(":"):
                    ssid = unquote(stripped[:-1])
                elif ":" in stripped:
                    k, v = stripped.split(":", 1)
                    if v.strip() in ("{}", "null", "~", ""):
                        ssid = unquote(k)
                if ssid:
                    current = {
                        "ssid": ssid,
                        "mode": "infrastructure",
                        "key_mgmt": None,
                        "psk": None,
                        "uuid": None,
                        "name": None,
                    }
                continue
            if current is not None and ":" in stripped:
                k, v = stripped.split(":", 1)
                k, v = k.strip(), unquote(v)
                if k == "mode":
                    current["mode"] = v
                elif k == "key-management":
                    current["key_mgmt"] = v
                elif k == "password":
                    current["psk"] = v
                elif k == "uuid" and current["uuid"] is None:
                    current["uuid"] = v
                elif k == "name" and current["name"] is None and v != "wlan0":
                    current["name"] = v
        elif ":" in stripped:
            k, v = stripped.split(":", 1)
            k, v = k.strip(), unquote(v)
            if k == "uuid" and file_uuid is None:
                file_uuid = v
            elif k == "name" and file_name is None and v != "wlan0":
                file_name = v

    flush_current()

    profiles: list[NetplanWifiProfile] = []
    single_ap = len(raw_aps) == 1
    for ap in raw_aps:
        ssid = ap.get("ssid")
        if not ssid or ap.get("mode") == "ap":
            continue
        psk = ap["psk"] if ap.get("key_mgmt") == "psk" and ap.get("psk") else None
        ap_uuid = ap.get("uuid") or (file_uuid if single_ap else None)
        ap_name = ap.get("name") or (file_name if single_ap else None)
        profiles.append(
            NetplanWifiProfile(ssid=ssid, psk=psk, uuid=ap_uuid, name=ap_name)
        )
    return profiles


def collect_netplan_dir(netplan_dir: pathlib.Path) -> list[NetplanWifiProfile]:
    profiles: list[NetplanWifiProfile] = []
    if not netplan_dir.is_dir():
        return profiles
    for yf in sorted(netplan_dir.glob("*.yaml")):
        try:
            text = yf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        profiles.extend(parse_netplan_yaml(text))
    return profiles
