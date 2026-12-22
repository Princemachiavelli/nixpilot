# Boot Journal Audit (`journalctl -p4 --boot=0`)

Audited on comma four (`Linux 7.3.7-mici`, post-modernization build `20af382` live-verified:
`0` failed systemd units, `66` priority `<= 4` lines total, down from `109`).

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
| `brightnessd.py: max_brightness_percent sysfs attribute not present` | Missing sysfs attr in mainline `panel-dwo-240x536.c` | `b56f6ad` + strict `git apply` — added `max_brightness_percent` (`30..100`) to `panel-dwo-240x536.c` |
| `avahi-daemon`: mDNS port 5353 collision (`comma-2/3/4`) & `No NSS support for mDNS` | `services.resolved` had `MulticastDNS` enabled alongside `avahi-daemon` | Fixed in `comma-system.nix` (`MulticastDNS = "no"`, `avahi.nssmdns4 = true`) |
| `systemd-tmpfiles`: 15x `Detected unsafe path transition /data -> /data/{etc,persist}` | Root-owned subdirs under `comma`-owned `/data` managed by tmpfiles | Fixed in `agnos-mainline.nix` + `mainline-boot.sh` (root-owned `/data/{etc,persist}` created in `boot.service`) |
| `systemd[1]`: 6x `Unit systemd-backlight@backlight:panel0-backlight.service is masked` | `99-systemd.rules` still set `ENV{SYSTEMD_WANTS}` on backlight uevents | Fixed via `99-zz-nixpilot-backlight.rules` clearing `ENV{SYSTEMD_WANTS}=""` |
| `systemd-networkd`: `Could not set hostname: Access denied` | DHCPv4 attempted to override static hostname | Fixed via `dhcpV4Config.UseHostname = false` |
| `kernel: workqueue: work func smb_typec_work enqueued on deprecated workqueue` | `qcom_smbx.c` used Linux <7.3 `system_wq` | Fixed via `pkgs/kernels/patches/qcom-smbx-system-dfl-wq.patch` (`system_dfl_wq`, applied with `git apply`) |
| `systemd-networkd: Found matching .network file, based on potentially unpredictable interface name` | `20-wlan0` / `60-usb-gadget-unmanaged` matched `Name=wlan0` / `Name=usb*` | Fixed in `agnos-mainline.nix` (match `Type=wlan` + `Driver=ath10k_snoc` + `WLANInterfaceType=station`, `Type=gadget ppp wwan`) |
| `ath10k_snoc`: `status=30` comeback hangs & 10x PMF throughput drop on WPA3-SAE | Stock `firmware-5.bin` (`fef6539e…`) omits `ATH10K_FW_FEATURE_MFP_SUPPORT` (`bit 12`) | Fixed in `os/modules/hardware/default.nix` (1-byte `vamOS#133` `mfp` bit patch with strict sha256 verification) |

---

## 2. Remaining Outstanding Items

### 2.1 Early GPU Firmware Load Race (`qcom/a630_sqe.fw`)
```
msm_dpu ae01000.display-controller: Direct firmware load for qcom/a630_sqe.fw failed with error -2
msm_dpu ae01000.display-controller: [drm:adreno_request_fw] *ERROR* failed to load a630_sqe.fw
```
- **Root cause:** Built-in `msm` DRM driver probes before `/lib/firmware` activation symlink is ready (subsequent open/load succeeds cleanly).
- **Fix:** Either bundle `qcom/a630_sqe.fw` + `qcom/a630_gmu.bin` in `CONFIG_EXTRA_FIRMWARE` / initrd, or make `msm` a loadable module after `local-fs.target`.

### 2.2 Early Remoteproc Firmware Load Race (`adsp.mdt` / `cdsp.mdt`)
```
remoteproc remoteproc0: Direct firmware load for adsp.mdt failed with error -2
remoteproc remoteproc1: Direct firmware load for cdsp.mdt failed with error -2
```
- **Root cause:** `qcom_q6v5_pas` auto-probes before `/firmware` (`modem_a`) is mounted; `boot.service` / `nixpilot-cdsp-init` subsequently load them cleanly once `/firmware` is mounted. Benign.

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
