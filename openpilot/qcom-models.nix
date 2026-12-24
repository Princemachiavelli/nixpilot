# Pre-compiled tinygrad QCOM model artifacts (ONNX -> .pkl + camera warps) for comma devices.
#
# Keyed strictly on the model inputs (the two ONNX LFS files, tinygrad_repo, and the three camera/NV12
# metadata files) — NOT on the patchset name or opendbc/openpilot code — so every flavor sharing the
# same ONNX models and tinygrad pin evaluates to the exact same derivation hash and shares one cached
# Nix store path.
#
# Runs natively on aarch64-linux with a Qualcomm Adreno GPU (requiredSystemFeatures = [ "qcom-gpu" ]):
# either directly on a comma device, via Nix remote builder over Tailscale, or fetched from a binary
# cache (niks3 / Cachix) during x86_64 cross-builds.
#
# Closure minimization:
# - Uses cross-compiled `pkgsDevice` / `npPkgsDevice` packages (bash, coreutils, util-linux, python312,
#   numpy, glibc, libgcc_s) so the comma device shares them 100% with `/run/current-system` (zero
#   duplicate native `pkgsArm64` toolchain).
# - Uses a minimal ~409 KB `libtcc.so` (pkgs/libtcc.nix) for tinygrad's `TCCRenderer` host CPU glue
#   instead of ~1.48 GB of clang + libLLVM (Adreno GPU shaders are compiled by `libllvm-qcom.so`).
# - Uses a bare `builtins.derivation` (no `stdenvNoCC`) so only ~115 MB of build-only inputs
#   (the two ONNX files + tinygrad_repo + libtcc) are unshared with the running OS.
{
  pkgs,
  pkgsDevice,
  npPkgsDevice,
  tinygradSrc,
  drivingOnnxOid,
  dmonitoringOnnxOid,
  cameraPy,
  modelPy,
  nv12InfoPy,
  kernelInterface ? "KGSL",
  libllvmQcom ? null,
}:
let
  isMsm = kernelInterface == "MSM";
  compileScript =
    if isMsm then ./deploy/nix-branch/compile_qcom_models_msm.py else ./deploy/nix-branch/compile_qcom_models.py;
  extraModelFiles = if isMsm then "      driving_fused_1344x760_tinygrad.pkl \\\n" else "";
  libtcc = pkgsDevice.callPackage ../pkgs/libtcc.nix { };
  python = npPkgsDevice.python312.withPackages (p: [ p.numpy ]);
  fetchLfs =
    name: oid:
    pkgs.fetchurl {
      inherit name;
      url = "https://huggingface.co/buckets/commaai/openpilot-lfs/resolve/sha256/${oid}";
      sha256 = oid;
    };
  drivingOnnx = fetchLfs "driving_supercombo.onnx" drivingOnnxOid;
  dmonitoringOnnx = fetchLfs "dmonitoring_model.onnx" dmonitoringOnnxOid;
  stageLibllvmQcom =
    if libllvmQcom != null then
      ''ln -s "${libllvmQcom}" "$TMPDIR/qcom-lib/libllvm-qcom.so"''
    else
      ''
        for d in /run/opengl-driver/lib /usr/lib/aarch64-linux-gnu; do
          if [ -e "$d/libllvm-qcom.so" ]; then
            ln -s "$d/libllvm-qcom.so" "$TMPDIR/qcom-lib/libllvm-qcom.so"
            break
          fi
        done
        if [ ! -e "$TMPDIR/qcom-lib/libllvm-qcom.so" ]; then
          echo "missing libllvm-qcom.so in /run/opengl-driver/lib or /usr/lib/aarch64-linux-gnu" >&2
          exit 1
        fi'';
  msmGuard = pkgs.lib.optionalString isMsm ''
    if [ ! -e /dev/dri/renderD128 ] || [ -e /dev/kgsl-3d0 ]; then
      echo "openpilot-qcom-models-msm requires an MSM DRM Adreno GPU (/dev/dri/renderD128 without /dev/kgsl-3d0)" >&2
      exit 1
    fi
  '';
  buildScript = pkgs.writeText "build-qcom-models.sh" ''
    set -euo pipefail
    export PATH="${pkgsDevice.coreutils}/bin:${pkgsDevice.util-linux.bin}/bin:${python}/bin"
    TMPDIR="''${TMPDIR:-''${NIX_BUILD_TOP:-/tmp}}"

    ${msmGuard}
    workdir="$TMPDIR/openpilot"
    mkdir -p \
      "$workdir/openpilot/common/transformations" \
      "$workdir/openpilot/system/camerad/cameras" \
      "$workdir/openpilot/selfdrive/modeld/models"

    touch \
      "$workdir/openpilot/__init__.py" \
      "$workdir/openpilot/common/__init__.py" \
      "$workdir/openpilot/common/transformations/__init__.py" \
      "$workdir/openpilot/system/__init__.py" \
      "$workdir/openpilot/system/camerad/__init__.py" \
      "$workdir/openpilot/system/camerad/cameras/__init__.py"

    cp "${cameraPy}" "$workdir/openpilot/common/transformations/camera.py"
    cp "${modelPy}" "$workdir/openpilot/common/transformations/model.py"
    cp "${nv12InfoPy}" "$workdir/openpilot/system/camerad/cameras/nv12_info.py"
    ln -s "${drivingOnnx}" "$workdir/openpilot/selfdrive/modeld/models/driving_supercombo.onnx"
    ln -s "${dmonitoringOnnx}" "$workdir/openpilot/selfdrive/modeld/models/dmonitoring_model.onnx"
    ln -s "${tinygradSrc}" "$workdir/tinygrad_repo"

    export HOME="$TMPDIR"
    export XDG_CACHE_HOME="$TMPDIR/cache"
    export DEV="QCOM;CPU:TCC"
    export LIBC_PATH="${pkgsDevice.stdenv.cc.libc}/lib/libc.so.6"
    export M_PATH="${pkgsDevice.stdenv.cc.libc}/lib/libm.so.6"
    export RT_PATH="${pkgsDevice.stdenv.cc.cc.lib}/lib/libgcc_s.so.1"
    # Stage ONLY libllvm-qcom.so and libtcc.so into a private dir so host /usr/lib/aarch64-linux-gnu/libc.so.6
    # never shadows Nix's glibc when python3 starts (works on both native NixOS and stock AGNOS).
    mkdir -p "$TMPDIR/qcom-lib"
    ${stageLibllvmQcom}
    ln -s "${libtcc}/lib/libtcc.so" "$TMPDIR/qcom-lib/libtcc.so"
    export LD_LIBRARY_PATH="$TMPDIR/qcom-lib:${pkgsDevice.stdenv.cc.cc.lib}/lib''${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

    python3 "${compileScript}" "$workdir"

    mkdir -p "$out"
    for f in \
      dmonitoring_model_tinygrad.pkl \
      driving_tinygrad.pkl \
${extraModelFiles}      driving_warp_1344x760_tinygrad.pkl \
      driving_warp_1928x1208_tinygrad.pkl \
      dm_warp_1344x760_tinygrad.pkl \
      dm_warp_1928x1208_tinygrad.pkl; do
      if [ ! -f "$workdir/openpilot/selfdrive/modeld/models/$f" ]; then
        echo "missing expected compiled QCOM model: $f" >&2
        exit 1
      fi
      cp "$workdir/openpilot/selfdrive/modeld/models/$f" "$out/$f"
    done
  '';
in
builtins.derivation {
  name = if isMsm then "openpilot-qcom-models-msm" else "openpilot-qcom-models";
  system = "aarch64-linux";
  builder = "${pkgsDevice.bash}/bin/bash";
  args = [
    "-e"
    buildScript
  ];
  requiredSystemFeatures = [ "qcom-gpu" ];
  # Pure data output (.pkl model artifacts): zero runtime references to Python, glibc, or tinygrad.
  allowedReferences = [ ];
}
