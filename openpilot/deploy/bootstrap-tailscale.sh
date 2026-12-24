#!/usr/bin/env bash
# Bootstrap persistent Tailscale (/data/tailscale) on stock AGNOS (read-only root).
# On native NixOS, os/modules/tailscale.nix owns tailscaled and autoconnect; this script
# only triggers autoconnect if /data/tailscale/authkey was freshly provisioned.
#
# Usage: bootstrap-tailscale.sh [--from /path/to/static-tailscaled] [--wait]
set -euo pipefail

ts_src=""
wait_up=0
while [ $# -gt 0 ]; do
  case "$1" in
  --from)
    if [ $# -lt 2 ]; then
      echo "error: --from requires an argument" >&2
      exit 2
    fi
    ts_src=$2
    shift
    ;;
  --wait)
    wait_up=1
    ;;
  *)
    echo "unknown option: $1" >&2
    exit 1
    ;;
  esac
  shift
done

# Native NixOS: tailscaled.service and tailscaled-autoconnect.service are managed by NixOS.
if [ -e /etc/NIXOS ]; then
  if [ -f /data/tailscale/authkey ]; then
    sudo systemctl restart tailscaled-autoconnect.service || true
  fi
  exit 0
fi

# Skip inside chroot / container test environments without TUN or systemd.
if [ ! -e /dev/net/tun ] || [ ! -d /run/systemd/system ]; then
  exit 0
fi

sudo mkdir -p /data/tailscale /data/tailscale-bin /run/tailscale
sudo chmod 700 /data/tailscale
sudo chmod 755 /data/tailscale-bin

updated_bin=0
if [ -n "$ts_src" ] && [ -f "$ts_src" ]; then
  if [ ! -x /data/tailscale-bin/tailscaled ] || ! cmp -s "$ts_src" /data/tailscale-bin/tailscaled; then
    echo "nixpilot: installing static tailscaled to /data/tailscale-bin/tailscaled"
    sudo install -m 755 "$ts_src" /data/tailscale-bin/tailscaled.tmp
    sudo mv -f /data/tailscale-bin/tailscaled.tmp /data/tailscale-bin/tailscaled
    sudo ln -sfn tailscaled /data/tailscale-bin/tailscale
    updated_bin=1
  fi
fi

if [ ! -x /data/tailscale-bin/tailscaled ]; then
  exit 0
fi

unit=/etc/systemd/system/tailscaled.service
want=/etc/systemd/system/multi-user.target.wants/tailscaled.service
if [ ! -L /usr/local/bin/tailscaled ] || [ ! -L /usr/local/bin/tailscale ] || [ "$(readlink /usr/local/bin/tailscaled)" != "/data/tailscale-bin/tailscaled" ] || [ ! -f "$unit" ] || [ ! -L "$want" ]; then
  echo "nixpilot: installing tailscaled.service and /usr/local/bin/tailscale* on read-only root"
  sudo mount -o remount,rw /
  trap 'sudo mount -o remount,ro / || true' EXIT
  sudo mkdir -p /usr/local/bin /etc/systemd/system/multi-user.target.wants
  sudo ln -sfn /data/tailscale-bin/tailscaled /usr/local/bin/tailscaled
  sudo ln -sfn /data/tailscale-bin/tailscale /usr/local/bin/tailscale
  sudo tee "$unit" >/dev/null <<'EOF'
[Unit]
Description=Tailscale node agent (nixpilot)
After=network.target boot.service time-sync.target
Wants=network.target time-sync.target

[Service]
Type=notify
RuntimeDirectory=tailscale
ExecStartPre=/bin/mkdir -p /data/tailscale
ExecStart=/data/tailscale-bin/tailscaled --state=/data/tailscale/tailscaled.state --socket=/run/tailscale/tailscaled.sock --tun=tailscale0
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
  sudo ln -sfn "$unit" "$want"
  sudo mount -o remount,ro /
  trap - EXIT
  sudo systemctl daemon-reload
  updated_bin=1
fi

if [ "$updated_bin" = 1 ]; then
  sudo systemctl restart tailscaled.service
else
  sudo systemctl start tailscaled.service
fi

autoconnect() {
  local keyfile=/data/tailscale/authkey
  sudo test -f "$keyfile" || return 0
  local state
  for _ in $(seq 1 30); do
    state=$(/data/tailscale-bin/tailscale status --json --peers=false 2>/dev/null | sed -n 's/.*"BackendState":[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1 || true)
    case "$state" in
    Running)
      sudo test -f /data/tailscale/keep-authkey || sudo rm -f "$keyfile"
      return 0
      ;;
    NeedsLogin | NeedsMachineAuth | Stopped)
      if sudo /data/tailscale-bin/tailscale up \
        --auth-key="file:$keyfile" \
        --hostname="$(uname -n)" \
        --accept-dns=true \
        --accept-routes=false; then
        sudo test -f /data/tailscale/keep-authkey || sudo rm -f "$keyfile"
        return 0
      fi
      ;;
    esac
    sleep 2
  done
  return 1
}

if sudo test -f /data/tailscale/authkey; then
  if [ "$wait_up" = 1 ]; then
    autoconnect
  else
    # Do not block openpilot boot if the device is offline; serialize retries with flock.
    sudo touch /run/tailscale/autoconnect.lock /run/tailscale/autoconnect.log
    sudo chown "$(id -un):$(id -gn)" /run/tailscale/autoconnect.lock /run/tailscale/autoconnect.log
    sudo chmod 600 /run/tailscale/autoconnect.lock /run/tailscale/autoconnect.log
    (
      flock -n 9 || exit 0
      autoconnect
    ) 9>/run/tailscale/autoconnect.lock >>/run/tailscale/autoconnect.log 2>&1 &
  fi
fi
