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
