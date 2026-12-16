# NixOS in place of AGNOS (proof of concept). See GOAL.md for the plan and README.md for the comparison.
#
#   reference      the AGNOS release of the openpilot pin (agnos.json), unpacked: manifest, units, blobs
#   vendor         Qualcomm blobs from it, patched for the Nix glibc (device)
#   boot-img       boot.img: AGNOS kernel built by Nix, AGNOS command line, signed as agnos-builder does
#   nixos          NixOS system for a patchset (cross-compiled), system-img: its ext4 image for system_<slot>
# One set for each patchset: openpilotSrc is the patchset's tree, its agnos.json names the AGNOS release (the fork's
# own: forks do not share one). agnosManifest: another agnos.json in its place (patchset option).
# pkgsKvm: nixpkgs for aarch64-linux, the builder of the KVM variants of the VM tests (kvm.nix); the images in them
# stay cross-built
{ pkgs, pkgsDevice, pkgsKvm ? null, lib, nixpkgs, overlay, agnos-builder, agnos-kernel, openpilotSrc, opPackages, agnosManifest ? null }:
let
  reference = pkgs.callPackage ./reference.nix {
    manifestFile = if agnosManifest != null then agnosManifest else "${openpilotSrc}/openpilot/common/hardware/comma/agnos.json";
  };
  vendor = pkgsDevice.callPackage ./vendor.nix { inherit reference; };
  python = pkgsDevice.python312.withPackages opPackages.run;
  commaUserspace = pkgsDevice.callPackage ./comma-userspace.nix { inherit reference python; };
  boot-img = pkgs.callPackage ./boot-img.nix { kernel = pkgsDevice.agnosKernel; inherit agnos-builder; };
  # boot.img of the vamOS mainline kernel (agnos.kernel = "vamos"): built, not tested on a device
  vamos-boot-img = pkgs.callPackage ./boot-img.nix { kernel = pkgsDevice.vamosKernel; inherit agnos-builder; vamos = true; };

  # extra: more NixOS modules (tests)
  nixos = openpilot: nixosWith openpilot [ ];
  nixosWith = openpilot: extra: nixpkgs.lib.nixosSystem {
    modules = extra ++ [
      ./nixos.nix
      {
        nixpkgs.buildPlatform = pkgs.stdenv.hostPlatform.system;
        nixpkgs.hostPlatform = pkgsDevice.stdenv.hostPlatform.system;
        nixpkgs.overlays = [ overlay ];
        agnos = { inherit vendor commaUserspace python openpilot; };
      }
    ];
  };

  # ext4 image for system_a or system_b (11.6 GiB each; AGNOS makes a 2 GiB file system)
  system-img = system: pkgs.callPackage "${nixpkgs}/nixos/lib/make-ext4-fs.nix" {
    storePaths = [ system.config.system.build.toplevel ];
    volumeLabel = "system";
    # the kernel starts /sbin/init (no initrd, no init= from ABL), as /sbin/init -> /usr/comma/init in AGNOS
    populateImageCommands = ''
      mkdir -p ./files/sbin
      ln -s ${system.config.system.build.toplevel}/init ./files/sbin/init
    '';
  };

  # static comparison with AGNOS, Markdown (compare.py)
  compare = system: let
    cfg = system.config;
    toplevel = cfg.system.build.toplevel;
    args = pkgs.writeText "agnos-compare.json" (builtins.toJSON {
      inherit reference vendor;
      inherit toplevel;
      systemImg = system-img system;
      closureInfo = pkgs.closureInfo { rootPaths = [ toplevel ]; };
      agnosBoot = reference.boot;
      nixBoot = boot-img;
      inherit (cfg.agnos) python openpilot;
      # system_a and system_b in AGNOS gpt_main_0.img: LBA 8712-3045143, 4096 byte sectors
      partition = (3045143 - 8712 + 1) * 4096;
      kernelRev = agnos-kernel.rev;
      kernelCompiler = pkgsDevice.stdenv.cc.cc.name;
      unitNotes = {
        "apport.service" = "not used (Ubuntu crash reports)";
        "apport-autoreport.path" = "not used (Ubuntu crash reports)";
        "apport-autoreport.timer" = "not used (Ubuntu crash reports)";
        "apport-forward.socket" = "not used (Ubuntu crash reports)";
        "e2scrub_reap.service" = "not used (Ubuntu e2fsprogs)";
        "netfilter-persistent.service" = "**not ported**: AGNOS iptables rules (rules.v4/v6)";
        "wpa_supplicant.service" = "NetworkManager starts it";
        "getty@tty1.service" = "NixOS default getty";
      };
      settings = [
        [ "user comma, groups" "root video gpio adm gpu audio disk dialout systemd-journal netdev sudo" (lib.concatStringsSep " " cfg.users.users.comma.extraGroups) ]
        [ "sudo without password" "yes" (if cfg.security.sudo.wheelNeedsPassword then "no" else "yes (wheel)") ]
        [ "limits comma" "rtprio 100, nice -10" (lib.concatMapStringsSep ", " (l: "${l.item} ${toString l.value}") cfg.security.pam.loginLimits) ]
        [ "sysctl" "rp_filter 2, dirty_expire_centisecs 200, sched_boost 1" (lib.concatStringsSep ", " (lib.mapAttrsToList (k: v: "${k} ${toString v}") (lib.filterAttrs (k: _: lib.elem k [ "net.ipv4.conf.all.rp_filter" "vm.dirty_expire_centisecs" "kernel.sched_boost" ]) cfg.boot.kernel.sysctl))) ]
        [ "init" "/sbin/init -> /usr/comma/init (CPU and IRQ isolation, then systemd)" "/sbin/init -> NixOS stage 2, then systemd (the same placement as systemd settings: isolation.nix)" ]
        [ "systemd" "255 (Ubuntu 24.04)" "${cfg.systemd.package.version}" ]
        [ "root file system" "read-only, /var and /home from /usr/default (readonly_setup.sh)" "read-write ext4" ]
      ];
      unverified = [
        "**Boot.** systemd ${cfg.systemd.package.version} requires Linux 5.10 or newer (258 removed cgroup v1 and required 5.4). The AGNOS kernel is 4.9: this system needs systemd 257 or older, or a newer kernel (GOAL.md)."
        "ABL accepts the boot.img signature and finds /sbin/init (no init= or root= in the boot.img command line; ABL adds them)."
        "The Qualcomm blobs (autoPatchelf to the Nix glibc) work: GL through /run/opengl-driver, the modem and DSP daemons."
        "Firmware loading: the NixOS firmware path for the a630/IPA/ICP files, /lib/firmware -> /firmware/image for the modem partition."
        "comma's scripts (boot.sh, magic.py, modem.py, lte.sh, wifi.sh) with NixOS paths and the Nix Python."
        "agnos-apps (setup, reset, updater): prebuilt Ubuntu programs, not patched."
        "openpilot started from the Nix tree (here only in the image; comma.sh still starts /data/openpilot)."
        "The AGNOS iptables rules, apt and the read-only root are not ported."
      ];
    });
  in
    pkgs.runCommand "agnos-compare.md" { nativeBuildInputs = [ pkgs.python3 pkgs.android-tools ]; } ''
      python3 ${./compare.py} ${args} > $out
    '';

  # the image as an openpilot OS update (manifest.nix); baseUrl: where the .img.xz files are hosted
  manifest = { system, baseUrl }: pkgs.callPackage ./manifest.nix {
    inherit reference boot-img baseUrl;
    system-img = system-img system;
    inherit (system.config.agnos) version;
  };

  # openpilot's agnos.py installs the manifest to slot b of files in place of the partitions (manifest_check.py)
  manifest-check = m: let
    stock = lib.filter (p: !(lib.elem p.name [ "boot" "system" ])) reference.manifest;
  in pkgs.runCommand "agnos-manifest-check" {
    nativeBuildInputs = [ (pkgs.python3.withPackages (ps: [ ps.requests ])) ];
  } ''
    python3 ${./manifest_check.py} ${openpilotSrc}/openpilot/common/hardware/comma/agnos.py ${m} ${boot-img} \
      ${m.system-img} ${lib.concatMapStringsSep " " (p: "${p.name}=${reference.image p.name}") stock} | tee $out
  '';
  # EL3 firmware for the 4.9 VMs (vm.nix, stock-vm.nix, ab-vm.nix)
  tfa = pkgs.callPackage ./tfa.nix { };
  # the device image on the 4.9 kernel in QEMU (vm.nix)
  vmTestArgs = system: {
    kernel = system.config.boot.kernelPackages.kernel;
    systemImg = system-img system;
    inherit (system.config.agnos) version;
    systemdVersion = system.config.systemd.package.version;
    mainline = system.config.agnos.cgroupCpus;
  };
  vm-test = system: pkgs.callPackage ./vm.nix ({ inherit tfa; } // vmTestArgs system);
  # the KVM variants (accel = "kvm"): built on an aarch64-linux builder with the kvm feature, no TF-A
  # closureInfo and mkBinaryCache from the x86_64 set: they only read store paths (the remote builder does not take
  # the aarch64 ones, they prefer a local build)
  kvmArgs = { tfa = null; accel = "kvm"; inherit (pkgs) closureInfo mkBinaryCache; };
  abVmTestArgs = { system, osBranch, manifest, kernel }: {
    inherit reference kernel osBranch manifest;
    nixosCmdline = (vm-test system).cmdline;
    inherit ((vm-test system)) hardwareUnits checkDisk checkDrive;
    inherit (system.config.agnos) version;
    systemdVersion = system.config.systemd.package.version;
  };
in
{
  inherit vm-test;
  vm-test-kvm = system: pkgsKvm.callPackage ./vm.nix (vmTestArgs system // kvmArgs);
  ab-vm-test-kvm = args: pkgsKvm.callPackage ./ab-vm.nix (abVmTestArgs args // kvmArgs);
  # the image against AGNOS in KVM: boot, memory, CPU placement and use, latency (baseline.nix)
  baseline-kvm = system: pkgsKvm.callPackage ./baseline.nix {
    agnosKernel = pkgsDevice.agnosKernel;
    agnosSystemImg = reference.system;
    kernel = system.config.boot.kernelPackages.kernel;
    systemImg = system-img system;
    inherit (system.config.agnos) version;
    rtlat = pkgsDevice.pkgsStatic.runCommandCC "rtlat" { } "mkdir -p $out/bin && $CC -O2 -Wall -static -pthread -o $out/bin/rtlat ${./baseline/rtlat.c}";
  };
  stock-vm-test-kvm = { branch, kernel }: pkgsKvm.callPackage ./stock-vm.nix ({ inherit branch kernel; systemImg = reference.system; } // kvmArgs);
  # install method (2) in QEMU: openpilot's OS update flashes the image to slot b of stock AGNOS, then slot b
  # boots (ab-vm.nix). manifest: its URLs at the HTTP server of the guest; osBranch: a branch with that manifest.
  ab-vm-test = args: pkgs.callPackage ./ab-vm.nix ({ inherit tfa; } // abVmTestArgs args);
  # stock AGNOS (the reference system image) on the 4.9 kernel in QEMU, with a nix branch installed (stock-vm.nix)
  stock-vm-test = { branch, kernel }: pkgs.callPackage ./stock-vm.nix {
    inherit tfa branch kernel;
    systemImg = reference.system;
  };
  inherit reference vendor commaUserspace boot-img vamos-boot-img nixos nixosWith system-img compare manifest manifest-check tfa;
}
