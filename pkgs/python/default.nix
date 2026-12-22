# Python packages that openpilot pins to a version that nixpkgs does not have, built from source in place of the
# wheels of uv.lock. pyFinal, pyPrev: the Python package set (pythonPackagesExtensions).
{
  lib,
  pkgs,
  pyFinal,
  pyPrev,
}:
let
  cross = !pkgs.stdenv.buildPlatform.canExecute pkgs.stdenv.hostPlatform;
in
{
  # newer than nixpkgs (2.x): SConstruct compiles nanobind 3.x sources
  nanobind = pyPrev.nanobind.overridePythonAttrs (_o: rec {
    version = "3.1.0";
    src = pkgs.fetchFromGitHub {
      owner = "wjakob";
      repo = "nanobind";
      tag = "v${version}";
      fetchSubmodules = true;
      hash = "sha256-k7TIsx+BcOaZKC01cMs4ZqCWG2uWbx1TkilbMq1qkdI=";
    };
  });

  # newer than nixpkgs (2.2.3): v2.3.0 fixes capnproto/pycapnp#406 (get_data_as_view leak)
  # and #407 (from_dict cyclic-reference leak) that forced upstream openpilot to pin 2.1.0.
  # Drop this override once nixpkgs updates pycapnp to >= 2.3.0.
  pycapnp = pyPrev.pycapnp.overridePythonAttrs (o: rec {
    version = "2.3.0";
    src = pkgs.fetchFromGitHub {
      owner = "capnproto";
      repo = "pycapnp";
      tag = "v${version}";
      hash = "sha256-Hrr4LRPiQ6QYxA64t9bLwm93QCW/BdkrUKOxr40dfKY=";
    };
    dependencies = (o.dependencies or [ ]) ++ [ pyFinal.jinja2 ];
    doCheck = false;
  });

  # Cross: CMake 4 does not search a Python interpreter without an emulator (CMP0190); same fix as libdatachannel-py.
  pyzmq =
    if !cross then
      pyPrev.pyzmq
    else
      pyPrev.pyzmq.overridePythonAttrs (o: {
        preBuild = (o.preBuild or "") + ''
          export CMAKE_ARGS="''${CMAKE_ARGS:-} -DPython_CROSSCOMPILING_EMULATOR=env -DPython_EXECUTABLE=$(command -v python3) -DPython_INCLUDE_DIR=${pyFinal.python}/include/${pyFinal.python.libPrefix}"
        '';
      });

  # not in nixpkgs: joystickd (pure Python)
  inputs = pyFinal.buildPythonPackage rec {
    pname = "inputs";
    version = "0.5";
    pyproject = true;
    src = pyFinal.fetchPypi {
      inherit pname version;
      hash = "sha256-ox1blqNSXxIy8ya+nnzozK+HPGsfuE2fPJvD15sj6uQ=";
    };
    build-system = [ pyFinal.setuptools ];
    pythonImportsCheck = [ "inputs" ];
    meta = {
      description = "Cross-platform Python support for keyboards, mice and gamepads";
      homepage = "https://github.com/zeth/inputs";
      license = lib.licenses.bsd3;
    };
  };

  # not in nixpkgs: teleoprtc (webrtcd). Shiguredo's binding (nanobind) with libdatachannel of nixpkgs in place
  # of its static builds of deps.json (libdatachannel 0.24.0 with MbedTLS); as there, libjuice for ICE (nixpkgs
  # builds libdatachannel with libnice)
  libdatachannel-py = pyFinal.buildPythonPackage rec {
    pname = "libdatachannel-py";
    version = "2026.1.0.dev2";
    pyproject = true;
    src = pkgs.fetchFromGitHub {
      owner = "shiguredo";
      repo = "libdatachannel-py";
      tag = version;
      hash = "sha256-B1WI0lTNAEy2CWxFnetwftl02F0NgDGB7w3sH011q1A=";
    };
    patches = [ ./libdatachannel-py-system-libdatachannel.patch ];
    # Cross: no type stubs, the stub generator imports the module of the host platform
    postPatch = lib.optionalString cross ''
      sed -i '/^nanobind_add_stub(/,/^)/d; /__init__.pyi\|py.typed/d' CMakeLists.txt
    '';
    # the CMake package of nanobind is in its Python package (upstream's dev.py gives it the same way).
    # Cross: CMake 4 does not search a Python interpreter without an emulator (CMP0190): env as the emulator, the
    # build Python runs (the sysconfigdata hook gives it the host's module suffix), with the headers of the host
    # Python.
    preBuild = ''
      export CMAKE_ARGS="-Dnanobind_DIR=$(python3 -m nanobind --cmake_dir)"
    ''
    + lib.optionalString cross ''
      CMAKE_ARGS+=" -DPython_CROSSCOMPILING_EMULATOR=env -DPython_EXECUTABLE=$(command -v python3)"
      CMAKE_ARGS+=" -DPython_INCLUDE_DIR=${pyFinal.python}/include/${pyFinal.python.libPrefix}"
    '';
    build-system = [
      pyFinal.scikit-build-core
      pyFinal.nanobind
    ];
    nativeBuildInputs = [
      pkgs.buildPackages.cmake
      pkgs.buildPackages.ninja
    ];
    dontUseCmakeConfigure = true;
    buildInputs = [
      (pkgs.libdatachannel.overrideAttrs (o: {
        cmakeFlags = lib.remove "-DUSE_NICE=ON" o.cmakeFlags ++ [ "-DUSE_NICE=OFF" ];
        buildInputs = lib.remove pkgs.libnice o.buildInputs ++ [ pkgs.libjuice ];
      }))
      pkgs.plog
    ];
    pythonImportsCheck = [ "libdatachannel" ];
    meta = {
      description = "Python binding for libdatachannel";
      homepage = "https://github.com/shiguredo/libdatachannel-py";
      license = lib.licenses.asl20;
    };
  };
}
