# Type 1: aarch64 QEMU device VMs (TCG via TF-A on x86_64; KVM on an aarch64-linux builder).
#
#   boot          boots our NixOS system.img on AGNOS 4.9 or vamOS mainline kernel
#   stock-install boots stock AGNOS on 4.9 with UFS-like GPT disks and tests Method (1) nix-branch
#   ab-update     6-LUN UFS layout: stock AGNOS slot a -> agnos.py --swap -> ABL emulation -> NixOS slot b
#   baseline      (KVM only) compares boot time, RAM, CPU placement, idle CPU, and SCHED_FIFO latency vs AGNOS
{
  pkgs,
  pkgsDevice,
  npPkgsDevice,
  pkgsKvm,
  os,
}:
let
  # EL3 firmware for TCG 4.9 VMs (KVM handles SMC directly without EL3)
  tfa = pkgs.callPackage ./tfa.nix { };

  vmTestArgs = system: {
    kernel = system.config.boot.kernelPackages.kernel;
    systemImg = os.system-img system;
    inherit (system.config.nixpilot) version camera;
    kernelType = system.config.nixpilot.kernel;
    systemdVersion = system.config.systemd.package.version;
    mainline = system.config.nixpilot.cgroupCpus;
    nixosInit = system.config.nixpilot.kernel == "agnos-mainline";
  };

  bootTcgWith =
    args: system: pkgs.callPackage ./boot.nix ({ inherit tfa; } // vmTestArgs system // args);
  bootTcg = bootTcgWith { };

  # closureInfo and mkBinaryCache from the x86_64 set: they only read store paths (the remote arm64
  # builder does not take the aarch64 ones, they prefer a local build)
  kvmArgs = {
    tfa = null;
    accel = "kvm";
    inherit (pkgs) closureInfo mkBinaryCache;
  };

  abVmTestArgs =
    {
      system,
      osBranch,
      manifest,
      kernel,
    }:
    let
      boot = bootTcg system;
    in
    {
      inherit (os) reference;
      inherit
        kernel
        osBranch
        manifest
        ;
      nixosCmdline = boot.cmdline;
      inherit (boot) hardwareUnits checkDisk checkDrive;
      inherit (system.config.nixpilot) version;
      systemdVersion = system.config.systemd.package.version;
    };
  uiMockupArgs = system: {
    kernel = npPkgsDevice.agnosMainlineVmKernel;
    systemImg = os.system-img system;
    gitBranch =
      if system.config.nixpilot.profile != "base" then
        system.config.nixpilot.profile
      else
        pkgs.lib.removePrefix "openpilot-device-" (system.config.nixpilot.openpilot.name or "nixpilot-vm");
    inherit (system.config.nixpilot) version;
  };
in
{
  inherit tfa;

  tcg = {
    boot = bootTcg;
    # with androidboot.slot_suffix=_b, as ABL adds it for the other slot
    boot-slot-b = bootTcgWith { slot = "_b"; };
    uefi-boot =
      system:
      pkgs.callPackage ./uefi-boot.nix {
        inherit system;
        systemImgFor = os.system-img;
        uboot = pkgs.pkgsCross.aarch64-multiplatform.ubootQemuAarch64;
      };
    ui-mockup =
      system:
      pkgs.callPackage ./ui-mockup (
        uiMockupArgs system
        // {
          inherit tfa;
          accel = "tcg";
        }
      );
    stock-install =
      { branch, kernel }:
      pkgs.callPackage ./stock-install.nix {
        inherit tfa branch kernel;
        systemImg = os.reference.system;
      };
    ab-update = args: pkgs.callPackage ./ab-update.nix ({ inherit tfa; } // abVmTestArgs args);
  };

  kvm = {
    boot =
      system:
      pkgsKvm.callPackage ./boot.nix (
        vmTestArgs system
        // {
          tfa = null;
          accel = "kvm";
        }
      );
    ui-mockup =
      system:
      pkgsKvm.callPackage ./ui-mockup (
        uiMockupArgs system
        // {
          tfa = null;
          accel = "kvm";
        }
      );
    stock-install =
      { branch, kernel }:
      pkgsKvm.callPackage ./stock-install.nix (
        {
          inherit branch kernel;
          systemImg = os.reference.system;
        }
        // kvmArgs
      );
    ab-update = args: pkgsKvm.callPackage ./ab-update.nix (abVmTestArgs args // kvmArgs);
    baseline =
      system:
      pkgsKvm.callPackage ./baseline {
        inherit (npPkgsDevice) agnosKernel;
        agnosSystemImg = os.reference.system;
        kernel = system.config.boot.kernelPackages.kernel;
        systemImg = os.system-img system;
        inherit (system.config.nixpilot) version;
        rtlat = pkgsDevice.pkgsStatic.runCommandCC "rtlat" { } ''
          mkdir -p $out/bin
          $CC -O2 -Wall -static -pthread -o $out/bin/rtlat ${./baseline/rtlat.c}
        '';
      };
  };
}
