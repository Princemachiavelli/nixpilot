# Android Auto USB-Gadget (AOA / FunctionFS) + Companion HUD / CV Sidecar module
# for NVIDIA Jetson Orin NX on mainline Linux (JetPack 7 BYOK).
#
# Configures the Orin NX USB-C OTG controller (tegra-xudc) via Linux ConfigFS as an
# Android Open Accessory (VID 0x18D1, PID 0x2D00) FunctionFS gadget at /dev/ffs-aa,
# optionally paired with a CDC-NCM USB-Ethernet interface for debugging/comma tether,
# plus GStreamer/NVENC + Wayland/Chromium tooling to render the comma four's /hud PWA
# or sidecar CV overlays onto a factory Android Auto head unit (e.g., 2023 Subaru
# Ascent 11.6" Starlink).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.orinAndroidAuto;
  l4tGstreamer = lib.optionals (
    pkgs ? nvidia-jetpack && pkgs.nvidia-jetpack ? l4t-gstreamer
  ) [ pkgs.nvidia-jetpack.l4t-gstreamer ];
  gstPluginPath = lib.makeSearchPath "lib/gstreamer-1.0" (
    l4tGstreamer
    ++ (with pkgs.gst_all_1; [
      (lib.getLib gstreamer)
      gst-plugins-base
      gst-plugins-good
      gst-plugins-bad
      gst-plugins-ugly
    ])
  );
  nvidiaLdPath = lib.concatStringsSep ":" (
    [ "/run/opengl-driver/lib" ] ++ map (p: "${p}/lib") l4tGstreamer
  );
  setupScript = pkgs.writeShellScript "nixpilot-aa-gadget-setup" ''
        set -euo pipefail
        G=/sys/kernel/config/usb_gadget/${cfg.gadgetName}
        FFS_DIR=${cfg.ffsMountPoint}

        modprobe libcomposite || true
        modprobe usb_f_fs || true
        ${lib.optionalString cfg.enableDebugNcm "modprobe usb_f_ncm || true"}
        modprobe tegra-xudc || true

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

        # Explicitly switch the peripheral USB2 role-switch (usb2-2 on Robotics J4012,
        # usb2-0 on devkit) into device mode.
        for role_file in /sys/class/usb_role/usb2-*-role-switch/role; do
          if [ -w "$role_file" ]; then
            echo device > "$role_file" || true
          fi
        done

        # Note: FunctionFS requires the userspace AA sender daemon to write USB
        # descriptors/strings to $FFS_DIR/ep0 BEFORE writing the UDC name to $G/UDC.
        # Export detected UDC path so the sender service can bind cleanly after ep0 init.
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

  primaryHudUrl = "http://${cfg.commaHost}:8082/hud";
  fallbackHudUrl = "http://${cfg.commaFallbackHost}:8082/hud";

  hudLauncherHtml = pkgs.runCommand "nixpilot-hud-launcher.html" { } ''
    sed \
      -e 's|@primaryHudUrl@|${primaryHudUrl}|g' \
      -e 's|@fallbackHudUrl@|${fallbackHudUrl}|g' \
      ${./hud-launcher.html} > $out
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

  layoutScript = pkgs.writeShellScript "aa-layout" ''
    export PATH="${
      lib.makeBinPath [
        pkgs.sway-unwrapped
        pkgs.jq
      ]
    }:$PATH"
    action="''${1:-hud}"
    hide_term() {
      if swaymsg -t get_tree | jq -e '.nodes[]?.nodes[]?.floating_nodes[]? | select(.app_id? == "aa-term")' >/dev/null 2>&1; then
        swaymsg '[app_id="aa-term"] move scratchpad' >/dev/null 2>&1 || true
      fi
    }
    case "$action" in
      hud)
        hide_term
        swaymsg 'workspace number 1' >/dev/null 2>&1 || true
        swaymsg '[con_mark="aa_hud"] focus' >/dev/null 2>&1 || true
        ;;
      web)
        hide_term
        swaymsg 'workspace number 2' >/dev/null 2>&1 || true
        swaymsg '[con_mark="aa_web"] focus' >/dev/null 2>&1 || true
        ;;
    esac
  '';

  waybarConfig = pkgs.writeText "aa-waybar-config.json" (
    builtins.toJSON {
      layer = "top";
      position = "top";
      height = 54;
      spacing = 10;
      modules-left = [
        "custom/hud"
        "custom/web"
      ];
      modules-center = [
        "custom/term"
        "custom/kbd"
      ];
      modules-right = [
        "clock"
      ];
      "custom/hud" = {
        format = "HUD";
        tooltip = false;
        on-click = "${layoutScript} hud";
      };
      "custom/web" = {
        format = "Web";
        tooltip = false;
        on-click = "${layoutScript} web";
      };
      "custom/term" = {
        format = ">_ Term";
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
  );

  waybarStyle = pkgs.writeText "aa-waybar-style.css" ''
    * {
      font-family: "DejaVu Sans", sans-serif;
      font-size: 18px;
      font-weight: 700;
      min-height: 0;
    }
    window#waybar {
      background: #0b1120;
      color: #f8fafc;
      border-bottom: 1px solid #1e293b;
    }
    #custom-hud,
    #custom-web,
    #custom-term,
    #custom-kbd,
    #clock {
      padding: 8px 20px;
      margin: 5px 3px;
      border-radius: 10px;
      background: #1e293b;
      color: #f1f5f9;
      border: 1px solid #334155;
    }
    #custom-hud {
      background: #1d4ed8;
      border-color: #3b82f6;
      color: #ffffff;
    }
    #custom-web {
      background: #0369a1;
      border-color: #38bdf8;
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
      padding: 8px 12px;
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
    print("Usage: nixpilot-aa-car-test {status|audio-tone|speech-tone|mic-record|cluster-nav|cluster-media|nvenc-test|rebind|watch|all}", file=sys.stderr)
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
      ]
    }:$PATH"

    mkdir -p /tmp/aa-chrome-hud /tmp/aa-chrome-web
    sed -i 's/"exit_type":"Crashed"/"exit_type":"Normal"/g' /tmp/aa-chrome-hud/Default/Preferences /tmp/aa-chrome-web/Default/Preferences 2>/dev/null || true

    # 0. Self-contained PipeWire + WirePlumber + PulseAudio compat with aa-car-audio
    # virtual sink so Chromium/apps output 48kHz stereo PCM to aa_sender.py (AA Channel 3).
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

    # 3. Tab 1 (workspace 1): openpilot Companion HUD (always full viewport below Waybar)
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

    # 4. Tab 2 (workspace 2): full Chromium browser (always full viewport below Waybar)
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
  '';

  swayConfig = pkgs.writeText "aa-sway-config" ''
    output HEADLESS-1 resolution 994x1080@30Hz bg #0b1120 solid_color
    default_orientation horizontal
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

    exec ${swaySessionInit}
  '';
in
{
  options.nixpilot.orinAndroidAuto = {
    enable = lib.mkEnableOption "Orin NX Android Auto USB-C AOA/FunctionFS gadget + HUD/CV sidecar";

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
      default = "100.102.238.81";
      description = "Primary Tailscale or LAN IP/hostname of the comma four running nixpilot-nav-bridge.";
    };

    commaFallbackHost = lib.mkOption {
      type = lib.types.str;
      default = "100.102.238.81";
      description = "Fallback IP/hostname (e.g. Tailscale) for the comma four companion HUD auto-launcher.";
    };

    browserUrl = lib.mkOption {
      type = lib.types.str;
      default = "https://duckduckgo.com";
      description = "Initial URL opened in the right-hand split-screen browser pane.";
    };

    desktopUser = lib.mkOption {
      type = lib.types.str;
      default = "jhoffer";
      description = "Unprivileged user that runs the headless Sway + Chromium + terminal + keyboard session.";
    };

    tlsCertFile = lib.mkOption {
      type = lib.types.nullOr (lib.types.either lib.types.path lib.types.str);
      default = null;
      description = "Optional path to a PEM TLS certificate (or certificate chain) for the AAP server (e.g. a sops-nix secret path like /run/secrets/aa-cert.pem). Falls back to /var/lib/nixpilot-aa/aa-cert.pem when null.";
    };

    tlsKeyFile = lib.mkOption {
      type = lib.types.nullOr (lib.types.either lib.types.path lib.types.str);
      default = null;
      description = "Optional path to the PEM TLS private key matching tlsCertFile (e.g. /run/secrets/aa-key.pem). Falls back to /var/lib/nixpilot-aa/aa-key.pem when null.";
    };

    waydroid.enable = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Enable Waydroid (LXC Android container) alongside native Linux.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = (cfg.tlsCertFile == null) == (cfg.tlsKeyFile == null);
        message = "nixpilot.orinAndroidAuto.tlsCertFile and tlsKeyFile must either both be set or both be null.";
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
        cage
        carTestScript
        chromium
        ffmpeg
        foot
        grim
        gst_all_1.gstreamer
        gst_all_1.gst-plugins-base
        gst_all_1.gst-plugins-good
        gst_all_1.gst-plugins-bad
        gst_all_1.gst-plugins-ugly
        i2c-tools
        jq
        openssl
        pipewire
        sway-unwrapped
        usbutils
        v4l-utils
        waybar
        wf-recorder
        wireplumber
        wlr-randr
        wvkbd
      ])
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

    systemd.services.nixpilot-aa-cage = {
      description = "Headless Sway split-screen Wayland desktop (openpilot HUD + Browser + Touch Bar + Terminal + OSK)";
      wantedBy = [ "multi-user.target" ];
      after = [ "network.target" ];
      path = with pkgs; [
        bash
        chromium
        coreutils
        foot
        gnused
        jq
        pipewire
        procps
        sway-unwrapped
        waybar
        wireplumber
        wvkbd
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
      description = "Android Auto FunctionFS/AAP sender (cage H.264 video + Wayland virtual pointer touch)";
      wantedBy = [ "multi-user.target" ];
      wants = [ "nixpilot-aa-cage.service" ];
      after = [
        "nixpilot-aa-gadget.service"
        "nixpilot-aa-cage.service"
      ];
      requires = [ "nixpilot-aa-gadget.service" ];
      path = with pkgs; [
        ffmpeg
        gst_all_1.gstreamer
        gst_all_1.gst-plugins-base
        gst_all_1.gst-plugins-good
        gst_all_1.gst-plugins-bad
        gst_all_1.gst-plugins-ugly
        openssl
        pipewire
        procps
        python3
        sway-unwrapped
        wf-recorder
        wlr-randr
      ];
      environment = {
        AA_FFS_DIR = cfg.ffsMountPoint;
        AA_WAYLAND_DIR = "/run/nixpilot-aa/wayland";
        LD_LIBRARY_PATH = nvidiaLdPath;
        GST_PLUGIN_SYSTEM_PATH_1_0 = gstPluginPath;
      }
      // lib.optionalAttrs (cfg.tlsCertFile != null) {
        AA_TLS_CERT = toString cfg.tlsCertFile;
      }
      // lib.optionalAttrs (cfg.tlsKeyFile != null) {
        AA_TLS_KEY = toString cfg.tlsKeyFile;
      };
      serviceConfig = {
        Type = "simple";
        ExecStart = "${pkgs.python3}/bin/python3 ${./aa_sender.py}";
        Restart = "on-failure";
        RestartSec = 2;
        StateDirectory = "nixpilot-aa";
      };
    };
  };
}
