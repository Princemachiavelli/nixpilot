# Opt-in on-device Cloudflare R2 drive segment uploader (disabled by default).
#
# Uploads immutable openpilot drive segments from /data/media/0/realdata to a
# Cloudflare R2 bucket via the S3 API (rclone) using comma's native path layout:
#   raw/<dongle_id>/<route_id>/<seg>/<filename>
#
# Secrets stay strictly out of /nix/store in `environmentFile` (default: /data/r2-sync.env, mode 0600):
#   R2_ACCOUNT_ID=...            # or R2_ENDPOINT_URL=https://<id>.r2.cloudflarestorage.com
#   R2_BUCKET=nixpilot-drives
#   R2_ACCESS_KEY_ID=...         # recommended: write-only R2 token scoped to this bucket
#   R2_SECRET_ACCESS_KEY=...
#   R2_DONGLE_ID=comma4          # optional override (defaults to /data/params/d/DongleId or hostname)
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.r2Sync;
  inherit (import ./lib/sandbox.nix { inherit lib; }) mkMainlineSandbox;
  syncScript = pkgs.writeShellApplication {
    name = "nixpilot-r2-sync";
    runtimeInputs = with pkgs; [
      coreutils
      gawk
      iproute2
      rclone
    ];
    text = ''
      set -euo pipefail

      if [ ! -r ${lib.escapeShellArg cfg.environmentFile} ]; then
        echo "nixpilot-r2-sync: missing ${cfg.environmentFile}; skipping"
        exit 0
      fi

      # shellcheck disable=SC1090
      set -a
      . ${lib.escapeShellArg cfg.environmentFile}
      set +a

      ENDPOINT="''${R2_ENDPOINT_URL:-}"
      if [ -z "$ENDPOINT" ] && [ -n "''${R2_ACCOUNT_ID:-}" ]; then
        ENDPOINT="https://''${R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
      fi
      if [ -z "$ENDPOINT" ] || [ -z "''${R2_BUCKET:-}" ] || [ -z "''${R2_ACCESS_KEY_ID:-}" ] || [ -z "''${R2_SECRET_ACCESS_KEY:-}" ]; then
        echo "nixpilot-r2-sync: incomplete R2_* vars in ${cfg.environmentFile}; skipping" >&2
        exit 0
      fi

      ${lib.optionalString (!cfg.allowCellular) ''
        # Only upload on Wi-Fi / wired Ethernet (skip cellular wwan*/rmnet*/cdc-wdm*/ppp* and
        # Quectel ECM cdc_ether/qmi_wwan usb* interfaces)
        DEFAULT_DEV=$(ip -4 route show default 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="dev"){print $(i+1); exit}}')
        DRIVER=$(basename "$(readlink -f "/sys/class/net/$DEFAULT_DEV/device/driver" 2>/dev/null || true)" 2>/dev/null || true)
        case "$DRIVER" in
          cdc_ether|qmi_wwan|cdc_mbim|cdc_ncm|rndis_host|option|qcserial)
            echo "nixpilot-r2-sync: default route '$DEFAULT_DEV' uses cellular driver '$DRIVER'; skipping"
            exit 0
            ;;
        esac
        case "$DEFAULT_DEV" in
          wl*|eth*|en*) ;;
          usb*)
            # Allow USB Ethernet only when not backed by a cellular modem driver (checked above)
            if [ -z "$DRIVER" ]; then
              echo "nixpilot-r2-sync: default route '$DEFAULT_DEV' has unknown driver; skipping"
              exit 0
            fi
            ;;
          *)
            echo "nixpilot-r2-sync: default route '$DEFAULT_DEV' is not Wi-Fi/Ethernet; skipping"
            exit 0
            ;;
        esac
      ''}

      DONGLE_ID="''${R2_DONGLE_ID:-}"
      if [ -z "$DONGLE_ID" ] && [ -r /data/params/d/DongleId ]; then
        DONGLE_ID=$(tr -dc 'A-Za-z0-9_-' < /data/params/d/DongleId)
      fi
      if [ -z "$DONGLE_ID" ] && [ -r /proc/sys/kernel/hostname ]; then
        DONGLE_ID=$(tr -dc 'A-Za-z0-9_-' < /proc/sys/kernel/hostname)
      fi
      DONGLE_ID="''${DONGLE_ID:-unknown}"

      REALDATA=${lib.escapeShellArg cfg.realdataDir}
      [ -d "$REALDATA" ] || exit 0

      export RCLONE_CONFIG_R2_TYPE=s3
      export RCLONE_CONFIG_R2_PROVIDER=Cloudflare
      export RCLONE_CONFIG_R2_ACCESS_KEY_ID="$R2_ACCESS_KEY_ID"
      export RCLONE_CONFIG_R2_SECRET_ACCESS_KEY="$R2_SECRET_ACCESS_KEY"
      export RCLONE_CONFIG_R2_ENDPOINT="$ENDPOINT"
      export RCLONE_CONFIG_R2_NO_CHECK_BUCKET=true

      FILES=(qlog.zst rlog.zst qcamera.ts${lib.optionalString cfg.includeHevc " fcamera.hevc ecamera.hevc"})

      for seg_dir in "$REALDATA"/*--*; do
        [ -d "$seg_dir" ] || continue
        base=$(basename "$seg_dir")
        seg="''${base##*--}"
        route="''${base%--*}"
        case "$seg" in
          ""|*[!0-9]*) continue ;;
        esac
        # Skip segments still being actively written (< 75s old)
        if [ -f "$seg_dir/qlog.zst" ] && [ $(( $(date +%s) - $(stat -c %Y "$seg_dir/qlog.zst") )) -lt 75 ]; then
          continue
        fi
        dest="r2:$R2_BUCKET/raw/$DONGLE_ID/$route/$seg"
        for f in "''${FILES[@]}"; do
          if [ -f "$seg_dir/$f" ]; then
            rclone copyto --ignore-existing --retries 3 "$seg_dir/$f" "$dest/$f"
          fi
        done
      done
    '';
  };
in
{
  options.nixpilot.r2Sync = {
    enable = lib.mkEnableOption "periodic Cloudflare R2 drive segment uploader on Wi-Fi";

    environmentFile = lib.mkOption {
      type = lib.types.str;
      default = "/data/r2-sync.env";
      description = "Out-of-store env file containing R2_BUCKET, R2_ACCOUNT_ID/R2_ENDPOINT_URL, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY.";
    };

    realdataDir = lib.mkOption {
      type = lib.types.str;
      default = "/data/media/0/realdata";
      description = "On-device openpilot realdata directory.";
    };

    includeHevc = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Also upload full-resolution fcamera.hevc and ecamera.hevc streams (in addition to qlog.zst, rlog.zst, qcamera.ts).";
    };

    allowCellular = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Allow R2 uploads over cellular LTE (default false: Wi-Fi / Ethernet only).";
    };

    interval = lib.mkOption {
      type = lib.types.str;
      default = "10min";
      description = "Systemd timer interval between R2 sync checks.";
    };
  };

  config = lib.mkIf cfg.enable {
    systemd.services.nixpilot-r2-sync = {
      description = "Sync completed openpilot drive segments to Cloudflare R2";
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      serviceConfig = {
        Type = "oneshot";
        User = "comma";
        Nice = 15;
        IOSchedulingClass = "idle";
        ExecStart = "${syncScript}/bin/nixpilot-r2-sync";
      }
      // mkMainlineSandbox {
        enable = config.nixpilot.isMainline or false;
        rwPaths = [ "/data" ];
        protectHome = false;
        privateDevices = true;
      };
    };

    systemd.timers.nixpilot-r2-sync = {
      description = "Periodic Cloudflare R2 drive segment sync";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "3min";
        OnUnitActiveSec = cfg.interval;
        RandomizedDelaySec = "30s";
      };
    };
  };
}
