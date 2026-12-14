# Python environment for building and running openpilot on a PC.
# Native dependencies and version-sensitive packages come from the wheels in openpilot's uv.lock
# (nix/wheels.json, made by scripts/sync-wheels). The other packages come from nixpkgs.
{ pkgs, lib }:
let
  system = pkgs.stdenv.hostPlatform.system;
  wheels = lib.importJSON ./wheels.json;
  python = pkgs.python312;

  # Libraries that the manylinux wheels link against
  wheelLibs = with pkgs; [
    stdenv.cc.cc.lib
    zlib
    libGL
    libdrm
    libgbm
    libx11
    libxcursor
    libxi
    libxinerama
    libxrandr
    wayland
    libxkbcommon
    alsa-lib
  ];

  mkWheel = ps: name: deps:
    let w = wheels.${name}; in
    ps.buildPythonPackage {
      pname = name;
      inherit (w) version;
      format = "wheel";
      src = pkgs.fetchurl { inherit (w.${system}) url sha256; };
      nativeBuildInputs = [ pkgs.autoPatchelfHook ];
      buildInputs = wheelLibs;
      dependencies = deps;
      dontCheckRuntimeDeps = true;
    };

  overlay = self: super:
    lib.genAttrs (lib.filter (lib.hasPrefix "comma-deps-") (lib.attrNames wheels))
      (name: mkWheel self name [ self.numpy ])
    // {
      nanobind = mkWheel self "nanobind" [ ];
      pycapnp = mkWheel self "pycapnp" [ ];
      scons = mkWheel self "scons" [ ];
    };

  ps = python.override { packageOverrides = overlay; self = ps; };
in
ps.withPackages (p: with p; [
  # build
  p.scons
  p.nanobind
  p.pycapnp
  numpy
  cython
  setuptools
  cffi
  sympy
  pycryptodome
  tqdm
  zstandard
  p."comma-deps-acados"
  p."comma-deps-bootstrap-icons"
  p."comma-deps-capnproto"
  p."comma-deps-eigen"
  p."comma-deps-ffmpeg"
  p."comma-deps-gcc-arm-none-eabi"
  p."comma-deps-imgui"
  p."comma-deps-json11"
  p."comma-deps-libusb"
  p."comma-deps-ncurses"
  p."comma-deps-raylib"
  p."comma-deps-zstd"

  # run
  requests
  pyjwt
  cryptography
  websocket-client
  setproctitle
  jeepney
  sounddevice
  libusb1
])
