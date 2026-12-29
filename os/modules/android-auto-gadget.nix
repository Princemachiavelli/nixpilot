# Android Auto USB-Gadget (AOA / FunctionFS / AAP 1.7) + Real-Phone Android Auto Bridge
# + Waydroid Android Apps + Companion HUD / CV Sidecar module for NVIDIA Jetson Orin NX.
#
# Configures the Orin NX USB-C OTG controller (tegra-xudc) via Linux ConfigFS as an
# Android Open Accessory (VID 0x18D1, PID 0x2D00) FunctionFS gadget at /dev/ffs-aa,
# paired with:
#   - Full AAP 1.7 sender (aa_sender.py) with Jetson NVENC hardware H.264 + dual-mode mux
#   - Real-phone Android Auto Receiver/Bridge (aa_phone_bridge.py) supporting Wireless AA
#     (BlueZ RFCOMM WPP + Wi-Fi TCP :5288) and USB-A AOA host phones, usable both inside
#     Sway (AA / Split tabs via aa_phone_viewer.py) AND in zero-reencode Native Passthrough
#   - Waydroid local Android container (LineageOS 20 Android 13 GAPPS arm64, optional OTA override)
#   - Headless Sway desktop with openpilot HUD, Chromium, AA Phone tab, Split HUD+AA,
#     Waydroid Apps tab, floating terminal, and on-screen keyboard.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.orinAndroidAuto;
  phoshMode = cfg.uiBackend == "phosh";
  pbCfg = cfg.phoneBridge;
  cpCfg = cfg.carplayBridge;
  apCfg = pbCfg.wireless.ap;
  dashCfg = config.nixpilot.dashcam or { enable = false; };
  dashEnabled = dashCfg.enable or false;

  l4tGstreamer = lib.optionals (pkgs ? nvidia-jetpack && pkgs.nvidia-jetpack ? l4t-gstreamer) [
    pkgs.nvidia-jetpack.l4t-gstreamer
  ];

  gstPluginsGoodGtk = pkgs.gst_all_1.gst-plugins-good.override { gtkSupport = true; };

  gstPluginPath = lib.makeSearchPath "lib/gstreamer-1.0" (
    l4tGstreamer
    ++ (with pkgs.gst_all_1; [
      (lib.getLib gstreamer)
      gst-plugins-base
      gstPluginsGoodGtk
      gst-plugins-bad
      gst-plugins-ugly
      gst-libav
    ])
  );

  nvidiaLdPath = lib.concatStringsSep ":" (
    [ "/run/opengl-driver/lib" ] ++ map (p: "${p}/lib") l4tGstreamer
  );

  pythonWithGi = pkgs.python3.withPackages (ps: [ ps.pygobject3 ]);

  giTypelibPath = lib.makeSearchPath "lib/girepository-1.0" [
    pkgs.gobject-introspection
    pkgs.glib.out
    pkgs.gtk3
    pkgs.gdk-pixbuf
    pkgs.pango.out
    pkgs.atk
    pkgs.harfbuzz
    pkgs.gst_all_1.gstreamer.out
    pkgs.gst_all_1.gst-plugins-base
  ];

  aaScriptsDir = ../../pkgs/nixpilot-aa-gadget;

  setupScript = pkgs.writeShellScript "nixpilot-aa-gadget-setup" ''
    set -euo pipefail
    G=/sys/kernel/config/usb_gadget/${cfg.gadgetName}
    FFS_DIR=${cfg.ffsMountPoint}

    modprobe libcomposite || true
    modprobe usb_f_fs || true
    ${lib.optionalString cfg.enableDebugNcm "modprobe usb_f_ncm || true"}
    modprobe tegra-xudc || true
    modprobe uinput || true

    mountpoint -q /sys/kernel/config || mount -t configfs none /sys/kernel/config

    mkdir -p "$G"
    cd "$G"

    echo 0x18d1 > idVendor
    echo 0x2d00 > idProduct
    echo 0x0100 > bcdDevice
    echo 0x0200 > bcdUSB
    echo 0x00 > bDeviceClass
    echo 0x00 > bDeviceSubClass
    echo 0x00 > bDeviceProtocol

    mkdir -p strings/0x409
    echo "nixpilot-orin-nx" > strings/0x409/serialnumber
    echo "nixpilot" > strings/0x409/manufacturer
    echo "Orin NX Android Auto Bridge" > strings/0x409/product

    mkdir -p configs/c.1/strings/0x409
    echo "Android Auto FunctionFS" > configs/c.1/strings/0x409/configuration
    echo 500 > configs/c.1/MaxPower

    mkdir -p functions/ffs.aa
    ln -sfn "$G/functions/ffs.aa" "$G/configs/c.1/ffs.aa"

    ${lib.optionalString cfg.enableDebugNcm ''
      mkdir -p functions/ncm.usb0
      ln -sfn "$G/functions/ncm.usb0" "$G/configs/c.1/ncm.usb0"
    ''}

    mkdir -p "$FFS_DIR"
    mountpoint -q "$FFS_DIR" || mount -t functionfs aa "$FFS_DIR"

    ${lib.optionalString cfg.enableSeeedJ4012TcpciWorkaround ''
      # On Seeed reComputer Robotics J4012, J19 (USB-C ALT Mode, usb2-2) has an ANX7447
      # TCPCI controller at i2c-0 0x2c strapped for DFP by default. Switch it to UFP (Rd/Rd)
      # and disable VBUS sourcing so both USB-A-to-C and USB-C-to-C head units detect us as
      # a standard USB peripheral without back-powering VBUS.
      python3 - <<'PY' || true
      import ctypes, fcntl, os
      I2C_SLAVE_FORCE, I2C_SMBUS = 0x0706, 0x0720
      class smbus_data(ctypes.Union):
          _fields_ = [("byte", ctypes.c_uint8), ("word", ctypes.c_uint16), ("block", ctypes.c_uint8 * 34)]
      class smbus_ioctl(ctypes.Structure):
          _fields_ = [("read_write", ctypes.c_uint8), ("command", ctypes.c_uint8), ("size", ctypes.c_uint32), ("data", ctypes.POINTER(smbus_data))]
      if os.path.exists("/dev/i2c-0"):
          fd = os.open("/dev/i2c-0", os.O_RDWR)
          try:
              fcntl.ioctl(fd, I2C_SLAVE_FORCE, 0x2c)
              def rb(r):
                  d = smbus_data()
                  fcntl.ioctl(fd, I2C_SMBUS, smbus_ioctl(1, r, 2, ctypes.pointer(d)))
                  return d.byte
              def wb(r, v):
                  d = smbus_data(); d.byte = v
                  fcntl.ioctl(fd, I2C_SMBUS, smbus_ioctl(0, r, 2, ctypes.pointer(d)))
              pid = rb(0x02) | (rb(0x03) << 8)
              if pid == 0x7447:
                  wb(0x23, 0x66) # DISABLE_SRC_VBUS
                  wb(0x1a, 0x0a) # ROLE_CTRL: CC1=Rd, CC2=Rd (UFP)
                  wb(0x23, 0x99) # LOOK4CONNECTION
          except OSError:
              pass
          finally:
              os.close(fd)
      PY
    ''}

    # Explicitly switch the peripheral USB2 role-switch (usb2-2 on Robotics J4012,
    # usb2-0 on devkit) into device mode.
    for role_file in /sys/class/usb_role/usb2-*-role-switch/role; do
      if [ -w "$role_file" ]; then
        echo device > "$role_file" || true
      fi
    done

    # FunctionFS requires aa_sender.py to write descriptors/strings to ep0 BEFORE UDC bind.
    UDC=""
    for candidate in /sys/class/udc/*xudc* /sys/class/udc/*; do
      if [ -e "$candidate" ]; then
        UDC=$(basename "$candidate")
        break
      fi
    done
    mkdir -p /run/nixpilot-aa
    echo "$UDC" > /run/nixpilot-aa/udc
    echo "$G/UDC" > /run/nixpilot-aa/udc_bind_path
  '';

  teardownScript = pkgs.writeShellScript "nixpilot-aa-gadget-teardown" ''
    set -euo pipefail
    G=/sys/kernel/config/usb_gadget/${cfg.gadgetName}
    FFS_DIR=${cfg.ffsMountPoint}
    if [ -e "$G/UDC" ]; then
      echo "" > "$G/UDC" || true
    fi
    if mountpoint -q "$FFS_DIR"; then
      umount "$FFS_DIR" || true
    fi
    rm -f "$G/configs/c.1/ffs.aa" "$G/configs/c.1/ncm.usb0" || true
    rmdir "$G/configs/c.1/strings/0x409" "$G/configs/c.1" "$G/functions/ffs.aa" "$G/functions/ncm.usb0" "$G/strings/0x409" "$G" 2>/dev/null || true
  '';

  # Optional local 5 GHz / 2.4 GHz Wi-Fi AP for Wireless Android Auto phone connections
  phoneApStart = pkgs.writeShellScript "nixpilot-aa-phone-ap-start" ''
        set -euo pipefail
        IFACE=${lib.escapeShellArg apCfg.interface}
        BASE_SPEC=${lib.escapeShellArg apCfg.baseInterface}
        BASE=""
        PSK_FILE=${lib.escapeShellArg apCfg.pskFile}
        RUN_DIR=/run/nixpilot-aa-ap
        CONF="$RUN_DIR/hostapd.conf"

        mkdir -p "$RUN_DIR" "$(dirname "$PSK_FILE")"
        if [ ! -s "$PSK_FILE" ]; then
          umask 077
          head -c 64 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | cut -c1-24 > "$PSK_FILE"
          chmod 600 "$PSK_FILE"
        fi
        PSK=$(tr -d '\r\n' < "$PSK_FILE")

        find_matching_base() {
          if [ "$BASE_SPEC" = "usb" ]; then
            for cand in /sys/class/net/*/wireless; do
              [ -d "$cand" ] || continue
              cand_if=$(basename "$(dirname "$cand")")
              [ "$cand_if" = "$IFACE" ] && continue
              subsys=$(basename "$(readlink -f "/sys/class/net/$cand_if/device/subsystem" 2>/dev/null || true)")
              if [ "$subsys" = "usb" ]; then
                printf '%s\n' "$cand_if"
                return 0
              fi
            done
            return 1
          fi
          if [ -d "/sys/class/net/$BASE_SPEC/wireless" ] && [ "$BASE_SPEC" != "$IFACE" ]; then
            printf '%s\n' "$BASE_SPEC"
            return 0
          fi
          # Prefix match (e.g. baseInterface = "wlu" matches predictable USB Wi-Fi wlu1u4/wlu2u4)
          for cand in /sys/class/net/"$BASE_SPEC"*/wireless; do
            [ -d "$cand" ] || continue
            cand_if=$(basename "$(dirname "$cand")")
            if [ "$cand_if" != "$IFACE" ]; then
              printf '%s\n' "$cand_if"
              return 0
            fi
          done
          return 1
        }

        # Wait up to 15 s for the configured AP radio (e.g. Realtek USB Wi-Fi finishing usb_modeswitch)
        # before giving up or (for shared-radio virtual VIFs only) falling back to another interface.
        for _ in $(seq 1 30); do
          if BASE=$(find_matching_base); then
            break
          fi
          sleep 0.5
        done

        ${lib.optionalString (!apCfg.dedicatedRadio) ''
          # Shared-radio fallback (only after waiting for the preferred baseInterface):
          if [ -z "$BASE" ]; then
            for cand in /sys/class/net/*/wireless; do
              [ -d "$cand" ] || continue
              cand_if=$(basename "$(dirname "$cand")")
              if [ "$cand_if" != "$IFACE" ]; then
                BASE="$cand_if"
                break
              fi
            done
          fi
        ''}

        if [ -z "$BASE" ] || [ ! -d "/sys/class/net/$BASE" ]; then
          echo "base wireless interface matching '$BASE_SPEC' not found" >&2
          exit 1
        fi

        ${lib.optionalString apCfg.dedicatedRadio ''
          # Dedicated AP radio: stop station wpa_supplicant and run hostapd directly on $BASE
          # (avoids secondary VIF MAC filter drops on rtw89 USB adapters and eliminates MCC hopping).
          ${config.systemd.package}/bin/systemctl stop "wpa_supplicant-wlan@$BASE.service" 2>/dev/null || true
          if [ "$BASE" != "$IFACE" ] && [ -d "/sys/class/net/$IFACE" ]; then
            ${pkgs.iw}/bin/iw dev "$IFACE" del 2>/dev/null || true
          fi
          IFACE="$BASE"
          ${pkgs.iproute2}/bin/ip addr flush dev "$IFACE" 2>/dev/null || true
        ''}

        ${pkgs.iw}/bin/iw reg set ${lib.escapeShellArg cfg.countryCode} || true
        ${lib.optionalString (!apCfg.dedicatedRadio) ''
          BASE_MAC=$(tr '[:upper:]' '[:lower:]' < "/sys/class/net/$BASE/address")
          FIRST_OCTET=$(( (0x''${BASE_MAC%%:*} | 0x02) & 0xfe ))
          AP_MAC=$(printf '%02x:%s' "$FIRST_OCTET" "''${BASE_MAC#*:}")
          if [ "$AP_MAC" = "$BASE_MAC" ]; then
            FIRST_OCTET=$(( (FIRST_OCTET ^ 0x04) & 0xfe ))
            AP_MAC=$(printf '%02x:%s' "$FIRST_OCTET" "''${BASE_MAC#*:}")
          fi

          if [ ! -d "/sys/class/net/$IFACE" ]; then
            ${pkgs.iw}/bin/iw dev "$BASE" interface add "$IFACE" type __ap addr "$AP_MAC"
          fi
        ''}

        ${pkgs.iproute2}/bin/ip link set "$IFACE" up
        ${pkgs.iproute2}/bin/ip addr replace ${lib.escapeShellArg "${apCfg.address}/${toString apCfg.prefixLength}"} dev "$IFACE"
        ${pkgs.iw}/bin/iw dev "$IFACE" set power_save off 2>/dev/null || true
        ${pkgs.iproute2}/bin/tc qdisc replace dev "$IFACE" root pfifo_fast 2>/dev/null || true

        USE_5G=0
        if [ ${lib.escapeShellArg apCfg.band} = "5g" ]; then
          USE_5G=1
        elif [ ${lib.escapeShellArg apCfg.band} = "auto" ]; then
          PHY=$(basename "$(readlink -f "/sys/class/net/$BASE/phy80211")")
          if ${pkgs.iw}/bin/iw phy "$PHY" channels | ${pkgs.gawk}/bin/awk -v ch="[${toString apCfg.channel5g}]" '
            /\* [0-9]+ MHz \[/ {
              active = (index($0, ch) > 0)
              if (active) ok = ($0 !~ /(No IR|disabled|Radar)/)
              next
            }
            active && /(No IR|disabled|Radar)/ { ok = 0 }
            END { exit (ok ? 0 : 1) }
          '; then
            USE_5G=1
          fi
        fi

        umask 077
        if [ "$USE_5G" -eq 1 ]; then
          cat > "$CONF" <<EOF
    interface=$IFACE
    driver=nl80211
    country_code=${cfg.countryCode}
    ieee80211d=1
    ieee80211h=1
    ssid=${apCfg.ssid}
    hw_mode=a
    channel=${toString apCfg.channel5g}
    ieee80211n=1
    ieee80211ac=1
    noscan=1
    dtim_period=1
    beacon_int=100
    uapsd_advertisement_enabled=0
    wmm_enabled=1
    ht_capab=[HT40+][SHORT-GI-20][SHORT-GI-40]
    vht_oper_chwidth=1
    vht_oper_centr_freq_seg0_idx=${toString apCfg.vhtCenterChannel}
    vht_capab=[SHORT-GI-80][RXLDPC]
    # Low-latency WMM/EDCA priority (benchmarked: AC_VO & AC_VI preempt starved AC_BK)
    wmm_ac_vo_aifs=1
    wmm_ac_vo_cwmin=1
    wmm_ac_vo_cwmax=2
    wmm_ac_vo_txop_limit=150
    wmm_ac_vo_acm=0
    wmm_ac_vi_aifs=1
    wmm_ac_vi_cwmin=1
    wmm_ac_vi_cwmax=2
    wmm_ac_vi_txop_limit=150
    wmm_ac_vi_acm=0
    wmm_ac_be_aifs=4
    wmm_ac_be_cwmin=4
    wmm_ac_be_cwmax=8
    wmm_ac_be_txop_limit=0
    wmm_ac_be_acm=0
    wmm_ac_bk_aifs=7
    wmm_ac_bk_cwmin=5
    wmm_ac_bk_cwmax=10
    wmm_ac_bk_txop_limit=0
    wmm_ac_bk_acm=0
    tx_queue_data0_aifs=1
    tx_queue_data0_cwmin=1
    tx_queue_data0_cwmax=3
    tx_queue_data0_burst=4.8
    tx_queue_data1_aifs=1
    tx_queue_data1_cwmin=1
    tx_queue_data1_cwmax=3
    tx_queue_data1_burst=4.8
    tx_queue_data3_aifs=7
    tx_queue_data3_cwmin=31
    tx_queue_data3_cwmax=1023
    tx_queue_data3_burst=0.0
    auth_algs=1
    wpa=2
    wpa_key_mgmt=WPA-PSK
    wpa_pairwise=CCMP
    rsn_pairwise=CCMP
    wpa_passphrase=$PSK
    EOF
        else
          cat > "$CONF" <<EOF
    interface=$IFACE
    driver=nl80211
    country_code=${cfg.countryCode}
    ssid=${apCfg.ssid}
    hw_mode=g
    channel=${toString apCfg.channel2g}
    ieee80211n=1
    dtim_period=1
    uapsd_advertisement_enabled=0
    wmm_enabled=1
    wmm_ac_vo_aifs=2
    wmm_ac_vo_cwmin=1
    wmm_ac_vo_cwmax=2
    wmm_ac_vo_txop_limit=150
    wmm_ac_vo_acm=0
    wmm_ac_vi_aifs=2
    wmm_ac_vi_cwmin=1
    wmm_ac_vi_cwmax=2
    wmm_ac_vi_txop_limit=150
    wmm_ac_vi_acm=0
    wmm_ac_be_aifs=4
    wmm_ac_be_cwmin=4
    wmm_ac_be_cwmax=8
    wmm_ac_be_txop_limit=0
    wmm_ac_be_acm=0
    wmm_ac_bk_aifs=7
    wmm_ac_bk_cwmin=5
    wmm_ac_bk_cwmax=10
    wmm_ac_bk_txop_limit=0
    wmm_ac_bk_acm=0
    auth_algs=1
    wpa=2
    wpa_key_mgmt=WPA-PSK
    wpa_pairwise=CCMP
    rsn_pairwise=CCMP
    wpa_passphrase=$PSK
    EOF
        fi

        exec ${pkgs.hostapd}/bin/hostapd "$CONF"
  '';

  phoneApStop = pkgs.writeShellScript "nixpilot-aa-phone-ap-stop" ''
    set -euo pipefail
    IFACE=${lib.escapeShellArg apCfg.interface}
    rm -f /run/nixpilot-aa-ap/hostapd.conf
    ${lib.optionalString (!apCfg.dedicatedRadio) ''
      if [ -d "/sys/class/net/$IFACE" ]; then
        ${pkgs.iw}/bin/iw dev "$IFACE" del || true
      fi
    ''}
  '';

  phoneApDnsmasqConf = pkgs.writeText "nixpilot-aa-phone-ap-dnsmasq.conf" ''
    ${
      if apCfg.dedicatedRadio then "listen-address=${apCfg.address}" else "interface=${apCfg.interface}"
    }
    bind-dynamic
    port=0
    dhcp-range=${apCfg.dhcpRangeStart},${apCfg.dhcpRangeEnd},255.255.255.0,12h
    dhcp-option=3
    dhcp-option=6
    dhcp-leasefile=/run/nixpilot-aa-ap/dnsmasq.leases
    no-hosts
  '';

  primaryHudUrl = "http://${cfg.commaHost}:8082/hud";
  fallbackHudUrl =
    if cfg.commaFallbackHost != null then "http://${cfg.commaFallbackHost}:8082/hud" else primaryHudUrl;
  displayMode = "${toString cfg.display.width}x${toString cfg.display.height}@${toString cfg.display.fps}Hz";
  waydroidHeight = if cfg.display.height > 54 then cfg.display.height - 54 else cfg.display.height;
  swaySplitLayout = if cfg.display.orientation == "portrait" then "splitv" else "splith";
  swayDefaultOrientation = if cfg.display.orientation == "portrait" then "vertical" else "horizontal";

  hudLauncherHtml = pkgs.runCommand "nixpilot-hud-launcher.html" { } ''
    sed \
      -e 's|@primaryHudUrl@|${primaryHudUrl}|g' \
      -e 's|@fallbackHudUrl@|${fallbackHudUrl}|g' \
      ${../../pkgs/nixpilot-aa-gadget/hud-launcher.html} > $out
  '';

  # Waydroid initialization & launch helpers (targets latest arm64 LineageOS 20 Android 13 GAPPS by default)
  waydroidInitScript = pkgs.writeShellScriptBin "nixpilot-waydroid-init" ''
    set -euo pipefail
    VARIANT="''${1:-${cfg.waydroid.imageVariant}}"
    echo "Initializing Waydroid ($VARIANT, arm64 — latest official LineageOS 20 / Android 13)..."
    INIT_ARGS=(-s "$VARIANT")
    ${lib.optionalString (cfg.waydroid.systemOta != null) ''
      INIT_ARGS+=(-c ${lib.escapeShellArg cfg.waydroid.systemOta})
    ''}
    ${lib.optionalString (cfg.waydroid.vendorOta != null) ''
      INIT_ARGS+=(-v ${lib.escapeShellArg cfg.waydroid.vendorOta})
    ''}
    sudo ${pkgs.waydroid}/bin/waydroid init "''${INIT_ARGS[@]}"
    # Configure headless pixman Sway compatibility (SwiftShader software EGL fallback)
    # and active display dimensions below Waybar.
    if [ -f /var/lib/waydroid/waydroid_base.prop ]; then
      sudo sed -i '/^ro\.hardware\.gralloc=/d;/^ro\.hardware\.egl=/d' /var/lib/waydroid/waydroid_base.prop
      {
        echo "ro.hardware.gralloc=default"
        echo "ro.hardware.egl=swiftshader"
      } | sudo tee -a /var/lib/waydroid/waydroid_base.prop >/dev/null
    fi
    sudo systemctl enable --now waydroid-container.service || true
    ${pkgs.waydroid}/bin/waydroid prop set persist.waydroid.multi_windows false || true
    ${pkgs.waydroid}/bin/waydroid prop set persist.waydroid.width ${toString cfg.display.width} || true
    ${pkgs.waydroid}/bin/waydroid prop set persist.waydroid.height ${toString waydroidHeight} || true
    echo "Waydroid initialized! Start from the 'Apps' tab in Waybar or run: nixpilot-waydroid-launch"
    echo "If using GAPPS, register your Google Play device ID with:"
    echo "  sudo waydroid shell -- sh -c 'sqlite3 /data/data/com.google.android.gsf/databases/gservices.db \"select value from main where name=\\\"android_id\\\";\"'"
  '';

  waydroidLaunchScript = pkgs.writeShellScriptBin "nixpilot-waydroid-launch" ''
    set -euo pipefail
    export XDG_RUNTIME_DIR="''${XDG_RUNTIME_DIR:-/run/nixpilot-aa/wayland}"
    export PULSE_SERVER="''${PULSE_SERVER:-unix:/run/nixpilot-aa/wayland/pulse/native}"
    if [ ! -f /var/lib/waydroid/waydroid.cfg ]; then
      echo "Waydroid is not initialized yet. Run: nixpilot-waydroid-init" >&2
      exit 1
    fi
    if ! ${pkgs.waydroid}/bin/waydroid status 2>/dev/null | grep -q "Session:.*RUNNING"; then
      ${pkgs.waydroid}/bin/waydroid session start >/dev/null 2>&1 &
      for _ in $(seq 1 30); do
        if ${pkgs.waydroid}/bin/waydroid status 2>/dev/null | grep -q "Session:.*RUNNING"; then
          break
        fi
        sleep 0.5
      done
    fi
    exec ${pkgs.waydroid}/bin/waydroid show-full-ui
  '';

  wvkbdArgs = lib.escapeShellArgs [
    "-L"
    "280"
    "-H"
    "280"
    "--landscape-layers"
    "landscape,landscapespecial,nav"
    "-l"
    "landscape,landscapespecial,nav"
    "--fn"
    "DejaVu Sans 16"
    "--bg"
    "0f172a"
    "--fg"
    "1e293b"
    "--fg-sp"
    "334155"
    "--press"
    "2563eb"
    "--press-sp"
    "1d4ed8"
    "--text"
    "f8fafc"
    "--text-sp"
    "93c5fd"
    "--wayland-layer"
    "overlay"
  ];

  toggleKeyboardScript = pkgs.writeShellScript "aa-toggle-keyboard" ''
    export PATH="${
      lib.makeBinPath [
        pkgs.procps
        pkgs.wvkbd
      ]
    }:$PATH"
    if pgrep -x wvkbd-mobintl >/dev/null; then
      pkill -SIGRTMIN wvkbd-mobintl
    else
      wvkbd-mobintl ${wvkbdArgs} >/dev/null 2>&1 &
    fi
  '';

  toggleTermScript = pkgs.writeShellScript "aa-toggle-term" ''
    export PATH="${
      lib.makeBinPath [
        pkgs.sway-unwrapped
        pkgs.jq
        pkgs.foot
        pkgs.coreutils
      ]
    }:$PATH"
    if swaymsg -t get_tree | jq -e '.. | objects | select(.app_id? == "aa-term")' >/dev/null 2>&1; then
      swaymsg '[app_id="aa-term"] scratchpad show' >/dev/null 2>&1 || true
    else
      foot --app-id=aa-term --font="DejaVu Sans Mono:size=11" --window-size-chars=76x10 >/dev/null 2>&1 &
      for _ in $(seq 1 30); do
        if swaymsg -t get_tree | jq -e '.. | objects | select(.app_id? == "aa-term")' >/dev/null 2>&1; then
          swaymsg '[app_id="aa-term"] floating enable, resize set 92 ppt 220 px, move position 32 px 46 px, focus' >/dev/null 2>&1 || true
          break
        fi
        sleep 0.1
      done
    fi
  '';

  passthroughToggleScript = pkgs.writeShellScript "aa-toggle-passthrough" ''
        ${pkgs.python3}/bin/python3 - <<'PY' >/dev/null 2>&1 || true
    import json, socket
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(2.0)
    s.connect("/run/nixpilot-aa/control.sock")
    s.sendall(b'{"cmd": "set_mode", "mode": "toggle"}\n')
    s.recv(4096)
    s.close()
    PY
  '';

  passthroughStatusScript = pkgs.writeShellScript "aa-passthrough-status" ''
        ${pkgs.python3}/bin/python3 - <<'PY'
    import json, socket
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(1.0)
        s.connect("/run/nixpilot-aa/control.sock")
        s.sendall(b'{"cmd": "phone_status"}\n')
        raw = s.recv(8192).decode("utf-8", "replace")
        s.close()
        res = json.loads(raw)
        phone = res.get("phone") or {}
        carplay = res.get("carplay") or {}
        if res.get("display_mode") == "passthrough":
            print(json.dumps({"text": "Pass*", "class": "active"}))
        elif phone.get("connected") or carplay.get("connected"):
            print(json.dumps({"text": "Pass", "class": "ready"}))
        else:
            print(json.dumps({"text": "Pass", "class": "idle"}))
    except Exception:
        print(json.dumps({"text": "Pass", "class": "idle"}))
    PY
  '';

  layoutScript = pkgs.writeShellScript "aa-layout" ''
    export PATH="${
      lib.makeBinPath (
        [
          pkgs.sway-unwrapped
          pkgs.jq
          pkgs.coreutils
        ]
        ++ lib.optionals cfg.waydroid.enable [
          pkgs.waydroid
          waydroidLaunchScript
        ]
      )
    }:/run/current-system/sw/bin:$PATH"
    action="''${1:-hud}"
    hide_term() {
      if swaymsg -t get_tree | jq -e '.nodes[]?.nodes[]?.floating_nodes[]? | select(.app_id? == "aa-term")' >/dev/null 2>&1; then
        swaymsg '[app_id="aa-term"] move scratchpad' >/dev/null 2>&1 || true
      fi
    }
    pause_dashcam() {
      ${lib.optionalString dashEnabled ''
        nixpilot-dashcam-tab pause-all >/dev/null 2>&1 || true
      ''}
    }
    case "$action" in
      hud)
        hide_term
        pause_dashcam
        swaymsg '[con_mark="aa_hud"] move container to workspace number 1' >/dev/null 2>&1 || true
        swaymsg '[con_mark="aa_phone"] move container to workspace number 3' >/dev/null 2>&1 || true
        swaymsg 'workspace number 1' >/dev/null 2>&1 || true
        swaymsg '[con_mark="aa_hud"] focus' >/dev/null 2>&1 || true
        ;;
      web)
        hide_term
        pause_dashcam
        swaymsg 'workspace number 2' >/dev/null 2>&1 || true
        swaymsg '[con_mark="aa_web"] focus' >/dev/null 2>&1 || true
        ;;
      aa)
        hide_term
        pause_dashcam
        swaymsg '[con_mark="aa_phone"] move container to workspace number 3' >/dev/null 2>&1 || true
        swaymsg 'workspace number 3' >/dev/null 2>&1 || true
        swaymsg '[con_mark="aa_phone"] focus' >/dev/null 2>&1 || true
        ;;
      split)
        hide_term
        pause_dashcam
        # Split view (vertical stack on portrait displays, side-by-side on landscape)
        swaymsg 'workspace number 4' >/dev/null 2>&1 || true
        swaymsg 'layout ${swaySplitLayout}' >/dev/null 2>&1 || true
        swaymsg '[con_mark="aa_hud"] move container to workspace number 4' >/dev/null 2>&1 || true
        swaymsg '[con_mark="aa_phone"] move container to workspace number 4' >/dev/null 2>&1 || true
        swaymsg 'workspace number 4; layout ${swaySplitLayout}' >/dev/null 2>&1 || true
        ;;
      apps)
        hide_term
        pause_dashcam
        swaymsg 'workspace number 5' >/dev/null 2>&1 || true
        ${lib.optionalString cfg.waydroid.enable ''
          if ! swaymsg -t get_tree | jq -e '.. | objects | select((.app_id? // "") | test("waydroid"; "i"))' >/dev/null 2>&1; then
            nixpilot-waydroid-launch >/dev/null 2>&1 &
          fi
        ''}
        ;;
      dash-front)
        hide_term
        swaymsg '[con_mark="aa_dash_front"] move container to workspace number 6' >/dev/null 2>&1 || true
        swaymsg 'workspace number 6' >/dev/null 2>&1 || true
        swaymsg '[con_mark="aa_dash_front"] focus' >/dev/null 2>&1 || true
        ${lib.optionalString dashEnabled ''
          nixpilot-dashcam-tab front >/dev/null 2>&1 || true
        ''}
        ;;
      dash-rear)
        hide_term
        swaymsg '[con_mark="aa_dash_rear"] move container to workspace number 7' >/dev/null 2>&1 || true
        swaymsg 'workspace number 7' >/dev/null 2>&1 || true
        swaymsg '[con_mark="aa_dash_rear"] focus' >/dev/null 2>&1 || true
        ${lib.optionalString dashEnabled ''
          nixpilot-dashcam-tab rear >/dev/null 2>&1 || true
        ''}
        ;;
    esac
  '';

  waybarConfig = pkgs.writeText "aa-waybar-config.json" (
    builtins.toJSON (
      {
        layer = "top";
        position = "top";
        height = 54;
        spacing = 6;
        modules-left = [
          "custom/aa"
          "custom/pass"
          "custom/hud"
          "custom/split"
          "custom/web"
        ]
        ++ lib.optionals cfg.waydroid.enable [ "custom/apps" ]
        ++ lib.optionals dashEnabled [
          "custom/dash-front"
          "custom/dash-rear"
        ];
        modules-center = [
          "custom/term"
          "custom/kbd"
        ];
        modules-right = [
          "clock"
        ];
        "custom/aa" = {
          format = "AA/CP";
          tooltip = false;
          on-click = "${layoutScript} aa";
        };
        "custom/pass" = {
          exec = "${passthroughStatusScript}";
          return-type = "json";
          interval = 3;
          tooltip = false;
          on-click = "${passthroughToggleScript}";
        };
        "custom/hud" = {
          format = "HUD";
          tooltip = false;
          on-click = "${layoutScript} hud";
        };
        "custom/split" = {
          format = "Split";
          tooltip = false;
          on-click = "${layoutScript} split";
        };
        "custom/web" = {
          format = "Web";
          tooltip = false;
          on-click = "${layoutScript} web";
        };
        "custom/term" = {
          format = ">_";
          tooltip = false;
          on-click = "${toggleTermScript}";
        };
        "custom/kbd" = {
          format = "Keys";
          tooltip = false;
          on-click = "${toggleKeyboardScript}";
        };
        clock = {
          format = "{:%H:%M}";
          tooltip = false;
        };
      }
      // lib.optionalAttrs cfg.waydroid.enable {
        "custom/apps" = {
          format = "Apps";
          tooltip = false;
          on-click = "${layoutScript} apps";
        };
      }
      // lib.optionalAttrs dashEnabled {
        "custom/dash-front" = {
          format = dashCfg.forwardLabel or "Front";
          tooltip = false;
          on-click = "${layoutScript} dash-front";
        };
        "custom/dash-rear" = {
          format = dashCfg.rearLabel or "Rear";
          tooltip = false;
          on-click = "${layoutScript} dash-rear";
        };
      }
    )
  );

  waybarStyle = pkgs.writeText "aa-waybar-style.css" ''
    * {
      font-family: "DejaVu Sans", sans-serif;
      font-size: 16px;
      font-weight: 700;
      min-height: 0;
    }
    window#waybar {
      background: #0b1120;
      color: #f8fafc;
      border-bottom: 1px solid #1e293b;
    }
    #custom-aa,
    #custom-pass,
    #custom-hud,
    #custom-split,
    #custom-web,
    #custom-apps,
    #custom-dash-front,
    #custom-dash-rear,
    #custom-term,
    #custom-kbd,
    #clock {
      padding: 8px ${if dashEnabled then "10px" else "14px"};
      margin: 5px 2px;
      border-radius: 10px;
      background: #1e293b;
      color: #f1f5f9;
      border: 1px solid #334155;
    }
    #custom-aa {
      background: #15803d;
      border-color: #22c55e;
      color: #ffffff;
    }
    #custom-pass.ready {
      background: #047857;
      border-color: #34d399;
      color: #ffffff;
    }
    #custom-pass.active {
      background: #16a34a;
      border-color: #86efac;
      color: #ffffff;
    }
    #custom-pass.idle {
      background: #1e293b;
      border-color: #334155;
      color: #64748b;
    }
    #custom-hud {
      background: #1d4ed8;
      border-color: #3b82f6;
      color: #ffffff;
    }
    #custom-split {
      background: #6d28d9;
      border-color: #a78bfa;
      color: #ffffff;
    }
    #custom-web {
      background: #0369a1;
      border-color: #38bdf8;
      color: #ffffff;
    }
    #custom-apps {
      background: #b45309;
      border-color: #f59e0b;
      color: #ffffff;
    }
    #custom-dash-front {
      background: #0e7490;
      border-color: #22d3ee;
      color: #ffffff;
    }
    #custom-dash-rear {
      background: #9f1239;
      border-color: #fb7185;
      color: #ffffff;
    }
    #custom-term {
      background: #0f766e;
      border-color: #14b8a6;
      color: #f0fdfa;
    }
    #custom-kbd {
      background: #4338ca;
      border-color: #6366f1;
      color: #eef2ff;
    }
    #clock {
      background: transparent;
      border: none;
      color: #94a3b8;
      padding: 8px 10px;
    }
  '';

  pipewireConfigDir = pkgs.runCommand "aa-pipewire-config-dir" { } ''
    mkdir -p "$out/pipewire.conf.d"
    ln -s ${pkgs.pipewire}/share/pipewire/* "$out/"
    cat > "$out/pipewire.conf.d/10-aa-car-audio.conf" <<'EOF'
    context.properties = {
      default.clock.rate = 48000
      default.clock.allowed-rates = [ 48000 ]
      default.clock.quantum = 960
    }
    context.objects = [
      {
        factory = adapter
        args = {
          factory.name            = support.null-audio-sink
          node.name               = "aa-car-audio"
          node.description        = "Android Auto Car Speakers"
          media.class             = "Audio/Sink"
          audio.position          = [ FL FR ]
          audio.rate              = 48000
          audio.channels          = 2
          monitor.channel-volumes = true
          priority.session        = 2000
          priority.driver         = 2000
        }
      }
    ]
    EOF
  '';

  carTestScript = pkgs.writeShellScriptBin "nixpilot-aa-car-test" ''
        set -euo pipefail
        CMD="''${1:-status}"
        shift || true
        if [ "$CMD" = "nvenc-test" ]; then
          export GST_PLUGIN_SYSTEM_PATH_1_0=${lib.escapeShellArg gstPluginPath}
          export LD_LIBRARY_PATH=${lib.escapeShellArg nvidiaLdPath}
          echo "=== gst-inspect-1.0 nvv4l2h264enc ==="
          ${pkgs.gst_all_1.gstreamer}/bin/gst-inspect-1.0 nvv4l2h264enc | head -n 20 || true
          echo "=== 60-frame 1080p nvv4l2h264enc test ==="
          time ${pkgs.gst_all_1.gstreamer}/bin/gst-launch-1.0 \
            videotestsrc num-buffers=60 \
            ! 'video/x-raw,width=1920,height=1080,framerate=30/1,format=NV12' \
            ! nvvidconv ! 'video/x-raw(memory:NVMM),format=NV12' \
            ! nvv4l2h264enc insert-sps-pps=true maxperf-enable=true \
            ! h264parse ! fakesink
          exit 0
        elif [ "$CMD" = "bt-pairable" ]; then
          ${pkgs.bluez}/bin/bluetoothctl <<'BT'
    power on
    discoverable-timeout 180
    pairable-timeout 180
    discoverable on
    pairable on
    agent NoInputNoOutput
    default-agent
    BT
          echo "Orin NX Bluetooth is now discoverable & pairable for 180s (Wireless Android Auto ready)."
          exit 0
        elif [ "$CMD" = "waydroid-status" ]; then
          if command -v waydroid >/dev/null 2>&1; then
            waydroid status || true
          else
            echo "Waydroid is disabled in NixOS configuration."
          fi
          exit 0
        fi
        ${pkgs.python3}/bin/python3 - "$CMD" "$@" <<'PY'
    import json, socket, sys, time

    SOCK = "/run/nixpilot-aa/control.sock"

    def rpc(payload: dict) -> dict:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(35.0)
        s.connect(SOCK)
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        chunks = []
        while True:
            b = s.recv(65536)
            if not b:
                break
            chunks.append(b)
        s.close()
        return json.loads(b"".join(chunks).decode("utf-8"))

    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    args = sys.argv[2:]

    if cmd == "status":
        print(json.dumps(rpc({"cmd": "status"}), indent=2))
    elif cmd == "phone-status":
        print(json.dumps(rpc({"cmd": "phone_status"}), indent=2))
    elif cmd == "phone-disconnect":
        print(json.dumps(rpc({"cmd": "phone_disconnect"}), indent=2))
    elif cmd == "mode":
        target = args[0] if args else "toggle"
        print(json.dumps(rpc({"cmd": "set_mode", "mode": target}), indent=2))
    elif cmd == "audio-tone":
        freq = float(args[0]) if len(args) > 0 else 440.0
        dur = float(args[1]) if len(args) > 1 else 1.5
        print(json.dumps(rpc({"cmd": "audio_tone", "channel": "media", "freq": freq, "duration": dur}), indent=2))
    elif cmd == "speech-tone":
        freq = float(args[0]) if len(args) > 0 else 660.0
        dur = float(args[1]) if len(args) > 1 else 1.5
        print(json.dumps(rpc({"cmd": "audio_tone", "channel": "speech", "freq": freq, "duration": dur}), indent=2))
    elif cmd == "mic-record":
        dur = float(args[0]) if len(args) > 0 else 4.0
        out = args[1] if len(args) > 1 else "/tmp/car-mic.wav"
        print(json.dumps(rpc({"cmd": "mic_record", "duration": dur, "out": out}), indent=2))
    elif cmd == "cluster-nav":
        road = args[0] if len(args) > 0 else "nixpilot Test Rd"
        meters = int(args[1]) if len(args) > 1 else 150
        print(json.dumps(rpc({"cmd": "cluster_nav", "road": road, "meters": meters}), indent=2))
    elif cmd == "cluster-media":
        title = args[0] if len(args) > 0 else "openpilot HUD"
        artist = args[1] if len(args) > 1 else "nixpilot"
        print(json.dumps(rpc({"cmd": "cluster_media", "title": title, "artist": artist}), indent=2))
    elif cmd == "rebind":
        print(json.dumps(rpc({"cmd": "rebind_udc"}), indent=2))
    elif cmd == "watch":
        secs = float(args[0]) if len(args) > 0 else 20.0
        end = time.monotonic() + secs
        last_key = None
        last_sensors = None
        print(f"Watching keys & sensors for {secs:.0f}s (press steering wheel buttons / toggle headlights)...")
        while time.monotonic() < end:
            st = rpc({"cmd": "status"})
            k = st.get("input", {}).get("last_key")
            sn = st.get("sensors", {}).get("values")
            if k != last_key:
                print("KEY:", json.dumps(k))
                last_key = k
            if sn != last_sensors:
                print("SENSORS:", json.dumps(sn))
                last_sensors = sn
            time.sleep(0.5)
    elif cmd == "all":
        print("1/6 Status:")
        print(json.dumps(rpc({"cmd": "status"}), indent=2))
        print("\n2/6 Cluster Media (Ch 9):")
        print(json.dumps(rpc({"cmd": "cluster_media", "title": "openpilot HUD", "artist": "nixpilot Orin NX"}), indent=2))
        print("\n3/6 Cluster Nav (Ch 10):")
        print(json.dumps(rpc({"cmd": "cluster_nav", "road": "nixpilot Test Ave", "meters": 200}), indent=2))
        print("\n4/6 Media Audio Chime 440Hz (Ch 3 stereo):")
        print(json.dumps(rpc({"cmd": "audio_tone", "channel": "media", "freq": 440.0, "duration": 1.2}), indent=2))
        time.sleep(0.5)
        print("\n5/6 Speech Ducking Chime 660Hz (Ch 4 mono):")
        print(json.dumps(rpc({"cmd": "audio_tone", "channel": "speech", "freq": 660.0, "duration": 1.2}), indent=2))
        time.sleep(0.5)
        print("\n6/6 Car Microphone Record 3s (Ch 5 -> /tmp/car-mic.wav):")
        print(json.dumps(rpc({"cmd": "mic_record", "duration": 3.0, "out": "/tmp/car-mic.wav"}), indent=2))
    else:
        print("Usage: nixpilot-aa-car-test {status|phone-status|phone-disconnect|mode [sway|passthrough|toggle]|bt-pairable|waydroid-status|audio-tone|speech-tone|mic-record|cluster-nav|cluster-media|nvenc-test|rebind|watch|all}", file=sys.stderr)
        sys.exit(2)
    PY
  '';

  chromiumFlags = lib.escapeShellArgs [
    "--ozone-platform=wayland"
    "--disable-gpu"
    "--disable-gpu-compositing"
    "--disable-dev-shm-usage"
    "--no-first-run"
    "--no-default-browser-check"
    "--disable-infobars"
    "--disable-session-crashed-bubble"
    "--hide-crash-restore-bubble"
    "--disable-features=Translate"
  ];

  swaySessionInit = pkgs.writeShellScript "aa-sway-session-init" ''
    export PATH="${
      lib.makeBinPath [
        pkgs.sway-unwrapped
        pkgs.waybar
        pkgs.wvkbd
        pkgs.chromium
        pkgs.foot
        pkgs.jq
        pkgs.coreutils
        pkgs.pipewire
        pkgs.wireplumber
        pythonWithGi
      ]
    }:$PATH"
    export GI_TYPELIB_PATH=${lib.escapeShellArg giTypelibPath}
    export GST_PLUGIN_SYSTEM_PATH_1_0=${lib.escapeShellArg gstPluginPath}
    export LD_LIBRARY_PATH=${lib.escapeShellArg nvidiaLdPath}
    export GDK_BACKEND=wayland

    mkdir -p /tmp/aa-chrome-hud /tmp/aa-chrome-web
    sed -i 's/"exit_type":"Crashed"/"exit_type":"Normal"/g' /tmp/aa-chrome-hud/Default/Preferences /tmp/aa-chrome-web/Default/Preferences 2>/dev/null || true

    # 0. Self-contained PipeWire + WirePlumber + PulseAudio compat with aa-car-audio
    # virtual sink so Chromium/Waydroid/apps output 48kHz stereo PCM to aa_sender.py (AA Channel 3).
    PIPEWIRE_CONFIG_DIR=${pipewireConfigDir} pipewire >/dev/null 2>&1 &
    sleep 0.4
    wireplumber >/dev/null 2>&1 &
    sleep 0.3
    PIPEWIRE_CONFIG_DIR=${pipewireConfigDir} pipewire-pulse >/dev/null 2>&1 &

    # 1. Touchscreen control bar + hidden on-screen virtual keyboard
    waybar -c ${waybarConfig} -s ${waybarStyle} >/dev/null 2>&1 &
    wvkbd-mobintl --hidden ${wvkbdArgs} >/dev/null 2>&1 &

    # 2. Pre-launch scratchpad terminal so toggling from the touch bar is instant
    foot --app-id=aa-term --font="DejaVu Sans Mono:size=11" --window-size-chars=76x10 >/dev/null 2>&1 &

    # 3. Tab 3 (workspace 3): Android Auto / CarPlay Phone Viewer
    ${lib.optionalString (pbCfg.enable || cpCfg.enable) ''
      ${pythonWithGi}/bin/python3 ${aaScriptsDir}/aa_phone_viewer.py >/dev/null 2>&1 &
      for _ in $(seq 1 60); do
        phone_id=$(swaymsg -t get_tree | jq -r '.. | objects | select((.app_id? // "") == "aa-phone" or (.name? // "") == "Android Auto Phone") | .id' | head -1)
        if [ -n "$phone_id" ]; then
          swaymsg "[con_id=$phone_id] mark aa_phone, move container to workspace number 3" >/dev/null 2>&1 || true
          break
        fi
        sleep 0.2
      done
    ''}

    # 4. Tab 1 (workspace 1): openpilot Companion HUD
    swaymsg 'workspace number 1' >/dev/null 2>&1 || true
    chromium ${chromiumFlags} \
      --user-data-dir=/tmp/aa-chrome-hud \
      --app="file://${hudLauncherHtml}" >/dev/null 2>&1 &

    hud_id=""
    for _ in $(seq 1 100); do
      hud_id=$(swaymsg -t get_tree | jq -r '.. | objects | select((.app_id? // "") | test("chrome|chromium"; "i")) | .id' | head -1)
      if [ -n "$hud_id" ]; then
        swaymsg "[con_id=$hud_id] mark aa_hud, move container to workspace number 1" >/dev/null 2>&1 || true
        break
      fi
      sleep 0.2
    done

    # 5. Tab 2 (workspace 2): full Chromium browser
    chromium ${chromiumFlags} \
      --user-data-dir=/tmp/aa-chrome-web \
      "${cfg.browserUrl}" >/dev/null 2>&1 &

    for _ in $(seq 1 100); do
      web_id=$(swaymsg -t get_tree | jq -r --arg hid "$hud_id" '.. | objects | select(((.app_id? // "") | test("chrome|chromium"; "i")) and ((.id | tostring) != $hid)) | .id' | head -1)
      if [ -n "$web_id" ]; then
        swaymsg "[con_id=$web_id] mark aa_web, move container to workspace number 2" >/dev/null 2>&1 || true
        swaymsg 'workspace number 1' >/dev/null 2>&1 || true
        swaymsg '[con_mark="aa_hud"] focus' >/dev/null 2>&1 || true
        break
      fi
      sleep 0.2
    done
    # 6. Tabs 6 & 7 (workspaces 6 & 7): Forward & Rear Dashcam Viewers
    ${lib.optionalString dashEnabled ''
      ${pythonWithGi}/bin/python3 ${dashCfg.viewerScript} \
        --role front \
        --label ${lib.escapeShellArg (dashCfg.forwardLabel or "Front")} \
        --app-id aa-dash-front \
        --camera-host ${lib.escapeShellArg dashCfg.cameraHost} \
        --rtsp-url ${lib.escapeShellArg dashCfg.forwardRtspUrl} \
        --channel-par ${
          toString (if (dashCfg.forwardChannelPar or null) != null then dashCfg.forwardChannelPar else -1)
        } \
        --pip-par ${toString (dashCfg.pipChannelPar or 2)} \
        --latency-ms ${toString (dashCfg.latencyMs or 80)} \
        --recordings-dir ${lib.escapeShellArg dashCfg.recordingsDir} \
        --control-sock /run/nixpilot-dashcam/front.sock >/dev/null 2>&1 &
      for _ in $(seq 1 60); do
        df_id=$(swaymsg -t get_tree | jq -r '.. | objects | select((.app_id? // "") == "aa-dash-front") | .id' | head -1)
        if [ -n "$df_id" ]; then
          swaymsg "[con_id=$df_id] mark aa_dash_front, move container to workspace number 6" >/dev/null 2>&1 || true
          break
        fi
        sleep 0.2
      done

      ${pythonWithGi}/bin/python3 ${dashCfg.viewerScript} \
        --role rear \
        --label ${lib.escapeShellArg (dashCfg.rearLabel or "Rear")} \
        --app-id aa-dash-rear \
        --camera-host ${lib.escapeShellArg dashCfg.cameraHost} \
        --rtsp-url ${lib.escapeShellArg dashCfg.rearRtspUrl} \
        --channel-par ${
          toString (if (dashCfg.rearChannelPar or null) != null then dashCfg.rearChannelPar else -1)
        } \
        --pip-par ${toString (dashCfg.pipChannelPar or 2)} \
        --latency-ms ${toString (dashCfg.latencyMs or 80)} \
        --recordings-dir ${lib.escapeShellArg dashCfg.recordingsDir} \
        --control-sock /run/nixpilot-dashcam/rear.sock >/dev/null 2>&1 &
      for _ in $(seq 1 60); do
        dr_id=$(swaymsg -t get_tree | jq -r '.. | objects | select((.app_id? // "") == "aa-dash-rear") | .id' | head -1)
        if [ -n "$dr_id" ]; then
          swaymsg "[con_id=$dr_id] mark aa_dash_rear, move container to workspace number 7" >/dev/null 2>&1 || true
          break
        fi
        sleep 0.2
      done
      swaymsg 'workspace number 1' >/dev/null 2>&1 || true
      swaymsg '[con_mark="aa_hud"] focus' >/dev/null 2>&1 || true
    ''}
  '';

  swayConfig = pkgs.writeText "aa-sway-config" ''
    output HEADLESS-1 resolution ${displayMode} bg #0b1120 solid_color
    default_orientation ${swayDefaultOrientation}
    workspace_layout default
    default_border none
    default_floating_border pixel 2
    hide_edge_borders both
    focus_follows_mouse no
    mouse_warping none

    # Colors: class border backgr text indicator child_border
    client.focused          #3b82f6 #1e293b #f8fafc #3b82f6 #3b82f6
    client.focused_inactive #334155 #0f172a #94a3b8 #334155 #334155
    client.unfocused        #1e293b #0b1120 #64748b #1e293b #1e293b

    for_window [app_id="aa-term"] floating enable, resize set 92 ppt 220 px, move position 32 px 46 px, move scratchpad
    for_window [app_id="Waydroid"] move container to workspace number 5

    exec ${swaySessionInit}
  '';

  phocConfig = pkgs.writeText "aa-phoc.ini" ''
    [core]
    xwayland = false

    [output:HEADLESS-1]
    mode = ${displayMode}
    scale = ${toString cfg.uiScale}
  '';

  # Car-tuned Phosh: taller 34 logical px (~51 physical px at 1.5x) home bar and lower
  # 0.12 swipe-up drag threshold so opening the app switcher is reliable on in-dash touchscreens.
  phoshCar = pkgs.phosh.overrideAttrs (old: {
    doCheck = false;
    postPatch = (old.postPatch or "") + ''
      substituteInPlace src/home.h \
        --replace-fail '#define PHOSH_HOME_BAR_HEIGHT 15' '#define PHOSH_HOME_BAR_HEIGHT 34'
      substituteInPlace src/home.c \
        --replace-fail '#define PHOSH_HOME_DRAG_THRESHOLD 0.3' '#define PHOSH_HOME_DRAG_THRESHOLD 0.12'
      substituteInPlace src/ui/home.ui \
        --replace-fail '<property name="height-request">15</property>' '<property name="height-request">34</property>'
      substituteInPlace src/stylesheet/common.css \
        --replace-fail 'background-size: 150px 15px;' 'background-size: 180px 22px;'
    '';
  });

  phoshSchemaDirs = lib.concatStringsSep ":" (
    map pkgs.glib.getSchemaDataDirPath [
      phoshCar
      pkgs.phoc
      pkgs.gnome-settings-daemon
      pkgs.gsettings-desktop-schemas
      pkgs.gtk3
    ]
  );

  phoshXdgDataDirs = "${phoshSchemaDirs}:${phoshCar}/share:${pkgs.squeekboard}/share:${pkgs.adwaita-icon-theme}/share:${pkgs.hicolor-icon-theme}/share:/run/current-system/sw/share";

  nixpilotLaunchHud = pkgs.writeShellScriptBin "nixpilot-launch-hud" ''
    set -euo pipefail
    mkdir -p /tmp/aa-chrome-hud
    ${pkgs.gnused}/bin/sed -i 's/"exit_type":"Crashed"/"exit_type":"Normal"/g' /tmp/aa-chrome-hud/Default/Preferences 2>/dev/null || true
    exec ${pkgs.chromium}/bin/chromium ${chromiumFlags} \
      --class=nixpilot-hud \
      --user-data-dir=/tmp/aa-chrome-hud \
      --app="file://${hudLauncherHtml}"
  '';

  nixpilotLaunchWeb = pkgs.writeShellScriptBin "nixpilot-launch-web" ''
    set -euo pipefail
    mkdir -p /tmp/aa-chrome-web
    ${pkgs.gnused}/bin/sed -i 's/"exit_type":"Crashed"/"exit_type":"Normal"/g' /tmp/aa-chrome-web/Default/Preferences 2>/dev/null || true
    exec ${pkgs.chromium}/bin/chromium ${chromiumFlags} \
      --class=nixpilot-web \
      --user-data-dir=/tmp/aa-chrome-web \
      "${cfg.browserUrl}"
  '';

  nixpilotLaunchAaPhone = pkgs.writeShellScriptBin "nixpilot-launch-aa-phone" ''
    set -euo pipefail
    export GI_TYPELIB_PATH=${lib.escapeShellArg giTypelibPath}
    export GST_PLUGIN_SYSTEM_PATH_1_0=${lib.escapeShellArg gstPluginPath}
    export LD_LIBRARY_PATH=${lib.escapeShellArg nvidiaLdPath}
    export GDK_BACKEND=wayland
    exec ${pythonWithGi}/bin/python3 ${aaScriptsDir}/aa_phone_viewer.py
  '';

  nixpilotLaunchDashFront = pkgs.writeShellScriptBin "nixpilot-launch-dashcam-front" ''
    set -euo pipefail
    export GI_TYPELIB_PATH=${lib.escapeShellArg giTypelibPath}
    export GST_PLUGIN_SYSTEM_PATH_1_0=${lib.escapeShellArg gstPluginPath}
    export LD_LIBRARY_PATH=${lib.escapeShellArg nvidiaLdPath}
    export GDK_BACKEND=wayland
    /run/current-system/sw/bin/nixpilot-dashcam-tab pause-all >/dev/null 2>&1 || true
    if [ -S /run/nixpilot-dashcam/front.sock ] && ${pkgs.procps}/bin/pgrep -f "dashcam_viewer.py.*--role front" >/dev/null 2>&1; then
      /run/current-system/sw/bin/nixpilot-dashcam-tab front >/dev/null 2>&1 || true
      exit 0
    fi
    exec ${pythonWithGi}/bin/python3 ${dashCfg.viewerScript} \
      --autostart \
      --role front \
      --label ${lib.escapeShellArg (dashCfg.forwardLabel or "Front")} \
      --app-id aa-dash-front \
      --camera-host ${lib.escapeShellArg dashCfg.cameraHost} \
      --rtsp-url ${lib.escapeShellArg dashCfg.forwardRtspUrl} \
      --channel-par ${
        toString (if (dashCfg.forwardChannelPar or null) != null then dashCfg.forwardChannelPar else -1)
      } \
      --pip-par ${toString (dashCfg.pipChannelPar or 2)} \
      --latency-ms ${toString (dashCfg.latencyMs or 80)} \
      --recordings-dir ${lib.escapeShellArg dashCfg.recordingsDir} \
      --control-sock /run/nixpilot-dashcam/front.sock
  '';

  nixpilotLaunchDashRear = pkgs.writeShellScriptBin "nixpilot-launch-dashcam-rear" ''
    set -euo pipefail
    export GI_TYPELIB_PATH=${lib.escapeShellArg giTypelibPath}
    export GST_PLUGIN_SYSTEM_PATH_1_0=${lib.escapeShellArg gstPluginPath}
    export LD_LIBRARY_PATH=${lib.escapeShellArg nvidiaLdPath}
    export GDK_BACKEND=wayland
    /run/current-system/sw/bin/nixpilot-dashcam-tab pause-all >/dev/null 2>&1 || true
    if [ -S /run/nixpilot-dashcam/rear.sock ] && ${pkgs.procps}/bin/pgrep -f "dashcam_viewer.py.*--role rear" >/dev/null 2>&1; then
      /run/current-system/sw/bin/nixpilot-dashcam-tab rear >/dev/null 2>&1 || true
      exit 0
    fi
    exec ${pythonWithGi}/bin/python3 ${dashCfg.viewerScript} \
      --autostart \
      --role rear \
      --label ${lib.escapeShellArg (dashCfg.rearLabel or "Rear")} \
      --app-id aa-dash-rear \
      --camera-host ${lib.escapeShellArg dashCfg.cameraHost} \
      --rtsp-url ${lib.escapeShellArg dashCfg.rearRtspUrl} \
      --channel-par ${
        toString (if (dashCfg.rearChannelPar or null) != null then dashCfg.rearChannelPar else -1)
      } \
      --pip-par ${toString (dashCfg.pipChannelPar or 2)} \
      --latency-ms ${toString (dashCfg.latencyMs or 80)} \
      --recordings-dir ${lib.escapeShellArg dashCfg.recordingsDir} \
      --control-sock /run/nixpilot-dashcam/rear.sock
  '';

  phoshAppPackages = [
    nixpilotLaunchHud
    nixpilotLaunchWeb
    (pkgs.makeDesktopItem {
      name = "nixpilot-hud";
      desktopName = "openpilot HUD";
      comment = "openpilot Companion HUD";
      exec = "${nixpilotLaunchHud}/bin/nixpilot-launch-hud";
      icon = "utilities-system-monitor";
      startupWMClass = "nixpilot-hud";
      categories = [ "Utility" ];
    })
    (pkgs.makeDesktopItem {
      name = "nixpilot-web";
      desktopName = "Browser";
      comment = "Chromium Web Browser";
      exec = "${nixpilotLaunchWeb}/bin/nixpilot-launch-web";
      icon = "web-browser";
      startupWMClass = "nixpilot-web";
      categories = [
        "Network"
        "WebBrowser"
      ];
    })
    (pkgs.makeDesktopItem {
      name = "nixpilot-term";
      desktopName = "Terminal";
      comment = "Touchscreen Terminal";
      exec = "${pkgs.foot}/bin/foot --app-id=nixpilot-term --font=\"DejaVu Sans Mono:size=12\"";
      icon = "utilities-terminal";
      startupWMClass = "nixpilot-term";
      categories = [
        "System"
        "TerminalEmulator"
      ];
    })
  ]
  ++ lib.optionals dashEnabled [
    nixpilotLaunchDashFront
    nixpilotLaunchDashRear
    (pkgs.makeDesktopItem {
      name = "nixpilot-dashcam-front";
      desktopName = "${dashCfg.forwardLabel or "Front"} Cam";
      comment = "Forward Dashcam Live Stream & Recordings";
      exec = "${nixpilotLaunchDashFront}/bin/nixpilot-launch-dashcam-front";
      icon = "camera-video";
      startupWMClass = "aa-dash-front";
      categories = [ "AudioVideo" ];
    })
    (pkgs.makeDesktopItem {
      name = "nixpilot-dashcam-rear";
      desktopName = "${dashCfg.rearLabel or "Rear"} Cam";
      comment = "Rear Dashcam Live Stream & Recordings";
      exec = "${nixpilotLaunchDashRear}/bin/nixpilot-launch-dashcam-rear";
      icon = "camera-web";
      startupWMClass = "aa-dash-rear";
      categories = [ "AudioVideo" ];
    })
  ]
  ++ lib.optionals (pbCfg.enable || cpCfg.enable) [
    nixpilotLaunchAaPhone
    (pkgs.makeDesktopItem {
      name = "nixpilot-aa-phone";
      desktopName = "AA / CarPlay";
      comment = "Android Auto / CarPlay Phone Viewer";
      exec = "${nixpilotLaunchAaPhone}/bin/nixpilot-launch-aa-phone";
      icon = "phone";
      startupWMClass = "aa-phone";
      categories = [ "Network" ];
    })
    (pkgs.makeDesktopItem {
      name = "nixpilot-passthrough";
      desktopName = "Passthrough";
      comment = "Toggle Native Zero-Reencode Phone Passthrough";
      exec = "${passthroughToggleScript}";
      icon = "video-display";
      categories = [ "System" ];
    })
  ]
  ++ lib.optionals cfg.waydroid.enable [
    (pkgs.makeDesktopItem {
      name = "nixpilot-waydroid";
      desktopName = "Android Apps";
      comment = "Waydroid Local Android Container";
      exec = "${waydroidLaunchScript}/bin/nixpilot-waydroid-launch";
      icon = "applications-games";
      startupWMClass = "Waydroid";
      categories = [ "System" ];
    })
  ];

  phoshFavorites = [
    "nixpilot-hud.desktop"
  ]
  ++ lib.optionals dashEnabled [
    "nixpilot-dashcam-front.desktop"
    "nixpilot-dashcam-rear.desktop"
  ]
  ++ lib.optionals (pbCfg.enable || cpCfg.enable) [
    "nixpilot-aa-phone.desktop"
    "nixpilot-passthrough.desktop"
  ]
  ++ [
    "nixpilot-web.desktop"
    "nixpilot-term.desktop"
  ]
  ++ lib.optionals cfg.waydroid.enable [
    "nixpilot-waydroid.desktop"
  ];

  phoshFavoritesGVariant = "[" + lib.concatStringsSep ", " (map (f: "'${f}'") phoshFavorites) + "]";

  phoshSessionStart = pkgs.writeShellScript "aa-phosh-session-start" ''
    export PATH="${
      lib.makeBinPath [
        phoshCar
        pkgs.squeekboard
        pkgs.glib
        pkgs.dconf
        pkgs.dbus
        pkgs.chromium
        pkgs.foot
        pkgs.coreutils
        pkgs.pipewire
        pkgs.wireplumber
        pkgs.procps
        pythonWithGi
      ]
    }:/run/current-system/sw/bin:$PATH"
    export XDG_DATA_DIRS=${lib.escapeShellArg phoshXdgDataDirs}
    export GIO_EXTRA_MODULES="${pkgs.dconf.lib}/lib/gio/modules"
    export GI_TYPELIB_PATH=${lib.escapeShellArg giTypelibPath}
    export GST_PLUGIN_SYSTEM_PATH_1_0=${lib.escapeShellArg gstPluginPath}
    export LD_LIBRARY_PATH=${lib.escapeShellArg nvidiaLdPath}
    export GDK_BACKEND=wayland
    export NIXOS_OZONE_WL=1

    # Bridge PAM's $XDG_RUNTIME_DIR (/run/user/<uid>) sockets into /run/nixpilot-aa/wayland
    # so aa_sender.py (wf-recorder, wlr-randr, PipeWire audio capture) connects seamlessly.
    mkdir -p /run/nixpilot-aa/wayland/pulse
    if [ -n "''${XDG_RUNTIME_DIR:-}" ] && [ -S "$XDG_RUNTIME_DIR/wayland-0" ]; then
      ln -sfn "$XDG_RUNTIME_DIR/wayland-0" /run/nixpilot-aa/wayland/wayland-0
    fi

    # Self-contained PipeWire + WirePlumber + PulseAudio compat with aa-car-audio sink
    PIPEWIRE_CONFIG_DIR=${pipewireConfigDir} pipewire >/dev/null 2>&1 &
    sleep 0.4
    wireplumber >/dev/null 2>&1 &
    sleep 0.3
    PIPEWIRE_CONFIG_DIR=${pipewireConfigDir} pipewire-pulse >/dev/null 2>&1 &
    sleep 0.3
    if [ -n "''${XDG_RUNTIME_DIR:-}" ]; then
      [ -S "$XDG_RUNTIME_DIR/pipewire-0" ] && ln -sfn "$XDG_RUNTIME_DIR/pipewire-0" /run/nixpilot-aa/wayland/pipewire-0
      [ -S "$XDG_RUNTIME_DIR/pulse/native" ] && ln -sfn "$XDG_RUNTIME_DIR/pulse/native" /run/nixpilot-aa/wayland/pulse/native
      export PULSE_SERVER="unix:$XDG_RUNTIME_DIR/pulse/native"
    fi

    # Configure car-friendly Phosh defaults (dark theme, never lock/suspend, OSK enabled, car app favorites)
    gsettings set org.gnome.desktop.screensaver lock-enabled false || true
    gsettings set org.gnome.desktop.screensaver idle-activation-enabled false || true
    gsettings set org.gnome.desktop.session idle-delay 0 || true
    gsettings set org.gnome.desktop.interface color-scheme 'prefer-dark' || true
    gsettings set org.gnome.desktop.interface gtk-theme 'Adwaita-dark' || true
    gsettings set org.gnome.desktop.interface icon-theme 'Adwaita' || true
    gsettings set org.gnome.desktop.a11y.applications screen-keyboard-enabled true || true
    gsettings set sm.puri.phosh enable-suspend false || true
    gsettings set sm.puri.phosh.lockscreen require-unlock false || true
    gsettings set sm.puri.phosh.emergency-calls enabled false || true
    gsettings set sm.puri.phosh app-filter-mode "[]" || true
    gsettings set sm.puri.phosh favorites ${lib.escapeShellArg phoshFavoritesGVariant} || true

    # Native Phosh on-screen keyboard (Squeekboard — compatible with phoc 0.54 Wayland protocols)
    (
      sleep 1
      exec ${pkgs.squeekboard}/bin/squeekboard >/dev/null 2>&1
    ) &

    # Auto-launch openpilot HUD once Phosh shell initializes
    (
      sleep 1.5
      exec ${nixpilotLaunchHud}/bin/nixpilot-launch-hud >/dev/null 2>&1
    ) &

    exec ${phoshCar}/libexec/phosh --unlocked
  '';
in
{
  options.nixpilot.orinAndroidAuto = {
    enable = lib.mkEnableOption "Orin NX Android Auto USB-C AOA/FunctionFS gadget + Phone Bridge + Waydroid + HUD/CV sidecar";

    gadgetName = lib.mkOption {
      type = lib.types.str;
      default = "nixpilot_aa";
      description = "ConfigFS gadget directory name under /sys/kernel/config/usb_gadget.";
    };

    ffsMountPoint = lib.mkOption {
      type = lib.types.str;
      default = "/dev/ffs-aa";
      description = "FunctionFS mount point where the userspace Android Auto sender opens ep0.";
    };

    enableDebugNcm = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Also expose a CDC-NCM USB-Ethernet function alongside FunctionFS (disable if car head unit rejects composite gadgets).";
    };

    commaHost = lib.mkOption {
      type = lib.types.str;
      default = "10.42.0.1";
      description = "Primary IP/hostname of the comma device running nixpilot-nav-bridge.";
    };

    commaFallbackHost = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Optional fallback IP/hostname (e.g. Tailscale) for the comma companion HUD auto-launcher.";
    };

    browserUrl = lib.mkOption {
      type = lib.types.str;
      default = "https://duckduckgo.com";
      description = "Initial URL opened in the Chromium Web tab.";
    };

    desktopUser = lib.mkOption {
      type = lib.types.str;
      default = "nixpilot";
      description = "Unprivileged user that runs the headless Sway/Phosh + Chromium + AA Viewer + Waydroid session.";
    };

    display = {
      width = lib.mkOption {
        type = lib.types.ints.positive;
        default = 1280;
        description = "Active headless Wayland output width in pixels (e.g. 1280 for 720p landscape or 994 for portrait Starlink).";
      };
      height = lib.mkOption {
        type = lib.types.ints.positive;
        default = 720;
        description = "Active headless Wayland output height in pixels (e.g. 720 for 720p landscape or 1080 for portrait Starlink).";
      };
      fps = lib.mkOption {
        type = lib.types.ints.positive;
        default = 30;
        description = "Headless Wayland output refresh rate in Hz.";
      };
      orientation = lib.mkOption {
        type = lib.types.enum [
          "landscape"
          "portrait"
        ];
        default = "landscape";
        description = "Head-unit display orientation for split-screen layout.";
      };
    };

    countryCode = lib.mkOption {
      type = lib.types.str;
      default = "US";
      description = "ISO 3166-1 alpha-2 Wi-Fi regulatory domain passed to `iw reg set` for the Wireless AA AP.";
    };

    enableSeeedJ4012TcpciWorkaround = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Switch the Seeed reComputer Robotics J4012 ANX7447 TCPCI controller (i2c-0 0x2c) to UFP mode before UDC bind.";
    };

    uiBackend = lib.mkOption {
      type = lib.types.enum [
        "sway"
        "phosh"
      ];
      default = "sway";
      description = "Touchscreen Wayland UI shell: 'phosh' (phoc + Phosh mobile shell + Stevia OSK + multi-touch gestures) or 'sway' (Sway + Waybar tabs).";
    };

    uiScale = lib.mkOption {
      type = lib.types.number;
      default = 1.5;
      description = "Display scale factor for Phosh/phoc on the headless Android Auto output.";
    };

    tlsCertFile = lib.mkOption {
      type = lib.types.nullOr (lib.types.either lib.types.path lib.types.str);
      default = null;
      description = "PEM TLS certificate chain for the AAP Phone/Sender role toward the car head unit (Android Auto 18.2.664664-release CarService cert).";
    };

    tlsKeyFile = lib.mkOption {
      type = lib.types.nullOr (lib.types.either lib.types.path lib.types.str);
      default = null;
      description = "PEM TLS private key matching tlsCertFile.";
    };

    dhuTlsCertFile = lib.mkOption {
      type = lib.types.nullOr (lib.types.either lib.types.path lib.types.str);
      default = null;
      description = "PEM TLS client certificate for the AAP Head-Unit/Receiver role toward a real Android phone (Google DHU 2.1 cert signed by Google Automotive Link CA).";
    };

    dhuTlsKeyFile = lib.mkOption {
      type = lib.types.nullOr (lib.types.either lib.types.path lib.types.str);
      default = null;
      description = "PEM TLS private key matching dhuTlsCertFile.";
    };

    phoneBridge = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Enable the AAP 1.7 Phone Receiver/Bridge so a real Android phone can project full Android Auto into Sway or Native Passthrough mode.";
      };

      usbHost = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Watch Orin NX USB-A host ports for Android phones and switch them into AOA v2 Android Auto mode.";
      };

      wireless = {
        enable = lib.mkOption {
          type = lib.types.bool;
          default = true;
          description = "Enable Wireless Android Auto receiver (BlueZ RFCOMM WPP UUID 4de17a00-52cb-11e6-bdf4-0800200c9a66 + Wi-Fi TCP listener).";
        };

        tcpPort = lib.mkOption {
          type = lib.types.port;
          default = 5288;
          description = "TCP port on which aa_phone_bridge accepts Wireless Android Auto connections.";
        };

        ap = {
          enable = lib.mkOption {
            type = lib.types.bool;
            default = false;
            description = "Run a dedicated local hostapd + DHCP-only dnsmasq Wi-Fi AP (aa-ap0) on Orin NX for Wireless Android Auto phone connections.";
          };

          baseInterface = lib.mkOption {
            type = lib.types.str;
            default = "wlan0";
            description = "Underlying wireless interface name, prefix (e.g. wlu), or 'usb' to match any USB Wi-Fi adapter regardless of USB controller/port (wlu* or wlP*u*).";
          };

          dedicatedRadio = lib.mkOption {
            type = lib.types.bool;
            default = false;
            description = "Dedicate baseInterface exclusively to this AP (stops station wpa_supplicant on that radio to avoid MCC channel hopping).";
          };

          interface = lib.mkOption {
            type = lib.types.str;
            default = "aa-ap0";
            description = "Virtual AP interface name (left unmanaged by NetworkManager).";
          };

          ssid = lib.mkOption {
            type = lib.types.str;
            default = "nixpilot-orin-aa";
            description = "SSID advertised over WPP Bluetooth RFCOMM for Wireless Android Auto.";
          };

          band = lib.mkOption {
            type = lib.types.enum [
              "auto"
              "5g"
              "2g"
            ];
            default = "auto";
            description = "Wi-Fi band for the Wireless AA AP.";
          };

          channel5g = lib.mkOption {
            type = lib.types.int;
            default = 36;
            description = "5 GHz channel for Wireless AA AP (36 avoids UNII-3 ch 149 used by comma four's nixpilot-ap).";
          };

          channel2g = lib.mkOption {
            type = lib.types.int;
            default = 11;
            description = "2.4 GHz fallback channel for Wireless AA AP.";
          };

          vhtCenterChannel = lib.mkOption {
            type = lib.types.int;
            default = 42;
            description = "80 MHz VHT center channel index for 5 GHz Wireless AA AP.";
          };

          address = lib.mkOption {
            type = lib.types.str;
            default = "10.43.0.1";
            description = "Static IPv4 address of the Wireless AA AP interface.";
          };

          prefixLength = lib.mkOption {
            type = lib.types.int;
            default = 24;
            description = "Subnet prefix length for Wireless AA AP.";
          };

          dhcpRangeStart = lib.mkOption {
            type = lib.types.str;
            default = "10.43.0.10";
            description = "First DHCP IP handed to phones on the Wireless AA AP.";
          };

          dhcpRangeEnd = lib.mkOption {
            type = lib.types.str;
            default = "10.43.0.50";
            description = "Last DHCP IP handed to phones on the Wireless AA AP.";
          };

          pskFile = lib.mkOption {
            type = lib.types.str;
            default = "/var/lib/nixpilot-aa/wireless-ap-psk";
            description = "Persistent on-device file storing the Wireless AA WPA2-PSK passphrase (auto-generated if absent).";
          };
        };
      };
    };

    carplayBridge = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Enable CarlinKit CPC200-CCPA / CPC200-CCPM USB-A Apple CarPlay passthrough bridge (VID 0x1314, PID 0x1520/0x1521).";
      };

      fps = lib.mkOption {
        type = lib.types.int;
        default = 30;
        description = "Target CarPlay H.264 stream frame rate (30 or 60 fps; 30 matches Subaru Starlink AA sink).";
      };

      dpi = lib.mkOption {
        type = lib.types.int;
        default = 160;
        description = "CarPlay display DPI sent to /tmp/screen_dpi on the CPC200-CCPA/CCPM dongle.";
      };

      wifi5g = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Use 5 GHz 802.11ac Wi-Fi on the CPC200-CCPA dongle for Wireless CarPlay.";
      };

      boxName = lib.mkOption {
        type = lib.types.str;
        default = "nixpilot-carplay";
        description = "Bluetooth/Wi-Fi name advertised by the CPC200-CCPA dongle to iPhones.";
      };
    };

    waydroid = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Enable Waydroid (LXC Android container) for running local Android apps in Sway alongside native Linux apps and phone Android Auto.";
      };

      imageVariant = lib.mkOption {
        type = lib.types.enum [
          "GAPPS"
          "VANILLA"
        ];
        default = "GAPPS";
        description = "Official Waydroid LineageOS 20 (Android 13) arm64 image variant initialized by nixpilot-waydroid-init.";
      };

      systemOta = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Optional custom Waydroid system OTA URL (e.g. for experimental LineageOS 21/22 arm64 builds).";
      };

      vendorOta = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Optional custom Waydroid vendor OTA URL.";
      };
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = (cfg.tlsCertFile == null) == (cfg.tlsKeyFile == null);
        message = "nixpilot.orinAndroidAuto.tlsCertFile and tlsKeyFile must either both be set or both be null.";
      }
      {
        assertion = (cfg.dhuTlsCertFile == null) == (cfg.dhuTlsKeyFile == null);
        message = "nixpilot.orinAndroidAuto.dhuTlsCertFile and dhuTlsKeyFile must either both be set or both be null.";
      }
    ];

    boot.kernelModules = [
      "libcomposite"
      "usb_f_fs"
      "tegra-xudc"
      "uinput"
    ]
    ++ lib.optionals cfg.enableDebugNcm [ "usb_f_ncm" ];

    virtualisation.waydroid.enable = cfg.waydroid.enable;
    programs.dconf.enable = lib.mkIf phoshMode true;

    # Tag the virtual /dev/uinput multi-touch device as a direct touchscreen accessible to the seat user.
    services.udev.extraRules = ''
      SUBSYSTEM=="input", ATTRS{name}=="nixpilot-aa-touch", ENV{ID_INPUT}="1", ENV{ID_INPUT_TOUCHSCREEN}="1", MODE="0660", GROUP="input", TAG+="uaccess"
    '';

    systemd.tmpfiles.rules = lib.optionals phoshMode [
      "d /run/nixpilot-aa/wayland 0755 ${cfg.desktopUser} users -"
    ];

    # Open Wireless AA TCP port (and DHCP UDP 67 when local AP is enabled)
    networking.firewall.allowedTCPPorts = lib.optionals (pbCfg.enable && pbCfg.wireless.enable) [
      pbCfg.wireless.tcpPort
    ];
    networking.firewall.allowedUDPPorts = lib.optionals (
      pbCfg.enable && pbCfg.wireless.enable && apCfg.enable
    ) [ 67 ];

    networking.networkmanager.unmanaged = lib.optionals (
      pbCfg.enable && pbCfg.wireless.enable && apCfg.enable
    ) [ "interface-name:${apCfg.interface}" ];

    systemd.network.networks."05-aa-ap-unmanaged" =
      lib.mkIf (pbCfg.enable && pbCfg.wireless.enable && apCfg.enable)
        {
          matchConfig.Name = apCfg.interface;
          linkConfig.Unmanaged = true;
        };

    environment.sessionVariables = {
      COMMA_HUD_URL = "http://${cfg.commaHost}:8082/hud";
      COMMA_EVENTS_URL = "http://${cfg.commaHost}:8082/events";
      AA_FFS_DIR = cfg.ffsMountPoint;
    };

    fonts.packages = with pkgs; [
      dejavu_fonts
    ];

    environment.systemPackages =
      (with pkgs; [
        bluez
        carTestScript
        chromium
        ffmpeg
        foot
        grim
        gst_all_1.gstreamer
        gst_all_1.gst-plugins-base
        gstPluginsGoodGtk
        gst_all_1.gst-plugins-bad
        gst_all_1.gst-plugins-ugly
        gst_all_1.gst-libav
        gtk3
        i2c-tools
        jq
        openssl
        pipewire
        pythonWithGi
        sway-unwrapped
        usbutils
        v4l-utils
        waybar
        wf-recorder
        wireplumber
        wlr-randr
        wvkbd
      ])
      ++ lib.optionals phoshMode (
        (with pkgs; [
          adwaita-icon-theme
          dbus
          dconf
          glib
          gnome-settings-daemon
          gsettings-desktop-schemas
          hicolor-icon-theme
          phoc
          squeekboard
        ])
        ++ [ phoshCar ]
        ++ phoshAppPackages
      )
      ++ lib.optionals cfg.waydroid.enable [
        waydroidInitScript
        waydroidLaunchScript
      ]
      ++ l4tGstreamer;

    systemd.services.nixpilot-aa-gadget = {
      description = "Configure Tegra XUDC ConfigFS USB Gadget for Android Auto FunctionFS";
      wantedBy = [ "multi-user.target" ];
      after = [ "systemd-udev-settle.service" ];
      path = with pkgs; [
        coreutils
        kmod
        python3
        util-linux
      ];
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        ExecStart = setupScript;
        ExecStop = teardownScript;
      };
    };

    systemd.services.nixpilot-aa-phone-ap =
      lib.mkIf (pbCfg.enable && pbCfg.wireless.enable && apCfg.enable)
        {
          description = "nixpilot Wireless Android Auto local Wi-Fi AP (hostapd on ${apCfg.interface})";
          wantedBy = [ "multi-user.target" ];
          after = [ "network.target" ];
          unitConfig.StartLimitIntervalSec = 0;
          serviceConfig = {
            ExecStart = phoneApStart;
            ExecStopPost = phoneApStop;
            Restart = "on-failure";
            RestartSec = 5;
          };
        };

    systemd.services.nixpilot-aa-phone-ap-dhcp =
      lib.mkIf (pbCfg.enable && pbCfg.wireless.enable && apCfg.enable)
        {
          description = "nixpilot Wireless Android Auto AP DHCP server (dnsmasq on ${apCfg.interface})";
          wantedBy = [ "multi-user.target" ];
          after = [ "nixpilot-aa-phone-ap.service" ];
          requires = [ "nixpilot-aa-phone-ap.service" ];
          serviceConfig = {
            ExecStartPre = "${pkgs.coreutils}/bin/mkdir -p /run/nixpilot-aa-ap";
            ExecStart = "${pkgs.dnsmasq}/bin/dnsmasq -k --conf-file=${phoneApDnsmasqConf}";
            Restart = "on-failure";
            RestartSec = 3;
          };
        };

    systemd.services.nixpilot-aa-cage =
      if phoshMode then
        {
          description = "Headless Phosh touchscreen car shell (phoc + Phosh + Squeekboard OSK + openpilot HUD + Dashcams + AA/CarPlay)";
          wantedBy = [ "multi-user.target" ];
          conflicts = [ "getty@tty1.service" ];
          after = [
            "network.target"
            "systemd-user-sessions.service"
            "systemd-logind.service"
          ];
          path =
            (with pkgs; [
              bash
              chromium
              coreutils
              dbus
              dconf
              foot
              glib
              gnused
              jq
              phoc
              pipewire
              procps
              pythonWithGi
              squeekboard
              wireplumber
            ])
            ++ [ phoshCar ]
            ++ phoshAppPackages
            ++ lib.optionals cfg.waydroid.enable [
              pkgs.waydroid
              waydroidLaunchScript
            ];
          environment = {
            XDG_SESSION_TYPE = "wayland";
            XDG_CURRENT_DESKTOP = "Phosh:GNOME";
            XDG_DATA_DIRS = phoshXdgDataDirs;
            GIO_EXTRA_MODULES = "${pkgs.dconf.lib}/lib/gio/modules";
            WLR_BACKENDS = "headless,libinput";
            WLR_LIBINPUT_NO_DEVICES = "1";
            WLR_RENDERER = "pixman";
            WLR_NO_HARDWARE_CURSORS = "1";
            NIXOS_OZONE_WL = "1";
            GI_TYPELIB_PATH = giTypelibPath;
            GST_PLUGIN_SYSTEM_PATH_1_0 = gstPluginPath;
            LD_LIBRARY_PATH = nvidiaLdPath;
          };
          serviceConfig = {
            Type = "simple";
            User = cfg.desktopUser;
            WorkingDirectory = "/home/${cfg.desktopUser}";
            PAMName = "login";
            TTYPath = "/dev/tty1";
            TTYReset = "yes";
            TTYVHangup = "yes";
            TTYVTDisallocate = "yes";
            UtmpIdentifier = "tty1";
            UtmpMode = "user";
            StandardInput = "tty";
            StandardOutput = "journal";
            StandardError = "journal";
            ExecStartPre = "+-${pkgs.kbd}/bin/chvt 1";
            ExecStart = "${pkgs.dbus}/bin/dbus-run-session -- ${pkgs.phoc}/bin/phoc -S -C ${phocConfig} --socket wayland-0 -E ${phoshSessionStart}";
            Restart = "always";
            RestartSec = 2;
          };
        }
      else
        {
          description = "Headless Sway desktop (AA Phone Viewer + openpilot HUD + Split + Browser + Waydroid Apps + Terminal + OSK)";
          wantedBy = [ "multi-user.target" ];
          after = [ "network.target" ];
          path =
            (with pkgs; [
              bash
              chromium
              coreutils
              foot
              gnused
              jq
              pipewire
              procps
              pythonWithGi
              sway-unwrapped
              waybar
              wireplumber
              wvkbd
            ])
            ++ lib.optionals cfg.waydroid.enable [
              pkgs.waydroid
              waydroidLaunchScript
            ];
          environment = {
            XDG_RUNTIME_DIR = "/run/nixpilot-aa/wayland";
            PULSE_SERVER = "unix:/run/nixpilot-aa/wayland/pulse/native";
            XDG_SESSION_TYPE = "wayland";
            WLR_BACKENDS = "headless";
            WLR_LIBINPUT_NO_DEVICES = "1";
            WLR_RENDERER = "pixman";
            WLR_NO_HARDWARE_CURSORS = "1";
            NIXOS_OZONE_WL = "1";
            GI_TYPELIB_PATH = giTypelibPath;
            GST_PLUGIN_SYSTEM_PATH_1_0 = gstPluginPath;
            LD_LIBRARY_PATH = nvidiaLdPath;
          };
          serviceConfig = {
            Type = "simple";
            User = cfg.desktopUser;
            WorkingDirectory = "/home/${cfg.desktopUser}";
            RuntimeDirectory = "nixpilot-aa/wayland";
            RuntimeDirectoryMode = "0755";
            ExecStart = "${pkgs.sway-unwrapped}/bin/sway --unsupported-gpu -c ${swayConfig}";
            Restart = "always";
            RestartSec = 2;
          };
        };

    systemd.services.nixpilot-aa-sender = {
      description = "Android Auto 1.7 FunctionFS/AAP sender + Phone Bridge (Sway NVENC + Zero-Reencode Passthrough)";
      wantedBy = [ "multi-user.target" ];
      wants = [
        "nixpilot-aa-cage.service"
        "bluetooth.service"
      ];
      after = [
        "nixpilot-aa-gadget.service"
        "nixpilot-aa-cage.service"
        "bluetooth.service"
      ];
      requires = [ "nixpilot-aa-gadget.service" ];
      path = with pkgs; [
        ffmpeg
        gst_all_1.gstreamer
        gst_all_1.gst-plugins-base
        gstPluginsGoodGtk
        gst_all_1.gst-plugins-bad
        gst_all_1.gst-plugins-ugly
        gst_all_1.gst-libav
        openssl
        pipewire
        procps
        pythonWithGi
        sway-unwrapped
        wf-recorder
        wlr-randr
      ];
      environment = {
        AA_FFS_DIR = cfg.ffsMountPoint;
        AA_WAYLAND_DIR = "/run/nixpilot-aa/wayland";
        AA_TOUCH_BACKEND = if phoshMode then "uinput" else "wayland";
        LD_LIBRARY_PATH = nvidiaLdPath;
        GST_PLUGIN_SYSTEM_PATH_1_0 = gstPluginPath;
        GI_TYPELIB_PATH = giTypelibPath;
        AA_PHONE_BRIDGE_ENABLE = if pbCfg.enable then "1" else "0";
        AA_PHONE_WIRELESS = if pbCfg.wireless.enable then "1" else "0";
        AA_PHONE_USB_HOST = if pbCfg.usbHost then "1" else "0";
        AA_PHONE_TCP_PORT = toString pbCfg.wireless.tcpPort;
        AA_PHONE_AP_IP = apCfg.address;
        AA_PHONE_AP_SSID = apCfg.ssid;
        AA_PHONE_AP_IFACE = apCfg.interface;
        AA_PHONE_AP_PSK_FILE = apCfg.pskFile;
        AA_CARPLAY_ENABLE = if cpCfg.enable then "1" else "0";
        AA_CARPLAY_FPS = toString cpCfg.fps;
        AA_CARPLAY_DPI = toString cpCfg.dpi;
        AA_CARPLAY_WIFI_5G = if cpCfg.wifi5g then "1" else "0";
        AA_CARPLAY_NAME = cpCfg.boxName;
      }
      // lib.optionalAttrs (cfg.tlsCertFile != null) {
        AA_TLS_CERT = toString cfg.tlsCertFile;
      }
      // lib.optionalAttrs (cfg.tlsKeyFile != null) {
        AA_TLS_KEY = toString cfg.tlsKeyFile;
      }
      // lib.optionalAttrs (cfg.dhuTlsCertFile != null) {
        AA_DHU_TLS_CERT = toString cfg.dhuTlsCertFile;
      }
      // lib.optionalAttrs (cfg.dhuTlsKeyFile != null) {
        AA_DHU_TLS_KEY = toString cfg.dhuTlsKeyFile;
      };
      serviceConfig = {
        Type = "simple";
        Group = config.users.users.${cfg.desktopUser}.group;
        ExecStart = "${pythonWithGi}/bin/python3 ${aaScriptsDir}/aa_sender.py";
        Restart = "on-failure";
        RestartSec = 2;
        StateDirectory = "nixpilot-aa";
      };
    };
  };
}
