# All package changes against nixpkgs. Use the nixpkgs version (also when it is newer) unless there is
# a reason to change it, and write the reason next to the change.
{ agnos-kernel }:
final: prev:
let
  lib = prev.lib;
  system = prev.stdenv.hostPlatform.system;

  # Wheels from openpilot's uv.lock, made by scripts/sync-wheels
  wheels = lib.importJSON ./wheels.json;

  # Libraries that the manylinux wheels link against
  wheelLibs = with final; [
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

  mkWheel = py: name: deps:
    let w = wheels.${name}; in
    py.buildPythonPackage {
      pname = name;
      inherit (w) version;
      format = "wheel";
      src = final.fetchurl { inherit (w.${system}) url sha256; };
      # a setup hook runs on the build platform
      nativeBuildInputs = [ final.buildPackages.autoPatchelfHook ];
      buildInputs = wheelLibs;
      # raylib's window backend (RGFW) opens libXcursor, libXext and libXi with dlopen and closes them with the
      # window. openpilot opens a window twice (screen size query, then the UI): when nothing else holds these
      # libraries they are unmapped, and the second window calls stale function pointers (segfault). As NEEDED
      # they stay loaded, and autoPatchelf finds them in buildInputs.
      preFixup = lib.optionalString (name == "comma-deps-raylib") ''
        for f in $(find $out -name '_raylib*desktop*.so'); do
          patchelf --add-needed libXcursor.so.1 --add-needed libXext.so.6 --add-needed libXi.so.6 "$f"
        done
      '';
      dependencies = deps;
      dontCheckRuntimeDeps = true;
    };
in
{
  # uapi headers of the AGNOS kernel (Qualcomm camera, video and ION interfaces) for the device build.
  # Linux 4.9 has no `make headers` target (5.3+), use headers_install.
  agnosKernelHeaders = (final.makeLinuxHeaders { version = "4.9-agnos"; src = agnos-kernel; }).overrideAttrs {
    buildPhase = ''
      make mrproper "''${makeFlags[@]}"
      make headers_install INSTALL_HDR_PATH=$PWD/usr "''${makeFlags[@]}"
    '';
  };

  # The AGNOS kernel (Linux 4.9 with the Qualcomm SDM845 drivers), tici_defconfig as in agnos-builder
  # build_kernel.sh. Same source as agnosKernelHeaders. Also builds Image-dtb (Image with the appended
  # device trees), which goes into the Android boot image for ABL.
  agnosKernel = (final.linuxManualConfig {
    version = "4.9.103-agnos";
    modDirVersion = "4.9.103";
    src = agnos-kernel;
    configfile = final.stdenv.mkDerivation {
      name = "agnos-kernel-config";
      src = agnos-kernel;
      depsBuildBuild = [ final.buildPackages.stdenv.cc ];
      nativeBuildInputs = with final.buildPackages; [ bison flex ];
      buildPhase = "make ARCH=arm64 tici_defconfig";
      installPhase = "cp .config $out";
    };
    allowImportFromDerivation = true;
  }).overrideAttrs (old: {
    # 4.9 has no scripts_gdb target
    buildFlags = lib.remove "scripts_gdb" old.buildFlags ++ [ "Image-dtb" ];
    # the dtc of 4.9 has no -@ (overlay symbols)
    makeFlags = lib.remove "DTC_FLAGS=-@" old.makeFlags;
    # the nixpkgs randstruct seed patch is for 5.19+, 4.9 has no GCC randstruct plugin
    patches = [ ];
    postPatch = (old.postPatch or "") + ''
      # 4.9 calls /bin/pwd, which is not in the sandbox
      substituteInPlace Makefile --replace-fail /bin/pwd pwd
    '';
    # as build_kernel.sh: the vendor code has many warnings that newer compilers make errors
    env = (old.env or { }) // { KCFLAGS = "-w"; };
    # before the install phase cleans the build tree
    preInstall = (old.preInstall or "") + ''
      mkdir -p $out
      cp $buildRoot/arch/arm64/boot/Image-dtb $out/
    '';
    # nixpkgs joins the per-module certificates of its newer module signing (kmodigest), 4.9 makes none
    postInstall = lib.replaceStrings [ "cat > modules.cer\n" "xargs -d'\\n' rm\n" ] [ "cat > /dev/null || true\n" "xargs -d'\\n' rm -f\n" ]
      old.postInstall;
  });

  pythonPackagesExtensions = prev.pythonPackagesExtensions ++ [
    (pyFinal: pyPrev:
      # openpilot requires Python 3.12 (pycapnp), the cp312 wheels only fit this version
      lib.optionalAttrs (pyPrev.python.pythonVersion == "3.12") (
        # comma's prebuilt native dependencies (acados, capnproto, ffmpeg, ...). Not in nixpkgs.
        lib.genAttrs (lib.filter (lib.hasPrefix "comma-deps-") (lib.attrNames wheels))
          (name: mkWheel pyFinal name [ pyFinal.numpy ])
        // {
          # newer than nixpkgs (2.x): SConstruct compiles nanobind 3.x sources
          nanobind = mkWheel pyFinal "nanobind" [ ];
          # older than nixpkgs: upstream pins 2.1.0, 2.2 has a memory leak (cyclic references)
          pycapnp = mkWheel pyFinal "pycapnp" [ ];
          # not in nixpkgs: joystickd, teleoprtc (webrtcd)
          inputs = mkWheel pyFinal "inputs" [ ];
          libdatachannel-py = mkWheel pyFinal "libdatachannel-py" [ ];
          # nixpkgs scons (setup hook, env.patch: uses the build PATH) as a module of this Python,
          # SConstruct imports numpy and the comma-deps modules
          scons = pyFinal.toPythonModule (final.scons.override { python3Packages = pyFinal; });
        }
      ))
  ];
}
