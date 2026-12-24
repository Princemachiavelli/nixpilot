# Minimal cross-compiled libtcc.so (TinyCC JIT backend) for tinygrad's TCCRenderer.
# Replaces ~1.48 GB of clang + libLLVM in QCOM model compilation with a ~409 KB shared
# library that embeds tccdefs.h (CONFIG_TCC_PREDEFS=1) and links only against glibc.
{
  lib,
  stdenv,
  buildPackages,
  tinycc,
}:
let
  tccVersion = lib.head (lib.splitString "-" tinycc.version);
  gccMajor = lib.versions.major stdenv.cc.version;
  gccMinor = lib.versions.minor stdenv.cc.version;
in
stdenv.mkDerivation {
  pname = "libtcc";
  inherit (tinycc) version src;

  depsBuildBuild = [ buildPackages.stdenv.cc ];
  dontConfigure = true;

  buildPhase = ''
        runHook preBuild
        cat > config.h <<EOF
    #define TCC_VERSION "${tccVersion}"
    #define CONFIG_TCCDIR "."
    #define CONFIG_TCC_PREDEFS 1
    #define GCC_MAJOR ${gccMajor}
    #define GCC_MINOR ${gccMinor}
    #define CC_NAME CC_gcc
    EOF
        "${buildPackages.stdenv.cc}/bin/cc" -DC2STR conftest.c -o c2str.exe
        ./c2str.exe include/tccdefs.h tccdefs_.h
        "$CC" -shared -fPIC -O2 -DONE_SOURCE=1 -DTCC_TARGET_ARM64 -I. libtcc.c -ldl -lm -lpthread -o libtcc.so
        runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/lib"
    cp libtcc.so "$out/lib/libtcc.so"
    runHook postInstall
  '';

  meta = {
    description = "Minimal cross-compiled TinyCC JIT shared library (libtcc.so) for ARM64";
    platforms = [ "aarch64-linux" ];
  };
}
