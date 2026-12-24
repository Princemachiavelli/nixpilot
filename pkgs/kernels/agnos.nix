# Downstream AGNOS kernel (Linux 4.9 with Qualcomm SDM845 drivers) and its uapi headers.
{ agnos-kernel }:
final: prev:
let
  inherit (prev) lib;
in
{
  # uapi headers of the AGNOS kernel (Qualcomm camera, video and ION interfaces) for the device build.
  # Linux 4.9 has no `make headers` target (5.3+), use headers_install.
  agnosKernelHeaders =
    (final.makeLinuxHeaders {
      version = "4.9-agnos";
      src = agnos-kernel;
    }).overrideAttrs
      {
        buildPhase = ''
          make mrproper "''${makeFlags[@]}"
          make headers_install INSTALL_HDR_PATH=$PWD/usr "''${makeFlags[@]}"
        '';
      };

  # The AGNOS kernel (Linux 4.9 with the Qualcomm SDM845 drivers), tici_defconfig as in agnos-builder
  # build_kernel.sh. Same source as agnosKernelHeaders. Also builds Image-dtb (Image with the appended
  # device trees), which goes into the Android boot image for ABL.
  # Plus the devices of QEMU's virt machine (virtio-mmio disk, PL011 serial, PL031 clock), for the 4.9 VM test
  # (tests/device-vm/boot.nix): one kernel for the device and the VM. These drivers bind only to their device tree
  # nodes, which the SDM845 device trees do not have.
  agnosKernel =
    (final.linuxManualConfig {
      version = "4.9.103-agnos";
      modDirVersion = "4.9.103";
      src = agnos-kernel;
      configfile = final.stdenv.mkDerivation {
        name = "agnos-kernel-config";
        strictDeps = true;
        src = agnos-kernel;
        depsBuildBuild = [ final.buildPackages.stdenv.cc ];
        nativeBuildInputs = with final.buildPackages; [
          bison
          flex
        ];
        buildPhase = ''
          make ARCH=arm64 tici_defconfig
          # SCSI_VIRTIO: the disks of the stock AGNOS VM are sd* as UFS (boot.sh finds the partitions there)
          # HW_RANDOM_VIRTIO: 4.9 has no other entropy source in the VM, the random pool is never ready and
          # getrandom() blocks (systemd 258's resolved did not start)
          for o in VIRTIO VIRTIO_MMIO VIRTIO_BLK VIRTIO_CONSOLE SCSI_VIRTIO SERIAL_AMBA_PL011 SERIAL_AMBA_PL011_CONSOLE \
              RTC_DRV_PL031 HW_RANDOM_VIRTIO; do
            bash scripts/config --enable $o
          done
          make ARCH=arm64 olddefconfig
          for o in VIRTIO_MMIO VIRTIO_BLK SCSI_VIRTIO SERIAL_AMBA_PL011_CONSOLE ARM_GIC_V3 ARM_PSCI_FW HW_RANDOM_VIRTIO; do
            grep -qx "CONFIG_$o=y" .config
          done
        '';
        installPhase = "cp .config $out";
      };
      # Explicit config avoids IFD on configfile (same options nixpkgs generic.nix passes to build.nix)
      config = {
        CONFIG_MODULES = "y";
        CONFIG_FW_LOADER = "y";
        CONFIG_RUST = "n";
      };
    }).overrideAttrs
      (old: {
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
        env = (old.env or { }) // {
          KCFLAGS = "-w";
        };
        # before the install phase cleans the build tree
        preInstall = (old.preInstall or "") + ''
          mkdir -p $out
          cp $buildRoot/arch/arm64/boot/Image-dtb $out/
        '';
        # nixpkgs joins the per-module certificates of its newer module signing (kmodigest), 4.9 makes none;
        # also drop the /lib/modules/4.9.103/{source,build} symlinks that drag -dev + host gcc (~860 MiB) into device closures.
        postInstall =
          let
            patched =
              lib.replaceStrings
                [
                  "cat > modules.cer\n"
                  "xargs -d'\\n' rm\n"
                ]
                [
                  "cat > /dev/null || true\n"
                  "xargs -d'\\n' rm -f\n"
                ]
                old.postInstall;
          in
          assert lib.assertMsg
            (
              lib.hasInfix "cat > modules.cer\n" old.postInstall
              && lib.hasInfix "xargs -d'\\n' rm\n" old.postInstall
              && patched != old.postInstall
            )
            "pkgs/kernels/agnos.nix: nixpkgs kernel postInstall drifted; expected kmodigest certificate lines not found";
          patched
          + ''
            rm -f $modules/lib/modules/*/source $modules/lib/modules/*/build
          '';
      });
}
