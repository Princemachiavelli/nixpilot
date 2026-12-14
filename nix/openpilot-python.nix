# Python packages for building and running openpilot.
# Package changes against nixpkgs are in overlays/default.nix.
rec {
  # comma's prebuilt native dependencies. SConstruct reads their INCLUDE_DIR and LIB_DIR.
  commaDeps = p: [
    p."comma-deps-acados"
    p."comma-deps-bootstrap-icons"
    p."comma-deps-capnproto"
    p."comma-deps-eigen"
    p."comma-deps-ffmpeg"
    p."comma-deps-imgui"
    p."comma-deps-json11"
    p."comma-deps-libusb"
    p."comma-deps-ncurses"
    p."comma-deps-raylib"
    p."comma-deps-zstd"
  ];

  # scons and the code generators that it runs
  build = p: with p; [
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
  ] ++ commaDeps p;

  run = p: with p; [
    requests
    pyjwt
    cryptography
    websocket-client
    setproctitle
    jeepney
    sounddevice
    libusb1
  ];

  all = p: build p ++ run p;
}
