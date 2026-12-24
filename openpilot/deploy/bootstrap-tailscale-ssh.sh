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

need_arg() {
  if [ "$2" -lt 2 ]; then
    echo "error: $1 requires an argument" >&2
    exit 2
  fi
}

while [ $# -gt 0 ]; do
  case "$1" in
  --auth-key)
    need_arg "$1" $#
    auth_key=$2
    shift
    ;;
  --auth-key-file)
    need_arg "$1" $#
    auth_key=$(tr -d '\r\n' <"$2")
    shift
    ;;
  --oauth)
    use_oauth=1
    ;;
  --tag)
    need_arg "$1" $#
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
  # Pass credentials via stdin (never argv) so client_secret does not leak to process listings.
  token=$(
    jq -rn '"client_id=\(env.TAILSCALE_OAUTH_CLIENT_ID | @uri)&client_secret=\(env.TAILSCALE_OAUTH_CLIENT_SECRET | @uri)"' |
      curl -fsS -X POST https://api.tailscale.com/api/v2/oauth/token \
        -H "Content-Type: application/x-www-form-urlencoded" \
        --data-binary @- |
      jq -er '.access_token | select(type == "string" and length > 0)'
  )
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
  auth_key=$(
    printf 'header = "Authorization: Bearer %s"\n' "$token" |
      curl -fsS -K - -X POST https://api.tailscale.com/api/v2/tailnet/-/keys \
        -H "Content-Type: application/json" \
        -d "$payload" |
      jq -er '.key | select(type == "string" and length > 0)'
  )
fi

is_nixos=$(ssh "${ssh_opts[@]}" "$device" '[ -e /etc/NIXOS ] && echo yes || echo no')

uploaded_bin=""
cleanup() {
  if [ -n "$uploaded_bin" ]; then
    # shellcheck disable=SC2029
    ssh "${ssh_opts[@]}" "$device" "rm -f $(printf '%q' "$uploaded_bin")" 2>/dev/null || true
  fi
}
trap cleanup EXIT

if [ "$is_nixos" = "no" ]; then
  local_sha=$(sha256sum "$ts_bin" | awk '{print $1}')
  remote_sha=$(ssh "${ssh_opts[@]}" "$device" 'sha256sum /data/tailscale-bin/tailscaled 2>/dev/null | awk "{print \$1}"' || true)
  if [ "$local_sha" != "$remote_sha" ]; then
    echo "uploading static aarch64 tailscaled to $device..."
    uploaded_bin=$(ssh "${ssh_opts[@]}" "$device" 'tmp=$(mktemp /tmp/nixpilot-tailscaled.XXXXXX) && cat > "$tmp" && chmod 755 "$tmp" && printf "%s\n" "$tmp"' <"$ts_bin")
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

if [ -n "$uploaded_bin" ]; then
  q_bin=$(printf '%q' "$uploaded_bin")
  # shellcheck disable=SC2029
  ssh "${ssh_opts[@]}" "$device" "f=$q_bin; trap 'rm -f \"\$f\"' EXIT; bash -s -- --from \"\$f\" --wait" <"$bootstrap_script"
  uploaded_bin=""
else
  ssh "${ssh_opts[@]}" "$device" 'bash -s -- --wait' <"$bootstrap_script"
fi

if [ -z "$auth_key" ]; then
  echo "no auth key provided; running interactive tailscale up on $device..."
  ssh -t "${ssh_opts[@]}" "$device" 'sudo PATH="$PATH:/usr/local/bin" tailscale up --hostname="$(uname -n)" --accept-dns=true --accept-routes=false'
fi

echo "Tailscale status on $device:"
ssh "${ssh_opts[@]}" "$device" 'PATH="$PATH:/usr/local/bin" tailscale status --peers=false && PATH="$PATH:/usr/local/bin" tailscale ip -4'
