# Qualcomm Neural Processing SDK (SNPE) 2.13.4.230831 — the final SNPE 2.x release
# shipping Hexagon v65 (`lib/hexagon-v65/unsigned/libSnpeDspV65Skel.so`) alongside
# `aarch64-oe-linux-gcc11.2` runtime libraries and `x86_64-linux-clang` model converters.
#
# Uses `requireFile` because Qualcomm gates SNPE 2.13.4 downloads behind a Qualcomm ID
# in Qualcomm Software Center (`qualcomm_neural_processing_sdk.2.13.4.230831.Linux-AnyCPU.qik`).
#
# Note: `libSnpeDspV65Skel.so` is a Hexagon DSP6 ELF — never patchelf or strip it.
{
  lib,
  stdenv,
  requireFile,
  buildPackages,
  qcom-fastrpc ? null,
  fastrpcMode ? "mainline",
}:
assert lib.elem fastrpcMode [
  "agnos"
  "mainline"
];
assert !stdenv.hostPlatform.isAarch64 || fastrpcMode != "mainline" || qcom-fastrpc != null;
let
  isAarch64 = stdenv.hostPlatform.isAarch64;
  version = "2.13.4.230831";

  src = requireFile {
    name = "snpe-${version}-linux.tar.zst";
    sha256 = "sha256-KMIqE4SW9mXhgnh3YZPKvDQcgwXM3mSsuv9yC83Wt9Y=";
    message = ''
      Qualcomm SNPE ${version} (Linux + Hexagon v65 subset) must be added to the Nix store
      manually (or substituted from the private binary cache):

        1. Download qualcomm_neural_processing_sdk.${version}.Linux-AnyCPU.qik from
           https://softwarecenter.qualcomm.com (requires free Qualcomm ID) and extract via QIK.
        2. Create a deterministic tarball containing:
           ReleaseNotes.txt include/SNPE
           lib/aarch64-oe-linux-gcc11.2/{libSNPE.so,libSnpeDspV65Stub.so,libSnpeDspV66Stub.so,libSnpeHta.so,libhta_hexagon_runtime_snpe.so}
           lib/hexagon-v65/unsigned/libSnpeDspV65Skel.so
           bin/aarch64-oe-linux-gcc11.2/{snpe-net-run,snpe-throughput-net-run,snpe-platform-validator}
           bin/x86_64-linux-clang lib/x86_64-linux-clang lib/python
        3. Add to the Nix store:
           nix-prefetch-url file://$PWD/snpe-${version}-linux.tar.zst
    '';
  };

  rpathBase =
    if fastrpcMode == "mainline" then
      "$ORIGIN:${stdenv.cc.cc.lib}/lib:${qcom-fastrpc}/lib"
    else
      "$ORIGIN:${stdenv.cc.cc.lib}/lib:/run/opengl-driver/lib";
in
stdenv.mkDerivation {
  pname = "qcom-snpe-${if isAarch64 then fastrpcMode else "host"}";
  inherit version src;

  # Never auto-strip or auto-patchelf: libSnpeDspV65Skel.so is a Hexagon DSP6 ELF.
  dontStrip = true;
  dontPatchELF = true;
  dontConfigure = true;
  dontBuild = true;
  strictDeps = true;

  nativeBuildInputs = [
    buildPackages.zstd
    buildPackages.patchelf
  ];

  buildInputs =
    [ stdenv.cc.cc.lib ] ++ lib.optional (isAarch64 && fastrpcMode == "mainline") qcom-fastrpc;

  unpackPhase = ''
    runHook preUnpack
    mkdir -p source
    tar --zstd -xf "$src" -C source
    runHook postUnpack
  '';

  installPhase = ''
    runHook preInstall

    mkdir -p "$out/include" "$out/share/doc/snpe"
    cp -r source/include/SNPE "$out/include/"
    cp source/ReleaseNotes.txt "$out/share/doc/snpe/"

    ${
      if isAarch64 then
        ''
          mkdir -p "$out/bin" "$out/lib/hexagon-v65/unsigned"

          # ARM64 runtime libraries (SNPE 2.13.4 aarch64-oe-linux-gcc11.2)
          cp -L source/lib/aarch64-oe-linux-gcc11.2/*.so "$out/lib/"
          chmod 755 "$out/lib/"*.so

          # All our devices are SDM845 (Hexagon v65), but soc_id is not consistent between
          # them, and QnnDsp rejects SDM845 even when soc_id is correct (321).
          # Offsets are for SNPE ${version}; patchBytes fails if the old bytes do not match.
          patchBytes() {
            local file="$1" offset="$2" old="$3" new="$4" actual
            actual="$(od -An -v -tx1 -j "$((offset))" -N "$((''${#old} / 2))" "$file" | tr -d ' \n')"
            if [ "$actual" != "$old" ]; then
              echo "patchBytes: $file at $offset: expected $old, found $actual" >&2
              return 1
            fi
            printf "$(printf '%s' "$new" | sed 's/../\\x&/g')" \
              | dd of="$file" bs=1 seek="$((offset))" conv=notrunc status=none
          }
          stub="$out/lib/libSnpeDspV65Stub.so"
          # Backend init: ignore the supported-model list.
          #   b.eq <"qnnBackend SOC not support">  ->  nop
          patchBytes "$stub" 0x34398 800a0054 1f2003d5
          # SoC detection: do not read soc_id from sysfs. Always select SDM845.
          #   paciasp; stp x29, x30, [sp, #-0x40]!; mov w1, #0
          #   ->  ldr x0, [x0]; mov w1, #321; b <findModelBySocId>
          patchBytes "$stub" 0xc8060 3f2303d5fd7bbca901008052 000040f92128805222070014

          # Hexagon v65 unsigned DSP skeleton (Hexagon DSP6 ELF — NEVER patchelf/strip!)
          cp -L source/lib/hexagon-v65/unsigned/libSnpeDspV65Skel.so \
            "$out/lib/hexagon-v65/unsigned/libSnpeDspV65Skel.so"
          chmod 644 "$out/lib/hexagon-v65/unsigned/libSnpeDspV65Skel.so"

          # Mainline FastRPC userspace libs alongside libSnpeDspV65Stub.so
          ${lib.optionalString (fastrpcMode == "mainline") ''
            cp -L --remove-destination ${qcom-fastrpc}/lib/libcdsprpc.so.1 "$out/lib/libcdsprpc.so"
            cp -L --remove-destination ${qcom-fastrpc}/lib/libcdsp_default_listener.so.1 "$out/lib/libcdsp_default_listener.so"
            chmod 755 "$out/lib/libcdsprpc.so" "$out/lib/libcdsp_default_listener.so"
          ''}

          # ARM64 CLI utilities
          cp -L source/bin/aarch64-oe-linux-gcc11.2/* "$out/bin/"
          chmod 755 "$out/bin/"*

          # Patch ARM64 ELF interpreters & RPATHs for NixOS
          interp="$(cat "$NIX_CC/nix-support/dynamic-linker")"
          for bin in "$out/bin/"*; do
            patchelf --set-interpreter "$interp" --set-rpath "$ORIGIN/../lib:${rpathBase}" "$bin"
          done
          for so in "$out/lib/"*.so; do
            existing="$(patchelf --print-rpath "$so" 2>/dev/null || true)"
            new_rpath=${lib.escapeShellArg rpathBase}
            if [ -n "$existing" ]; then
              new_rpath="$new_rpath:$existing"
            fi
            patchelf --set-rpath "$new_rpath" "$so"
          done
        ''
      else
        ''
          mkdir -p "$out/bin" "$out/lib"
          cp -r source/bin/x86_64-linux-clang "$out/bin/"
          cp -r source/lib/x86_64-linux-clang "$out/lib/"
          cp -r source/lib/python "$out/lib/"
          cp -r source/lib/hexagon-v65 "$out/lib/"
          cp -r source/lib/aarch64-oe-linux-gcc11.2 "$out/lib/"
        ''
    }

    runHook postInstall
  '';

  passthru = {
    inherit fastrpcMode;
    dspSkelDir = "${placeholder "out"}/lib/hexagon-v65/unsigned";
  };

  meta = {
    description = "Qualcomm Neural Processing SDK (SNPE) ${version} runtime & tools (final SNPE 2.x with Hexagon v65)";
    homepage = "https://softwarecenter.qualcomm.com/";
    license = lib.licenses.unfree;
    platforms = [
      "x86_64-linux"
      "aarch64-linux"
    ];
  };
}
