# hev-socks5-tunnel: the tun2socks tunnel of StarPilot's companion uplink (galaxy/companion_uplink_worker.py), in
# place of the committed upstream release binary (galaxy/bin/hev-socks5-tunnel_linux_arm64). The version that
# THIRD_PARTY_NOTICES.md names. Not in nixpkgs (UPSTREAM.md). Static, as the release: call it from pkgsStatic.
{
  lib,
  stdenv,
  fetchFromGitHub,
}:
stdenv.mkDerivation (finalAttrs: {
  pname = "hev-socks5-tunnel";
  version = "2.18.0";
  strictDeps = true;
  src = fetchFromGitHub {
    owner = "heiher";
    repo = "hev-socks5-tunnel";
    rev = finalAttrs.version;
    fetchSubmodules = true;
    hash = "sha256-KsC+uRysGMOUhlrvekKui5/uYpIDnevzLqmdXU4a2iA=";
  };

  # the version stamp comes from git (build.mk) without .rev-id
  postPatch = ''
    echo ${finalAttrs.version} > .rev-id
  '';
  makeFlags = [
    "CROSS_PREFIX=${stdenv.cc.targetPrefix}"
    "ENABLE_STATIC=${if stdenv.hostPlatform.isStatic then "1" else ""}"
    "INSTDIR=${placeholder "out"}"
  ];
  enableParallelBuilding = true;

  meta = {
    description = "Tunnel over SOCKS5 proxy (tun2socks)";
    homepage = "https://github.com/heiher/hev-socks5-tunnel";
    license = lib.licenses.mit;
    mainProgram = "hev-socks5-tunnel";
    platforms = lib.platforms.linux;
  };
})
