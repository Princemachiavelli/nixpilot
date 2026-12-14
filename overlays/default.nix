# All package changes against nixpkgs. Use the nixpkgs version (also when it is newer) unless there is
# a reason to change it, and write the reason next to the change.
{ agnos-kernel, nixpkgs-systemd257, nixpkgs-systemd258 }:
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
  olderSystemd = src: extraPatches: final.callPackage "${src}/pkgs/os-specific/linux/systemd" {
    stdenv = final.stdenv // {
      mkDerivation = f: final.stdenv.mkDerivation (fa: let a = if lib.isFunction f then f fa else f; in a // {
        separateDebugInfo = false;
        # the current kernel headers define EFSBADCRC and EFSCORRUPTED as aliases: the errno table of 257 sets the
        # entry twice (same value)
        env = (a.env or { }) // { NIX_CFLAGS_COMPILE = toString [ (a.env.NIX_CFLAGS_COMPILE or "") "-Wno-error=override-init" ]; };
        # the man pages of 257 do not build with the current lxml; the image has no documentation. The man output
        # stays (NixOS refers to it), empty.
        mesonFlags = map (f: if f == "-Dman=enabled" then "-Dman=disabled" else f) a.mesonFlags;
        # The user units that current NixOS lists (nixos/modules/system/boot/systemd/user.nix) and 257 does not have
        # (258 and newer; that list has no option to skip units): inert units with a false condition.
        postInstall = (a.postInstall or "") + ''
          mkdir -p $man/share/man
          user=$out/example/systemd/user
          mkdir -p $user/portable $user/sockets.target.wants
          # upstreamSystemWants of nixos/modules/system/boot/systemd.nix (no option to skip it)
          mkdir -p $out/example/systemd/system/factory-reset.target.wants
          for u in systemd-ask-password@.service systemd-ask-password.socket systemd-journalctl@.service \
              systemd-journalctl.socket dbus-org.freedesktop.import1.service systemd-importd.service \
              systemd-importd.socket machine.slice machines.target dbus-org.freedesktop.machine1.service \
              systemd-machined.service systemd-machined.socket systemd-nspawn@.service \
              dbus-org.freedesktop.portable1.service systemd-portabled.service systemd-storage-fs@.service \
              systemd-storage-fs.socket systemd-vmspawn@.service; do
            [ -e "$user/$u" ] || printf '[Unit]\nDescription=%s (not in systemd 257)\nConditionPathExists=/systemd-257-has-no-%s\n' "$u" "$u" > "$user/$u"
          done
        '';
        # current NixOS modules read more feature flags (withLogind, ...) from the package than 257 exports: the
        # flags of the current systemd package (the same defaults), then those of 257
        passthru = lib.filterAttrs (n: v: lib.hasPrefix "with" n && lib.isBool v) prev.systemd.passthru // (a.passthru or { });
      } // lib.optionalAttrs (extraPatches != [ ]) { patches = (a.patches or [ ]) ++ extraPatches; }
        # 258: no bash in the closure (a size rule of nixpkgs). The gnupg of current nixpkgs refers to bash; the
        # image has bash
        // lib.optionalAttrs (a ? disallowedRequisites) { disallowedRequisites = [ ]; });
    };
  };
in
{
  # An older systemd for the NixOS image on the AGNOS kernel (Linux 4.9): 258 needs Linux 5.4 (pidfd), 260 needs
  # 5.10 and has no code for older kernels (262 stops at boot on 4.9: no statx mount root). The package of an older
  # NixOS release (with its patches), built with current nixpkgs.
  # separateDebugInfo off: current stdenv needs __structuredAttrs with it and the reference limits (overrideAttrs
  # is too late, the check runs on the first evaluation); the image has no debug outputs.
  systemd257 = olderSystemd nixpkgs-systemd257 [ ];
  # 258 with the pidfd fallback of 257 (258 removed it: without pidfd_open, below Linux 5.4, every process
  # reference fails). Test: agnos-vm-test-systemd258-<patchset>.
  systemd258 = olderSystemd nixpkgs-systemd258 [ ./systemd258-pidfd-fallback.patch ];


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
  # Plus the devices of QEMU's virt machine (virtio-mmio disk, PL011 serial, PL031 clock), for the 4.9 VM test
  # (nix/agnos/vm.nix): one kernel for the device and the VM. These drivers bind only to their device tree nodes,
  # which the SDM845 device trees do not have.
  agnosKernel = (final.linuxManualConfig {
    version = "4.9.103-agnos";
    modDirVersion = "4.9.103";
    src = agnos-kernel;
    configfile = final.stdenv.mkDerivation {
      name = "agnos-kernel-config";
      src = agnos-kernel;
      depsBuildBuild = [ final.buildPackages.stdenv.cc ];
      nativeBuildInputs = with final.buildPackages; [ bison flex ];
      buildPhase = ''
        make ARCH=arm64 tici_defconfig
        # SCSI_VIRTIO: the disks of the stock AGNOS VM are sd* as UFS (boot.sh finds the partitions there)
        for o in VIRTIO VIRTIO_MMIO VIRTIO_BLK VIRTIO_CONSOLE SCSI_VIRTIO SERIAL_AMBA_PL011 SERIAL_AMBA_PL011_CONSOLE \
            RTC_DRV_PL031; do
          bash scripts/config --enable $o
        done
        make ARCH=arm64 olddefconfig
        for o in VIRTIO_MMIO VIRTIO_BLK SCSI_VIRTIO SERIAL_AMBA_PL011_CONSOLE ARM_GIC_V3 ARM_PSCI_FW; do
          grep -qx "CONFIG_$o=y" .config
        done
      '';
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
