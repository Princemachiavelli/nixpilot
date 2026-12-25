# Qualcomm open-source FastRPC userspace library & listener daemons (quic/fastrpc)
# for mainline Linux (/dev/fastrpc-cdsp, /dev/dma_heap/system).
#
# Provides libcdsprpc.so, libcdsp_default_listener.so, cdsprpcd, and fastrpc-healthcheck
# built with -DENABLE_UPSTREAM_DRIVER_INTERFACE so SNPE / QNN workloads can talk to the
# SDM845 Hexagon v65 CDSP on mainline Linux kernels (e.g. agnos-mainline Linux 7.3).
{
  lib,
  stdenv,
  fetchFromGitHub,
  autoreconfHook,
  pkg-config,
  libyaml,
  libbsd,
}:
stdenv.mkDerivation {
  pname = "qcom-fastrpc";
  version = "0-unstable-2026-12-03";

  src = fetchFromGitHub {
    owner = "quic";
    repo = "fastrpc";
    rev = "cee3789f0dad7238908acf3c6fded7d17a71ba6a";
    hash = "sha256-1zcZP7RdmWWCxZA8bBu3RbhQlZXffeJpBZNxTjY/+L8=";
  };

  patches = [
    ./patches/mainline-sdm845-fixes.patch
  ];

  # Bind internal library calls (especially rpcmem_*) symbolically so prebuilt
  # DSP runtimes (e.g. SNPE 1.61 libsnpe_dsp_domains_v2.so exporting legacy
  # /dev/ion rpcmem_* stubs) cannot interpose libcdsprpc.so's DMA-BUF allocator.
  env.NIX_LDFLAGS = "-Bsymbolic-functions";

  strictDeps = true;

  nativeBuildInputs = [
    autoreconfHook
    pkg-config
  ];

  buildInputs = [
    libyaml
    libbsd
  ];

  configureFlags = [
    "--with-systemdsystemunitdir=${placeholder "out"}/lib/systemd/system"
    "--with-udevrulesdir=${placeholder "out"}/lib/udev/rules.d"
    "--with-sysusersdir=${placeholder "out"}/lib/sysusers.d"
    "--with-config-base-dir=${placeholder "out"}/share/qcom"
  ];

  # Keep libtool from baking build-only paths; libraries find libyaml/libbsd via Nix RPATH
  enableParallelBuilding = true;

  meta = {
    description = "Qualcomm FastRPC userspace library and listener daemons for mainline Linux DSPs";
    homepage = "https://github.com/quic/fastrpc";
    license = lib.licenses.bsd3;
    platforms = lib.platforms.linux;
  };
}
