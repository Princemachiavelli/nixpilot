# Boot Journal Audit (`journalctl -p4 --boot=0`)

Audited on comma four (`Linux 7.3.7-mici`, active config before deploying the
modernization stack `b288394`..`74b1391`; `0` failed systemd units, `109`
priority `<= 4` lines total).

---

## 1. Already Fixed by Our Modernization Stack (`b288394`..`74b1391`)

These warnings/errors come from the pre-modernization build and are eliminated
once the new build is deployed:

| Log / Error | Root Cause on Old Build | Fix Commit |
|---|---|---|
| `nm-initrd-generator.sh failed with exit status 1` | Broken upstream nixpkgs NM initrd generator | `74b1391` — NetworkManager removed on `agnos-mainline` |
| `dbus-broker-launch: Ignoring duplicate name 'org.freedesktop.nm_dispatcher' / 'nm_priv_helper' / 'ModemManager1' / 'fi.w1.wpa_supplicant1'` | Duplicate D-Bus service files from NM / MM / D-Bus `wpa_supplicant` | `74b1391` — NM, MM, and D-Bus `wpa_supplicant` removed on `agnos-mainline` |
| `NetworkManager: device (p2p-dev-wlan0): error setting IPv4 forwarding to '0'` | NM attempting IPv4 sysctl on virtual P2P device | `74b1391` — NM removed |
| `NetworkManager: Activation: (wifi) association took too long / no secrets` + `wpa_supplicant: RSNXE mismatch between Beacon/ProbeResp and EAPOL-Key msg 3/4 (Reason 17=IE_DIFFERENT)` | NM profile forced WPA2-PSK (`key-mgmt=wpa-psk`) against WPA2/WPA3-Transition Eero AP advertising RSNXE `f4 01 20` (SAE H2E) | `74b1391` + `sae_pwe=2` — standalone `wpa_supplicant-wlan0` uses `key_mgmt=WPA-PSK SAE`, `ieee80211w=1`, `sae_pwe=2` |
| `polkit-agent-helper-1: pam_unix(polkit-1:auth): conversation failed` | Non-root `nmcli`/NM polkit auth prompt | `74b1391` — NM removed; `WifiManager` uses `networkd` Varlink + `wpa_supplicant` Unix socket |
| `pppd: kernel does not support PPP filtering` / `Could not determine remote IP address: defaulting to 10.64.64.64` | Legacy serial `pppd` dial-up | `8621ba0` + `74b1391` — Quectel CDC-ECM (`cdc_ether`) + `systemd-networkd` DHCP; `pppd` removed from closure |
| `brightnessd.py: max_brightness_percent sysfs attribute not present` | Missing sysfs attr in mainline `panel-dwo-240x536.c` | `b288394` — added `max_brightness_percent` (`30..100`) to `panel-dwo-240x536.c` |

---

## 2. Outstanding Actionable Issues

### 2.1 `avahi-daemon` vs `systemd-resolved` mDNS Port 5353 Collision
```
avahi-daemon[595]: WARNING: No NSS support for mDNS detected, consider installing nss-mdns!
avahi-daemon[595]: *** WARNING: Detected another IPv4/IPv6 mDNS stack running on this host. ***
avahi-daemon[595]: Host name conflict, retrying with comma-2 / comma-3 / comma-4
```
- **Root cause:** Both `services.resolved` (with `MulticastDNS` enabled by default) and `services.avahi` bind UDP 5353, causing self-collisions and hostname renaming (`comma` -> `comma-4`).
- **Fix:** Disable mDNS in `systemd-resolved` (`services.resolved.settings.Resolve.MulticastDNS = "no";`) in `os/modules/comma-system.nix` (or drop `avahi-daemon` and publish `_ssh._tcp` via `systemd-resolved` dnssd units).

### 2.2 `systemd-tmpfiles` Unsafe Path Transitions under `/data` (13 warnings)
```
systemd-tmpfiles[443]: Detected unsafe path transition /data (owned by comma) → /data/etc (owned by root)
systemd-tmpfiles[443]: Detected unsafe path transition /data (owned by comma) → /data/persist (owned by root)
```
- **Root cause:** `/data` is owned by `comma:comma` (required by stock AGNOS/openpilot), while `/data/etc/*` and `/data/persist/*` are root-owned. Modern `systemd-tmpfiles` refuses to traverse an unprivileged-owned directory into root-owned subdirectories.
- **Fix:** Ensure `/data/etc/*` and `/data/persist/*` directories are created by a tiny `ExecStartPre` / activation step instead of `systemd.tmpfiles.rules` (or run tmpfiles rules only for `comma`-owned paths under `/data`).

### 2.3 Masked `systemd-backlight@panel0-backlight.service` Udev Enqueue Noise (6+ warnings)
```
systemd[1]: sys-devices-...-panel0-backlight.device: Failed to enqueue SYSTEMD_WANTS job, ignoring: Unit systemd-backlight@backlight:panel0-backlight.service is masked.
```
- **Root cause:** Built-in `99-systemd.rules` adds `ENV{SYSTEMD_WANTS}+="systemd-backlight@..."` on every backlight uevent (boot + display wake/sleep). Masking the unit blocks execution but still logs a warning on every event.
- **Fix:** Clear `ENV{SYSTEMD_WANTS}=""` (or `TAG-="systemd"`) for `SUBSYSTEM=="backlight", KERNEL=="panel0-backlight"` in `services.udev.extraRules`.

### 2.4 `qcom_smbx` Deprecated Workqueue Warning (Linux 7.3)
```
kernel: workqueue: work func smb_typec_work enqueued on deprecated workqueue. Use system_{percpu|dfl}_wq instead.
```
- **Root cause:** Custom `qcom_smbx` Type-C/charger driver schedules `smb_typec_work` on `system_wq` (deprecated in Linux 7.3 in favor of `system_dfl_wq`).
- **Fix:** Patch `schedule_work` / `system_wq` -> `system_dfl_wq` in the mainline `qcom_smbx` kernel driver (and upstream to `agnos-builder#779` / `vamOS`).

### 2.5 Early GPU Firmware Load Race (`qcom/a630_sqe.fw`)
```
msm_dpu ae01000.display-controller: Direct firmware load for qcom/a630_sqe.fw failed with error -2
msm_dpu ae01000.display-controller: [drm:adreno_request_fw] *ERROR* failed to load a630_sqe.fw
```
- **Root cause:** Built-in `msm` DRM driver probes before `/lib/firmware` activation symlink is ready (subsequent open/load succeeds cleanly).
- **Fix:** Either bundle `qcom/a630_sqe.fw` + `qcom/a630_gmu.bin` in `CONFIG_EXTRA_FIRMWARE` / initrd, or make `msm` a loadable module after `local-fs.target`.

### 2.6 `dbus-broker-launch`: Duplicate `org.freedesktop.PolicyKit1`
```
dbus-broker-launch[578]: Ignoring duplicate name 'org.freedesktop.PolicyKit1'
```
- **Root cause:** `polkit` D-Bus service file is present in two directories searched by `dbus-broker-launch`. Benign; low priority.

---

## 3. Benign / Hardware-Expected Warnings (No Action Needed)

| Log | Explanation |
|---|---|
| `[Firmware Bug]: Kernel image misaligned at boot` | Fixed in Qualcomm ABL bootloader; kernel relocates safely. |
| `ITS: No ITS available, not enabling LPIs` | SDM845 GICv3 hardware has no ITS block. |
| `adreno 5000000.gpu: supply vdd/vddcx not found, using dummy regulator` | Normal on mainline SDM845 DTS (GMU controls GPU rails directly). |
| `adreno 5000000.gpu: [drm:a6xx_gmu_init] *ERROR* Mx Level 416 not found in the RPMh list` | Comma 4 RPMh MX vote table tops out at `384` while mainline `a6xx_gmu` probes `416`; GMU falls back cleanly (worth reporting to `agnos-builder#779` / `vamOS`). |
| `auxiliary aux_bridge.aux_bridge.0: deferred probe pending: failed to acquire drm_bridge` | Comma 4 USB-C has no DisplayPort alt-mode bridge wired. |
| `Module qcom_wdt / qcom_pbs / qcom_pd_mapper is blacklisted` | Intentional blacklists (`qcom_pd_mapper` conflicts with userspace `pd-mapper`). |
| `kernel: failed to announce new service` / `failed while handling packet from 0:-2` | Transient QRTR startup race before userspace `pd-mapper`/`tqftpserv` bind. |
| `cdsprpcd` / `qcom,fastrpc`: `Error: dsp information is incorrect err: -1`, `adspmsgd_init failed`, `Couldn't find file cdsprpcd.farf` | Mainline `qcom,fastrpc` does not implement downstream debug/capability ioctls queried at `cdsprpcd` startup; DSP vision inference works normally. |
| `kernel: process ... (openpilot.selfd) no longer affine to cpu5` | Expected when `nixpilot-powersave` offlines big cores (`cpu4–7`) while offroad. |
| `chronyd: System clock wrong by ...` / `systemd-journald: ... corrupted or uncleanly shut down` | Result of prior manual hard reboot before RTC offset / journal flush. |
