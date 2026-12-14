# Python packages for building and running openpilot (pyproject.toml of openpilot and its submodules).
# Package changes against nixpkgs are in overlays/default.nix.
rec {
  # comma's prebuilt native dependencies that openpilot uses at runtime (libraries, raylib for the UI)
  commaDepsRun = p: [
    p."comma-deps-acados"
    p."comma-deps-capnproto"
    p."comma-deps-ffmpeg"
    p."comma-deps-json11"
    p."comma-deps-raylib"
    p."comma-deps-zstd"
  ];

  # all comma-deps. SConstruct reads their INCLUDE_DIR and LIB_DIR.
  commaDeps = p: commaDepsRun p ++ [
    p."comma-deps-bootstrap-icons"
    p."comma-deps-eigen"
    p."comma-deps-imgui"
    p."comma-deps-libusb"
    p."comma-deps-ncurses"
  ];

  # the openpilot processes on the device or PC
  run = p: with p; [
    requests
    tqdm
    pycapnp
    numpy
    pyjwt
    cryptography
    websocket-client
    inputs
    setproctitle
    jeepney
    zstandard
    sounddevice
    # opendbc, panda, rednose, teleoprtc
    pycryptodome
    libusb1
    libusb-package
    cffi
    libdatachannel-py
  ] ++ commaDepsRun p;

  # scons and the code generators that it runs
  build = p: with p; [
    scons
    nanobind
    cython
    setuptools
    sympy
  ] ++ commaDeps p;

  all = p: build p ++ run p;
}
