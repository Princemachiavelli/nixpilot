# VIOFO / Novatek Wi-Fi Dashcam Live Streams (Forward / Rear) + Recordings Viewer module
# for NVIDIA Jetson Orin NX (orin-nx-aa).
#
# Provides:
#   - Safe NetworkManager Wi-Fi client provisioning (ipv4.never-default=yes and
#     ipv4.ignore-auto-routes=yes so VIOFO's DHCP 10.0.0.0/8 route never hijacks
#     Tailscale / LTE / comma four routing)
#   - Periodic Novatek heartbeat (cmd=3016) to prevent Wi-Fi idle auto-off during drives
#   - Wayland GTK3 + GStreamer (NVDEC with SW fallback) viewer script for dedicated
#     Forward ('Front', workspace 6) and Rear ('Rear', workspace 7) tabs in Sway/Waybar
#   - `nixpilot-dashcam` CLI for status, channel switching, clip listing/downloading,
#     and configuring camera SSID/passphrase (cmd=3003 / cmd=3004 / cmd=3018).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.dashcam;
  singleRtsp = cfg.forwardRtspUrl == cfg.rearRtspUrl;

  pythonWithGi = pkgs.python3.withPackages (ps: [ ps.pygobject3 ]);

  dashcamScriptsDir = ../../pkgs/nixpilot-dashcam;

  dashcamTabCtl = pkgs.writeShellScriptBin "nixpilot-dashcam-tab" ''
    set -euo pipefail
    action="''${1:-status}"
    front_sock="/run/nixpilot-dashcam/front.sock"
    rear_sock="/run/nixpilot-dashcam/rear.sock"

    send_ipc() {
      local sock="$1" payload="$2"
      [ -S "$sock" ] || return 0
      ${pkgs.python3}/bin/python3 - "$sock" "$payload" <<'PY' >/dev/null 2>&1 || true
    import socket, sys
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1.5)
    s.connect(sys.argv[1])
    s.sendall((sys.argv[2] + "\n").encode("utf-8"))
    s.recv(4096)
    s.close()
    PY
    }

    case "$action" in
      front|forward)
        ${lib.optionalString singleRtsp ''send_ipc "$rear_sock" '{"cmd":"pause"}' ''}
        send_ipc "$front_sock" '{"cmd":"activate"}'
        ;;
      rear)
        ${lib.optionalString singleRtsp ''send_ipc "$front_sock" '{"cmd":"pause"}' ''}
        send_ipc "$rear_sock" '{"cmd":"activate"}'
        ;;
      pause-all)
        send_ipc "$front_sock" '{"cmd":"pause"}'
        send_ipc "$rear_sock" '{"cmd":"pause"}'
        ;;
      status)
        send_ipc "$front_sock" '{"cmd":"status"}'
        send_ipc "$rear_sock" '{"cmd":"status"}'
        ;;
      *)
        echo "Usage: nixpilot-dashcam-tab {front|rear|pause-all|status}" >&2
        exit 2
        ;;
    esac
  '';

  dashcamWifiProvision = pkgs.writeShellScript "nixpilot-dashcam-wifi-provision" ''
    set -euo pipefail
    export PATH="${
      lib.makeBinPath [
        pkgs.coreutils
        pkgs.gnugrep
        pkgs.networkmanager
      ]
    }:$PATH"

    CON_NAME="nixpilot-dashcam"
    SSID=${lib.escapeShellArg cfg.wifi.ssid}
    PSK_FILE=${lib.escapeShellArg cfg.wifi.pskFile}
    IFACE=${lib.escapeShellArg (if cfg.wifi.interface != null then cfg.wifi.interface else "")}
    AUTOCONNECT=${if cfg.wifi.autoconnect then "yes" else "no"}

    if [ -s "$PSK_FILE" ]; then
      PSK=$(tr -d '\r\n' < "$PSK_FILE")
    else
      PSK="12345678"
    fi

    if ! nmcli -t -f NAME con show | grep -Fxq "$CON_NAME"; then
      ADD_ARGS=(type wifi con-name "$CON_NAME" ssid "$SSID")
      if [ -n "$IFACE" ]; then
        ADD_ARGS+=(ifname "$IFACE")
      fi
      nmcli con add "''${ADD_ARGS[@]}" \
        wifi-sec.key-mgmt wpa-psk \
        wifi-sec.psk "$PSK" \
        ipv4.method auto \
        ipv4.never-default yes \
        ipv4.ignore-auto-routes yes \
        ipv4.ignore-auto-dns yes \
        ipv6.method ignore \
        connection.autoconnect "$AUTOCONNECT" >/dev/null
    else
      MOD_ARGS=(
        802-11-wireless.ssid "$SSID"
        wifi-sec.key-mgmt wpa-psk
        wifi-sec.psk "$PSK"
        ipv4.method auto
        ipv4.never-default yes
        ipv4.ignore-auto-routes yes
        ipv4.ignore-auto-dns yes
        ipv6.method ignore
        connection.autoconnect "$AUTOCONNECT"
      )
      if [ -n "$IFACE" ]; then
        MOD_ARGS+=(connection.interface-name "$IFACE")
      fi
      nmcli con modify "$CON_NAME" "''${MOD_ARGS[@]}" >/dev/null
    fi
  '';

  dashcamCli = pkgs.writeShellScriptBin "nixpilot-dashcam" ''
            set -euo pipefail
            export PATH="${
              lib.makeBinPath [
                pkgs.coreutils
                pkgs.curl
                pkgs.gnused
                pkgs.networkmanager
                pkgs.python3
              ]
            }:/run/wrappers/bin:/run/current-system/sw/bin:$PATH"

            CAM_HOST=${lib.escapeShellArg cfg.cameraHost}
            REC_DIR=${lib.escapeShellArg cfg.recordingsDir}
            PSK_FILE=${lib.escapeShellArg cfg.wifi.pskFile}
            FRONT_PAR=${toString (if cfg.forwardChannelPar != null then cfg.forwardChannelPar else 0)}
            REAR_PAR=${toString (if cfg.rearChannelPar != null then cfg.rearChannelPar else 1)}
            PIP_PAR=${toString cfg.pipChannelPar}

            usage() {
              cat <<'EOF'
    Usage: nixpilot-dashcam <command> [args]

    Commands:
      status                         Show camera firmware, SD free space, Wi-Fi SSID, and RTSP status
      channel <front|rear|pip|0|1|2> Switch active live-view camera channel (cmd=3028)
      list [front|rear|ro|all]       List recordings on the dashcam (newest first)
      pull <filename> [dest_dir]     Download a recording with HTTP resume support
      connect                        Bring up the nixpilot-dashcam Wi-Fi profile
      set-wifi <ssid> <passphrase>   Update dashcam SSID & WPA2 passphrase (cmd=3003/3004/3018) and local Wi-Fi profile
    EOF
            }

            cmd="''${1:-status}"
            shift || true

            case "$cmd" in
              -h|--help|help)
                usage
                ;;
              status)
                echo "Camera: $CAM_HOST  (Front RTSP: ${cfg.forwardRtspUrl}, Rear RTSP: ${cfg.rearRtspUrl})"
                echo -n "Firmware: "
                curl -sf --max-time 3 "http://$CAM_HOST/?custom=1&cmd=3012" | sed -n 's|.*<String>\(.*\)</String>.*|\1|p' || echo "unreachable"
                echo -n "Wi-Fi AP: "
                curl -sf --max-time 3 "http://$CAM_HOST/?custom=1&cmd=3029" | tr '\r\n' ' ' || echo "unreachable"
                echo
                echo -n "SD Free:  "
                free_b=$(curl -sf --max-time 3 "http://$CAM_HOST/?custom=1&cmd=3017" | sed -n 's|.*<Value>\(.*\)</Value>.*|\1|p' || true)
                if [ -n "$free_b" ]; then
                  python3 -c 'import sys
        try:
            print(f"{int(sys.argv[1])/1073741824:.2f} GB")
        except ValueError:
            print("unknown")
        ' "$free_b"
                else
                  echo "unknown"
                fi
                ;;
              channel)
                target="''${1:-front}"
                case "$target" in
                  front|forward) par="$FRONT_PAR" ;;
                  rear) par="$REAR_PAR" ;;
                  pip) par="$PIP_PAR" ;;
                  0|1|2|3|4) par="$target" ;;
                  *) echo "error: unknown channel '$target'" >&2; exit 2 ;;
                esac
                curl -sf --max-time 4 "http://$CAM_HOST/?custom=1&cmd=3028&par=$par"
                echo
                ;;
              list)
                filt="''${1:-all}"
                python3 - "$CAM_HOST" "$filt" <<'PY'
    import sys
    sys.path.insert(0, "${dashcamScriptsDir}")
    from dashcam_viewer import fetch_clips
    host, filt = sys.argv[1], sys.argv[2].lower()
    cam_filter = filt if filt in ("front", "rear") else "all"
    clips = fetch_clips(host, cam_filter)
    if filt == "ro":
        clips = [c for c in clips if c.locked]
    for c in clips[:50]:
        lock = "[RO] " if c.locked else "     "
        print(f"{c.timestamp:19s}  {c.size_label:9s}  {lock}{c.name}  {c.url}")
    PY
                ;;
              pull)
                fname="''${1:?usage: nixpilot-dashcam pull <filename> [dest_dir]}"
                dest_dir="''${2:-$REC_DIR}"
                mkdir -p "$dest_dir"
                url="http://$CAM_HOST/DCIM/Movie/$fname"
                if ! curl -sfI --max-time 3 "$url" >/dev/null 2>&1; then
                  url="http://$CAM_HOST/DCIM/Movie/RO/$fname"
                fi
                echo "Downloading $url -> $dest_dir/$fname"
                curl -fL -C - --progress-bar -o "$dest_dir/$fname" "$url"
                ;;
              connect)
                WPA_SOCK=""
                for cand in /run/wpa_supplicant/wlan0 /run/wpa_supplicant/wl*; do
                  if [ -S "$cand" ]; then
                    WPA_SOCK="$cand"
                    break
                  fi
                done
                if [ -n "$WPA_SOCK" ]; then
                  ${pkgs.python3}/bin/python3 - "$WPA_SOCK" ${lib.escapeShellArg cfg.wifi.ssid} <<'PY'
    import os, socket, sys, tempfile
    sock_path, target = sys.argv[1], sys.argv[2]
    with tempfile.TemporaryDirectory(prefix="dashcam_wpa_", dir="/tmp") as tmpdir:
      local = os.path.join(tmpdir, "ctrl.sock")
      with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.bind(local)
        s.settimeout(3)
        s.connect(sock_path)
        s.send(b"LIST_NETWORKS")
        for line in s.recv(8192).decode(errors="replace").splitlines()[1:]:
          parts = line.split("\t")
          if len(parts) >= 2 and parts[1] == target:
            s.send(f"SELECT_NETWORK {parts[0]}".encode())
            print(f"Selected wpa_supplicant network {parts[0]} ({target}) on {sock_path}:", s.recv(1024).decode().strip())
            sys.exit(0)
        sys.exit(f"error: SSID {target!r} not found in wpa_supplicant ({sock_path})")
    PY
                elif systemctl is-active --quiet NetworkManager.service 2>/dev/null; then
                  sudo nmcli con up nixpilot-dashcam
                else
                  echo "error: neither wpa_supplicant (/run/wpa_supplicant/wl*) nor NetworkManager is active" >&2
                  exit 1
                fi
                ;;
              set-wifi)
                new_ssid="''${1:?usage: nixpilot-dashcam set-wifi <ssid> <passphrase>}"
                new_psk="''${2:?usage: nixpilot-dashcam set-wifi <ssid> <passphrase>}"
                if [ "''${#new_psk}" -lt 8 ]; then
                  echo "error: WPA2 passphrase must be at least 8 characters" >&2
                  exit 2
                fi
                curl -sf --max-time 5 --get --data-urlencode "str=$new_ssid" "http://$CAM_HOST/?custom=1&cmd=3003"
                echo
                curl -sf --max-time 5 --get --data-urlencode "str=$new_psk" "http://$CAM_HOST/?custom=1&cmd=3004"
                echo
                curl -sf --max-time 3 "http://$CAM_HOST/?custom=1&cmd=3018" || true
                echo
                sudo install -d -m 0755 "$(dirname "$PSK_FILE")"
                (umask 077; printf '%s\n' "$new_psk" | sudo tee "$PSK_FILE" >/dev/null)
                sudo chmod 600 "$PSK_FILE"
                WPA_SOCK=""
                for cand in /run/wpa_supplicant/wlan0 /run/wpa_supplicant/wl*; do
                  if [ -S "$cand" ]; then
                    WPA_SOCK="$cand"
                    break
                  fi
                done
                if [ -n "$WPA_SOCK" ]; then
                  ${pkgs.python3}/bin/python3 - "$WPA_SOCK" ${lib.escapeShellArg cfg.wifi.ssid} "$new_ssid" "$new_psk" <<'PY'
    import os, socket, sys, tempfile
    sock_path, old_ssid, new_ssid, new_psk = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
    def wpa_cmd(sock, cmd: str) -> str:
      sock.send(cmd.encode("utf-8"))
      return sock.recv(8192).decode(errors="replace").strip()
    with tempfile.TemporaryDirectory(prefix="dashcam_wpa_", dir="/tmp") as tmpdir:
      local = os.path.join(tmpdir, "ctrl.sock")
      with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.bind(local)
        s.settimeout(3)
        s.connect(sock_path)
        net_id = None
        for line in wpa_cmd(s, "LIST_NETWORKS").splitlines()[1:]:
          parts = line.split("\t")
          if len(parts) >= 2 and parts[1] in (new_ssid, old_ssid):
            net_id = parts[0]
            break
        if net_id is None:
          net_id = wpa_cmd(s, "ADD_NETWORK")
        ssid_hex = new_ssid.encode("utf-8").hex()
        psk_escaped = new_psk.replace("\\", "\\\\").replace('"', '\\"')
        for c in (
          f"SET_NETWORK {net_id} ssid {ssid_hex}",
          f'SET_NETWORK {net_id} psk "{psk_escaped}"',
          f"ENABLE_NETWORK {net_id}",
          "SAVE_CONFIG",
        ):
          resp = wpa_cmd(s, c)
          if resp != "OK":
            sys.exit(f"error: wpa_supplicant command {c.split()[0]} failed: {resp}")
    PY
                  echo "Updated dashcam & wpa_supplicant profile to SSID='$new_ssid'. Reconnect with: nixpilot-dashcam connect"
                elif systemctl is-active --quiet NetworkManager.service 2>/dev/null; then
                  sudo nmcli con modify nixpilot-dashcam 802-11-wireless.ssid "$new_ssid" wifi-sec.psk "$new_psk"
                  echo "Updated dashcam & local nixpilot-dashcam NM profile to SSID='$new_ssid'. Reconnect with: nixpilot-dashcam connect"
                else
                  echo "Updated dashcam & $PSK_FILE (no active wpa_supplicant or NetworkManager to update)"
                fi
                ;;
              *)
                echo "error: unknown command '$cmd'" >&2
                usage >&2
                exit 2
                ;;
            esac
  '';

  dashcamKeepalive = pkgs.writeShellScript "nixpilot-dashcam-keepalive" ''
    set -euo pipefail
    CAM_HOST=${lib.escapeShellArg cfg.cameraHost}
    ${pkgs.curl}/bin/curl -sf --max-time 2 "http://$CAM_HOST/?custom=1&cmd=3016" >/dev/null 2>&1 || true
  '';
in
{
  options.nixpilot.dashcam = {
    enable = lib.mkEnableOption "VIOFO / Novatek Wi-Fi dashcam live streams (Forward / Rear tabs) & recordings viewer";

    cameraHost = lib.mkOption {
      type = lib.types.str;
      default = "192.168.1.254";
      description = "IP address or hostname of the Wi-Fi dashcam (192.168.1.254 for VIOFO A229 Plus AP mode).";
    };

    forwardRtspUrl = lib.mkOption {
      type = lib.types.str;
      default = "rtsp://192.168.1.254/xxx.mov";
      description = "RTSP URL for the Forward dashcam stream.";
    };

    rearRtspUrl = lib.mkOption {
      type = lib.types.str;
      default = "rtsp://192.168.1.254/xxx.mov";
      description = "RTSP URL for the Rear dashcam stream (identical to forwardRtspUrl on single-RTSP Novatek cameras using cmd=3028 switching).";
    };

    forwardChannelPar = lib.mkOption {
      type = lib.types.nullOr lib.types.int;
      default = 0;
      description = "Novatek cmd=3028 par value selecting the Forward camera view (null to skip CGI switching).";
    };

    rearChannelPar = lib.mkOption {
      type = lib.types.nullOr lib.types.int;
      default = 1;
      description = "Novatek cmd=3028 par value selecting the Rear camera view (null to skip CGI switching).";
    };

    pipChannelPar = lib.mkOption {
      type = lib.types.int;
      default = 2;
      description = "Novatek cmd=3028 par value selecting Picture-in-Picture (PiP) dual-camera view.";
    };

    forwardLabel = lib.mkOption {
      type = lib.types.str;
      default = "Front";
      description = "Waybar tab label for the Forward dashcam view.";
    };

    rearLabel = lib.mkOption {
      type = lib.types.str;
      default = "Rear";
      description = "Waybar tab label for the Rear dashcam view.";
    };

    latencyMs = lib.mkOption {
      type = lib.types.int;
      default = 80;
      description = "GStreamer rtspsrc jitterbuffer latency in milliseconds.";
    };

    recordingsDir = lib.mkOption {
      type = lib.types.str;
      default = "/var/lib/nixpilot-dashcam/recordings";
      description = "Local directory where downloaded dashcam clips are stored.";
    };

    desktopUser = lib.mkOption {
      type = lib.types.str;
      default = config.nixpilot.orinAndroidAuto.desktopUser or "nixpilot";
      description = "Unprivileged user running the dashcam viewer windows.";
    };

    wifi = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Provision a safe NetworkManager Wi-Fi client profile (never-default + ignore-auto-routes) for the dashcam AP.";
      };

      interface = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Optional Wi-Fi interface to bind the dashcam profile to (e.g. wlan1 for a dedicated USB Wi-Fi adapter).";
      };

      ssid = lib.mkOption {
        type = lib.types.str;
        default = "";
        description = "Dashcam Wi-Fi SSID (required when nixpilot.dashcam.wifi.enable = true).";
      };

      pskFile = lib.mkOption {
        type = lib.types.str;
        default = "/var/lib/nixpilot-dashcam/wifi-psk";
        description = "Persistent on-device file containing the dashcam WPA2 passphrase (chmod 600; falls back to 12345678 if absent).";
      };

      autoconnect = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Automatically connect to the dashcam SSID whenever it is in range.";
      };
    };

    keepalive = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Periodically send Novatek heartbeat (cmd=3016) while the dashcam is reachable to prevent idle Wi-Fi timeout.";
      };

      intervalSec = lib.mkOption {
        type = lib.types.int;
        default = 25;
        description = "Seconds between Novatek heartbeat requests.";
      };
    };

    # Internal path exported for android-auto-gadget.nix Sway session integration
    viewerScript = lib.mkOption {
      type = lib.types.path;
      readOnly = true;
      internal = true;
      default = ../../pkgs/nixpilot-dashcam/dashcam_viewer.py;
      description = "Path to the GTK3 + GStreamer dashcam viewer Python script.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = !cfg.wifi.enable || cfg.wifi.ssid != "";
        message = "nixpilot.dashcam.wifi.ssid must be set when nixpilot.dashcam.wifi.enable is true";
      }
    ];

    systemd.tmpfiles.rules = [
      "d /var/lib/nixpilot-dashcam 0755 root root -"
      "d ${cfg.recordingsDir} 0755 ${cfg.desktopUser} users -"
      "d /run/nixpilot-dashcam 0775 ${cfg.desktopUser} users -"
    ];

    environment.systemPackages = [
      dashcamCli
      dashcamTabCtl
      pythonWithGi
      pkgs.curl
    ];

    systemd.services.nixpilot-dashcam-wifi =
      lib.mkIf (cfg.wifi.enable && config.networking.networkmanager.enable)
        {
          description = "Provision safe NetworkManager profile for VIOFO / Novatek dashcam Wi-Fi";
          wantedBy = [ "multi-user.target" ];
          after = [ "NetworkManager.service" ];
          wants = [ "NetworkManager.service" ];
          serviceConfig = {
            Type = "oneshot";
            RemainAfterExit = true;
            ExecStart = dashcamWifiProvision;
          };
        };

    systemd.services.nixpilot-dashcam-keepalive = lib.mkIf cfg.keepalive.enable {
      description = "Send Novatek Wi-Fi keepalive heartbeat (cmd=3016) to dashcam";
      serviceConfig = {
        Type = "oneshot";
        ExecStart = dashcamKeepalive;
      };
    };

    systemd.timers.nixpilot-dashcam-keepalive = lib.mkIf cfg.keepalive.enable {
      description = "Periodic VIOFO / Novatek dashcam Wi-Fi keepalive";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "30s";
        OnUnitActiveSec = "${toString cfg.keepalive.intervalSec}s";
        AccuracySec = "5s";
      };
    };
  };
}
