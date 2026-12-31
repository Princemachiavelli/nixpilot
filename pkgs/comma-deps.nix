# comma's native dependencies (comma-deps-* of commaai/dependencies) as Python packages made from nixpkgs, in place
# of comma's prebuilt wheels. Each has the module of the wheel with the same names (DIR, INCLUDE_DIR, LIB_DIR,
# BIN_DIR, ...): `install/` is the nixpkgs package (its outputs joined), so SConstruct and the Python code find
# headers, libraries and programs where the wheel has them. The libraries are shared (the wheels are static): the
# linker wrapper adds the RUNPATH.
#
# pkgs: the package set of the Python (host platform); python: its package set.
{
  lib,
  pkgs,
  python,
}:
let
  inherit (pkgs) symlinkJoin;

  mk =
    {
      name,
      module,
      version,
      paths,
      extra ? "",
      scripts ? { },
      links ? { },
      dependencies ? [ ],
    }:
    python.buildPythonPackage {
      pname = "comma-deps-${name}";
      inherit version;
      format = "other";
      inherit dependencies;
      dontUnpack = true;
      installPhase = ''
        runHook preInstall
        d=$out/${python.python.sitePackages}/${module}
        mkdir -p $d
        ln -s ${
          symlinkJoin {
            name = "comma-deps-${name}-install";
            inherit paths;
          }
        } $d/install
        cat > $d/__init__.py <<'EOF'
        import os

        DIR = os.path.join(os.path.dirname(__file__), "install")
        BIN_DIR = os.path.join(DIR, "bin")
        LIB_DIR = os.path.join(DIR, "lib")
        INCLUDE_DIR = os.path.join(DIR, "include")
        ${extra}
        EOF
        sed -i 's/^      //' $d/__init__.py
        ${lib.concatStrings (lib.mapAttrsToList (l: target: "ln -s ${target} $d/${l}\n") links)}
        ${lib.concatStrings (
          lib.mapAttrsToList (s: target: ''
            mkdir -p $out/bin
            ln -s ${target} $out/bin/${s}
          '') scripts
        )}
        runHook postInstall
      '';
      postFixup = import ./python/compile-bytecode.nix python.python;
      meta.description = "${name} from nixpkgs with the module of comma's comma-deps-${name} wheel";
    };
in
{
  comma-deps-zstd = mk {
    name = "zstd";
    module = "zstd";
    inherit (pkgs.zstd) version;
    paths = [
      pkgs.zstd.out
      pkgs.zstd.dev
    ];
  };
  comma-deps-ncurses = mk {
    name = "ncurses";
    module = "ncurses";
    inherit (pkgs.ncurses) version;
    paths = [
      pkgs.ncurses.out
      pkgs.ncurses.dev
    ];
  };
  comma-deps-libusb = mk {
    name = "libusb";
    module = "libusb";
    inherit (pkgs.libusb1) version;
    paths = [
      pkgs.libusb1.out
      pkgs.libusb1.dev
    ];
    extra = ''PKGCONFIG_DIR = os.path.join(LIB_DIR, "pkgconfig")'';
  };
  # header-only; SConstruct adds eigen3/ to INCLUDE_DIR
  comma-deps-eigen = mk {
    name = "eigen";
    module = "eigen";
    inherit (pkgs.eigen) version;
    paths = [ "${pkgs.eigen}/include" ];
    extra = ''
      INCLUDE_DIR = DIR
      LIB_DIR = DIR'';
  };
  comma-deps-json11 =
    let
      json11 = pkgs.callPackage ./json11.nix { };
    in
    mk {
      name = "json11";
      module = "json11";
      inherit (json11) version;
      paths = [ json11 ];
    };
  # Header-only modern C++ JSON replacing archived json11 (MODERNIZE.md 1.1)
  comma-deps-nlohmann-json = mk {
    name = "nlohmann-json";
    module = "nlohmann_json";
    inherit (pkgs.nlohmann_json) version;
    paths = [
      pkgs.nlohmann_json
      (pkgs.runCommand "nlohmann-json-empty-lib" { } "mkdir -p $out/lib")
    ];
  };
  # capnp and capnpc-c++ run on the build platform: openpilot.nix takes BIN_DIR of the build Python's package
  comma-deps-capnproto = mk {
    name = "capnproto";
    module = "capnproto";
    inherit (pkgs.capnproto) version;
    paths = [ pkgs.capnproto ];
    scripts = {
      capnp = "${pkgs.capnproto}/bin/capnp";
      capnpc = "${pkgs.capnproto}/bin/capnpc";
    };
  };
  # acados (pkgs/acados) with the Python template (acados.acados_template) and CasADi (pkgs/casadi.nix), which
  # the wheel vendors
  comma-deps-acados =
    let
      acados = pkgs.callPackage ./acados { };
    in
    mk {
      name = "acados";
      module = "acados";
      inherit (acados) version;
      paths = [ acados ];
      links.acados_template = "${acados}/acados_template";
      dependencies = [
        (pkgs.callPackage ./casadi.nix { inherit (python) python; })
        python.numpy
      ];
      extra = ''
        TERA_PATH = os.path.join(BIN_DIR, "t_renderer")
        TEMPLATE_DIR = os.path.join(os.path.dirname(__file__), "acados_template")'';
    };
  # the UI: comma's raylib fork with its CFFI and nanobind bindings (pkgs/raylib.nix)
  comma-deps-raylib = pkgs.callPackage ./raylib.nix { inherit (python) python; };
  # cabana, jotpluggler: ImGui at comma's commits (pkgs/imgui.nix)
  comma-deps-imgui =
    let
      imgui = pkgs.callPackage ./imgui.nix { };
    in
    mk {
      name = "imgui";
      module = "imgui";
      inherit (imgui) version;
      paths = [ imgui ];
      extra = ''MESA_DIR = os.path.join(LIB_DIR, "mesa")'';
    };
  # cabana, jotpluggler: the icon SVG and the font (TTF from the WOFF, as comma's build.sh)
  comma-deps-bootstrap-icons =
    let
      # only the two files of twbs/icons that the build uses
      icon =
        path: hash:
        pkgs.fetchurl {
          url = "https://raw.githubusercontent.com/twbs/icons/d5aa187483a1b0b186f87adcfa8576350d970d98/${path}";
          inherit hash;
        };
      svg = icon "bootstrap-icons.svg" "sha256-1+z6rDVeUcm5Uxn99Ggc9MQjEJ/Ud+lhr1iLkmB6dto=";
      woff = icon "font/fonts/bootstrap-icons.woff" "sha256-xladRqLpK3Z7Z9EMBbWeXXCdp8CdNUJrYp4xroHRnQA=";
      install =
        pkgs.runCommand "bootstrap-icons-1.10.5"
          {
            nativeBuildInputs = [ (pkgs.buildPackages.python3.withPackages (p: [ p.fonttools ])) ];
          }
          ''
            mkdir $out
            cp ${svg} $out/bootstrap-icons.svg
            python3 -c 'import sys; from fontTools.ttLib import TTFont; f = TTFont(sys.argv[1]); f.flavor = None; f.save(sys.argv[2])' \
              ${woff} $out/bootstrap-icons.ttf
          '';
    in
    mk {
      name = "bootstrap-icons";
      module = "bootstrap_icons";
      version = "1.10.5";
      paths = [ install ];
      extra = ''
        INSTALL_DIR = DIR
        SVG_PATH = os.path.join(DIR, "bootstrap-icons.svg")
        TTF_PATH = os.path.join(DIR, "bootstrap-icons.ttf")'';
    };
  # shared libraries, like comma's build (SConstruct: RPATH=[ffmpeg.LIB_DIR]). The libraries of comma's build.sh
  # (x264, zlib; the hardware codecs: NVDEC/CUVID and VAAPI on the PC, V4L2 M2M on Linux), none of the other
  # nixpkgs defaults (ffmpeg-headless has about 40 codec libraries)
  comma-deps-ffmpeg =
    let
      ffmpeg = pkgs.ffmpeg-headless.override (
        {
          withHeadlessDeps = false;
          buildFfmpeg = true;
          buildFfprobe = true;
          buildAvcodec = true;
          buildAvdevice = true;
          buildAvfilter = true;
          buildAvformat = true;
          buildAvutil = true;
          buildSwresample = true;
          buildSwscale = true;
          # the tests of libavutil do not compile without it (UPSTREAM.md)
          withPixelutils = true;
          withX264 = true;
          withZlib = true;
          withV4l2 = pkgs.stdenv.hostPlatform.isLinux;
          withHardcodedTables = true;
        }
        // lib.optionalAttrs pkgs.stdenv.hostPlatform.isx86_64 {
          withNvcodec = true;
          withCuvid = true;
          withNvdec = true;
          withVaapi = true;
        }
      );
    in
    mk {
      name = "ffmpeg";
      module = "ffmpeg";
      inherit (ffmpeg) version;
      paths = [
        ffmpeg.bin
        ffmpeg.lib
        ffmpeg.dev
      ];
      scripts = {
        ffmpeg = "${ffmpeg.bin}/bin/ffmpeg";
        ffprobe = "${ffmpeg.bin}/bin/ffprobe";
      };
    };
}
