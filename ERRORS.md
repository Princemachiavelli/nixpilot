# Boot Journal Audit (`journalctl -p4 --boot=0`)

Audited on comma four (`Linux 7.3.9-mici`, `mainline-pix-sng-e2e`, commit `0952761` live-verified):

- **`0` failed systemd units**, **`0` coredumps**, **`0` `/sys/class/gpio` sysfs exports**, trial **`confirmed`**.
- **`44` priority `<= 4` lines total** (down from `109` pre-modernization) — zero actionable systemd, GPU, GMU, Wi-Fi, firewall, RTC, or remoteproc errors remain.

---

## 1. Fixed Across Modernization & Mainline Cleanup (`b288394`..`0952761`)

| Log / Error | Root Cause | Fix |
|---|---|---|
| `nm-initrd-generator.sh failed with exit status 1` | Broken upstream nixpkgs NM initrd generator | NetworkManager removed on `agnos-mainline` |
| `dbus-broker-launch: Ignoring duplicate name 'org.freedesktop.nm_dispatcher' / 'ModemManager1' / 'fi.w1.wpa_supplicant1'` | Duplicate D-Bus service files from NM / MM / D-Bus `wpa_supplicant` | NM, MM, and D-Bus `wpa_supplicant` removed on `agnos-mainline` |
| `NetworkManager: RSNXE mismatch (Reason 17=IE_DIFFERENT)` / `polkit-agent-helper-1` | NM WPA2-PSK forced against WPA2/WPA3-Transition AP + non-root polkit | Standalone `wpa_supplicant-wlan0` (`key_mgmt=WPA-PSK SAE`, `sae_pwe=2`, `ieee80211w=1`) + `systemd-networkd` Varlink + `nixpilot-tetherd.socket` |
| `pppd: kernel does not support PPP filtering` / `10.64.64.64` | Legacy serial `pppd` dial-up | Quectel CDC-ECM (`cdc_ether`) + `AT+CGPADDR` real carrier IP + `systemd-networkd` DHCP; `pppd` removed |
| `brightnessd.py: max_brightness_percent sysfs attribute not present` | Missing sysfs attr in mainline `panel-dwo-240x536.c` | `pkgs/kernels/patches/panel-dwo-max-brightness-percent.patch` + `DynamicUser` (`1.8 OK`) |
| `avahi-daemon`: mDNS port 5353 collision & `No NSS support for mDNS` | `services.resolved` had `MulticastDNS` enabled alongside `avahi-daemon` | `MulticastDNS = "no"`, `avahi.nssmdns4 = true` |
| `systemd-tmpfiles`: 15x `Detected unsafe path transition /data -> /data/{etc,persist}` | Root-owned subdirs under `comma`-owned `/data` managed by tmpfiles | Moved to `tqftpserv` `ExecStartPre` and `migrate-wifi-to-wpa.py` |
| `systemd[1]`: 6x `Unit systemd-backlight@backlight:panel0-backlight.service is masked` | `99-systemd.rules` set `ENV{SYSTEMD_WANTS}` on backlight uevents | `99-zz-nixpilot-backlight.rules` clearing `ENV{SYSTEMD_WANTS}=""` |
| `systemd-networkd`: `Could not set hostname: Access denied` & unpredictable interface warning | DHCPv4 hostname override + `Name=wlan0`/`usb*` match | `UseHostname = false` + `Type=wlan`/`Driver=ath10k_snoc`/`WLANInterfaceType=station` |
| `qcom-spmi-rradc ... Error reading in continuous mode:-110`, `pmi8998-charger: driver failed to report 'voltage_now'` | The charger ADC does not answer. The driver returned `-ETIMEDOUT`, and journald repeated the read for 4 s. | `pkgs/kernels/patches/rradc-not-ready-no-data.patch`. Remove the power to repair the ADC. |
| `kernel: workqueue: smb_typec_work enqueued on deprecated workqueue` | `qcom_smbx.c` used Linux `<7.3` `system_wq` | `pkgs/kernels/patches/qcom-smbx-system-dfl-wq.patch` (`system_dfl_wq`) |
| `ath10k_snoc`: `status=30` comeback hangs & 5.4x PMF throughput drop | Stock WCN3990 `firmware-5.bin` omitted `ATH10K_FW_FEATURE_MFP_SUPPORT` | 1-byte verified `vamOS#133` patch in `os/modules/hardware/default.nix` (`1.05` → `5.7 MB/s`) |
| `firewall.service` failed (`xt_pkttype` missing) | Legacy iptables backend used `xt_pkttype` absent in Linux `7.3` | Native `networking.nftables.enable = true` + `logRefusedConnections = false` |
| `nixpilot-rtc-save.service` failed (`Permission denied`) | Empty `CapabilityBoundingSet` blocked writing `/data/nixpilot/rtc-offset.tmp` | Granted `CAP_DAC_OVERRIDE` in `os/modules/rtc-offset.nix` |
| `wpa_supplicant`: 4x `drop_unicast_in_l2_multicast: Read-only file system` | `ProtectKernelTunables = true` mounted `/proc/sys` read-only | Dropped `ProtectKernelTunables` on `wpa_supplicant-wlan0.service` |
| `adreno 5000000.gpu`: 18x `[drm:a6xx_gmu_init] *ERROR* Mx Level 416 not found` | `sdm845.dtsi` `opp-710000000` (`TURBO_L1 = 416`) exceeded comma four RPMh MX max (`384`) | `&gpu_opp_table { /delete-node/ opp-710000000; };` in `pkgs/kernels/agnos-mainline.nix` |
| `msm_dpu` / `adreno`: early `-2` load failures for `qcom/a630_sqe.fw` & `a630_zap.mdt` | Built-in `CONFIG_DRM_MSM=y` probed at `t=0.7s` before rootfs mounted at `t=1.5s` | Embedded 81 KiB `qcom/a630_sqe.fw`, `qcom/a630_gmu.bin`, `a630_zap.{mdt,b00,b01,b02}` via `CONFIG_EXTRA_FIRMWARE` |
| `remoteproc0/1`: early `-2` load failures for `adsp.mdt` / `cdsp.mdt` | `qcom_q6v5_pas` probed before `/firmware` mounted | `boot.kernelModules` + `systemd-modules-load.after = [ "firmware.mount" ]` |

---

## 2. Remaining Benign / Hardware-Expected Warnings (44 Lines, No Action Needed)

| Log | Explanation |
|---|---|
| `[Firmware Bug]: Kernel image misaligned at boot` | Fixed in Qualcomm ABL bootloader; kernel relocates safely. |
| `ITS: No ITS available, not enabling LPIs` | SDM845 GICv3 hardware has no ITS block. |
| `adreno 5000000.gpu: supply vdd/vddcx not found, using dummy regulator` | Normal on mainline SDM845 DTS (GMU controls GPU rails directly). |
| `auxiliary aux_bridge.aux_bridge.0: deferred probe pending: failed to acquire drm_bridge` | Comma four USB-C has no DisplayPort alt-mode bridge wired. |
| `Module qcom_wdt / qcom_pbs / qcom_pd_mapper is blacklisted` | Intentional blacklists (`qcom_pd_mapper` conflicts with userspace `pd-mapper`). |
| `cdsprpcd` / `qcom,fastrpc`: `Error: dsp information is incorrect err: -1`, `adspmsgd_init failed`, `Couldn't find file cdsprpcd.farf` | Mainline `qcom,fastrpc` does not implement downstream debug/capability ioctls queried at `cdsprpcd` startup; DSP vision inference works normally. |
| `kernel: process ... (openpilot.selfd) no longer affine to cpu5` | Expected when `nixpilot-powersave` offlines big cores (`cpu4–7`) while offroad. |
| `chronyd` / `systemd-resolved` early boot DNS/NTP retries | Transient before Wi-Fi/LTE route installs; `nixpilot-chrony-burst` steps clock within seconds of link up. |
