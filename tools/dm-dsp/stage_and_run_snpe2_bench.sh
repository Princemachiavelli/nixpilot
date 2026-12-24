#!/usr/bin/env bash
# Build & stage SNPE 2.13.4.230831 + dm-dsp directly from the Nix flake outputs
# (`nixpilotPkgsDevice.qcom-snpe-mainline` and `nixpilotPkgsDevice.nixpilot-dm-dsp-mainline`),
# push them to comma4 via `nix copy`, stage the 6 quantized DLCs + eval_60.npz into /dev/shm,
# and run the on-device benchmark + 60-frame parity evaluation.
#
# Usage:
#   ./tools/dm-dsp/stage_and_run_snpe2_bench.sh                # build flake pkgs, nix copy, run all 6 DLCs
#   ./tools/dm-dsp/stage_and_run_snpe2_bench.sh --stage-only   # stage only (leaves /dev/shm/dm_dsp_bench)
#   ./tools/dm-dsp/stage_and_run_snpe2_bench.sh --keep         # keep /dev/shm/dm_dsp_bench after running
#   HOST=192.168.4.26 MODE=dsp|dsp_fallback|cpu ./tools/dm-dsp/stage_and_run_snpe2_bench.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
SCR="/home/jhoffer/.gemini/antigravity-cli/brain/a39e2c78-fb21-4467-b4b9-ac46941fa91c/scratch"
DM="${ART_DIR:-$SCR/dm_dsp}"

HOST="${HOST:-192.168.4.26}"
USER="${USER_REMOTE:-comma}"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/personal}"
MODE="${MODE:-dsp}"
REMOTE_DIR="/dev/shm/dm_dsp_bench"

STAGE_ONLY=0
KEEP=0
for arg in "$@"; do
  case "$arg" in
    --stage-only) STAGE_ONLY=1; KEEP=1 ;;
    --keep) KEEP=1 ;;
    -h|--help)
      sed -n '2,12p' "$0"
      exit 0
      ;;
    *) echo "Unknown arg: $arg" >&2; exit 2 ;;
  esac
done

SSH_OPTS=(-i "$SSH_KEY" -o ConnectTimeout=10)
VARIANTS=(w8a8_tf w8a8_enh w8a8_enh_cle w8a8_axis_enh w8a8_axis_cle w8a16_enh)

echo "=== Building Nix flake packages (qcom-snpe-mainline & nixpilot-dm-dsp-mainline) ==="
SNPE_OUT=$(nix build --no-link --print-out-paths "$REPO_ROOT#legacyPackages.x86_64-linux.nixpilotPkgsDevice.qcom-snpe-mainline")
DM_OUT=$(nix build --no-link --print-out-paths "$REPO_ROOT#legacyPackages.x86_64-linux.nixpilotPkgsDevice.nixpilot-dm-dsp-mainline")
echo "  SNPE_OUT=$SNPE_OUT"
echo "  DM_OUT=$DM_OUT"

echo "=== Copying Nix flake outputs to ${USER}@${HOST} ==="
NIX_SSHOPTS="-i $SSH_KEY -o ConnectTimeout=10" \
  nix copy --no-check-sigs --to "ssh-ng://${USER}@${HOST}?compress=true" "$SNPE_OUT" "$DM_OUT"

echo "=== Staging 6 quantized DLCs + eval_60.npz -> ${USER}@${HOST}:${REMOTE_DIR} ==="
tar -cf - \
  -C "$DM" eval_60.npz \
    dm_backbone_w8a8_tf.dlc \
    dm_backbone_w8a8_enh.dlc \
    dm_backbone_w8a8_enh_cle.dlc \
    dm_backbone_w8a8_axis_enh.dlc \
    dm_backbone_w8a8_axis_cle.dlc \
    dm_backbone_w8a16_enh.dlc \
  | zstd -3 -T0 \
  | ssh "${SSH_OPTS[@]}" "${USER}@${HOST}" "mkdir -p '$REMOTE_DIR' && zstd -dc | tar -xf - -C '$REMOTE_DIR'"

echo "=== Preparing inputs_60.bin (NHWC float32) on device ==="
ssh "${SSH_OPTS[@]}" "${USER}@${HOST}" "
  set -e
  cd '$REMOTE_DIR'
  PY=\$(ls /nix/store/*python3-aarch64*-env/bin/python3 | head -n 1)
  \"\$PY\" -c '
import numpy as np
ev = np.load(\"eval_60.npz\")[\"warped_u8\"]
with open(\"inputs_60.bin\", \"wb\") as f:
  for w in ev:
    s2d = (w.astype(np.float32) / 255.0).reshape(960, 360, 4).transpose(1, 0, 2).reshape(360, 240, 16).transpose(1, 0, 2)
    f.write(np.ascontiguousarray(s2d, dtype=np.float32).tobytes())
print(\"Wrote inputs_60.bin:\", len(ev), \"frames\")
'
  ls -lh '$REMOTE_DIR'
"

if [ "$STAGE_ONLY" -eq 1 ]; then
  echo "Staged Nix flake outputs + DLCs on ${USER}@${HOST} (--stage-only)."
  exit 0
fi

echo "=== Running benchmark on ${HOST} using Nix flake SNPE & dm-dsp (mode=${MODE}) ==="
ssh "${SSH_OPTS[@]}" "${USER}@${HOST}" "
  set -e
  cd '$REMOTE_DIR'
  mkdir -p logs

  # Expose Nix-packaged Hexagon v65 skel to cdsprpcd (until OS is rebuilt with nixpilot.dsp.snpe2.enable)
  sudo ln -sf '$SNPE_OUT/lib/hexagon-v65/unsigned/libSnpeDspV65Skel.so' /usr/lib/dsp/libSnpeDspV65Skel.so
  cleanup() {
    sudo rm -f /usr/lib/dsp/libSnpeDspV65Skel.so
    sudo nixpilot-powersave enable >/dev/null 2>&1 || true
  }
  trap cleanup EXIT
  sudo nixpilot-powersave disable >/dev/null

  export ADSP_LIBRARY_PATH='$SNPE_OUT/lib/hexagon-v65/unsigned;/usr/lib/dsp;/dsp/cdsp'
  export DSP_LIBRARY_PATH=\"\$ADSP_LIBRARY_PATH\"
  export SNPE_LOG_DIR='$REMOTE_DIR/logs'

  for v in ${VARIANTS[*]}; do
    echo '============================================================'
    echo \"=== dm_backbone_\${v}.dlc (${MODE}) ===\"
    taskset -c 6 '$DM_OUT/bin/dm_snpe2_bench' \"dm_backbone_\${v}.dlc\" inputs_60.bin 60 \"out_\${v}.bin\" '$MODE' 2>&1 || true
  done
"

mkdir -p "$DM/cdsp_outs"
rm -f "$DM/cdsp_outs/"out_*.bin
scp "${SSH_OPTS[@]}" -q "${USER}@${HOST}:${REMOTE_DIR}/out_*.bin" "$DM/cdsp_outs/" 2>/dev/null || true

if [ "$KEEP" -eq 0 ]; then
  ssh "${SSH_OPTS[@]}" "${USER}@${HOST}" "rm -rf '$REMOTE_DIR'"
fi

FOUND=()
for v in "${VARIANTS[@]}"; do
  f="$DM/cdsp_outs/out_${v}.bin"
  if [ -s "$f" ]; then
    FOUND+=("${v}:${f}")
  fi
done

if [ "${#FOUND[@]}" -gt 0 ]; then
  echo "=== Running 60-frame 1-to-1 parity evaluation ==="
  PY=/nix/store/9vjd9nprdm5d5rsgb9d8xpwg851jcs1j-python3-3.12.16-env/bin/python3
  GCC_LIB=/nix/store/0zc5wxw8qm4xqc10la1xzl6wk02hhqr8-gcc-15.3.0-lib/lib
  ONNX_PKG=/nix/store/bn4gyc3wv1435z0xvily3hrs6w3grgg8-python3.12-onnx-1.23.2
  SP="$ONNX_PKG/lib/python3.12/site-packages"
  for dep in $(cat "$ONNX_PKG/nix-support/propagated-build-inputs" 2>/dev/null || true); do
    [ -d "$dep/lib/python3.12/site-packages" ] && SP="$SP:$dep/lib/python3.12/site-packages"
  done
  LD_LIBRARY_PATH="$GCC_LIB" PYTHONPATH="$SP" \
    "$PY" "$SCRIPT_DIR/eval_dsp_parity.py" \
      --eval-npz "$DM/eval_60.npz" \
      --heads-npz "$DM/dm_heads.npz" \
      --variants "${FOUND[@]}"
else
  echo "No output .bin files generated (check benchmark errors above)."
fi
