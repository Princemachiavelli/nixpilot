# Native NixOS in place of AGNOS for a comma device (GOAL.md).
#
#   reference       the AGNOS release of the patchset (agnos.json), unpacked: manifest, units, blobs
#   vendor          Qualcomm blobs from it, patched for the Nix glibc (device)
#   commaUserspace  comma's scripts and systemd units, patched for NixOS paths
#   boot-img        Android boot.img for the AGNOS 4.9 kernel, signed with vble-qti.key
#   vamos-boot-img  Android boot.img for the vamOS mainline kernel
#   nixos           NixOS system for a patchset (cross-compiled) matching its kernel & camera
#   system-img      ext4 system partition image for system_<slot>
#   manifest        OTA update manifest (agnos.json + sparse .img.xz files)
#   manifest-check  verifies openpilot's agnos.py installs the manifest cleanly to slot b
#   compare         Markdown comparison report against stock AGNOS
#
# One set for each patchset: openpilotSrc is the patchset's tree whose agnos.json selects the stock
# AGNOS release (forks may ship their own). agnosManifest overrides that file if non-null.
{
  pkgs,
  pkgsDevice,
  lib,
  nixpkgs,
  overlay,
  agnos-builder,
  agnos-kernel,
  openpilotSrc,
  opPackages,
  agnosManifest ? null,
  osKernel ? "agnos",
  osCamera ? "none",
  osMapd ? false,
  osMapdRegion ? "southern-california",
  nixpilotRev ? "unknown",
}:
let
  reference = pkgs.callPackage ./agnos/reference.nix {
    manifestFile =
      if agnosManifest != null then
        agnosManifest
      else
        "${openpilotSrc.src or openpilotSrc}/openpilot/common/hardware/comma/agnos.json";
  };
  vendor = pkgsDevice.callPackage ./agnos/vendor.nix { inherit reference; };
  python = pkgsDevice.python312.withPackages opPackages.run;
  commaUserspace = pkgsDevice.callPackage ./agnos/comma-userspace.nix { inherit reference python; };

  bootImgForKernel =
    {
      kernel,
      vamos ? false,
    }:
    pkgs.callPackage ./image/boot-img.nix {
      inherit kernel agnos-builder vamos;
    };

  boot-img = bootImgForKernel { kernel = pkgsDevice.agnosKernel; };
  vamos-boot-img = bootImgForKernel {
    kernel = pkgsDevice.vamosKernel;
    vamos = true;
  };

  bootImgFor =
    system:
    if system.config.nixpilot.kernel == "vamos" then
      bootImgForKernel {
        kernel = system.config.boot.kernelPackages.kernel;
        vamos = true;
      }
    else
      boot-img;

  # extra: additional NixOS modules (e.g. OS-matrix overrides)
  nixosWith =
    openpilot: extra:
    nixpkgs.lib.nixosSystem {
      modules = [
        ./modules/device.nix
        {
          nixpkgs.buildPlatform = pkgs.stdenv.hostPlatform.system;
          nixpkgs.hostPlatform = pkgsDevice.stdenv.hostPlatform.system;
          nixpkgs.overlays = [ overlay ];
          nixpilot = {
            inherit
              vendor
              commaUserspace
              python
              openpilot
              nixpilotRev
              ;
            kernel = lib.mkDefault osKernel;
            camera = lib.mkDefault osCamera;
            mapd = {
              enable = lib.mkDefault osMapd;
              region = lib.mkDefault osMapdRegion;
            };
          };
        }
      ]
      ++ extra;
    };

  nixos = openpilot: nixosWith openpilot [ ];

  # ext4 image for system_a or system_b (11.6 GiB each; AGNOS makes a 2 GiB file system)
  system-img =
    system:
    pkgs.callPackage "${nixpkgs}/nixos/lib/make-ext4-fs.nix" {
      storePaths = [ system.config.system.build.toplevel ];
      volumeLabel = "system";
      # the kernel starts /sbin/init (no initrd, no init= from ABL), as /sbin/init -> /usr/comma/init in AGNOS
      populateImageCommands = ''
        mkdir -p ./files/sbin
        ln -s ${system.config.system.build.toplevel}/init ./files/sbin/init
      '';
    };

  # static comparison with stock AGNOS, Markdown (os/agnos/compare.py)
  compare =
    system:
    let
      cfg = system.config;
      toplevel = cfg.system.build.toplevel;
      args = pkgs.writeText "os-compare.json" (
        builtins.toJSON {
          inherit reference vendor toplevel;
          systemImg = system-img system;
          closureInfo = pkgs.closureInfo { rootPaths = [ toplevel ]; };
          agnosBoot = reference.boot;
          nixBoot = bootImgFor system;
          inherit (cfg.nixpilot) python openpilot;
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
            [
              "user comma, groups"
              "root video gpio adm gpu audio disk dialout systemd-journal netdev sudo"
              (lib.concatStringsSep " " cfg.users.users.comma.extraGroups)
            ]
            [
              "sudo without password"
              "yes"
              (if cfg.security.sudo.wheelNeedsPassword then "no" else "yes (wheel)")
            ]
            [
              "limits comma"
              "rtprio 100, nice -10"
              (lib.concatMapStringsSep ", " (l: "${l.item} ${toString l.value}") cfg.security.pam.loginLimits)
            ]
            [
              "sysctl"
              "rp_filter 2, dirty_expire_centisecs 200, sched_boost 1"
              (lib.concatStringsSep ", " (
                lib.mapAttrsToList (k: v: "${k} ${toString v}") (
                  lib.filterAttrs (
                    k: _:
                    lib.elem k [
                      "net.ipv4.conf.all.rp_filter"
                      "vm.dirty_expire_centisecs"
                      "kernel.sched_boost"
                    ]
                  ) cfg.boot.kernel.sysctl
                )
              ))
            ]
            [
              "init"
              "/sbin/init -> /usr/comma/init (CPU and IRQ isolation, then systemd)"
              "/sbin/init -> NixOS stage 2, then systemd (the same placement as systemd settings: isolation.nix)"
            ]
            [
              "systemd"
              "255 (Ubuntu 24.04)"
              "${cfg.systemd.package.version}"
            ]
            [
              "root file system"
              "read-only, /var and /home from /usr/default (readonly_setup.sh)"
              "read-write ext4"
            ]
          ];
          unverified = [
            "**Boot.** systemd ${cfg.systemd.package.version} requires Linux 5.10 or newer (258 removed cgroup v1 and required 5.4). The AGNOS kernel is 4.9: this system needs systemd 257 or older, patched 258, or a newer kernel (GOAL.md)."
            "ABL accepts the boot.img signature and finds /sbin/init (no init= or root= in the boot.img command line; ABL adds them)."
            "The Qualcomm blobs (autoPatchelf to the Nix glibc) work: GL through /run/opengl-driver, the modem and DSP daemons."
            "Firmware loading: the NixOS firmware path for the a630/IPA/ICP files, /lib/firmware -> /firmware/image for the modem partition."
            "comma's scripts (boot.sh, magic.py, modem.py, lte.sh, wifi.sh) with NixOS paths and the Nix Python."
            "agnos-apps (setup, reset, updater): prebuilt Ubuntu programs, not patched."
            "openpilot started from the Nix tree (here only in the image; comma.sh still starts /data/openpilot)."
            "The AGNOS iptables rules, apt and the read-only root are not ported."
          ];
        }
      );
    in
    pkgs.runCommand "os-compare.md"
      {
        nativeBuildInputs = [
          pkgs.python3
          pkgs.android-tools
        ];
      }
      ''
        python3 ${./agnos/compare.py} ${args} > $out
      '';

  # the image as an openpilot OS update (os/image/manifest.nix); baseUrl: where the .img.xz files are hosted
  manifest =
    { system, baseUrl }:
    pkgs.callPackage ./image/manifest.nix {
      inherit reference baseUrl;
      boot-img = bootImgFor system;
      system-img = system-img system;
      inherit (system.config.nixpilot) version;
    };

  # openpilot's agnos.py installs the manifest to slot b of files in place of the partitions (manifest_check.py)
  manifest-check =
    m:
    let
      stock = lib.filter (
        p:
        !(lib.elem p.name [
          "boot"
          "system"
        ])
      ) reference.manifest;
    in
    pkgs.runCommand "os-manifest-check"
      {
        nativeBuildInputs = [ (pkgs.python3.withPackages (ps: [ ps.requests ])) ];
      }
      ''
        python3 ${./image/manifest_check.py} ${openpilotSrc}/openpilot/common/hardware/comma/agnos.py ${m} ${m.boot-img} \
          ${m.system-img} ${
            lib.concatMapStringsSep " " (p: "${p.name}=${reference.image p.name}") stock
          } | tee $out
      '';
in
{
  inherit
    reference
    vendor
    commaUserspace
    boot-img
    vamos-boot-img
    bootImgFor
    nixos
    nixosWith
    system-img
    compare
    manifest
    manifest-check
    ;
}
