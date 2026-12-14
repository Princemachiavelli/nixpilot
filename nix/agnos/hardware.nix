# The comma device for system.nix: the AGNOS kernel and boot flow (ABL boots boot.img without initrd, the kernel
# mounts the system partition and starts /sbin/init), the Qualcomm blobs and the units that need the hardware.
{ config, lib, pkgs, ... }:
let
  cfg = config.agnos;
in
{
  options.agnos.vendor = lib.mkOption { type = lib.types.package; description = "Qualcomm blobs (vendor.nix)"; };
  options.agnos.version = lib.mkOption {
    type = lib.types.str;
    # changes with each part of the image, so that openpilot's updater flashes a new image (it compares /VERSION
    # with AGNOS_VERSION of the branch)
    default = "nixos-" + builtins.substring 0 12 (builtins.hashString "sha256" (lib.concatStringsSep " " (map toString [
      cfg.openpilot cfg.commaUserspace cfg.python cfg.vendor pkgs.agnosKernel config.system.nixos.version
    ])));
    description = "/VERSION: the AGNOS_VERSION (launch_env.sh) of a branch that installs this image (agnos-manifest)";
  };

  config = {
    nixpkgs.config.allowUnfreePredicate = p: lib.getName p == "agnos-vendor";

    # --- boot: ABL -> boot.img (kernel + dtb, no initrd) -> kernel mounts system_<slot> -> /sbin/init
    boot.kernelPackages = pkgs.linuxPackagesFor pkgs.agnosKernel;
    boot.initrd.enable = false;
    boot.loader.grub.enable = false;
    # /sbin/init is also in the image (agnos-system-img), the kernel needs it on the first boot
    boot.loader.initScript.enable = true;
    # The AGNOS kernel has the drivers built in, NixOS must not ask for modules it does not have
    boot.initrd.includeDefaultModules = false;
    boot.kernelModules = lib.mkForce [ ];
    # the kernel command line is in boot.img; the root partition comes from ABL
    fileSystems."/" = { device = "/dev/root"; fsType = "ext4"; };
    # /data, /persist, /cache, /firmware, /dsp: mounted by comma's boot.service (boot.sh), as in AGNOS

    # /usr/comma/init: CPU and IRQ isolation before systemd. Stage 2 runs this before it starts systemd.
    boot.postBootCommands = ''
      BACKGROUND=/dev/cpusets/background
      mkdir -p /dev/cpusets &&
      mount -n -t cgroup -o cpuset,cpu cpusets /dev/cpusets &&
      mkdir "$BACKGROUND" &&
      echo 0,1 > "$BACKGROUND/cpuset.cpus" &&
      echo 0 > "$BACKGROUND/cpuset.mems" &&
      echo 64 > "$BACKGROUND/cpu.shares" &&
      echo 0 > "$BACKGROUND/cpu.rt_runtime_us" &&
      chgrp comma /dev/cpusets/cgroup.procs &&
      chmod 664 /dev/cpusets/cgroup.procs &&
      echo $$ > "$BACKGROUND/cgroup.procs"
      echo 3 > /proc/irq/default_smp_affinity
      for irq in /proc/irq/*/smp_affinity; do echo 3 2> /dev/null > "$irq"; done
    '';
    # Qualcomm scheduler setting (not in mainline kernels)
    boot.kernel.sysctl."kernel.sched_boost" = 1;

    system.activationScripts.agnosHardware = lib.stringAfter [ "agnos" ] ''
      # openpilot checks these files for the hardware
      touch /AGNOS /TICI
      # openpilot's launch script and updater compare it with AGNOS_VERSION (HARDWARE.get_os_version)
      echo -n ${lib.escapeShellArg cfg.version} > /VERSION
      # firmware: the NixOS path (hardware.firmware) for the blobs, the kernel fallback /lib/firmware for
      # the modem partition (AGNOS: firmware_class.path=/firmware/image)
      mkdir -p /lib && ln -sfn /firmware/image /lib/firmware
    '';

    # --- Qualcomm userspace: GL/EGL for the UI, firmware
    hardware.graphics.enable = true;
    hardware.graphics.package = cfg.vendor;
    hardware.firmware = [ cfg.vendor ];

    # --- comma units that need the device
    agnos.units = {
      boot = "local-fs.target";
      agnos-debug = "multi-user.target";
      ultimate_provisioning = "multi-user.target";
      lte = "multi-user.target";
      modem = "multi-user.target";
      magic = "multi-user.target";
      wifi = "multi-user.target";
      power_monitor = "multi-user.target";
      power_drop_monitor = "multi-user.target";
      brightnessd = "multi-user.target";
      uevent-helper = "multi-user.target";
      adb-param-watcher = "multi-user.target";
    };
    systemd.paths.adb-param-watcher.wantedBy = [ "multi-user.target" ];

    # A/B slots: abctl (closed AGNOS program) for openpilot's OS update (agnos.py: --boot_slot, --set_active,
    # --set_unbootable) and the launch script (sudo abctl --set_success after a good boot)
    environment.systemPackages = [ (pkgs.runCommand "abctl" { } "mkdir -p $out/bin && ln -s ${cfg.vendor}/bin/abctl $out/bin/") ];

    system.disableInstallerTools = true;
  };
}
