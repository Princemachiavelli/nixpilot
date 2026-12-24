# Prebuilt Mesa Freedreno / NIR compiler shared library (`libtinymesa.so`) from tinygrad's
# `tinymesa` wheel (`tinygrad/tinymesa`), patched cleanly for Nix glibc/zlib/zstd.
# Used by tinygrad's `DEV=QCOM:IR3` backend to compile NIR -> Adreno a630 ISA without
# proprietary Qualcomm `libllvm-qcom.so`. Works on both x86_64-linux and aarch64-linux.
{
  lib,
  stdenv,
  fetchurl,
  unzip,
  zlib,
  zstd,
  buildPackages,
}:
let
  version = "25.2.7.2";
  sources = {
    x86_64-linux = {
      url = "https://files.pythonhosted.org/packages/29/9f/45417bb237d57ecdbe2d96195ff836c5c80ee58c1b83cf4cd0f0498c0a47/tinymesa-${version}-py3-none-manylinux_2_32_x86_64.whl";
      hash = "sha256-oLHZNAX8OCAsA9C3bQ5LcoJBFszj4W4IhpCDO9o5ugw=";
    };
    aarch64-linux = {
      url = "https://files.pythonhosted.org/packages/98/ef/3e0fa4662ba3cc27d5d58669f048625f9f9267933db0ba64cf0094f38376/tinymesa-${version}-py3-none-manylinux_2_32_aarch64.whl";
      hash = "sha256-d4EEoTciKXeO7TPCcSSUhHM4N/3+ZitDwij+8qXOH6M=";
    };
  };
  srcInfo =
    sources.${stdenv.hostPlatform.system}
      or (throw "tinymesa: unsupported system ${stdenv.hostPlatform.system}");
  rpath = lib.makeLibraryPath [
    zlib
    zstd.out
    stdenv.cc.cc.lib
    stdenv.cc.libc
  ];
in
stdenv.mkDerivation {
  pname = "tinymesa";
  inherit version;

  src = fetchurl {
    inherit (srcInfo) url hash;
  };

  nativeBuildInputs = [
    unzip
    buildPackages.patchelf
  ];

  dontUnpack = true;
  dontConfigure = true;
  dontBuild = true;
  dontStrip = true;

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/lib"
    unzip -p "$src" tinymesa/libtinymesa.so > "$out/lib/libtinymesa.so"
    chmod 0755 "$out/lib/libtinymesa.so"
    patchelf --set-rpath "${rpath}" "$out/lib/libtinymesa.so"
    runHook postInstall
  '';

  meta = {
    description = "Minimal Mesa NIR/IR3 compiler library (libtinymesa.so) for tinygrad";
    homepage = "https://github.com/tinygrad/tinymesa";
    license = lib.licenses.mit;
    platforms = [
      "x86_64-linux"
      "aarch64-linux"
    ];
  };
}
