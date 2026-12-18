# comma-deps-raylib from source: commaai/dependencies at the commit of the pinned wheel (6.0.0.1.post115: the
# 115th commit) with comma's raylib fork at the commit of its build.sh. Its setup.py builds the static raylib of
# each backend (build.sh), the CFFI module and the nanobind module (raylib_nb) of each, then runs raylib_nb's
# tests and writes its type stubs.
# Nix: build.sh does not clone, the backends are the ones that build.sh and setup.py build on the host platform
# (they ask the machine that runs the build), and a cross build does not run the tests and the stub generator (they import the
# host platform modules).
{
  lib,
  stdenv,
  fetchFromGitHub,
  fetchurl,
  python,
  libGL,
  libx11,
  libxrandr,
  libxcursor,
  libxi,
  libxext,
  libxinerama,
  libxrender,
  libdrm,
}:
let
  cross = !stdenv.buildPlatform.canExecute stdenv.hostPlatform;
  raylib-src = fetchFromGitHub {
    owner = "commaai";
    repo = "raylib";
    rev = "eed079308644246c9655b74422c1a4cec26d65c1";
    hash = "sha256-ZQAQgdEM6d1hfPmLVaZ6mh1I5r0tAG5/he/YVbXCyEk=";
  };
  # commaai/raylib#43: runtime fallback to DRM dumb buffers + cache-tiled CPU rotation + DRM page flip
  # event on mainline kernels without /dev/ion or /dev/video2 (sde_rotator); 4.9 ION path stays unchanged.
  mainlineDrmPatch = fetchurl {
    name = "commaai-raylib-43-mainline-drm.patch";
    url = "https://github.com/commaai/raylib/commit/bde152546a04c32b06c00c460343a92f084c8352.patch";
    hash = "sha256-C3v5UjYJ1Kt0LryIxFTqVNJlnr8VFkScWRpXNhyjKuI=";
  };
  # raylib/_backend.py: host_backends()
  backends = [ "desktop" ] ++ lib.optional stdenv.hostPlatform.isAarch64 "comma" ++ [ "headless" ];
in
python.pkgs.buildPythonPackage {
  pname = "comma-deps-raylib";
  version = "6.0.0.1";
  pyproject = true;
  src = fetchFromGitHub {
    owner = "commaai";
    repo = "dependencies";
    rev = "91406bb0a66e4f7f1ceeb0a37bdb6ca566629250";
    hash = "sha256-GiMiG28KHD1/yDghYGFVGtkm7UbiCIF3RzwaxpjeTeM=";
  };
  sourceRoot = "source/raylib";
  postUnpack = ''
    cp -r ${raylib-src} $sourceRoot/raylib-src
    chmod -R u+w $sourceRoot/raylib-src
    patch -d $sourceRoot/raylib-src -p1 < ${mainlineDrmPatch}
  '';
  postPatch = ''
    sed -i '/^if \[ ! -d "raylib-src\/.git" \]/,/^git reset --hard/d' build.sh
    # no ccache in the sandbox
    sed -i '/^CC="ccache/d' build.sh
    substituteInPlace build.sh --replace-fail 'CC="''${CC:-gcc}"' 'CC="$CC" AR="$AR"'
    substituteInPlace build.sh --replace-fail 'for backend in $BACKENDS; do' 'for backend in $NIX_RAYLIB_BACKENDS; do'
    substituteInPlace setup.py --replace-fail \
      'backends = (detect_backend(),) if os.environ.get("RAYLIB_BACKEND") else host_backends()' \
      'backends = tuple(os.environ["NIX_RAYLIB_BACKENDS"].split())'
    # the header preprocessor (-undef -nostdinc: the same for every target) by the name of the toolchain
    substituteInPlace build_cffi.py --replace-fail "command = ['gcc', " "command = [os.environ.get('CC', 'gcc'), "
    # the tests import numpy: keep the PYTHONPATH of the build
    substituteInPlace setup.py --replace-fail \
      'PYTHONPATH=str(Path(self.build_lib).resolve()),' \
      'PYTHONPATH=os.pathsep.join([str(Path(self.build_lib).resolve()), os.environ.get("PYTHONPATH", "")]),'
  ''
  + lib.optionalString cross ''
    sed -i '/"-m", "unittest", "discover"/d; /"gen_stubs.py"/d' setup.py
  '';
  env = {
    NIX_RAYLIB_BACKENDS = toString backends;
  }
  // lib.optionalAttrs stdenv.hostPlatform.isAarch64 {
    # the comma backend: xf86drm.h includes drm.h of include/libdrm
    NIX_CFLAGS_COMPILE = "-isystem ${lib.getDev libdrm}/include/libdrm";
  };
  # run on the build platform
  build-system = with python.pythonOnBuildForHost.pkgs; [
    setuptools
    cffi
    nanobind
    numpy
  ];
  # RGFW (desktop) includes the headers of these X11 libraries
  buildInputs = [
    libGL
    libx11
    libxrandr
    libxcursor
    libxi
    libxext
    libxinerama
    libxrender
  ]
  ++ lib.optional stdenv.hostPlatform.isAarch64 libdrm;
  dependencies = [ python.pkgs.cffi ];
  # RGFW (desktop) opens libXcursor, libXext and libXi with dlopen and closes them with the window. openpilot opens
  # a window twice (screen size query, then the UI): when nothing else holds these libraries they are unmapped,
  # and the second window calls stale function pointers (segfault). As NEEDED they stay loaded.
  postFixup = ''
    for f in $(find $out -name '_raylib*desktop*.so'); do
      patchelf --add-needed libXcursor.so.1 --add-needed libXext.so.6 --add-needed libXi.so.6 \
        --add-rpath ${
          lib.makeLibraryPath [
            libxcursor
            libxext
            libxi
          ]
        } "$f"
    done
  '';
  pythonImportsCheck = lib.optionals (!cross) [
    "raylib"
    "raylib_nb"
  ];
  meta = {
    description = "raylib with CFFI and nanobind Python bindings (comma's fork)";
    homepage = "https://github.com/commaai/dependencies";
    license = lib.licenses.zlib;
  };
}
