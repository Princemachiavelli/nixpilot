# The downstream Qualcomm Spectra camera driver of vamOS (kernel/spectra-camera of liberation-day-7.2) as an
# external module of the vamOS kernel: spectra_camera.ko, the request manager, sync, sensor, ISP and ICP ABI of
# openpilot's camerad. vamOS builds it the same way (build_kernel.sh: make M=... modules_install).
# The dev output has the uapi headers that vamOS installs to /usr/include/media (camerad and loggerd include them).
{
  lib,
  stdenv,
  kernel,
  kernelModuleMakeFlags,
  src,
}:
stdenv.mkDerivation {
  pname = "spectra-camera";
  version = "${kernel.version}-vamos";
  strictDeps = true;
  inherit src;
  outputs = [
    "out"
    "dev"
  ];
  nativeBuildInputs = kernel.moduleBuildDependencies;
  makeFlags = kernelModuleMakeFlags ++ [
    "-C"
    "${kernel.dev}/lib/modules/${kernel.modDirVersion}/build"
    "M=$(PWD)"
    "INSTALL_MOD_PATH=${placeholder "out"}"
  ];
  buildFlags = [ "modules" ];
  installTargets = [ "modules_install" ];
  postInstall = ''
    mkdir -p $dev/include/media
    cp uapi/media/*.h $dev/include/media/
  '';
  meta = {
    description = "Qualcomm Spectra camera driver (vamOS external module)";
    license = lib.licenses.gpl2Only;
    platforms = [ "aarch64-linux" ];
  };
}
