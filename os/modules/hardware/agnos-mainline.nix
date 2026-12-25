# Mainline Linux 7.3 hardware profile for comma four (mici, commaai/agnos-builder#779):
# native NixOS fileSystems, boot.kernelModules, systemd-tmpfiles, udev rules, and native
# Qualcomm QRTR systemd units (tqftpserv, pd-mapper, rmtfs) without closed vendor daemons.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
  npPkgs = cfg.pkgs;
  fwPkgs = cfg.firmwarePkgs;
  alsaUtils = npPkgs.alsa-utils-minimal;
  inherit (import ../lib/sandbox.nix { inherit lib; }) mkMainlineSandbox;

  mainlineRmtfsStage = pkgs.writeShellScript "nixpilot-rmtfs-stage" (
    builtins.readFile ./scripts/rmtfs-stage.sh
  );
  kexecPrepScript = pkgs.writeShellScript "nixpilot-kexec-prep" (
    builtins.readFile ./scripts/kexec-prep.sh
  );
  kexecLoadScript = pkgs.writeShellScript "nixpilot-kexec-load" (
    builtins.readFile ./scripts/kexec-load.sh
  );
  nixpilotKexec = pkgs.writeShellScriptBin "nixpilot-kexec" ''
    set -euo pipefail
    target="''${1:-}"
    if [ -z "$target" ] && [ -L /sbin/init ]; then
      target=$(${pkgs.coreutils}/bin/dirname "$(${pkgs.coreutils}/bin/readlink -f /sbin/init)")
    fi
    if [ -z "$target" ] || [ ! -f "$target/kernel" ]; then
      target=$(${pkgs.coreutils}/bin/readlink -f /run/current-system)
    fi
    if [ ! -f "$target/kernel" ]; then
      echo "nixpilot-kexec: could not find kernel image in $target" >&2
      exit 1
    fi
    echo "nixpilot-kexec: loading $target/kernel (--dtb=/sys/firmware/fdt --reuse-cmdline)"
    ${pkgs.kexec-tools}/bin/kexec -l "$target/kernel" --dtb=/sys/firmware/fdt --reuse-cmdline
    exec ${config.systemd.package}/bin/systemctl kexec
  '';
  xblSplashImage = lib.optionalString (cfg.splashImage != null) (
    pkgs.runCommand "nixpilot-xbl-splash.img"
      {
        nativeBuildInputs = [
          (pkgs.buildPackages.python3.withPackages (p: [ p.pillow ]))
        ];
      }
      ''
        python3 ${../../../scripts/make-splash-img.py} ${cfg.splashImage} $out \
          --label-a "slot _a" \
          --label-b "slot _b"
      ''
  );
  nixpilotSyncSplash = pkgs.writeShellScriptBin "nixpilot-sync-splash" ''
    set -euo pipefail
    [ -b /dev/disk/by-partlabel/splash ] || exit 0
    ${lib.optionalString (cfg.splashImage != null) ''
      img="${xblSplashImage}"
      sz=$(${pkgs.coreutils}/bin/stat -c%s "$img")
      part_sz=$(${pkgs.util-linux}/bin/blockdev --getsize64 /dev/disk/by-partlabel/splash)
      if [ "$sz" -gt "$part_sz" ]; then
        echo "nixpilot-sync-splash: splash image ($sz bytes) exceeds partition ($part_sz bytes)" >&2
        exit 1
      fi
      want=$(${pkgs.coreutils}/bin/sha256sum "$img" | ${pkgs.gawk}/bin/awk '{print $1}')
      cur=$(${pkgs.coreutils}/bin/head -c "$sz" /dev/disk/by-partlabel/splash | ${pkgs.coreutils}/bin/sha256sum | ${pkgs.gawk}/bin/awk '{print $1}')
      if [ "$cur" != "$want" ]; then
        echo "nixpilot-sync-splash: updating /dev/disk/by-partlabel/splash ($sz bytes, sha256=''${want:0:12})"
        ${pkgs.coreutils}/bin/dd if="$img" of=/dev/disk/by-partlabel/splash bs=4096 conv=fsync status=none
        got=$(${pkgs.coreutils}/bin/head -c "$sz" /dev/disk/by-partlabel/splash | ${pkgs.coreutils}/bin/sha256sum | ${pkgs.gawk}/bin/awk '{print $1}')
        if [ "$got" != "$want" ]; then
          echo "nixpilot-sync-splash: splash partition read-back mismatch ($got != $want)" >&2
          exit 1
        fi
      fi
    ''}
    ${lib.optionalString cfg.patchXblSplash ''
      # Only patch the INACTIVE xbl slot by default (pass --all-slots manually to patch both)
      # so A/B primary bootloader redundancy is never jeopardized in a single live switch.
      active_slot=$(${pkgs.gnused}/bin/sed -n 's/.*androidboot\.slot_suffix=_\([ab]\).*/\1/p' /proc/cmdline)
      slots=""
      if [ "''${1:-}" = "--all-slots" ]; then
        slots="a b"
      elif [ "$active_slot" = "a" ]; then
        slots="b"
      elif [ "$active_slot" = "b" ]; then
        slots="a"
      else
        echo "nixpilot-sync-splash: cannot determine active slot; pass --all-slots to override" >&2
        exit 0
      fi
      for slot in $slots; do
        dev="/dev/disk/by-partlabel/xbl_$slot"
        [ -b "$dev" ] || continue
        ${cfg.python}/bin/python3 ${../../../scripts/patch-xbl-splash.py} \
          --slot "$slot" --brightness 0xA5 --in-place-if-needed "$dev" "$dev"
      done
    ''}
  '';
  netplanWifiLib = pkgs.writeTextDir "netplan_wifi.py" (builtins.readFile ../scripts/netplan_wifi.py);
  migrateWifiToWpa = pkgs.writeScript "migrate-wifi-to-wpa" ''
    #!${cfg.python}/bin/python3
    import sys
    sys.path.insert(0, "${netplanWifiLib}")
    ${builtins.readFile ../scripts/migrate-wifi-to-wpa.py}
  '';
  slotMountScript = pkgs.writeShellScript "nixpilot-slot-mounts" ''
    set -euo pipefail
    mp=${pkgs.util-linux}/bin/mountpoint
    if "$mp" -q /firmware && "$mp" -q /dsp; then
      exit 0
    fi
    slot=$(${pkgs.gnused}/bin/sed -n 's/.*androidboot\.slot_suffix=\(_[ab]\)\([[:space:]]\|$\).*/\1/p' /proc/cmdline | ${pkgs.coreutils}/bin/head -n 1)
    case "$slot" in
      _a|_b) ;;
      *) slot="_a" ;;
    esac

    find_part() {
      local want="$1"
      if [ -b "/dev/disk/by-partlabel/$want" ]; then
        printf '%s\n' "/dev/disk/by-partlabel/$want"
        return 0
      fi
      for uevent_file in /sys/class/block/[sv]d[a-f][0-9]*/uevent; do
        [ -r "$uevent_file" ] || continue
        local dev="''${uevent_file#/sys/class/block/}"
        dev="''${dev%/uevent}"
        while IFS='=' read -r k v; do
          if [ "$k" = "PARTNAME" ] && [ "$v" = "$want" ] && [ -b "/dev/$dev" ]; then
            printf '/dev/%s\n' "$dev"
            return 0
          fi
        done < "$uevent_file"
      done
      return 1
    }

    if ! "$mp" -q /firmware; then
      if dev=$(find_part "modem$slot"); then
        ${pkgs.coreutils}/bin/mkdir -p /firmware
        ${pkgs.util-linux}/bin/mount -t vfat -o ro "$dev" /firmware || true
      fi
    fi
    if ! "$mp" -q /dsp; then
      if dev=$(find_part "dsp$slot"); then
        ${pkgs.coreutils}/bin/mkdir -p /dsp
        ${pkgs.util-linux}/bin/mount -t ext4 -o ro "$dev" /dsp || true
      fi
    fi
  '';
  tetherdHandler = pkgs.writeScript "nixpilot-tetherd" ''
    #!${cfg.python}/bin/python3
    import json, os, pathlib, re, subprocess, sys

    RUN_DIR = pathlib.Path("/run/openpilot-tethering")
    NET_FILE = pathlib.Path("/run/systemd/network/10-wlan0-tether.network")
    CONF_FILE = RUN_DIR / "hostapd.conf"
    SYSTEMCTL = "${config.systemd.package}/bin/systemctl"
    NETWORKCTL = "${config.systemd.package}/bin/networkctl"

    def respond(obj):
      try:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()
      except BrokenPipeError:
        os._exit(0)

    def write_file_mode(path: pathlib.Path, text: str, mode: int, uid=None, gid=None):
      path.parent.mkdir(parents=True, exist_ok=True)
      tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
      fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
      try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
          fd = -1
          f.write(text)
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

    raw = sys.stdin.readline(16384)
    if not raw:
      sys.exit(0)
    try:
      req = json.loads(raw)
    except Exception as e:
      respond({"ok": False, "error": str(e)})
      sys.exit(0)

    op = str(req.get("op", ""))
    iface = str(req.get("iface", "wlan0"))
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,15}", iface):
      respond({"ok": False, "error": "invalid iface"})
      sys.exit(0)

    if op == "status":
      r = subprocess.run([SYSTEMCTL, "is-active", "--quiet", "openpilot-tethering.service"], check=False)
      respond({"ok": True, "active": r.returncode == 0})
    elif op == "start":
      ssid = str(req.get("ssid", "weedle")).replace("\n", "").replace("\r", "")[:32]
      pw = str(req.get("password", "")).replace("\n", "").replace("\r", "")
      if len(pw) < 8 or len(pw) > 63:
        respond({"ok": False, "error": "invalid password length"})
        sys.exit(0)
      fwd = bool(req.get("ipv4_forward", False))
      RUN_DIR.mkdir(parents=True, exist_ok=True)
      NET_FILE.parent.mkdir(parents=True, exist_ok=True)
      write_file_mode(
        CONF_FILE,
        f"interface={iface}\ndriver=nl80211\nssid={ssid}\nhw_mode=g\nchannel=6\n"
        f"ieee80211n=1\nwmm_enabled=1\nauth_algs=1\nwpa=2\nwpa_key_mgmt=WPA-PSK\n"
        f"rsn_pairwise=CCMP\nwpa_passphrase={pw}\n",
        0o600,
      )
      write_file_mode(
        NET_FILE,
        f"[Match]\nType=wlan\nDriver=ath10k_snoc\nWLANInterfaceType=ap\n\n"
        f"[Network]\nAddress=192.168.43.1/24\nDHCPServer=yes\n"
        f"IPMasquerade={'ipv4' if fwd else 'no'}\nConfigureWithoutCarrier=yes\n\n"
        f"[DHCPServer]\nEmitRouter=yes\nEmitDNS=yes\n",
        0o644,
      )
      try:
        pathlib.Path("/proc/sys/net/ipv4/ip_forward").write_text("1\n" if fwd else "0\n")
      except OSError:
        pass
      subprocess.run([NETWORKCTL, "reload"], check=False, timeout=5)
      r = subprocess.run([SYSTEMCTL, "restart", "openpilot-tethering.service"], check=False, timeout=10)
      if r.returncode != 0:
        NET_FILE.unlink(missing_ok=True)
        try:
          pathlib.Path("/proc/sys/net/ipv4/ip_forward").write_text("0\n")
        except OSError:
          pass
        subprocess.run([NETWORKCTL, "reload"], check=False, timeout=5)
        respond({"ok": False, "error": f"openpilot-tethering restart failed (rc={r.returncode})"})
        sys.exit(0)
      subprocess.run([NETWORKCTL, "reconfigure", iface], check=False, timeout=5)
      respond({"ok": True})
    elif op == "stop":
      subprocess.run([SYSTEMCTL, "stop", "openpilot-tethering.service"], check=False, timeout=10)
      NET_FILE.unlink(missing_ok=True)
      try:
        pathlib.Path("/proc/sys/net/ipv4/ip_forward").write_text("0\n")
      except OSError:
        pass
      subprocess.run([NETWORKCTL, "reload"], check=False, timeout=5)
      subprocess.run([NETWORKCTL, "reconfigure", iface], check=False, timeout=5)
      subprocess.run([SYSTEMCTL, "start", f"wpa_supplicant-{iface}.service"], check=False, timeout=10)
      respond({"ok": True})
    elif op in ("renew", "reconfigure"):
      r = subprocess.run([NETWORKCTL, op, iface], check=False, timeout=5)
      respond({"ok": r.returncode == 0})
    elif op == "reload":
      r = subprocess.run([NETWORKCTL, "reload"], check=False, timeout=5)
      respond({"ok": r.returncode == 0})
    elif op == "save_json":
      TARGETS = {
        "metered": (pathlib.Path("/data/etc/wifi_metered.json"), 0o664),
        "tethering": (pathlib.Path("/data/etc/wifi_tethering.json"), 0o600),
      }
      target_info = TARGETS.get(str(req.get("target", "")))
      data = req.get("data")
      if target_info is None or not isinstance(data, dict):
        respond({"ok": False, "error": "invalid save_json request"})
        sys.exit(0)
      path, mode = target_info
      uid = gid = None
      try:
        import pwd
        pw = pwd.getpwnam("comma")
        uid, gid = pw.pw_uid, pw.pw_gid
      except (KeyError, OSError):
        pass
      write_file_mode(path, json.dumps(data, indent=2, sort_keys=True) + "\n", mode, uid=uid, gid=gid)
      respond({"ok": True})
    else:
      respond({"ok": False, "error": f"unknown op {op}"})
  '';
  chronyRouteWatcher = pkgs.writeShellScript "nixpilot-chrony-burst" ''
    set -u
    trigger_burst() {
      ${config.services.chrony.package}/bin/chronyc onoffline >/dev/null 2>&1 || true
      ${config.services.chrony.package}/bin/chronyc burst 4/4 >/dev/null 2>&1 || true
    }
    if ${pkgs.iproute2}/bin/ip route show default 2>/dev/null | ${pkgs.gnugrep}/bin/grep -q '^default '; then
      trigger_burst
    fi
    exec ${pkgs.iproute2}/bin/ip -o monitor route | while IFS= read -r line; do
      case "$line" in
        default\ *|unicast\ default\ *)
          trigger_burst
          ;;
      esac
    done
  '';

  # Compatibility shim translating legacy `abctl` flags to nixpkgs `qbootctl`
  # (keeps openpilot hardware.h, agnos.py, and flash.sh working without Python abctl).
  abctlCompat = pkgs.writeShellScriptBin "abctl" ''
    set -euo pipefail
    cmd=""
    arg=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --boot_slot|--set_success|--version)
          cmd="$1"
          shift
          ;;
        --set_active|--set_unbootable)
          cmd="$1"
          arg="''${2:?missing slot argument for $1}"
          shift 2
          ;;
        --dbg)
          shift 2
          ;;
        *)
          echo "abctl: unsupported argument: $1" >&2
          exit 2
          ;;
      esac
    done
    case "$cmd" in
      --boot_slot)
        for tok in $(cat /proc/cmdline 2>/dev/null || true); do
          case "$tok" in
            androidboot.slot_suffix=*)
              printf '%s\n' "''${tok#androidboot.slot_suffix=}"
              exit 0
              ;;
          esac
        done
        exec ${pkgs.qbootctl}/bin/qbootctl -x
        ;;
      --set_active)
        ${pkgs.qbootctl}/bin/qbootctl -s "$arg"
        slot="a"
        [ "$arg" = "1" ] && slot="b"
        echo "setting /dev/disk/by-partlabel/xbl_''${slot} lun as boot lun"
        ;;
      --set_success)
        exec ${pkgs.qbootctl}/bin/qbootctl -m
        ;;
      --set_unbootable)
        exec ${pkgs.qbootctl}/bin/qbootctl -u "$arg"
        ;;
      --version)
        echo "Version: v1.0 (qbootctl)"
        ;;
      *)
        echo "usage: abctl [--boot_slot | --set_active N | --set_success | --set_unbootable N]" >&2
        exit 2
        ;;
    esac
  '';
in
{
  imports = [ ./stage2-init.nix ];

  config = lib.mkIf (cfg.kernel == "agnos-mainline") {
    boot.kernelPackages = npPkgs.agnosMainlineKernelPackagesFor cfg.camera;
    # Enforce mainline module blacklists in userspace (/etc/modprobe.d) instead of kernel cmdline
    # `module_blacklist=` so udev skips them cleanly without kernel KERN_ERR "is blacklisted" noise.
    boot.blacklistedKernelModules = [
      "qcom_rng"
      "qcom_eud"
      "qcom_pbs"
      "qcom_pd_mapper"
      "pmic_glink"
      "qcom_usb_vbus_regulator"
      "nvmem_sec_qfprom"
      "pm8916_wdt"
    ]
    ++ lib.optional (!(cfg.dsp.enable or false)) "fastrpc";
    # Defer qcom_q6v5_pas and venus_core from udev coldplug (before firmware.mount) to boot.service
    # (After=firmware.mount) via explicit `modprobe` so adsp/cdsp and Venus V4L2 video codec probe
    # cleanly on first try with zero -ENOENT/-EINVAL races.
    boot.extraModprobeConfig = ''
      blacklist qcom_q6v5_pas
      blacklist venus_core
    '';
    boot.kernelModules = [
      "qcom_wdt"
      "qrtr"
      "qrtr_smd"
      "qrtr_tun"
      "qcom_q6v5_mss"
      "ath10k_snoc"
      "snd_soc_spdif_tx"
      "snd_soc_spdif_rx"
      "snd_soc_sdm845"
    ];

    # Arm SDM845 APSS hardware watchdog (qcom_wdt @ 17980000.watchdog; 31s max @ 32.768 kHz sleep_clk,
    # qcom_scm download_mode=off -> clean hard reset on runtime freeze, shutdown/reboot, or kexec hang).
    systemd.settings.Manager = {
      RuntimeWatchdogSec = "30s";
      RebootWatchdogSec = "30s";
      KExecWatchdogSec = "30s";
    };

    system.activationScripts.agnosHardwareMainline = lib.stringAfter [ "agnosHardware" ] ''
      # Point firmware_class.path directly at /firmware/image so pd-mapper (modemuw.jsn / adspua.jsn),
      # tqftpserv, and kernel remoteproc firmware loading find modem/ADSP/Venus/zap blobs directly,
      # while /lib/firmware exposes the linux-firmware subset (ath10k WCN3990, a630, qca BT).
      if [ -e /sys/module/firmware_class/parameters/path ]; then
        echo -n "/firmware/image" > /sys/module/firmware_class/parameters/path
      fi
      mkdir -p /lib && ln -sfn ${fwPkgs.mainlineFirmware}/lib/firmware /lib/firmware
    '';

    system.activationScripts.nixpilotSplash = lib.stringAfter [ "agnosHardwareMainline" ] ''
      # Sync dual-slot XBL splash partition + unsigned XBL EnvDxe/brightness patch only during
      # live switch-to-configuration (never during early boot) and only when content differs.
      if [ -n "''${NIXOS_ACTION:-}" ] && [ -b /dev/disk/by-partlabel/splash ]; then
        ${nixpilotSyncSplash}/bin/nixpilot-sync-splash || true
      fi
    '';

    # Mask unused systemd generators on comma four (keep fstab, getty, debug, run).
    systemd.generators = {
      systemd-bless-boot-generator = "/dev/null";
      systemd-clonesetup-generator = "/dev/null";
      systemd-cryptsetup-generator = "/dev/null";
      systemd-factory-reset-generator = "/dev/null";
      systemd-gpt-auto-generator = "/dev/null";
      systemd-hibernate-resume-generator = "/dev/null";
      systemd-imds-generator = "/dev/null";
      systemd-import-generator = "/dev/null";
      systemd-integritysetup-generator = "/dev/null";
      systemd-ssh-generator = "/dev/null";
      systemd-system-update-generator = "/dev/null";
      systemd-tpm2-generator = "/dev/null";
      systemd-veritysetup-generator = "/dev/null";
    };

    # Mainline Linux device permissions and symlinks (replaces boot.sh setup_devices & uevent-helper;
    # renderD* is 0666 so Nix sandbox builds with requiredSystemFeatures = [ "qcom-gpu" ] can open it)
    services.udev.extraRules = ''
      SUBSYSTEM=="drm", KERNEL=="card*", GROUP="gpu", MODE="0660"
      SUBSYSTEM=="drm", KERNEL=="renderD*", GROUP="gpu", MODE="0666"
      SUBSYSTEM=="dma_heap", GROUP="gpu", MODE="0660"
      SUBSYSTEM=="input", KERNEL=="event*|mouse*|mice", GROUP="input", MODE="0666"
      SUBSYSTEM=="spidev", MODE="0666"
      SUBSYSTEM=="i2c-dev", GROUP="gpio", MODE="0660"
      SUBSYSTEM=="gpio", KERNEL=="gpiochip*", GROUP="gpio", MODE="0660"
      SUBSYSTEM=="rmtfs", KERNEL=="qcom_rmtfs_mem*", TAG+="systemd"
      SUBSYSTEM=="remoteproc", ACTION=="add", ATTR{recovery}="enabled"
      SUBSYSTEM=="tty", KERNEL=="ttyHS*", GROUP="gpio", MODE="0660"
      SUBSYSTEM=="tty", KERNEL=="ttyHS1", SYMLINK+="ttyHS0"
      SUBSYSTEM=="tty", KERNEL=="ttyMSM*|ttyUSB*", GROUP="dialout", MODE="0660"
      SUBSYSTEM=="tty", ATTRS{idVendor}=="2c7c", ENV{ID_USB_INTERFACE_NUM}=="02", GROUP="dialout", MODE="0660", SYMLINK+="modem_at0"
      SUBSYSTEM=="tty", ATTRS{idVendor}=="2c7c", ENV{ID_USB_INTERFACE_NUM}=="03", GROUP="dialout", MODE="0660", SYMLINK+="modem_at1"
      SUBSYSTEM=="video4linux", GROUP="video", MODE="0660"
      SUBSYSTEM=="media", GROUP="video", MODE="0660"
      SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", MODE="0664"
      KERNEL=="rfkill", MODE="0664"
      SUBSYSTEM=="block", ENV{PARTNAME}=="?*", SYMLINK+="block/bootdevice/by-name/$env{PARTNAME}"
      SUBSYSTEM=="backlight", KERNEL=="panel0-backlight", ACTION=="add|change", RUN+="${pkgs.coreutils}/bin/chmod 0666 /sys$devpath/brightness /sys$devpath/bl_power", RUN+="${pkgs.coreutils}/bin/chgrp -f video /sys$devpath/max_brightness_percent", RUN+="${pkgs.coreutils}/bin/chmod -f 0664 /sys$devpath/max_brightness_percent"
      SUBSYSTEM=="leds", ACTION=="add", RUN+="${pkgs.coreutils}/bin/chgrp -f video /sys$devpath/brightness", RUN+="${pkgs.coreutils}/bin/chmod -f 0664 /sys$devpath/brightness"
      SUBSYSTEM=="sound", KERNEL=="controlC0", ACTION=="add", RUN+="${pkgs.runtimeShell} -c 'PATH=${alsaUtils}/bin:${pkgs.coreutils}/bin ${fwPkgs.commaUserspace}/comma/sound/init_audio.sh'"
      # Modeswitch Realtek USB Wi-Fi adapters that boot in Driver CDROM Mode (e.g. BrosTrend AXE5400 0bda:1a2b -> 0bda:c832).
      # Dispatched asynchronously via systemd so udev coldplug never blocks or races with /dev/bus/usb creation.
      # Targeted by VID:PID so internal cellular modems (Quectel 2c7c:*) are never touched.
      ACTION=="add", SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="0bda", ATTR{idProduct}=="1a2b", TAG+="systemd", ENV{SYSTEMD_WANTS}+="usb-modeswitch-realtek@1a2b.service"
      ACTION=="add", SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="0bda", ATTR{idProduct}=="b711", TAG+="systemd", ENV{SYSTEMD_WANTS}+="usb-modeswitch-realtek@b711.service"
    ''
    + lib.optionalString (!config.networking.networkmanager.enable) ''
      SUBSYSTEM=="net", ACTION=="add", ENV{DEVTYPE}=="wlan", SUBSYSTEMS=="usb", TAG+="systemd", ENV{SYSTEMD_WANTS}+="wpa_supplicant-usb@$name.service"
    '';

    services.udev.packages = [
      # Skip all 60-persistent-storage.rules (blkid, scsi_id, path_id) on internal Qualcomm UFS
      # disks/partitions (sd[a-f]*); create /dev/disk/by-partlabel/* directly from the kernel's
      # GPT PARTNAME uevent. External USB drives (sd[g-z]*) still get full persistent-storage rules.
      (pkgs.writeTextDir "lib/udev/rules.d/59-nixpilot-skip-blkid.rules" ''
        SUBSYSTEM=="block", KERNEL=="[sv]d[a-f]*", ENV{UDEV_DISABLE_PERSISTENT_STORAGE_RULES_FLAG}="1"
        SUBSYSTEM=="block", ENV{DEVTYPE}=="partition", KERNEL=="[sv]d[a-f]*", ENV{PARTNAME}=="?*", SYMLINK+="disk/by-partlabel/$env{PARTNAME}"
      '')
      # Run after 99-systemd.rules to clear SYSTEMD_WANTS for masked systemd-backlight@ on panel0-backlight.
      (pkgs.writeTextDir "lib/udev/rules.d/99-zz-nixpilot-backlight.rules" ''
        SUBSYSTEM=="backlight", KERNEL=="panel0-backlight", ENV{SYSTEMD_WANTS}=""
      '')
    ];

    # Native NixOS mounts replacing boot.sh's mount_* functions on mainline Linux 7.3.
    # Factory Qualcomm/comma GPT partitions use nofail + x-systemd.before=local-fs.target + 5s timeout
    # so real hardware mounts all partitions before local-fs.target while QEMU VM tests never hang.
    # (/cache is intentionally omitted now that systemd-pstore.service replaces agnos-debug.service.)
    fileSystems = {
      "/" = {
        options = [
          "defaults"
          "discard"
        ];
      };
      "/tmp" = {
        device = "tmpfs";
        fsType = "tmpfs";
        options = [
          "rw"
          "nosuid"
          "nodev"
          "size=150M"
          "nr_inodes=1M"
          "mode=1777"
        ];
      };
      "/dev/shm" = {
        device = "tmpfs";
        fsType = "tmpfs";
        options = [
          "nosuid"
          "nodev"
          "nr_inodes=1M"
        ];
      };
      # /firmware (modem_<slot>) and /dsp (dsp_<slot>) are mounted slot-aware by stage2-init.c
      # (with nixpilot-slot-mounts.service as fallback) rather than hardcoded *_a fstab entries.
      "/persist" = {
        device = "/dev/disk/by-partlabel/persist";
        fsType = "squashfs";
        noCheck = true;
        options = [
          "ro"
          "nosuid"
          "nodev"
          "noexec"
          "nofail"
          "x-systemd.device-timeout=5s"
          "x-systemd.before=local-fs.target"
        ];
      };
      "/data" = {
        device = "/dev/disk/by-partlabel/userdata";
        fsType = "ext4";
        noCheck = true;
        options = [
          "discard"
          "noatime"
          "nodiratime"
          "nosuid"
          "nodev"
          "nofail"
          "x-systemd.device-timeout=5s"
          "x-systemd.before=local-fs.target"
        ];
      };
      # Persist systemd journals on /data/log/journal/<slot-machine-id> so sda6/sda7 stay
      # write-quiescent while driving; `nofail` falls back to /var/log/journal on the root slot
      # automatically if /data fails to mount.
      "/var/log/journal" = {
        device = "/data/log/journal";
        fsType = "none";
        options = [
          "bind"
          "nofail"
          "x-systemd.requires-mounts-for=/data"
          "x-systemd.before=systemd-journal-flush.service"
        ];
      };
    };

    # Ensure /data subdirs exist on a fresh userdata partition so ProtectSystem=strict units
    # (tqftpserv, wpa_supplicant-wlan0, journald) never hit EROFS on first boot.
    systemd.tmpfiles.rules = [
      "d /data 0755 comma comma -"
      "D /data/tmp 0755 comma comma -"
      "d /data/ssh 0755 comma comma -"
      "d /data/persist 0755 root root -"
      "d /data/etc 0755 root root -"
      "d /data/etc/wpa_supplicant 0750 root root -"
      "d /data/log/journal 2755 root systemd-journal -"
      "d /run/openpilot-tethering 0755 root root -"
      "w- /sys/class/firmware/timeout - - - - 1"
      "w- /sys/class/graphics/fb0/blank - - - - 0"
    ];

    # Stage 2 perlless boot: mount /etc via erofs + overlayfs (eliminates Perl setup-etc.pl in stage-2)
    # and manage users with Rust userborn (eliminates Perl update-users-groups.pl).
    # Keep users.mutableUsers = true so userborn skips 10 sequential umount/mount --bind -o ro forks
    # (~280ms directly on systemd-udevd/magic/comma critical path) while still syncing declarative users.
    # Leave time.timeZone unmanaged so LTE NITZ updates /etc/localtime in /.rw-etc/upper dynamically.
    # Default quietBoot on mainline (quiet loglevel=3, no fbcon/tty0) for fast silent boot straight to splash.
    system.etc.overlay.enable = lib.mkDefault true;
    time.timeZone = lib.mkDefault null;
    users.mutableUsers = lib.mkDefault true;
    services.userborn.enable = lib.mkDefault true;
    services.userborn.importLegacyState = lib.mkDefault false;
    services.fstrim.enable = lib.mkDefault true;
    nixpilot.quietBoot = lib.mkDefault true;

    users.groups = {
      render = { };
      i2c = { };
    };
    users.users.comma.extraGroups = [
      "render"
      "input"
      "i2c"
    ];
    environment.etc."asound.conf".source = "${fwPkgs.commaUserspace}/etc/asound.conf";
    nixpilot.cellularMode = lib.mkDefault "ecm";

    # Replace NetworkManager + D-Bus Wi-Fi stack with systemd-networkd (Varlink) + wpa_supplicant
    # Unix control socket + hostapd (commaai/openpilot#37752).
    networking.networkmanager.enable = lib.mkOverride 900 false;
    networking.useNetworkd = lib.mkDefault true;
    # Enable native nftables stateful firewall on mainline (Linux 7.3 has CONFIG_NF_TABLES=y
    # without xt_pkttype or NFT_LOG): allow SSH, mDNS (via avahi.openFirewall), and openpilot
    # hotspot DHCP; Tailscale, wifi-ap, nav-bridge, and jetlink open their own ports.
    # Loose reverse-path filtering is already handled by sysctl net.ipv4.conf.all.rp_filter = 2.
    networking.nftables.enable = lib.mkOverride 900 true;
    networking.firewall = {
      enable = lib.mkOverride 900 true;
      checkReversePath = false;
      logRefusedConnections = false;
      allowedTCPPorts = [ 22 ];
      allowedUDPPorts = [ 67 ];
    };
    services.avahi.openFirewall = lib.mkDefault true;
    systemd.network.wait-online.enable = lib.mkDefault false;
    systemd.network.networks = {
      # External USB Wi-Fi adapters (e.g. BrosTrend AXE5400 / rtw89_8852cu, mt7921u, mt7925u)
      # get lower route metric than onboard wlan0 so traffic automatically prefers USB Wi-Fi 6E/7
      # when plugged in and seamlessly falls back to wlan0 when unplugged.
      "15-usb-wlan" = {
        matchConfig = {
          Type = "wlan";
          Driver = "!ath10k_snoc";
          WLANInterfaceType = "station";
        };
        networkConfig = {
          DHCP = "yes";
          IgnoreCarrierLoss = "3s";
        };
        dhcpV4Config = {
          RouteMetric = 50;
          UseHostname = false;
        };
        ipv6AcceptRAConfig.RouteMetric = 50;
        linkConfig.RequiredForOnline = "no";
      };
      "20-wlan0" = {
        matchConfig = {
          Type = "wlan";
          Driver = "ath10k_snoc";
          WLANInterfaceType = "station";
        };
        networkConfig = {
          DHCP = "yes";
          IgnoreCarrierLoss = "3s";
        };
        dhcpV4Config = {
          RouteMetric = 100;
          UseHostname = false;
        };
        ipv6AcceptRAConfig.RouteMetric = 100;
        linkConfig.RequiredForOnline = "no";
      };
      "30-cellular-ecm" = lib.mkIf (cfg.cellularMode == "ecm") {
        matchConfig.Driver = "cdc_ether";
        networkConfig.DHCP = "yes";
        dhcpV4Config = {
          RouteMetric = 1000;
          UseHostname = false;
        };
        ipv6AcceptRAConfig.RouteMetric = 1000;
        linkConfig.RequiredForOnline = "no";
      };
      "40-usb-tether" = {
        matchConfig.Driver = "rndis_host cdc_ncm";
        networkConfig.DHCP = "yes";
        dhcpV4Config = {
          RouteMetric = 200;
          UseHostname = false;
        };
        ipv6AcceptRAConfig.RouteMetric = 200;
        linkConfig.RequiredForOnline = "no";
      };
      "50-wired" = {
        matchConfig = {
          Type = "ether";
          Driver = "!cdc_ether !rndis_host !cdc_ncm !g_ether";
        };
        networkConfig.DHCP = "yes";
        dhcpV4Config = {
          RouteMetric = 150;
          UseHostname = false;
        };
        ipv6AcceptRAConfig.RouteMetric = 150;
        linkConfig.RequiredForOnline = "no";
      };
      # Leave ConfigFS USB Ethernet gadget (usb-gadget.nix) and legacy ppp/wwan unmanaged.
      "60-usb-gadget-unmanaged" = {
        matchConfig.Type = "gadget ppp wwan";
        linkConfig.Unmanaged = true;
      };
    };

    nixpilot.extraEnv = {
      # Keep Adreno 630 at max OPP (675 MHz) while onroad so simple_ondemand downclocking
      # never spikes modeld past 50 ms (dropping a frame -> cameraOdometry invalid -> locationdTemporaryError);
      # hardwared still restores simple_ondemand (257 MHz) automatically when powersave_enabled is true.
      QCOM_GPU_GOV = "performance";
    }
    // lib.optionalAttrs (cfg.camera == "camss-pix") {
      CAMSS_MODE = cfg.cameraMode;
    };

    # Open-source mainline Qualcomm QRTR daemons (rmtfs, tqftpserv, pd-mapper, qrtr),
    # qbootctl (+ abctl compat shim), hostapd (for openpilot UI tethering), and hardware diagnostics.
    environment.systemPackages = [
      abctlCompat
      pkgs.hostapd
      pkgs.wpa_supplicant
      pkgs.qrtr
      npPkgs.tqftpserv
      npPkgs.pd-mapper
      pkgs.rmtfs
      pkgs.qbootctl
      pkgs.libgpiod
      pkgs.usb-modeswitch
      (pkgs.v4l-utils.override {
        withGUI = false;
        withBPF = false;
      })
      pkgs.i2c-tools
      pkgs.iw
      pkgs.ethtool
      pkgs.kmod
      pkgs.iproute2
      pkgs.kexec-tools
      nixpilotKexec
      nixpilotSyncSplash
    ];

    systemd.sockets.nixpilot-tetherd = lib.mkIf (!config.networking.networkmanager.enable) {
      description = "Privileged tethering/networkd helper socket for unprivileged openpilot WifiManager";
      wantedBy = [ "sockets.target" ];
      socketConfig = {
        ListenStream = "/run/nixpilot-tetherd/sock";
        SocketMode = "0660";
        SocketGroup = "netdev";
        DirectoryMode = "0755";
        Accept = true;
      };
    };

    systemd.paths.nixpilot-timezone = {
      description = "Watch LTE NITZ timezone updates from modem.service";
      wantedBy = [
        "paths.target"
        "modem.service"
      ];
      before = [
        "modem.service"
        "shutdown.target"
      ];
      conflicts = [ "shutdown.target" ];
      unitConfig.DefaultDependencies = false;
      pathConfig.PathChanged = "/run/modem-tz/timezone";
    };

    systemd.services = {
      # Override 10-agnos-background.conf (Nice=10 / IOSchedulingClass=idle) on journal-flush
      # since comma.service waits on sysinit.target -> systemd-tmpfiles-setup -> systemd-journal-flush.
      systemd-journal-flush.serviceConfig = {
        Nice = 0;
        IOSchedulingClass = "best-effort";
        IOSchedulingPriority = 4;
      };

      # Slot-aware fallback mount for /firmware (modem_<slot>) and /dsp (dsp_<slot>) when not
      # already pre-mounted by stage2-init.c (e.g. init.sh fallback on slot _a or _b).
      nixpilot-slot-mounts = {
        description = "Mount active A/B slot /firmware and /dsp partitions if not pre-mounted";
        before = [
          "local-fs.target"
          "systemd-modules-load.service"
          "nixpilot-dsp-wake.service"
          "nixpilot-rmtfs-stage.service"
          "shutdown.target"
        ];
        conflicts = [ "shutdown.target" ];
        wantedBy = [ "local-fs.target" ];
        unitConfig.DefaultDependencies = false;
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = "${slotMountScript}";
        };
      };

      # Ensure firmware-dependent modules (qcom_q6v5_pas, venus, snd_soc_sdm845) load after /firmware mounts.
      systemd-modules-load.after = [
        "nixpilot-slot-mounts.service"
        "firmware.mount"
      ];

      # Declarative hostapd unit for openpilot UI tethering (atomically stops wpa_supplicant-wlan0 via Conflicts=).
      openpilot-tethering = lib.mkIf (!config.networking.networkmanager.enable) {
        description = "openpilot Wi-Fi tethering AP (hostapd on wlan0)";
        conflicts = [ "wpa_supplicant-wlan0.service" ];
        after = [ "wpa_supplicant-wlan0.service" ];
        unitConfig.ConditionPathExists = "/run/openpilot-tethering/hostapd.conf";
        serviceConfig = {
          ExecStart = "${pkgs.hostapd}/bin/hostapd /run/openpilot-tethering/hostapd.conf";
        }
        // mkMainlineSandbox {
          caps = [
            "CAP_NET_ADMIN"
            "CAP_NET_RAW"
          ];
        };
      };

      "nixpilot-tetherd@" = lib.mkIf (!config.networking.networkmanager.enable) {
        description = "Privileged tethering/networkd helper for openpilot WifiManager";
        serviceConfig = {
          ExecStart = "${tetherdHandler}";
          StandardInput = "socket";
          StandardOutput = "socket";
        }
        // mkMainlineSandbox {
          noNewPrivileges = false;
          protectSystem = false;
          protectKernelTunables = false;
          caps = null;
        };
      };

      # Harden AGNOS-originated commaUserspace services on mainline Linux 7.3 (DynamicUser + SupplementaryGroups + Type=notify + Watchdog).
      brightnessd.serviceConfig = {
        Type = "notify";
        WatchdogSec = "30s";
        User = "";
        DynamicUser = true;
        SupplementaryGroups = [ "video" ];
      }
      // mkMainlineSandbox {
        rwPaths = [ "/sys/class/backlight" ];
        privateDevices = true;
        privateNetwork = true;
        protectKernelTunables = false;
        systemCallFilter = [
          "@system-service"
          "~@privileged"
        ];
      };

      # Start modem.service immediately once lte.service + /data + /run/chrony are ready (do not
      # serialize behind Wi-Fi/network.target). On fatal failure (unresponsive AT or watchdog timeout),
      # OnFailure=lte-reset.service performs an unprivileged hard GPIO reset and restarts modem.service.
      modem = {
        unitConfig = {
          DefaultDependencies = false;
          After = [
            "lte.service"
            "lte-reset.service"
            "local-fs.target"
            "systemd-tmpfiles-setup.service"
          ];
          Before = [ "shutdown.target" ];
          Conflicts = [ "shutdown.target" ];
          OnFailure = [ "lte-reset.service" ];
          StartLimitBurst = 5;
          StartLimitIntervalSec = 300;
        };
        serviceConfig = {
          Type = "notify";
          WatchdogSec = "60s";
          Restart = lib.mkForce "no";
          # Run as comma (with full systemd sandboxing) so /dev/shm/modem.lock matches openpilot UI
          # (lpa.py) UID 1000 under Linux fs.protected_regular=2 in sticky /dev/shm.
          User = "comma";
          Group = "comma";
          RuntimeDirectory = "modem-tz";
          SupplementaryGroups = [
            "dialout"
            "chrony"
          ];
        }
        // mkMainlineSandbox {
          rwPaths = [
            "/dev/shm"
            "-/data/etc"
            "/run/chrony"
          ];
          addressFamilies = [
            "AF_UNIX"
            "AF_NETLINK"
          ];
        };
      };

      magic = {
        # Never restart the boot splash on live NixOS switches while openpilot UI holds DRM master.
        restartIfChanged = false;
        stopIfChanged = false;
        serviceConfig = {
          # Factory OLED gamma curves are now cached by stage2-init and applied in-kernel inside
          # dwo_240x536_prepare() before DSI video mode (~15ms), avoiding magic.py's 2.9s stall.
          OpenFile = "";
          Type = "notify";
          WatchdogSec = "30s";
        }
        // mkMainlineSandbox {
          rwPaths = [
            "/tmp"
            "/sys/class/backlight"
          ];
          privateTmp = false;
          privateNetwork = true;
          protectKernelTunables = false;
          addressFamilies = [ "AF_UNIX" ];
        };
      };

      power_monitor.serviceConfig = {
        Type = "notify";
        WatchdogSec = "180s";
      }
      // mkMainlineSandbox {
        rwPaths = [
          "/data/params"
          "/var/tmp"
        ];
        privateTmp = false;
        caps = [
          "CAP_DAC_OVERRIDE"
          "CAP_SYS_BOOT"
        ];
        addressFamilies = [
          "AF_UNIX"
          "AF_NETLINK"
        ];
      };

      # Minimal declarative mainline boot.service (preserves the boot.service ordering target
      # shared with AGNOS 4.9 units): asserts SOM_ST_IO (TLMM 49) high via libgpiod (~5ms) so
      # panda/fan sees SOM awake; ADSP/CDSP/Venus remoteproc wake runs in parallel below so
      # comma.service / ui.py never waits ~350ms for DSP/video codec firmware before rendering.
      boot = {
        description = "SDM845 mainline SOM_ST_IO assertion";
        after = [ "local-fs.target" ];
        before = [
          "sysinit.target"
          "shutdown.target"
        ];
        conflicts = [ "shutdown.target" ];
        wantedBy = [ "sysinit.target" ];
        unitConfig.DefaultDependencies = false;
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = [
            "-${pkgs.bash}/bin/bash -c 'chip=$(basename /sys/bus/platform/devices/3400000.pinctrl/gpiochip* 2>/dev/null); [ -n \"$chip\" ] && ${pkgs.libgpiod}/bin/gpioset -c \"$chip\" -t0 49=1 || true'"
          ];
          TimeoutStopSec = 5;
        };
      };

      # Load deferred ADSP/CDSP/Venus modules and wake remoteprocs in parallel with UI startup
      # (runs in system.slice on cores 0-1 so it never contends with ui.py on big core 5).
      nixpilot-dsp-wake = {
        description = "SDM845 mainline ADSP/CDSP remoteproc and Venus video codec wake";
        after = [
          "local-fs.target"
          "nixpilot-slot-mounts.service"
          "firmware.mount"
          "systemd-modules-load.service"
        ];
        before = [ "shutdown.target" ];
        conflicts = [ "shutdown.target" ];
        wantedBy = [ "multi-user.target" ];
        unitConfig.DefaultDependencies = false;
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = [
            "-${pkgs.kmod}/bin/modprobe -a qcom_q6v5_pas venus_core venus_dec venus_enc"
            "-${pkgs.bash}/bin/bash -c 'for rp in /sys/class/remoteproc/remoteproc*; do case \"$(cat $rp/name 2>/dev/null)\" in adsp|cdsp) [ \"$(cat $rp/state 2>/dev/null)\" = offline ] && echo start > $rp/state || true ;; esac; done'"
          ];
          TimeoutStopSec = 5;
        };
      };

      # Native systemd replacement for mainline wifi.sh (in-kernel Linux 7.3 QRTR nameserver
      # replaces qrtr-ns; each Qualcomm daemon is supervised directly by systemd).
      nixpilot-rmtfs-stage = {
        description = "Stage compact 2 MiB EFS copies in /run/rmtfs for Qualcomm rmtfs";
        after = [
          "nixpilot-slot-mounts.service"
          "firmware.mount"
        ];
        wants = [ "nixpilot-slot-mounts.service" ];
        before = [ "shutdown.target" ];
        conflicts = [ "shutdown.target" ];
        restartIfChanged = false;
        stopIfChanged = false;
        unitConfig = {
          DefaultDependencies = false;
          ConditionPathExists = "/firmware/image";
        };
        path = [ pkgs.coreutils ];
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = "${mainlineRmtfsStage}";
        };
      };

      tqftpserv = {
        description = "Qualcomm QRTR TFTP server";
        after = [
          "nixpilot-rmtfs-stage.service"
          "data.mount"
        ];
        requires = [ "nixpilot-rmtfs-stage.service" ];
        wants = [ "data.mount" ];
        before = [ "shutdown.target" ];
        conflicts = [ "shutdown.target" ];
        restartIfChanged = false;
        stopIfChanged = false;
        unitConfig = {
          DefaultDependencies = false;
          ConditionPathExists = "/firmware/image";
        };
        serviceConfig = {
          Type = "notify";
          WatchdogSec = "90s";
          ExecStartPre = "${pkgs.coreutils}/bin/install -d -m 0755 /data/persist /data/persist/hlos_rfs /data/persist/hlos_rfs/shared /data/persist/rfs /data/persist/rfs/shared /data/persist/rfs/msm /data/persist/rfs/msm/adsp /data/persist/rfs/msm/mpss";
          ExecStart = "${npPkgs.tqftpserv}/bin/tqftpserv";
          StateDirectory = "tqftpserv";
          Restart = "always";
          RestartSec = 1;
        }
        // mkMainlineSandbox {
          rwPaths = [
            "-/data"
            "-/data/persist"
            "/var/lib/tqftpserv"
          ];
          privateDevices = true;
          memoryDenyWriteExecute = true;
          caps = [
            "CAP_NET_ADMIN"
            "CAP_DAC_OVERRIDE"
          ];
          addressFamilies = [
            "AF_QIPCRTR"
            "AF_UNIX"
          ];
        };
      };

      pd-mapper = {
        description = "Qualcomm QRTR Protection Domain mapper";
        after = [ "nixpilot-rmtfs-stage.service" ];
        requires = [ "nixpilot-rmtfs-stage.service" ];
        before = [ "shutdown.target" ];
        conflicts = [ "shutdown.target" ];
        restartIfChanged = false;
        stopIfChanged = false;
        unitConfig = {
          DefaultDependencies = false;
          ConditionPathExists = "/firmware/image";
        };
        serviceConfig = {
          Type = "notify";
          WatchdogSec = "90s";
          DynamicUser = true;
          ExecStart = "${npPkgs.pd-mapper}/bin/pd-mapper";
          Restart = "always";
          RestartSec = 1;
        }
        // mkMainlineSandbox {
          privateDevices = true;
          memoryDenyWriteExecute = true;
          ambientCaps = [ "CAP_NET_ADMIN" ];
          caps = [ "CAP_NET_ADMIN" ];
          addressFamilies = [
            "AF_QIPCRTR"
            "AF_UNIX"
          ];
        };
      };

      # rmtfs -s boots 4080000.remoteproc (qcom_q6v5_mss, auto_boot=false) natively once EFS is staged
      # and tqftpserv/pd-mapper are listening on QRTR; ath10k_snoc receives QMI service 69 asynchronously
      # and brings up wlan0 (permanent SoC-serial MAC in kernel) with zero polling or sleeps.
      rmtfs = {
        description = "Qualcomm QRTR Remote Filesystem service";
        after = [
          "nixpilot-rmtfs-stage.service"
          "tqftpserv.service"
          "pd-mapper.service"
          "systemd-modules-load.service"
          "dev-qcom_rmtfs_mem1.device"
        ];
        requires = [ "nixpilot-rmtfs-stage.service" ];
        wants = [
          "tqftpserv.service"
          "pd-mapper.service"
        ];
        before = [ "shutdown.target" ];
        conflicts = [ "shutdown.target" ];
        wantedBy = [ "multi-user.target" ];
        restartIfChanged = false;
        stopIfChanged = false;
        unitConfig = {
          DefaultDependencies = false;
          ConditionPathExists = "/firmware/image";
        };
        serviceConfig = {
          ExecStart = "${pkgs.rmtfs}/bin/rmtfs -o /run/rmtfs -s";
          # rmtfs -s catches SIGTERM and calls do_rproc_stop() on 4080000.remoteproc (MPSS);
          # on SDM845 stopping MPSS while ath10k_snoc/TZ is live triggers an immediate hard SoC
          # reset mid-shutdown before /data unmounts, journald closes, or / remounts ro.
          # rmtfs only serves read-only /run/rmtfs copies so SIGKILL is clean and instant.
          KillSignal = "SIGKILL";
          SuccessExitStatus = "SIGKILL";
          Restart = "always";
          RestartSec = 1;
        }
        // mkMainlineSandbox {
          rwPaths = [
            "/run/rmtfs"
            "/sys/devices"
          ];
          protectKernelTunables = false;
          memoryDenyWriteExecute = true;
          caps = [
            "CAP_NET_ADMIN"
            "CAP_DAC_OVERRIDE"
          ];
          addressFamilies = [
            "AF_QIPCRTR"
            "AF_UNIX"
          ];
        };
      };

      # Run lte.sh unprivileged via DynamicUser + gpio group; hiding /sys/class/gpio forces lte.sh
      # onto its native libgpiod v2 (gpiodetect + gpioset) path so zero /sys/class/gpio pins are exported.
      # Start immediately after systemd-udev-trigger (t=~3s) in parallel with mounts & Wi-Fi;
      # lte.sh start is idempotent (skips warm-boot reset in ~30ms when modem is already enumerated)
      # and only powers off the modem on halt/poweroff (preserving tower registration across reboot).
      lte = {
        restartIfChanged = false;
        stopIfChanged = false;
        unitConfig = {
          DefaultDependencies = false;
          After = [
            "systemd-udev-trigger.service"
          ];
          Before = [
            "modem.service"
            "poweroff.target"
            "halt.target"
          ];
          Conflicts = [
            "poweroff.target"
            "halt.target"
          ];
        };
        path = [
          pkgs.libgpiod
          pkgs.usbutils
          pkgs.gawk
          pkgs.gnused
        ];
        serviceConfig = {
          Type = "oneshot";
          DynamicUser = true;
          SupplementaryGroups = [ "gpio" ];
        }
        // mkMainlineSandbox {
          inaccessiblePaths = [ "/sys/class/gpio" ];
          privateNetwork = true;
        };
      };

      # Explicit unprivileged hard GPIO reset for wedged/unresponsive modem (invoked automatically
      # via modem.service OnFailure= or manually via `systemctl start lte-reset.service`).
      lte-reset = {
        description = "Hard GPIO reset of Quectel LTE modem";
        before = [
          "modem.service"
          "shutdown.target"
        ];
        wants = [ "modem.service" ];
        conflicts = [ "shutdown.target" ];
        unitConfig = {
          DefaultDependencies = false;
          After = [ "systemd-udev-trigger.service" ];
        };
        path = [
          pkgs.libgpiod
          pkgs.usbutils
          pkgs.gawk
          pkgs.gnused
        ];
        serviceConfig = {
          Type = "oneshot";
          ExecStart = "${fwPkgs.commaUserspace}/comma/lte/lte.sh reset";
          TimeoutStartSec = "90s";
          DynamicUser = true;
          SupplementaryGroups = [ "gpio" ];
        }
        // mkMainlineSandbox {
          inaccessiblePaths = [ "/sys/class/gpio" ];
          privateNetwork = true;
        };
      };

      # Standalone wpa_supplicant on wlan0 with plain Unix control socket (/run/wpa_supplicant/wlan0,
      # GROUP=netdev) — zero D-Bus dependency; openpilot WifiManager speaks directly to it.
      # Triggered purely event-driven on sys-subsystem-net-devices-wlan0.device (zero polling/sleeps,
      # and never blocks network.target for sshd/tailscaled/chronyd/LTE).
      wpa_supplicant-wlan0 = lib.mkIf (!config.networking.networkmanager.enable) {
        description = "WPA supplicant for wlan0 (Unix control socket, no D-Bus)";
        bindsTo = [ "sys-subsystem-net-devices-wlan0.device" ];
        after = [
          "sys-subsystem-net-devices-wlan0.device"
          "network-pre.target"
        ];
        wantedBy = [ "sys-subsystem-net-devices-wlan0.device" ];
        reloadIfChanged = true;
        stopIfChanged = false;
        serviceConfig = {
          ExecStartPre = [ "-${migrateWifiToWpa}" ];
          ExecStart = "${pkgs.wpa_supplicant}/bin/wpa_supplicant -i wlan0 -c /data/etc/wpa_supplicant/wpa_supplicant-wlan0.conf -s";
          ExecReload = "${pkgs.coreutils}/bin/kill -HUP $MAINPID";
          RuntimeDirectory = "wpa_supplicant";
          RuntimeDirectoryMode = "0750";
          RuntimeDirectoryPreserve = "yes";
          Group = "netdev";
          Restart = "on-failure";
          RestartSec = 2;
        }
        // mkMainlineSandbox {
          rwPaths = [
            "-/data"
            "-/data/etc"
            "/run/wpa_supplicant"
            "/tmp"
          ];
          # Host /tmp must remain visible so wpa_supplicant can reply to WifiManager's /tmp/wpa_ctrl_* datagram sockets.
          privateTmp = false;
          protectKernelTunables = false;
          memoryDenyWriteExecute = true;
          caps = [
            "CAP_NET_ADMIN"
            "CAP_NET_RAW"
            "CAP_DAC_OVERRIDE"
            "CAP_CHOWN"
            "CAP_FOWNER"
          ];
        };
      };

      # Asynchronous modeswitch for Realtek USB Wi-Fi adapters that boot in Driver CDROM Mode (0bda:1a2b / 0bda:b711).
      "usb-modeswitch-realtek@" = {
        description = "Modeswitch Realtek USB Wi-Fi adapter (0bda:%i) out of Driver CDROM mode";
        after = [ "systemd-udevd.service" ];
        serviceConfig = {
          Type = "oneshot";
          ExecStart = "${pkgs.usb-modeswitch}/bin/usb_modeswitch -K -v 0bda -p %i";
        };
      };

      # Event-driven wpa_supplicant for external USB Wi-Fi adapters (triggered by udev on
      # SUBSYSTEM=="net", ENV{DEVTYPE}=="wlan", SUBSYSTEMS=="usb"). Reuses saved SSIDs/PSKs from
      # wpa_supplicant-wlan0.conf read-only so wlan0 stays the single writer for UI config saves.
      "wpa_supplicant-usb@" = lib.mkIf (!config.networking.networkmanager.enable) {
        description = "WPA supplicant for external USB Wi-Fi %i";
        bindsTo = [ "sys-subsystem-net-devices-%i.device" ];
        after = [
          "sys-subsystem-net-devices-%i.device"
          "local-fs.target"
          "network-pre.target"
        ];
        unitConfig.ConditionPathExists = "/data/etc/wpa_supplicant/wpa_supplicant-wlan0.conf";
        reloadIfChanged = true;
        stopIfChanged = false;
        serviceConfig = {
          ExecStart = "${pkgs.wpa_supplicant}/bin/wpa_supplicant -i %i -c /data/etc/wpa_supplicant/wpa_supplicant-wlan0.conf -s";
          ExecReload = "${pkgs.coreutils}/bin/kill -HUP $MAINPID";
          RuntimeDirectory = "wpa_supplicant";
          RuntimeDirectoryMode = "0750";
          RuntimeDirectoryPreserve = "yes";
          Group = "netdev";
          Restart = "on-failure";
          RestartSec = 2;
        }
        // mkMainlineSandbox {
          rwPaths = [
            "/run/wpa_supplicant"
            "/tmp"
          ];
          privateTmp = false;
          protectKernelTunables = false;
          memoryDenyWriteExecute = true;
          caps = [
            "CAP_NET_ADMIN"
            "CAP_NET_RAW"
            "CAP_DAC_OVERRIDE"
            "CAP_CHOWN"
            "CAP_FOWNER"
          ];
        };
      };

      # Apply validated LTE NITZ timezone from /run/modem-tz/timezone to /etc/localtime (persists
      # in /.rw-etc/upper across reboots/switches while keeping modem.service 100% unprivileged).
      nixpilot-timezone = {
        description = "Apply LTE NITZ timezone to /etc/localtime";
        serviceConfig = {
          Type = "oneshot";
          ExecStart = pkgs.writeShellScript "nixpilot-timezone" ''
            set -euo pipefail
            [ -r /run/modem-tz/timezone ] || exit 0
            IFS= read -r tz < /run/modem-tz/timezone || true
            case "$tz" in
              UTC|Etc/GMT[+-][1-9]|Etc/GMT[+-]1[0-4]|America/St_Johns|Asia/Tehran|Asia/Kabul|Asia/Kolkata|Asia/Kathmandu|Asia/Yangon|Australia/Darwin|Australia/Adelaide|Pacific/Chatham) ;;
              *)
                echo "nixpilot-timezone: ignoring invalid timezone: $tz" >&2
                exit 1
                ;;
            esac
            target="/etc/zoneinfo/$tz"
            [ -f "$target" ] || exit 1
            cur="$(${pkgs.coreutils}/bin/readlink /etc/localtime 2>/dev/null || true)"
            if [ "$cur" != "$target" ]; then
              ${pkgs.coreutils}/bin/ln -sfn "$target" /etc/localtime
              echo "nixpilot-timezone: /etc/localtime -> $target"
            fi
          '';
        }
        // mkMainlineSandbox {
          rwPaths = [ "/etc" ];
          privateDevices = true;
          privateNetwork = true;
        };
      };

      # SDM845 pre-kexec DSP/MPSS/Wi-Fi teardown: ordered After=rmtfs/tqftpserv/pd-mapper so on
      # shutdown (inverse order) ExecStop runs while QRTR daemons are still alive, stopping
      # ADSP/CDSP/MPSS cleanly (~320 ms) and unbinding ath10k_snoc/qcom-venus before rmtfs stops.
      # Exits immediately on normal reboot/poweroff/halt (zero boot or reboot overhead).
      nixpilot-kexec-prep = {
        description = "SDM845 pre-kexec DSP/MPSS/Wi-Fi teardown";
        wantedBy = [ "multi-user.target" ];
        after = [
          "rmtfs.service"
          "tqftpserv.service"
          "pd-mapper.service"
        ];
        before = [ "shutdown.target" ];
        conflicts = [ "shutdown.target" ];
        restartIfChanged = false;
        stopIfChanged = false;
        unitConfig.DefaultDependencies = false;
        path = [
          config.systemd.package
          pkgs.coreutils
          pkgs.gnugrep
          pkgs.iproute2
        ];
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = "${pkgs.coreutils}/bin/true";
          ExecStop = "${kexecPrepScript}";
        };
      };

      # Override NixOS's stock prepare-kexec.service (which assumes initrd and /nix/var/nix/profiles/system)
      # to unbind qcom_rmtfs_mem after rmtfs stops and load the active kernel + live FDT (when invoked
      # via `systemctl isolate kexec.target` without a pre-loaded kernel).
      # Note: never pre-load kexec at boot, because systemd's `reboot` redirects to kexec.target
      # whenever /sys/kernel/kexec_loaded == 1 (which would bypass XBL/ABL & boot.img switches).
      prepare-kexec = {
        after = [
          "rmtfs.service"
          "nixpilot-kexec-prep.service"
        ];
        before = [ "systemd-kexec.service" ];
        path = [
          pkgs.kexec-tools
          pkgs.coreutils
        ];
        script = lib.mkForce ''
          exec ${kexecLoadScript}
        '';
      };

      # Since qcom_wdt is a loadable module (loaded by systemd-modules-load after PID 1 startup),
      # PID 1's initial RuntimeWatchdogSec check misses /dev/watchdog0. Nudge RuntimeWatchdogUSec
      # via D-Bus once /dev/watchdog0 exists so PID 1 opens and starts petting it immediately
      # without a full daemon-reload.
      nixpilot-arm-watchdog = {
        description = "Arm systemd hardware watchdog after qcom_wdt module loads";
        after = [
          "systemd-modules-load.service"
          "dbus.socket"
        ];
        wants = [ "dbus.socket" ];
        wantedBy = [ "multi-user.target" ];
        unitConfig.ConditionPathExists = "/dev/watchdog0";
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = pkgs.writeShellScript "nixpilot-arm-watchdog" ''
            busctl=${config.systemd.package}/bin/busctl
            last=$($busctl get-property org.freedesktop.systemd1 /org/freedesktop/systemd1 \
              org.freedesktop.systemd1.Manager WatchdogLastPingTimestampMonotonic 2>/dev/null || true)
            case "$last" in
              *"18446744073709551615"*)
                $busctl set-property org.freedesktop.systemd1 /org/freedesktop/systemd1 \
                  org.freedesktop.systemd1.Manager RuntimeWatchdogUSec t 29000000
                $busctl set-property org.freedesktop.systemd1 /org/freedesktop/systemd1 \
                  org.freedesktop.systemd1.Manager RuntimeWatchdogUSec t 30000000
                ;;
            esac
          '';
        };
      };

      # Instant NTP burst whenever any interface (wlan0, ECM usb0, eth*, USB tether) installs a default route.
      nixpilot-chrony-burst =
        lib.mkIf (config.services.chrony.enable && !config.networking.networkmanager.enable)
          {
            description = "Trigger chronyd burst immediately when a default route appears";
            after = [ "chronyd.service" ];
            wants = [ "chronyd.service" ];
            wantedBy = [ "multi-user.target" ];
            serviceConfig = {
              User = "chrony";
              Group = "chrony";
              ExecStart = "${chronyRouteWatcher}";
              Restart = "always";
              RestartSec = 2;
            }
            // mkMainlineSandbox {
              rwPaths = [ "/run/chrony" ];
              privateDevices = true;
              addressFamilies = [
                "AF_NETLINK"
                "AF_UNIX"
              ];
            };
          };
    };
  };
}
