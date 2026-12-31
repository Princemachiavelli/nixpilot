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

  # comma's Cap'n Proto for C++ and Python, in place of capnproto and pycapnp (openpilot PR 39781). Built as its
  # build.sh does, but with the suffix and the headers of the host Python (cross) and a shared libstdc++. SConstruct
  # imports it: it must come from the build Python, thus it is not in commaDeps (openpilot/python-env.nix).
  comma-deps-fastcapnp = pyFinal.buildPythonPackage {
    pname = "comma-deps-fastcapnp";
    version = "0.1.0.post124";
    format = "other";
    src = pkgs.fetchFromGitHub {
      owner = "commaai";
      repo = "dependencies";
      rev = "e278f44c2bae5ce380fc153164f967e24bb57992";
      hash = "sha256-eTKasvI7BlcqF8l6tEfo7qQ2vLNUi+usXwR0mSGVk10=";
    };
    sourceRoot = "source/fastcapnp";
    buildPhase = ''
      runHook preBuild
      suffix=$(python3 -c 'import sysconfig; print(sysconfig.get_config_var("EXT_SUFFIX"))')
      $CXX -std=c++17 -O3 -fPIC -fvisibility=hidden -fno-plt -Isrc \
        -I${pyFinal.python}/include/${pyFinal.python.libPrefix} \
        -shared -Wl,--gc-sections src/compiler.cpp src/core.cpp -o "fastcapnp/_core$suffix"
      runHook postBuild
    '';
    # the tests compile C++ and compare with numpy
    doCheck = !cross;
    nativeCheckInputs = [ pyFinal.numpy ];
    checkPhase = ''
      runHook preCheck
      python3 -W error -m unittest discover -s tests
      runHook postCheck
    '';
    installPhase = ''
      runHook preInstall
      mkdir -p $out/${pyFinal.python.sitePackages}
      cp -r fastcapnp $out/${pyFinal.python.sitePackages}/
      runHook postInstall
    '';
    postFixup = import ./compile-bytecode.nix pyFinal.python;
    pythonImportsCheck = lib.optional (!cross) "fastcapnp";
    meta = {
      description = "Fast Cap'n Proto for C++ and Python: schema compiler, C++ runtime and CPython extension";
      homepage = "https://github.com/commaai/dependencies";
      license = lib.licenses.mit;
    };
  };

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
    patches = [
      ./libdatachannel-py-system-libdatachannel.patch
    ]
    # Cross: no type stubs, the stub generator imports the module of the host platform.
    ++ lib.optional cross ./libdatachannel-py-cross-no-stubs.patch;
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
      # Pin libdatachannel to v0.24.0 (matching libdatachannel-py's deps.json): nixpkgs 23bf328
      # bumped libdatachannel to 0.25.0 which changed Description::Entry, MediaHandler::requestKeyframe,
      # and WebSocket::open C++ signatures.
      (pkgs.libdatachannel.overrideAttrs (o: {
        version = "0.24.0";
        src = pkgs.fetchFromGitHub {
          owner = "paullouisageneau";
          repo = "libdatachannel";
          tag = "v0.24.0";
          hash = "sha256-3plF41klzGsxyHdflNqJcNw3pcol1waYXuHBmDUeZco=";
        };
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
