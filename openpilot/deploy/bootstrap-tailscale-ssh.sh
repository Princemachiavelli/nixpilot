#!/usr/bin/env bash
# Install and register Tailscale on a comma device over SSH (stock AGNOS or native NixOS).
#
# Usage:
#   nix run .#bootstrap-tailscale -- <ssh-destination> [options] [-- extra ssh args...]
#
# Options:
#   --auth-key <tskey-...>        Pre-auth key to write to /data/tailscale/authkey (deleted after join)
#   --auth-key-file <path>        File containing the pre-auth key
#   --oauth                       Mint a single-use preauthorized key via Tailscale OAuth API
#                                 (uses TAILSCALE_OAUTH_CLIENT_ID & TAILSCALE_OAUTH_CLIENT_SECRET)
#   --tag <tag:...>               Optional Tailscale ACL tag for --oauth minted key (e.g. tag:comma)
#   --ephemeral                   Make --oauth minted key ephemeral (default: persistent)
#   --keep-authkey                Keep /data/tailscale/authkey after join (for reusable keys)
#
# Without --auth-key / --auth-key-file / --oauth / TS_AUTHKEY, installs/starts tailscaled
# and runs interactive `tailscale up` so you can authenticate via URL.
set -euo pipefail

ts_bin=$1
bootstrap_script=$2
shift 2

if [ $# -lt 1 ]; then
  echo "usage: bootstrap-tailscale <ssh-destination> [--auth-key KEY | --auth-key-file FILE | --oauth] [-- ssh-args...]" >&2
  exit 1
fi

device=$1
shift

auth_key="${TS_AUTHKEY:-}"
use_oauth=0
tag=""
ephemeral=false
keep_authkey=0
ssh_opts=()

while [ $# -gt 0 ]; do
  case "$1" in
  --auth-key)
    auth_key=$2
    shift
    ;;
  --auth-key-file)
    auth_key=$(tr -d '\r\n' <"$2")
    shift
    ;;
  --oauth)
    use_oauth=1
    ;;
  --tag)
    tag=$2
    shift
    ;;
  --ephemeral)
    ephemeral=true
    ;;
  --keep-authkey)
    keep_authkey=1
    ;;
  --)
    shift
    ssh_opts=("$@")
    break
    ;;
  *)
    ssh_opts+=("$1")
    ;;
  esac
  shift
done

if [ "$use_oauth" = 1 ]; then
  : "${TAILSCALE_OAUTH_CLIENT_ID:?set TAILSCALE_OAUTH_CLIENT_ID for --oauth}"
  : "${TAILSCALE_OAUTH_CLIENT_SECRET:?set TAILSCALE_OAUTH_CLIENT_SECRET for --oauth}"
  echo "minting single-use Tailscale pre-auth key ($tag) via OAuth..."
  token=$(curl -fsS -X POST https://api.tailscale.com/api/v2/oauth/token \
    -d "client_id=${TAILSCALE_OAUTH_CLIENT_ID}" \
    -d "client_secret=${TAILSCALE_OAUTH_CLIENT_SECRET}" | jq -r '.access_token')
  payload=$(jq -nc --arg tag "$tag" --argjson ephemeral "$ephemeral" '{
    capabilities: {
      devices: {
        create: ({
          reusable: false,
          ephemeral: $ephemeral,
          preauthorized: true
        } + (if $tag != "" then { tags: [$tag] } else {} end))
      }
    },
    expirySeconds: 300,
    description: "nixpilot comma bootstrap"
  }')
  auth_key=$(curl -fsS -X POST https://api.tailscale.com/api/v2/tailnet/-/keys \
    -H "Authorization: Bearer $token" \
    -H "Content-Type: application/json" \
    -d "$payload" | jq -r '.key')
fi

is_nixos=$(ssh "${ssh_opts[@]}" "$device" '[ -e /etc/NIXOS ] && echo yes || echo no')

if [ "$is_nixos" = "no" ]; then
  local_sha=$(sha256sum "$ts_bin" | awk '{print $1}')
  remote_sha=$(ssh "${ssh_opts[@]}" "$device" 'sha256sum /data/tailscale-bin/tailscaled 2>/dev/null | awk "{print \$1}"' || true)
  if [ "$local_sha" != "$remote_sha" ]; then
    echo "uploading static aarch64 tailscaled to $device..."
    ssh "${ssh_opts[@]}" "$device" 'cat > /tmp/nixpilot-tailscaled && chmod 755 /tmp/nixpilot-tailscaled' <"$ts_bin"
  else
    echo "static tailscaled already up to date on $device"
  fi
fi

if [ -n "$auth_key" ]; then
  echo "provisioning /data/tailscale/authkey on $device..."
  printf '%s\n' "$auth_key" | ssh "${ssh_opts[@]}" "$device" \
    'sudo mkdir -p /data/tailscale && sudo chmod 700 /data/tailscale && sudo tee /data/tailscale/authkey >/dev/null && sudo chmod 600 /data/tailscale/authkey'
  if [ "$keep_authkey" = 1 ]; then
    ssh "${ssh_opts[@]}" "$device" 'sudo touch /data/tailscale/keep-authkey'
  fi
fi

if [ "$is_nixos" = "no" ]; then
  ssh "${ssh_opts[@]}" "$device" 'bash -s -- --from /tmp/nixpilot-tailscaled --wait && rm -f /tmp/nixpilot-tailscaled' <"$bootstrap_script"
else
  ssh "${ssh_opts[@]}" "$device" 'bash -s -- --wait' <"$bootstrap_script"
fi

if [ -z "$auth_key" ]; then
  echo "no auth key provided; running interactive tailscale up on $device..."
  ssh -t "${ssh_opts[@]}" "$device" 'sudo PATH="$PATH:/usr/local/bin" tailscale up --hostname="$(uname -n)" --accept-dns=true --accept-routes=false'
fi

echo "Tailscale status on $device:"
ssh "${ssh_opts[@]}" "$device" 'PATH="$PATH:/usr/local/bin" tailscale status --peers=false && PATH="$PATH:/usr/local/bin" tailscale ip -4'
