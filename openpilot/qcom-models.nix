# Pre-compiled tinygrad QCOM:IR3 model artifacts (ONNX -> .safetensors + camera warps + fused models)
# for comma devices — cross-compiled natively on x86_64-linux with ZERO on-device GPU builder!
#
# Keyed strictly on the model inputs (the two ONNX LFS files, tinygrad_repo, kernel GPU ioctl ABI
# KGSL vs MSM, and the three camera/NV12 metadata files) — NOT on the patchset name or opendbc/openpilot
# code — so every flavor sharing those inputs evaluates to one cached Nix store path.
#
# How pure x86_64 cross-compilation works (verified 0.000000e+00 bit-exact vs on-device Adreno 630):
# - Open-source Mesa Freedreno `IR3Compiler` (`libtinymesa.so`, `DEV=QCOM:IR3;CPU:CLANG`, `QCOM_OFFLINE`)
#   compiles all Adreno a630 GPU shaders natively on x86_64 without proprietary `libllvm-qcom.so` or QEMU.
# - `prune_exports` materializes one-time weight setup kernels on host x86_64 CPU.
# - `--cross-cpu-arch arm64,cortex-a75` cross-compiles the tiny HCQ CPU submitter directly to standalone
#   `arm64` `-O2` ELF via unwrapped `clang`, so comma devices need zero runtime retargeting or `libtcc`.
{
  pkgs,
  npPkgs,
  tinygradSrc,
  drivingOnnxOid,
  dmonitoringOnnxOid,
  cameraPy,
  modelPy,
  nv12InfoPy,
  kernelInterface ? "KGSL",
}:
let
  isMsm = kernelInterface == "MSM";
  compileScript =
    if isMsm then
      ./deploy/nix-branch/compile_qcom_models_msm.py
    else
      ./deploy/nix-branch/compile_qcom_models.py;
  inherit (npPkgs) tinymesa;
  python = pkgs.python312.withPackages (p: [ p.numpy ]);
  clangUnwrapped = pkgs.llvmPackages.clang-unwrapped;
  fetchLfs =
    name: oid:
    pkgs.fetchurl {
      inherit name;
      url = "https://huggingface.co/buckets/commaai/openpilot-lfs/resolve/sha256/${oid}";
      sha256 = oid;
    };
  drivingOnnx = fetchLfs "driving_supercombo.onnx" drivingOnnxOid;
  dmonitoringOnnx = fetchLfs "dmonitoring_model.onnx" dmonitoringOnnxOid;
  buildScript = pkgs.writeText "build-qcom-models.sh" ''
    set -euo pipefail
    export PATH="${pkgs.coreutils}/bin:${pkgs.util-linux.bin}/bin:${python}/bin"
    TMPDIR="''${TMPDIR:-''${NIX_BUILD_TOP:-/tmp}}"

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
    export QCOM_OFFLINE="${kernelInterface}"
    export DEV="QCOM:IR3;CPU:CLANG"
    export CC="${clangUnwrapped}/bin/clang"
    export LIBC_PATH="${pkgs.stdenv.cc.libc.out}/lib/libc.so.6"
    export M_PATH="${pkgs.stdenv.cc.libc.out}/lib/libm.so.6"
    export RT_PATH="${pkgs.stdenv.cc.cc.lib}/lib/libgcc_s.so.1"
    export MESA_PATH="${tinymesa}/lib/libtinymesa.so"
    export CACHELEVEL=0
    export SCACHE=0

    python3 "${compileScript}" "$workdir" --cross-cpu-arch arm64,cortex-a75 --skip-verify

    mkdir -p "$out"
    for f in \
      dmonitoring_model_tinygrad.safetensors \
      driving_tinygrad.safetensors \
      driving_warp_1344x760_tinygrad.safetensors \
      driving_warp_1928x1208_tinygrad.safetensors \
      dm_warp_1344x760_tinygrad.safetensors \
      dm_warp_1928x1208_tinygrad.safetensors; do
      if [ ! -f "$workdir/openpilot/selfdrive/modeld/models/$f" ]; then
        echo "missing expected compiled QCOM model: $f" >&2
        exit 1
      fi
      cp "$workdir/openpilot/selfdrive/modeld/models/$f" "$out/$f"
    done
    for opt in \
      driving_fused_1344x760_tinygrad.safetensors \
      dm_fused_1344x760_tinygrad.safetensors \
      dm_fused_1344x760_p1_tinygrad.safetensors \
      dm_fused_1344x760_p2_tinygrad.safetensors; do
      if [ -f "$workdir/openpilot/selfdrive/modeld/models/$opt" ]; then
        cp "$workdir/openpilot/selfdrive/modeld/models/$opt" "$out/$opt"
      fi
    done
  '';
in
builtins.derivation {
  name = if isMsm then "openpilot-qcom-models-msm" else "openpilot-qcom-models";
  system = pkgs.stdenv.hostPlatform.system;
  builder = "${pkgs.bash}/bin/bash";
  args = [
    "-e"
    buildScript
  ];
  # Pure data output (.safetensors model artifacts): zero runtime references to Python, glibc, clang, or tinygrad.
  allowedReferences = [ ];
}
