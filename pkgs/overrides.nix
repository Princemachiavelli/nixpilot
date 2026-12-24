# Toolchain, cross-compilation fixes, emulator patches, and missing packages against nixpkgs.
final: prev:
let
  inherit (prev) lib;
in
{
  # newer than nixpkgs (4.3.1): StarPilot's BlueALSA runtime requires 5.0.0 (soloist/bluealsa_runtime.py). Also
  # cross: gdbus-codegen runs on the build platform (glib of buildPackages); systemd is a library, not a build tool
  # (UPSTREAM.md)
  bluez-alsa = prev.bluez-alsa.overrideAttrs (o: {
    version = "5.0.0";
    src = final.fetchFromGitHub {
      owner = "Arkq";
      repo = "bluez-alsa";
      tag = "v5.0.0";
      hash = "sha256-g4HLurGkNSysHXyGArvOrsbOCdLB7uHYLvcWp+HveSI=";
    };
    # 5.0.0 moved the code generator to src/dbus/
    postPatch = "patchShebangs --build src/dbus/dbus-codegen.py";
    nativeBuildInputs = lib.remove final.systemdLibs o.nativeBuildInputs ++ [
      final.buildPackages.glib
    ];
    buildInputs = o.buildInputs ++ [ final.systemdLibs ];
    # 5.0.0 installs the D-Bus interface XML, by default to the interfaces_dir of dbus-1 (/etc)
    configureFlags = o.configureFlags ++ [
      "--with-dbus-iface-xml=${placeholder "out"}/share/dbus-1/interfaces"
    ];
  });

  # cross: the dashboard (web assets, platform-independent) is built with the Node.js of the host platform, so a
  # cross build compiles Node.js for the target. Use the dashboard of the build platform (UPSTREAM.md)
  frp =
    if prev.stdenv.buildPlatform.canExecute prev.stdenv.hostPlatform then
      prev.frp
    else
      prev.frp.overrideAttrs {
        preBuild = ''
          cp -r ${final.buildPackages.frp.web.frpc} web/frpc/dist
          cp -r ${final.buildPackages.frp.web.frps} web/frps/dist
        '';
      };

  # arm-none-eabi-gcc for the panda firmware, built from source: the nixpkgs package is Arm's prebuilt toolchain.
  # The GCC and binutils of nixpkgs for arm-none-eabi (pkgsCross.arm-embedded, with newlib); newer than Arm's 15.3
  # and comma's 13.2.1. The firmware links with -nostdlib.
  gcc-arm-embedded =
    let
      armPkgs = final.pkgsCross.arm-embedded.buildPackages;
    in
    final.symlinkJoin {
      name = "arm-none-eabi-gcc-${armPkgs.gcc.version}";
      paths = [
        armPkgs.gcc
        armPkgs.binutils
      ];
      inherit (armPkgs.gcc) version;
      passthru.unwrappedPaths = [
        armPkgs.gcc
        armPkgs.gcc.cc
        armPkgs.binutils
      ];
      meta.mainProgram = "arm-none-eabi-gcc";
    };

  # Slim headless Adreno (freedreno) Mesa for mainline SDM845 devices: GLES 3.1 + EGL + GBM via ir3
  # with zero LLVM (~534 MiB), zero X11/Wayland/Vulkan bloat (~230 MiB), and zero Python 3.14 runtime refs.
  mesa-freedreno =
    (prev.mesa.override {
      galliumDrivers = [ "freedreno" ];
      vulkanDrivers = [ ];
      vulkanLayers = [ ];
      eglPlatforms = [ ];
      enablePatentEncumberedCodecs = false;
      withValgrind = false;
    }).overrideAttrs
      (old: {
        pname = "mesa-freedreno";
        outputs = [ "out" ];
        preConfigure = "";
        mesonAutoFeatures = "auto";
        mesonFlags =
          (lib.filter (
            f:
            !(lib.hasPrefix "-Dgallium-rusticl" f)
            && !(lib.hasPrefix "-Dclang-libdir" f)
            && !(lib.hasPrefix "-Dteflon" f)
            && !(lib.hasPrefix "-Dintel-rt" f)
            && !(lib.hasPrefix "-Dfreedreno-kmds" f)
            && !(lib.hasPrefix "-Damdgpu-virtio" f)
            && !(lib.hasPrefix "-Dmesa-clc" f)
            && !(lib.hasPrefix "-Dprecomp-compiler" f)
            && !(lib.hasPrefix "-Dtools" f)
            && !(lib.hasPrefix "-Dinstall-mesa-clc" f)
            && !(lib.hasPrefix "-Dinstall-precomp-compiler" f)
            && !(lib.hasPrefix "-Dgallium-extra-hud" f)
          ) old.mesonFlags)
          ++ [
            "-Dllvm=disabled"
            "-Dgallium-rusticl=false"
            "-Dteflon=false"
            "-Dgallium-extra-hud=false"
            "-Dfreedreno-kmds=msm"
            "-Dglx=disabled"
            "-Dxlib-lease=disabled"
            "-Degl=enabled"
            "-Dgles1=disabled"
            "-Dgles2=enabled"
            "-Dopengl=true"
          ];
        buildInputs = [
          final.expat
          final.libdrm
          final.libgbm
          final.libglvnd
          final.libunwind
          final.udev
          final.zlib
          final.zstd
        ];
        postInstall = "";
        postFixup = ''
          shopt -s nullglob
          for js in $out/share/glvnd/egl_vendor.d/*.json; do
            substituteInPlace "$js" --replace-fail '"libEGL_' '"'"$out/lib/libEGL_"
          done
          rm -f $out/lib/pkgconfig/dri.pc
          for header in ${toString final.mesa-gl-headers.headers}; do
            rm -f $out/$header
          done
          find $out -type d -empty -delete
        '';
        disallowedReferences = [
          final.llvmPackages.libllvm
          final.python3
        ];
      });

  # Renode (the panda emulation, tests/panda-renode) with fixes for the STM32H7 panda firmware (UPSTREAM.md):
  # Cortex-M MSR/MRS keep the APSR GE bits (DSP extension, the CPU self-test checks them); a USB control read ends
  # at a short packet (USB/IP waited for wLength bytes); a SETUP packet drops the unread EP0 IN data of the earlier
  # control transfer; the OTG EP0 stays active after a core soft reset; the OTG IN token interrupt ITTXFE (the panda
  # writes its bulk IN packets on demand); the format arguments of a BDMA log message (an exception stopped emulation).
  renode = prev.renode.overrideAttrs (o: {
    patches = (o.patches or [ ]) ++ [ ./patches/renode-fixes.patch ];
  });

  # not in nixpkgs: openpilot's JSON library (comma-deps-json11, UPSTREAM.md)
  json11 = final.callPackage ./json11.nix { };

  # not in nixpkgs: Qualcomm Protection Domain mapper over QRTR (linux-msm/pd-mapper, for mainline kernels)
  pd-mapper = final.callPackage ./pd-mapper.nix { };

  # not in nixpkgs: UFS BSG utility for inspecting UFS health/wear descriptors (SanDisk-Open-Source/ufs-utils)
  ufs-utils = final.callPackage ./ufs-utils.nix { };

  # agnos-builder#779: support /readonly/vendor/firmware_mnt/image/ and /readonly/vendor/firmware/ paths
  # and serve wlanmdsp.mbn from /lib/firmware/ath10k/WCN3990/hw1.0/wlanmdsp.mbn (linux-firmware).
  tqftpserv = prev.tqftpserv.overrideAttrs (o: {
    patches = (o.patches or [ ]) ++ [ ./patches/tqftpserv-sd-notify.patch ];
    postPatch = (o.postPatch or "") + ''
      substituteInPlace translate.c \
        --replace-fail '#define READONLY_PATH	"/readonly/firmware/image/"' \
          $'#define READONLY_PATH\t"/readonly/firmware/image/"\n#define READONLY_VENDOR_PATH\t"/readonly/vendor/firmware/"\n#define READONLY_VENDOR_MNT_PATH\t"/readonly/vendor/firmware_mnt/image/"' \
        --replace-fail \
          'if (!strncmp(path, READONLY_PATH, strlen(READONLY_PATH)))' \
          $'if (strstr(path, "wlanmdsp.mbn") && access("/lib/firmware/ath10k/WCN3990/hw1.0/wlanmdsp.mbn", F_OK) == 0)\n\t\treturn open("/lib/firmware/ath10k/WCN3990/hw1.0/wlanmdsp.mbn", O_RDONLY);\n\tif (!strncmp(path, READONLY_PATH, strlen(READONLY_PATH)))' \
        --replace-fail \
          'else if (!strncmp(path, READWRITE_PATH, strlen(READWRITE_PATH)))' \
          $'else if (!strncmp(path, READONLY_VENDOR_MNT_PATH, strlen(READONLY_VENDOR_MNT_PATH)))\n\t\treturn translate_readonly(path + strlen(READONLY_VENDOR_MNT_PATH));\n\telse if (!strncmp(path, READONLY_VENDOR_PATH, strlen(READONLY_VENDOR_PATH)))\n\t\treturn translate_readonly(path + strlen(READONLY_VENDOR_PATH));\n\telse if (!strncmp(path, READWRITE_PATH, strlen(READWRITE_PATH)))'
    '';
  });

  # Headless fastfetch for comma device terminals: disables X11, Wayland, Vulkan, ImageMagick,
  # ZFS, RPM, EFL, and Python completion scripts so it adds ~1.5 MiB with zero desktop/Python bloat.
  fastfetch-headless = prev.fastfetch-unwrapped.overrideAttrs (_o: {
    pname = "fastfetch-headless";
    strictDeps = true;
    outputs = [ "out" ];
    buildInputs = [
      final.yyjson
      final.zlib
    ];
    cmakeFlags = [
      (lib.cmakeOptionType "filepath" "CMAKE_INSTALL_SYSCONFDIR" "${placeholder "out"}/etc")
      (lib.cmakeBool "ENABLE_SYSTEM_YYJSON" true)
      (lib.cmakeBool "ENABLE_DIRECTX_HEADERS" false)
      (lib.cmakeBool "ENABLE_EMBEDDED_PCIIDS" false)
      (lib.cmakeBool "ENABLE_EMBEDDED_AMDGPUIDS" false)
      (lib.cmakeBool "ENABLE_VULKAN" false)
      (lib.cmakeBool "ENABLE_WAYLAND" false)
      (lib.cmakeBool "ENABLE_XCB_RANDR" false)
      (lib.cmakeBool "ENABLE_XRANDR" false)
      (lib.cmakeBool "ENABLE_DRM" false)
      (lib.cmakeBool "ENABLE_DRM_AMDGPU" false)
      (lib.cmakeBool "ENABLE_GIO" false)
      (lib.cmakeBool "ENABLE_DCONF" false)
      (lib.cmakeBool "ENABLE_DBUS" false)
      (lib.cmakeBool "ENABLE_XFCONF" false)
      (lib.cmakeBool "ENABLE_SQLITE3" false)
      (lib.cmakeBool "ENABLE_RPM" false)
      (lib.cmakeBool "ENABLE_IMAGEMAGICK7" false)
      (lib.cmakeBool "ENABLE_IMAGEMAGICK6" false)
      (lib.cmakeBool "ENABLE_CHAFA" false)
      (lib.cmakeBool "ENABLE_EGL" false)
      (lib.cmakeBool "ENABLE_GLX" false)
      (lib.cmakeBool "ENABLE_OSMESA" false)
      (lib.cmakeBool "ENABLE_OPENCL" false)
      (lib.cmakeBool "ENABLE_PULSE" false)
      (lib.cmakeBool "ENABLE_DDCUTIL" false)
      (lib.cmakeBool "ENABLE_ELF" false)
      (lib.cmakeBool "ENABLE_LIBZFS" false)
      (lib.cmakeBool "ENABLE_LINUX_VIDEODEV2" false)
    ];
    postPatch = "";
    preConfigure = "";
    doInstallCheck = false;
    postInstall = ''
      rm -rf $out/share/bash-completion $out/share/fish $out/share/zsh $out/share/man
    '';
    disallowedReferences = [ final.python3 ];
  });

  # Cross-compiled Go in nixpkgs defaults to -linkmode=external even with CGO_ENABLED=0; forcing -linkmode=internal
  # emits a pure static ELF with no PT_INTERP or libc dependency while reusing the upstream go-modules derivation.
  tailscale-static = prev.tailscale.overrideAttrs (o: {
    outputs = [ "out" ];
    subPackages = [ "cmd/tailscaled" ];
    ldflags = (o.ldflags or [ ]) ++ [ "-linkmode=internal" ];
    postInstall = "ln -s tailscaled $out/bin/tailscale";
  });

  # Cross-compiled networkmanager leaves #!/bin/bash unpatched in nm-initrd-generator.sh
  # (causing systemd to log exit status 1 on every boot/daemon-reload on NixOS).
  networkmanager = prev.networkmanager.overrideAttrs (o: {
    postInstall = (o.postInstall or "") + ''
      if [ -f "$out/lib/systemd/system-generators/nm-initrd-generator.sh" ]; then
        substituteInPlace "$out/lib/systemd/system-generators/nm-initrd-generator.sh" \
          --replace-quiet "#!/bin/bash" "#!${final.bash}/bin/bash"
      fi
    '';
  });
}
