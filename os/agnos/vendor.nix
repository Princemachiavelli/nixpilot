# The closed Qualcomm userspace of AGNOS (comma's SDM845 BSP), taken unchanged from the AGNOS system image and
# made to load with the Nix glibc. Built for the device (callPackage of pkgsDevice).
#
#   lib/            Adreno GL (libEGL_adreno, libGLESv2_adreno, comma's libgbm), KGSL (libgsl), QMI, diag.
#                   libEGL.so.1 and libGLESv2.so.2 point to the Adreno libraries, as in AGNOS: they are not
#                   glvnd vendor libraries (no __egl_Main). Used as hardware.graphics.package, so programs find
#                   them in /run/opengl-driver/lib (addDriverRunpath), like the NVIDIA driver.
#   bin/            remote storage, TFTP, PD mapper and WLAN daemons for the modem and DSPs, abctl (A/B slots)
#   lib/firmware/   GPU (a630), IPA, camera ICP and WLAN firmware
{
  lib,
  stdenv,
  buildPackages,
  reference,
  zlib,
  json_c,
  glib,
}:
stdenv.mkDerivation {
  name = "agnos-vendor";
  outputs = [
    "out"
    "bin"
  ];
  # Keep lib/firmware in $out and binaries in $bin without multiple-outputs.sh propagating $bin into $out
  outputLib = "out";
  outputDev = "bin";
  strictDeps = true;
  dontUnpack = true;
  nativeBuildInputs = [ buildPackages.autoPatchelfHook ];
  # Ubuntu libraries that the blobs link against. The others (libcutils, liblog, ...) come with them.
  buildInputs = [
    stdenv.cc.cc.lib
    zlib
    json_c
    glib
  ];

  installPhase = ''
    runHook preInstall
    mkdir -p $out/lib $bin/bin
    # the store copies are read-only: make each target writable before the next copy
    cp -a ${reference}/rootfs/usr/lib/aarch64-linux-gnu/. $out/lib/ && chmod -R u+w $out/lib
    cp -a ${reference}/rootfs/usr/sbin/. $bin/bin/ && chmod -R u+w $bin/bin
    cp -a ${reference}/rootfs/usr/bin/. $bin/bin/ && chmod -R u+w $bin/bin
    cp -a ${reference}/rootfs/usr/lib/firmware $out/lib/firmware && chmod -R u+w $out/lib/firmware
    ln -s libEGL_adreno.so $out/lib/libEGL.so.1
    ln -s libGLESv2_adreno.so $out/lib/libGLESv2.so.2
    # libeglSubDriverWayland links libgbm.so (AGNOS has comma's libgbm under both names)
    ln -s libgbm.so.1 $out/lib/libgbm.so
    # abctl is a Python script with #!/usr/bin/python3 (absent on NixOS) and defaults to 7 retries;
    # point it at the NixOS system profile Python and use 3 boot retries for faster A/B rollback.
    substituteInPlace $bin/bin/abctl \
      --replace-fail '#!/usr/bin/python3' '#!/run/current-system/sw/bin/python3' \
      --replace-fail 'RETRIES = 7 << 51' 'RETRIES = 3 << 51'
    runHook postInstall
  '';

  # Qualcomm SDA845 Linux Embedded BSP (LE.UM.2.3.x) binaries, from comma. No license file and no
  # redistribution grant (GOAL.md): unfree, fetched by hash from the AGNOS image, never in a binary cache.
  meta.license = lib.licenses.unfree;
  preferLocalBuild = true;
  allowSubstitutes = false;

  # autoPatchelf only on the CPU code: the firmware files are ELF for the DSPs and the GPU
  dontAutoPatchelf = true;
  postFixup = ''
    autoPatchelf $out/lib/*.so* $bin/bin
  '';
}
