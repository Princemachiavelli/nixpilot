# json11 (Dropbox, archived): the commit and the build of commaai/dependencies (json11/build.sh): one object as a
# static library, the header in include/json11/. Not in nixpkgs (UPSTREAM.md).
{
  lib,
  stdenv,
  fetchFromGitHub,
}:
stdenv.mkDerivation {
  pname = "json11";
  version = "0-unstable-2017-04-11";
  strictDeps = true;
  src = fetchFromGitHub {
    owner = "dropbox";
    repo = "json11";
    rev = "db00e9369a92aa74bf630a2ffb092a4b0b132c01";
    hash = "sha256-j4+e1bveUgWV4S+GQSU6zgbRfiBPWzO+p4zd7zmY/WM=";
  };
  # current compilers do not include <cstdint> through the other headers
  postPatch = ''
    sed -i '1i #include <cstdint>' json11.cpp
  '';
  buildPhase = ''
    runHook preBuild
    $CXX -std=c++11 -fPIC -O2 -c json11.cpp -o json11.o
    $AR rcs libjson11.a json11.o
    runHook postBuild
  '';
  installPhase = ''
    runHook preInstall
    install -Dm644 libjson11.a $out/lib/libjson11.a
    install -Dm644 json11.hpp $out/include/json11/json11.hpp
    runHook postInstall
  '';
  meta = {
    description = "Tiny JSON library for C++11";
    homepage = "https://github.com/dropbox/json11";
    license = lib.licenses.mit;
    platforms = lib.platforms.all;
  };
}
