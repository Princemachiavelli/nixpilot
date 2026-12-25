# Standalone Hexagon v65 DSP Vision runtime & models extracted from StarPilot `stable`:
#   - V-ASM (Visual Adjacent-Spot Monitoring): QAT ShuffleNetV2 batch-2 (`vasm.dlc`)
#     + NEON-accelerated one-pass NV12->RGB/crop/mask/letterbox (`libvasm_prep.so`)
#   - Vision Speed-Limit & STOP Sign detection/OCR: quantized US detector, PAN96 proposals,
#     face verifier, and multi-head digit readers (`signs/*.dlc`)
#
# Built cleanly from the pinned `starpilot-dsp` flake input without committing any binary
# blobs to this repository. Supports both:
#   - fastrpcMode = "agnos"    (AGNOS 4.9 downstream /dev/adsprpc-smd + /dev/ion)
#   - fastrpcMode = "mainline" (Linux 7.3 upstream /dev/fastrpc-cdsp via pkgs.qcom-fastrpc)
#
# Note: `libsnpe_dsp_v65_domains_v2_skel.so` is a Hexagon DSP6 ELF — never patchelf or strip it.
{
  lib,
  stdenv,
  buildPackages,
  starpilot-dsp,
  glib,
  qcom-fastrpc ? null,
  fastrpcMode ? "agnos",
}:
assert lib.elem fastrpcMode [
  "agnos"
  "mainline"
];
assert fastrpcMode != "mainline" || qcom-fastrpc != null;
let
  isAarch64 = stdenv.hostPlatform.isAarch64;
  rpathBase =
    if fastrpcMode == "mainline" then
      "$ORIGIN:${stdenv.cc.cc.lib}/lib:${glib.out}/lib:${qcom-fastrpc}/lib"
    else
      "$ORIGIN:${stdenv.cc.cc.lib}/lib:${glib.out}/lib:/run/opengl-driver/lib";
in
stdenv.mkDerivation {
  pname = "nixpilot-dsp-vision-${fastrpcMode}";
  version = "0-unstable-${lib.substring 0 8 (starpilot-dsp.rev or "dev")}";

  dontUnpack = true;
  # Never strip or shrink-rpath after installPhase:
  #  - libsnpe_dsp_v65_domains_v2_skel.so is a Hexagon DSP6 ELF
  #  - /run/opengl-driver/lib (AGNOS) and libyaml/libbsd (mainline) must stay in RPATH
  #  - runtime.json and dsp_manifest.json SHA-256 digests are computed in installPhase
  dontStrip = true;
  dontPatchELF = true;
  strictDeps = true;

  nativeBuildInputs = [
    buildPackages.patchelf
    buildPackages.python312
  ];

  buildInputs = [
    stdenv.cc.cc.lib
    glib
  ]
  ++ lib.optional (fastrpcMode == "mainline") qcom-fastrpc;

  buildPhase = ''
    runHook preBuild
    mkdir -p build
    # Compile StarPilot's fused NV12->RGB/crop/mask/INTER_AREA preparation library from source
    # (uses ARM64 NEON intrinsics when cross-compiled for comma hardware, portable C++ on host).
    $CXX -O2 -fPIC -shared -std=c++17 \
      ${starpilot-dsp}/openpilot/starpilot/spot_monitor/vasm_prep.cc \
      -o build/libvasm_prep.so
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall

    # Layout keeps exact relative depth to starpilot/assets/vision_models while using a dedicated
    # top-level Python namespace (`nixpilot_dsp.starpilot.*`) so it never collides with stock
    # `openpilot/__init__.py` when both are on PYTHONPATH.
    pyroot=$out/nixpilot_dsp/starpilot
    assets=$out/starpilot/assets/vision_models
    mkdir -p \
      $out/nixpilot_dsp \
      $pyroot/spot_monitor \
      $pyroot/speed_limits/vision/assets \
      $assets/vasm \
      $assets/signs

    # Minimal package markers (we intentionally do NOT expose unrelated StarPilot modules)
    touch $out/nixpilot_dsp/__init__.py $pyroot/__init__.py \
          $pyroot/spot_monitor/__init__.py \
          $pyroot/speed_limits/__init__.py \
          $pyroot/speed_limits/vision/__init__.py

    # 1. Self-contained V-ASM core modules (zero StarPilot UI/car/params dependencies)
    for f in dsp.py inference.py policy.py; do
      cp ${starpilot-dsp}/openpilot/starpilot/spot_monitor/$f $pyroot/spot_monitor/$f
    done
    install -m755 build/libvasm_prep.so $pyroot/spot_monitor/libvasm_prep.so

    # 2. Self-contained Vision Speed-Limit & STOP Sign core modules
    cp ${starpilot-dsp}/openpilot/starpilot/vision_dsp.py $pyroot/vision_dsp.py
    for f in model.py speed_face.py stop_signs.py traffic_signs.py pan96.py dsp_networks.py dsp_signs.py; do
      cp ${starpilot-dsp}/openpilot/starpilot/speed_limits/vision/$f $pyroot/speed_limits/vision/$f
    done
    cp -r ${starpilot-dsp}/openpilot/starpilot/speed_limits/vision/assets/. \
      $pyroot/speed_limits/vision/assets/
    chmod -R u+w $pyroot

    # 3. Copy DSP models, runners, and SNPE runtime as regular files (never symlinks:
    #    StarPilot's checked_file() and verify_runtime() explicitly reject symlinks).
    cp -L ${starpilot-dsp}/starpilot/assets/vision_models/vasm/* $assets/vasm/
    cp -L ${starpilot-dsp}/starpilot/assets/vision_models/*.so $assets/
    cp -L ${starpilot-dsp}/starpilot/assets/vision_models/vision_runner $assets/vision_runner
    cp -L ${starpilot-dsp}/starpilot/assets/vision_models/vision_readers $assets/vision_readers
    cp -L ${starpilot-dsp}/starpilot/assets/vision_models/signs/* $assets/signs/
    chmod -R u+w $assets

    ${lib.optionalString (isAarch64 && fastrpcMode == "mainline") ''
      # Replace downstream AGNOS 4.9 FastRPC blobs with open-source quic/fastrpc built for
      # mainline Linux /dev/fastrpc-cdsp (+ /dev/dma_heap/system). Copy real files (no symlinks).
      for dir in "$assets" "$assets/vasm"; do
        cp -L --remove-destination ${qcom-fastrpc}/lib/libcdsprpc.so.1 "$dir/libcdsprpc.so"
        cp -L --remove-destination ${qcom-fastrpc}/lib/libcdsp_default_listener.so.1 "$dir/libcdsp_default_listener.so"
        chmod 755 "$dir/libcdsprpc.so" "$dir/libcdsp_default_listener.so"
      done
    ''}

    ${lib.optionalString isAarch64 ''
      # Patch ARM64 ELF interpreters & RPATHs for NixOS (no /lib/ld-linux-aarch64.so.1).
      # IMPORTANT: Never touch libsnpe_dsp_v65_domains_v2_skel.so (Qualcomm Hexagon DSP6 ELF).
      interp="$(cat "$NIX_CC/nix-support/dynamic-linker")"
      for bin in "$assets/vasm/dsp_runner" "$assets/vision_runner" "$assets/vision_readers"; do
        patchelf --set-interpreter "$interp" --set-rpath ${lib.escapeShellArg rpathBase} "$bin"
        ${lib.optionalString (fastrpcMode == "mainline") ''
          # Load quic/fastrpc libcdsprpc.so into the global ELF symbol scope before
          # libSNPE.so dlopen()s libsnpe_dsp_domains_v2.so. SNPE 1.61 statically links
          # and globally exports legacy /dev/ion rpcmem_* stubs in libsnpe_dsp_domains_v2.so;
          # without DT_NEEDED libcdsprpc.so here, those stubs hijack rpcmem_alloc_internal /
          # rpcmem_to_fd_internal (falling back to malloc -> fd -1 -> remote_init Error 0x200).
          patchelf --add-needed libcdsprpc.so "$bin"
        ''}
        chmod 755 "$bin"
      done
      for dir in "$assets" "$assets/vasm"; do
        for so in libSNPE.so libsnpe_dsp_domains_v2.so libhta.so libcdsprpc.so libcdsp_default_listener.so; do
          existing="$(patchelf --print-rpath "$dir/$so" || true)"
          new_rpath=${lib.escapeShellArg rpathBase}
          if [ -n "$existing" ]; then
            new_rpath="$new_rpath:$existing"
          fi
          patchelf --set-rpath "$new_rpath" "$dir/$so"
        done
        ${lib.optionalString (fastrpcMode == "mainline") ''
          patchelf --add-needed libcdsprpc.so "$dir/libSNPE.so"
        ''}
      done
    ''}

    # 4. Adapt StarPilot's hardcoded AGNOS 20.8.3 version check to support NixOS AGNOS 4.9
    #    (/dev/adsprpc-smd) and mainline Linux (/dev/fastrpc-cdsp), and regenerate SHA-256
    #    manifests for the NixOS-patched runners/libraries so integrity checks stay enforced.
    patch --fuzz=0 -d "$pyroot" -p1 < ${./patches/dsp-signs-compat.patch}
    python3 ${./fixup_manifests.py} "$out" ${lib.escapeShellArg fastrpcMode}

    # 5. Pre-compile deterministic hash-checked Python 3.12 bytecode for fast cold imports.
    python3 -m compileall -q -f --invalidation-mode checked-hash "$out/nixpilot_dsp"

    runHook postInstall
  '';

  passthru = {
    inherit fastrpcMode;
  };

  meta = {
    description = "Standalone StarPilot Hexagon v65 DSP Vision runtime & models (V-ASM + Speed/STOP Signs)";
    homepage = "https://github.com/StarPilotHQ/StarPilot";
    platforms = lib.platforms.linux;
  };
}
