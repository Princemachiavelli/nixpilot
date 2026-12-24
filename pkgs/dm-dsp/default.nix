# Driver-monitoring DSP preparation, benchmark, and parity tooling:
#   - `lib/libdm_prep.so`: bit-exact CPU nearest-neighbor luma warp + fused 4x4 space-to-depth
#     matching `dm_warp_1344x760_tinygrad.pkl` (0/1,382,400 pixel error, 0.76 ms u8 / 1.30 ms f32)
#   - `bin/dm_snpe2_bench`: standalone SNPE 2.13.4 C++ benchmark runner (when `qcom-snpe` is provided)
#   - `share/dm-dsp/`: split/capture/benchmark/parity Python scripts
{
  lib,
  stdenv,
  qcom-snpe ? null,
  qcom-fastrpc ? null,
}:
stdenv.mkDerivation {
  pname = "nixpilot-dm-dsp";
  version = "0.1.0";

  src = ../../tools/dm-dsp;

  strictDeps = true;

  buildInputs =
    [ stdenv.cc.cc.lib ]
    ++ lib.optional (qcom-snpe != null) qcom-snpe
    ++ lib.optional (qcom-fastrpc != null) qcom-fastrpc;

  buildPhase = ''
    runHook preBuild
    mkdir -p build

    # Bit-exact CPU luma warp + fused 4x4 space-to-depth (zero external deps)
    $CC -O3 -fPIC -shared dm_prep.c -lm -o build/libdm_prep.so

    ${lib.optionalString (qcom-snpe != null && stdenv.hostPlatform.isAarch64) ''
      $CXX -O3 -std=c++17 \
        -I${qcom-snpe}/include/SNPE \
        dm_snpe2_bench.cc \
        -L${qcom-snpe}/lib -lSNPE \
        -Wl,-rpath,${qcom-snpe}/lib:${stdenv.cc.cc.lib}/lib${lib.optionalString (qcom-fastrpc != null) ":${qcom-fastrpc}/lib"} \
        -o build/dm_snpe2_bench
    ''}

    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/lib" "$out/share/dm-dsp"
    install -m755 build/libdm_prep.so "$out/lib/libdm_prep.so"

    if [ -x build/dm_snpe2_bench ]; then
      mkdir -p "$out/bin"
      install -m755 build/dm_snpe2_bench "$out/bin/dm_snpe2_bench"
    fi

    for f in split_dm_onnx.py bench_dm_cpu_vs_gpu.py capture_dm_calib.py eval_dsp_parity.py; do
      install -m755 "$f" "$out/share/dm-dsp/$f"
    done
    runHook postInstall
  '';

  meta = {
    description = "Driver-monitoring CPU warp/prep library and SNPE 2.x DSP benchmark/parity tooling";
    platforms = lib.platforms.linux;
  };
}
