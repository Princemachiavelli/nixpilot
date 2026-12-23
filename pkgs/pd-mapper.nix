# Qualcomm Protection Domain mapper daemon (linux-msm/pd-mapper), not yet in nixpkgs.
# Required on mainline SDM845 kernels to serve *.jsn PD maps over QRTR to the modem and ADSP.
{
  lib,
  stdenv,
  fetchFromGitHub,
  qrtr,
  xz,
}:
stdenv.mkDerivation {
  pname = "pd-mapper";
  version = "1.1-unstable-2026-01-01";
  strictDeps = true;

  src = fetchFromGitHub {
    owner = "linux-msm";
    repo = "pd-mapper";
    rev = "34ae9570a7ab70850c84ba65bcc6994a73eabc79";
    hash = "sha256-ThftrHet71P0Z4DTB/dYAMoeCEWzsESpTYLWvl/7kDU=";
  };

  patches = [ ./patches/pd-mapper-sd-notify.patch ];

  buildInputs = [
    qrtr
    xz
  ];

  makeFlags = [
    "CC=${stdenv.cc.targetPrefix}cc"
    "prefix=${placeholder "out"}"
  ];

  meta = {
    description = "Qualcomm Protection Domain mapper service over QRTR";
    homepage = "https://github.com/linux-msm/pd-mapper";
    license = lib.licenses.bsd3;
    platforms = lib.platforms.linux;
    mainProgram = "pd-mapper";
  };
}
