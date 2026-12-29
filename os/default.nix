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
  npPkgsDevice,
  lib,
  nixpkgs,
  agnos-builder,
  agnos-builder-mainline,
  agnos-kernel,
  tribuchet,
  openpilotSrc,
  opPackages,
  agnosManifest ? null,
  osKernel ? "agnos",
  osCamera ? (import ./modules/compat.nix).${osKernel}.default,
  osDevice ? "mici",
  osMapd ? false,
  osMapdRegion ? null,
  osQcomBuilder ? false,
  nixpilotRev ? "unknown",
}:
let
  compat = import ./modules/compat.nix;
  reference = pkgs.callPackage ./agnos/reference.nix {
    manifestFile =
      if agnosManifest != null then
        agnosManifest
      else
        "${openpilotSrc.src or openpilotSrc}/openpilot/common/hardware/comma/agnos.json";
  };
  vendor = pkgsDevice.callPackage ./agnos/vendor.nix { inherit reference; };
  python = npPkgsDevice.python312.withPackages opPackages.run;
  commaUserspaceFor =
    {
      mainline ? false,
      splashImage ? null,
    }:
    pkgsDevice.callPackage ./agnos/comma-userspace.nix {
      inherit
        python
        mainline
        splashImage
        ;
      reference = if mainline then null else reference;
      agnos-builder-mainline = if mainline then agnos-builder-mainline else null;
    };
  commaUserspace = commaUserspaceFor { };

  # Kernel command lines (ABL adds the root partition of the active slot).
  cmdlineFor =
    {
      kernelType,
      device ? "mici",
      quietBoot ? false,
    }:
    let
      fbRotate = if device == "mici" then "3" else "1";
      # Explicit console/ttyMSM0 dimensions and TERM=dumb skip systemd 262's blocking ANSI
      # serial probes on unattached UART (terminal_fix_size 666ms + query_term_for_tty 333ms).
      ttySizeArgs = "systemd.tty.term.console=dumb systemd.tty.term.ttyMSM0=dumb systemd.tty.rows.console=24 systemd.tty.columns.console=80 systemd.tty.rows.ttyMSM0=24 systemd.tty.columns.ttyMSM0=80";
      mainlineConsole =
        if quietBoot then
          "console=ttyMSM0,115200n8 quiet loglevel=3 panic=5 systemd.show_status=false ${ttySizeArgs}"
        else
          "console=tty0 console=ttyMSM0,115200n8 fbcon=rotate:${fbRotate} fbcon=font:SUN12x22 loglevel=6 panic=5 systemd.show_status=true ${ttySizeArgs}";
    in
    {
      agnos = ''console=ttyMSM0,115200n8 isolcpus=6,7 irqaffinity=0-1 quiet loglevel=3 earlycon=msm_geni_serial,0xA84000 androidboot.hardware=qcom androidboot.console=ttyMSM0 ehci-hcd.park=3 lpm_levels.sleep_disabled=1 service_locator.enable=1 androidboot.selinux=permissive firmware_class.path=/firmware/image net.ifnames=0 dyndbg=""'';
      vamos =
        "console=ttyMSM0,115200n8 isolcpus=6,7 irqaffinity=0-1"
        + lib.optionalString quietBoot " quiet loglevel=3"
        + " earlycon=msm_geni_serial,0xA84000 androidboot.hardware=qcom androidboot.console=ttyMSM0 ehci-hcd.park=3 lpm_levels.sleep_disabled=1 service_locator.enable=1 androidboot.selinux=permissive net.ifnames=0";
      # From commaai/agnos-builder#779 build_kernel.sh plus irqaffinity=0-1 for isolation.nix
      # and driver_async_probe=* for parallel platform/USB/UFS probing (ABL passes rootwait).
      # isolcpus=4,5,6,7 isolates all four Kryo Gold cores from the kernel CFS load balancer so
      # unpinned threads never leak onto controls (4), UI (5), camerad/plannerd (6), or modeld (7).
      # nohz_full=4-7 rcu_nocbs=4-7 suppress periodic timer ticks & offload RCU callbacks off Gold cores.
      # (module blacklists live in /etc/modprobe.d via boot.blacklistedKernelModules to avoid KERN_ERR logs).
      agnos-mainline = "${mainlineConsole} driver_async_probe=* isolcpus=4,5,6,7 nohz_full=4-7 rcu_nocbs=4-7 irqaffinity=0-1 firmware_class.path=/firmware/image net.ifnames=0";
    }
    .${kernelType};

  bootImgForSpec =
    {
      kernel,
      kernelType,
      device ? "mici",
      quietBoot ? false,
      enableDsp ? false,
    }:
    assert lib.assertMsg (lib.elem device
      compat.${kernelType}.devices
    ) "device \"${device}\" is not supported by kernel \"${kernelType}\"";
    let
      spec =
        {
          agnos = {
            name = "agnos-boot.img";
            kernelFormat = "image-dtb";
            dtbs = [ ];
          };
          vamos = {
            name = "vamos-${device}-boot.img";
            kernelFormat = "gzip";
            dtbs = [ "qcom/sdm845-comma-${device}.dtb" ];
          };
          agnos-mainline = {
            name = "agnos-mainline-${device}-boot.img";
            kernelFormat = "uncompressed-img";
            dtbs = [ "qcom/sdm845-comma-${device}.dtb" ];
          };
        }
        .${kernelType};
    in
    pkgs.callPackage ./image/boot-img.nix (
      spec
      // {
        inherit kernel agnos-builder;
        enableCdsp = enableDsp && kernelType != "agnos";
        cmdline = cmdlineFor {
          inherit
            kernelType
            device
            quietBoot
            ;
        };
      }
    );

  boot-img = bootImgForSpec {
    kernel = npPkgsDevice.agnosKernel;
    kernelType = "agnos";
  };
  vamos-boot-img = bootImgForSpec {
    kernel = npPkgsDevice.vamosKernel;
    kernelType = "vamos";
    device = osDevice;
  };
  agnos-mainline-boot-img = bootImgForSpec {
    kernel = npPkgsDevice.agnosMainlineKernel;
    kernelType = "agnos-mainline";
    device = "mici";
  };

  bootImgFor =
    system:
    bootImgForSpec {
      kernel = system.config.boot.kernelPackages.kernel;
      kernelType = system.config.nixpilot.kernel;
      device = system.config.nixpilot.device;
      quietBoot = system.config.nixpilot.quietBoot;
      enableDsp = system.config.nixpilot.dsp.enable;
    };

  # extra: additional NixOS modules (e.g. OS-matrix overrides)
  nixosWith =
    openpilot: extra:
    nixpkgs.lib.nixosSystem {
      modules = [
        tribuchet.nixosModules.default
        ./modules/device.nix
        (
          { config, ... }:
          {
            nixpkgs.buildPlatform = pkgs.stdenv.hostPlatform.system;
            nixpkgs.hostPlatform = pkgsDevice.stdenv.hostPlatform.system;
            nixpilot = {
              basePkgs = lib.mkDefault npPkgsDevice;
              inherit
                python
                openpilot
                nixpilotRev
                ;
              agnosBuilderMainline = agnos-builder-mainline;
              vendor = lib.mkIf (config.nixpilot.kernel != "agnos-mainline") vendor;
              commaUserspace = lib.mkDefault (commaUserspaceFor {
                mainline = config.nixpilot.kernel == "agnos-mainline";
                inherit (config.nixpilot) splashImage;
              });
              kernel = lib.mkDefault osKernel;
              # Only apply the patchset's camera default when the kernel wasn't overridden by an extra module
              # (so e.g. os-matrix overriding nixpilot.kernel falls back to compat.<kernel>.default).
              camera = lib.mkIf (config.nixpilot.kernel == osKernel) (lib.mkDefault osCamera);
              device = lib.mkDefault osDevice;
              bootImg = lib.mkDefault (
                if lib.elem config.nixpilot.device compat.${config.nixpilot.kernel}.devices then
                  bootImgForSpec {
                    kernel = config.boot.kernelPackages.kernel;
                    kernelType = config.nixpilot.kernel;
                    device = config.nixpilot.device;
                    quietBoot = config.nixpilot.quietBoot;
                    enableDsp = config.nixpilot.dsp.enable;
                  }
                else
                  null
              );
              mapd = {
                enable = lib.mkDefault osMapd;
                region = lib.mkDefault osMapdRegion;
              };
              qcomBuilder = {
                enable = lib.mkDefault osQcomBuilder;
                package = lib.mkDefault tribuchet.packages.aarch64-linux.default;
              };
            };
          }
        )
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
      ''
      # the first boot: nixpilot-root-files.service runs beside udev, which can load drivers with firmware
      + lib.optionalString (system.config.nixpilot.init == "nixos-init") ''
        mkdir ./files/lib
        ln -s ${system.config.nixpilot.firmwarePkgs.mainlineFirmware}/lib/firmware ./files/lib/firmware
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
          vendorBin = vendor.bin;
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
            "The AGNOS iptables rules (`netfilter-persistent`), `apt`, and the read-only root overlay are intentionally not ported (NixOS manages packages via `/nix/store` and runs a read-write ext4 root)."
            "comma 3X (`tizi`) hardware bring-up on mainline kernels (`agnos-mainline` currently targets comma four `mici` only)."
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
    agnos-mainline-boot-img
    bootImgForSpec
    bootImgFor
    nixos
    nixosWith
    system-img
    compare
    manifest
    manifest-check
    ;
}
