# Import Wi-Fi client profiles saved by Ubuntu netplan on stock AGNOS (/data/etc/netplan/*.yaml)
# into /data/etc/NetworkManager/system-connections so Wi-Fi connects automatically on first NixOS boot.
import os
import pathlib
import re
import uuid

from netplan_wifi import collect_netplan_dir, write_secret_file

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

for prof in collect_netplan_dir(netplan_dir):
    conn_uuid = prof.uuid or str(
        uuid.uuid5(uuid.NAMESPACE_DNS, f"nixpilot-wifi-{prof.ssid}")
    )
    if conn_uuid in existing_uuids:
        continue
    existing_uuids.add(conn_uuid)
    conn_name = prof.name or f"openpilot connection {prof.ssid}"
    out = nm_dir / f"netplan-{conn_uuid}.nmconnection"
    sec = ""
    if prof.psk:
        sec = f"\n[wifi-security]\nauth-alg=open\nkey-mgmt=wpa-psk\npsk={prof.psk}\n"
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
        f"ssid={prof.ssid}\n"
        f"{sec}"
        f"\n[ipv4]\n"
        f"method=auto\n"
        f"\n[ipv6]\n"
        f"addr-gen-mode=default\n"
        f"method=auto\n"
    )
    write_secret_file(out, content, mode=0o600)
