# UFS (Universal Flash Storage) BSG utility (SanDisk-Open-Source/ufs-utils), not in nixpkgs.
# Used on comma devices to inspect UFS health/wear descriptors (bPreEOLInfo, bDeviceLifeTimeEstA/B).
{
  lib,
  stdenv,
  fetchFromGitHub,
}:
stdenv.mkDerivation (finalAttrs: {
  pname = "ufs-utils";
  version = "8.14.13";
  strictDeps = true;

  src = fetchFromGitHub {
    owner = "SanDisk-Open-Source";
    repo = "ufs-utils";
    tag = "v${finalAttrs.version}";
    hash = "sha256-oH/1dg9jdqK1kQmNEKJqXEhaYUpwaQzCKUBs+eOQKkg=";
  };

  env.CFLAGS = "-O2 -D_GNU_SOURCE";

  makeFlags = [
    "CC=${stdenv.cc.targetPrefix}cc"
  ];

  installPhase = ''
    runHook preInstall
    install -Dm755 ufs-utils $out/bin/ufs-utils
    runHook postInstall
  '';

  meta = {
    description = "Utility for managing and querying Universal Flash Storage (UFS) devices via BSG";
    homepage = "https://github.com/SanDisk-Open-Source/ufs-utils";
    license = lib.licenses.gpl2Plus;
    platforms = lib.platforms.linux;
    mainProgram = "ufs-utils";
  };
})
