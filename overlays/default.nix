# All package changes against nixpkgs. Use the nixpkgs version (also when it is newer) unless there is
# a reason to change it, and write the reason next to the change.
{ agnos-kernel, nixpkgs-systemd257, nixpkgs-systemd258 }:
final: prev:
let
  lib = prev.lib;
  system = prev.stdenv.hostPlatform.system;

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
    nativeBuildInputs = lib.remove final.systemdLibs o.nativeBuildInputs ++ [ final.buildPackages.glib ];
    buildInputs = o.buildInputs ++ [ final.systemdLibs ];
    # 5.0.0 installs the D-Bus interface XML, by default to the interfaces_dir of dbus-1 (/etc)
    configureFlags = o.configureFlags ++ [ "--with-dbus-iface-xml=${placeholder "out"}/share/dbus-1/interfaces" ];
  });

  # cross: the dashboard (web assets, platform-independent) is built with the Node.js of the host platform, so a
  # cross build compiles Node.js for the target. Use the dashboard of the build platform (UPSTREAM.md)
  frp = if prev.stdenv.buildPlatform.canExecute prev.stdenv.hostPlatform then prev.frp else prev.frp.overrideAttrs {
    preBuild = ''
      cp -r ${final.buildPackages.frp.web.frpc} web/frpc/dist
      cp -r ${final.buildPackages.frp.web.frps} web/frps/dist
    '';
  };

  # arm-none-eabi-gcc for the panda firmware, built from source: the nixpkgs package is Arm's prebuilt toolchain.
  # The GCC and binutils of nixpkgs for arm-none-eabi (pkgsCross.arm-embedded, with newlib); newer than Arm's 15.3
  # and comma's 13.2.1. The firmware links with -nostdlib.
  gcc-arm-embedded = final.symlinkJoin {
    name = "arm-none-eabi-gcc-${final.pkgsCross.arm-embedded.buildPackages.gcc.version}";
    paths = with final.pkgsCross.arm-embedded.buildPackages; [ gcc binutils ];
    inherit (final.pkgsCross.arm-embedded.buildPackages.gcc) version;
    meta.mainProgram = "arm-none-eabi-gcc";
  };

  # Renode (the panda emulation, nix/panda-renode) with fixes for the STM32H7 panda firmware (UPSTREAM.md):
  # Cortex-M MSR/MRS keep the APSR GE bits (DSP extension, the CPU self-test checks them); a USB control read ends
  # at a short packet (USB/IP waited for wLength bytes); a SETUP packet drops the unread EP0 IN data of the earlier
  # control transfer; the OTG EP0 stays active after a core soft reset; the OTG
  # IN token interrupt ITTXFE (the panda writes its bulk IN packets on demand); the format arguments of a BDMA log
  # message (an exception stopped the emulation)
  renode = prev.renode.overrideAttrs (o: { patches = (o.patches or [ ]) ++ [ ./renode-fixes.patch ]; });

  # not in nixpkgs: openpilot's JSON library (comma-deps-json11, UPSTREAM.md)
  json11 = final.callPackage ../nix/json11.nix { };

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
      # openpilot requires Python 3.12 (pycapnp)
      lib.optionalAttrs (pyPrev.python.pythonVersion == "3.12") (
        # comma's native dependencies (comma-deps-* of uv.lock): built by Nix, with the modules of comma's wheels
        # (nix/comma-deps.nix). pyFinal.pkgs: the package set of this Python's platform
        import ../nix/comma-deps.nix { inherit lib; pkgs = pyFinal.pkgs; python = pyFinal; }
        # nanobind, pycapnp, inputs, libdatachannel-py: from source, with the versions of uv.lock
        // import ../nix/python { inherit lib pyFinal pyPrev; pkgs = pyFinal.pkgs; }
        // {
          # nixpkgs scons (setup hook, env.patch: uses the build PATH) as a module of this Python,
          # SConstruct imports numpy and the comma-deps modules
          scons = pyFinal.toPythonModule (final.scons.override { python3Packages = pyFinal; });
        }
      ))
  ];
}
