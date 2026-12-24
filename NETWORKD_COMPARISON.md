# Network Stack Comparison: `systemd-networkd` + `wpa_supplicant` vs Upstream `openpilot/system/networkd.py` (`#39719`)

Both stacks eliminate **NetworkManager**, **D-Bus Wi-Fi**, and **Polkit** (commaai/openpilot#37752), replacing them with a plain Unix control socket to `wpa_supplicant`. They differ in who owns IP/DHCP/routing/hotspot management and how privileges are separated.

---

## 1. Architecture Summary

| Dimension | Nixpilot (`systemd-networkd` + `wpa_supplicant`) | Upstream `commaai/openpilot#39719` (`networkd.py`) |
|---|---|---|
| **Wi-Fi STA daemon** | Standalone `wpa_supplicant-wlan0.service` (systemd-supervised, `GROUP=netdev`, zero D-Bus) | `wpa_supplicant -B` spawned & supervised inside Python `networkd.py` (root) |
| **DHCP client / L3 routing** | `systemd-networkd` (C, built-in DHCPv4/v6, route metrics, carrier grace, Varlink JSON API) | `dhcpcd` spawned per interface by `networkd.py` |
| **Hotspot / tethering AP** | Declarative `openpilot-tethering.service` (`hostapd` + `systemd-networkd` `DHCPServer=yes` + `IPMasquerade=ipv4`), controlled via socket-activated `nixpilot-tetherd.socket` (`0660 root:netdev`) | `wpa_supplicant` AP mode (`mode=2`) + `dnsmasq` + `iptables` spawned by `networkd.py` |
| **Multi-interface routing** | Declarative `.network` files with deterministic `RouteMetric`: Wi-Fi `100`, wired `150`, USB tether `200`, Quectel ECM LTE `1000` | Wi-Fi only in `networkd.py`; cellular/USB/wired handled separately by `modem.py` / scripts |
| **UI IPC (`WifiManager`)** | Direct Unix datagram socket `/run/wpa_supplicant/wlan0` + Varlink `/run/systemd/netif/io.systemd.Network` + `nixpilot-tetherd.socket` (zero `sudo`) | Custom `AF_UNIX` `SOCK_SEQPACKET` JSON protocol to `networkd.py` (`/run/networkd.sock`) |
| **WPA3-SAE / PMF support** | `key_mgmt=WPA-PSK SAE`, `ieee80211w=1`, `sae_pwe=2` + `vamOS#133` WCN3990 `mfp` firmware patch | Hardcodes `WPA-PSK WPA-PSK-SHA256` with PBKDF2-prehashed PSK (no `SAE` / `sae_pwe=2`; fails on WPA3-only and Eero WPA2/WPA3-Transition APs per `agnos-builder#171`) |
| **Credential store** | Native `/data/etc/wpa_supplicant/wpa_supplicant-wlan0.conf` (`0600`) with automatic NM/netplan migration; `_safe_save_config()` preserves explicitly `[DISABLED]` networks (e.g. dashcams) | Reads/writes NetworkManager `.nmconnection` keyfiles in `/data/etc/NetworkManager/system-connections/` |
| **Privilege boundary** | `systemd-networkd` (`2.9 OK`), `wpa_supplicant` (`~4.5`), `WifiManager` (unprivileged `comma`), narrow allow-listed `nixpilot-tetherd@` JSON helper | Single root Python daemon (`networkd.py`) running `wpa_supplicant`, `dhcpcd`, `dnsmasq`, `ip`, and `iptables` |

---

## 2. Live Performance & Footprint (Comma Four, Linux `7.3.9-mici`)

Measured live on comma four (`mainline-pix-sng-e2e`, commit `149257e`):

| Metric | Nixpilot (`systemd-networkd` + `wpa_supplicant`) | Upstream `networkd.py` (`#39719`, estimated/structural) | Legacy AGNOS (NetworkManager + D-Bus) |
|---|---|---|---|
| **Resident RAM (RSS)** | **`23.7 MiB` total** (`systemd-networkd` `11.8 MiB` + `wpa_supplicant` `11.9 MiB`, `nixpilot-tetherd.socket` `0 B` idle) | `~30–40 MiB` (Python 3.12 daemon `~18–25 MiB` + `wpa_supplicant` `~12 MiB` + `dhcpcd` `~2 MiB` + `dnsmasq` when AP) | `~55–70 MiB` (`NetworkManager` + `dbus-broker` + `polkitd` + `ModemManager` + D-Bus `wpa_supplicant`) |
| **Boot startup time** | `systemd-networkd.service`: **`1.21 s`**; `wpa_supplicant-wlan0.service`: **`0.36 s`** (concurrent with boot) | `~1.5–2.5 s` (Python startup + parsing keyfiles + spawning `wpa_supplicant` + `dhcpcd`) | `~4–6 s` (NM + D-Bus + Polkit + `nm-initrd-generator`) |
| **Idle CPU** | `0.00 s` over 5+ min (event-driven epoll / netlink) | Periodic 1–2 Hz Python polling loop in `networkd.py` | Periodic D-Bus + NM state churn |
| **LAN throughput (WPA3-SAE + PMF)** | **`5.7 MB/s`** (with `vamOS#133` `mfp` bit + `SAE`) | Fails or falls back (`Reason 17 RSNXE mismatch` on transition APs without `SAE`) | `1.05 MB/s` (unpatched `firmware-5.bin`) or `Reason 17` fail |
| **Security exposure (`systemd-analyze`)** | `systemd-networkd`: **`2.9 OK`**; `systemd-resolved`: **`2.2 OK`**; `wpa_supplicant`: hardened | Unsandboxed root Python daemon (`~9.6 UNSAFE`) | NM + Polkit + root D-Bus helpers (`~8–9`) |

---

## 3. Pros & Cons

### Nixpilot (`systemd-networkd` + `wpa_supplicant`)

- **Pros:**
  - **Zero custom root network daemon** to maintain: `systemd-networkd` is battle-tested C already shipping in systemd, handling Wi-Fi, Quectel ECM LTE (`cdc_ether`), USB tethering (`rndis_host`/`cdc_ncm`), wired Ethernet, IPv6 RA, deterministic route metrics, and `IgnoreCarrierLoss=3s` uniformly.
  - **Full WPA3-SAE + PMF** (`key_mgmt=WPA-PSK SAE`, `sae_pwe=2`, `ieee80211w=1`) with native `wpa_supplicant` config persistence.
  - **Event-driven & low footprint:** `0` Python daemon overhead, `0 B` idle tethering helper (socket-activated), instant chrony burst on default-route netlink events.
  - **Strong privilege separation & sandboxing:** every daemon runs with `ProtectSystem=strict`, tight capabilities, and zero `sudo`.
- **Cons:**
  - Requires maintaining `patchsets/modernize/openpilot-networkd` against upstream `openpilot/system/ui/lib/wifi_manager.py` (which now speaks to `networkd.py`).
  - Does not directly read/write `.nmconnection` files at runtime (migrates them one-way at boot via `migrate-wifi-to-wpa.py`).
  - Hotspot uses `hostapd` (separate package) rather than `wpa_supplicant`'s built-in `mode=2` AP.

### Upstream `commaai/openpilot#39719` (`networkd.py`)

- **Pros:**
  - **Self-contained inside openpilot:** works identically on Ubuntu-based AGNOS without depending on `systemd-networkd` or Varlink versions.
  - **100% backward-compatible with `.nmconnection` files** on existing comma 3/3X/4 devices (no migration script needed).
  - **Simple UI client:** `wifi_manager.py` shrinks to ~180 lines forwarding requests over a single `SOCK_SEQPACKET` socket.
  - **Zero extra AP binary:** uses `wpa_supplicant` `mode=2` for hotspot.
- **Cons:**
  - Re-implements DHCP/routing/hotspot supervision in a root Python process (`dhcpcd`, `dnsmasq`, `iptables`, polling loop).
  - Currently lacks WPA3-SAE (`key_mgmt=WPA-PSK SAE`, `sae_pwe=2`) and raw-passphrase handling (PBKDF2 pre-hashing breaks SAE), hitting `agnos-builder#171` and Eero WPA2/WPA3-Transition `Reason 17` failures.
  - Does not manage non-Wi-Fi links (`cdc_ether` LTE, USB tethering, wired Ethernet) or unified route metrics.

---

## 4. Upstream Recommendation

1. **For Nixpilot (NixOS):** Keep `systemd-networkd` (Varlink) + standalone `wpa_supplicant` + `nixpilot-tetherd.socket`. It is lighter, faster, sandboxed (`2.9 OK`), handles all 4 link classes (Wi-Fi, ECM LTE, USB tether, Ethernet) declaratively, and supports WPA3-SAE out of the box.
2. **For upstream `commaai/openpilot`:** Contribute the **WPA3-SAE fix** (`key_mgmt=WPA-PSK SAE`, `ieee80211w=1`, `sae_pwe=2`, storing raw passphrase instead of PBKDF2-only PSK) directly to `openpilot/system/networkd.py` (resolving `agnos-builder#171`) and link `commaai/vamOS#133` for WCN3990 `mfp` firmware throughput.
