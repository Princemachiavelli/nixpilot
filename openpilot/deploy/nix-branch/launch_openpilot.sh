#!/usr/bin/env bash
# nixpilot: openpilot built by Nix, on stock AGNOS. The branch is the prebuilt tree (like comma's release
# branches); its programs use the Nix glibc, Python and libraries from /nix (.nixpilot/setup.sh). Then the normal
# start: launch_chffrplus.sh (OS update check, overlay update, manager.py), with the Nix Python first in PATH.
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# the first start copies the closure: wait for the network
until "$DIR/.nixpilot/setup.sh"; do
  echo "nixpilot: setup failed, retrying in 10 s"
  sleep 10
done

root=$(<"$DIR/.nixpilot/root")

# Ensure persistent Tailscale (/data/tailscale) is running on stock AGNOS (no-op in chroots / NixOS).
if [ -x "$root/bin/tailscaled" ]; then
  "$DIR/.nixpilot/bootstrap-tailscale.sh" --from "$root/bin/tailscaled" || true
fi

has_qcom_gpu=0
if [ -e /dev/kgsl-3d0 ] || [ -e /dev/dri/renderD128 ]; then
  has_qcom_gpu=1
fi

# First-boot fallback for model-free branches (nix-branch-with-models-* already bundles compiled .safetensors models).
# On stock AGNOS, use the OS venv Python so tinygrad loads AGNOS's native libllvm-qcom.so and clang cleanly.
if [ "$has_qcom_gpu" = 1 ] && [ ! -e /etc/NIXOS ] && [ -x /usr/local/venv/bin/python3 ]; then
  /usr/local/venv/bin/python3 "$DIR/.nixpilot/compile_qcom_models.py" "$DIR" || exit 1
fi

export PATH="$root/bin:${PATH:-/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin}"
# the libraries that tinygrad loads with ctypes: the Nix ones, not the Ubuntu ones
set -a
# shellcheck source=/dev/null
source "$root/env"
set +a

if [ "$has_qcom_gpu" = 1 ] && [ -e /etc/NIXOS ]; then
  python3 "$DIR/.nixpilot/compile_qcom_models.py" "$DIR" || exit 1
fi

exec "$DIR/launch_chffrplus.sh"
