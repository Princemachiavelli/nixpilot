# Python environment for building and running openpilot on a PC.
# Package changes against nixpkgs are in overlays/default.nix.
{ pkgs }:
pkgs.python312.withPackages (p: with p; [
  # build
  scons
  nanobind
  pycapnp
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
