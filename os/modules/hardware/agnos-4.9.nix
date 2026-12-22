# Downstream AGNOS Linux 4.9 hardware profile (comma four & comma 3X fallback slot).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
  npPkgs = cfg.pkgs;
  fwPkgs = cfg.firmwarePkgs;
in
{
  config = lib.mkIf (cfg.kernel == "agnos") {
    boot.kernelPackages = pkgs.linuxPackagesFor npPkgs.agnosKernel;

    # systemd 258 mounts cgroup2 with nsdelegate, which 4.9 does not have (EINVAL: "Failed to mount API filesystems",
    # PID 1 freezes); it uses a mount that is already there. AGNOS' init mounts it the same way.
    # The cpuset controller of 4.9 is not a cgroup2 controller, but it stays bound to the cgroup2 root while no v1
    # hierarchy has it: each move of a task to another cgroup (PID 1 to init.scope, a service to its cgroup) then
    # resets its CPU affinity to all CPUs (cpuset_attach, top_cpuset), and CPUAffinity= of system.conf is lost
    # (isolation.nix). A v1 hierarchy with only cpuset, without groups, unbinds it; AGNOS' /dev/cpusets does this too.
    boot.postBootCommands = lib.mkBefore ''
      mountpoint -q /sys/fs/cgroup || mount -n -t cgroup2 -o nosuid,nodev,noexec cgroup2 /sys/fs/cgroup
      mkdir -p /dev/cpusets && mount -n -t cgroup -o cpuset cpusets /dev/cpusets
    '';

    # Qualcomm scheduler setting (not in mainline kernels)
    boot.kernel.sysctl."kernel.sched_boost" = 1;

    system.activationScripts.agnosHardware49 = lib.stringAfter [ "agnosHardware" ] ''
      # AGNOS 4.9 mounts these partitions in boot.sh before systemd-tmpfiles-setup runs
      mkdir -p /data /persist /cache /firmware /dsp
      # Match stock AGNOS firmware layout on Linux 4.9:
      # pil-q6v5-mss opens 25+ modem.b* blobs inside a single open("/dev/subsys_modem") syscall; if
      # /lib/firmware is a symlink to /firmware/image, each blob traverses 4 symlinks and hits Linux 4.9's
      # MAXSYMLINKS (40 -> -ELOOP) on modem.b09/modem.b12, preventing the modem/Wi-Fi subsystem from booting.
      # Pointing firmware_class.path directly at /firmware/image (0 symlinks) and /lib/firmware at the
      # vendor firmware tree (a630, CAMERA_ICP, ipa_fws, wlan/qca_cld) matches stock AGNOS 1:1.
      if [ -e /sys/module/firmware_class/parameters/path ]; then
        echo -n "/firmware/image" > /sys/module/firmware_class/parameters/path
      fi
      mkdir -p /lib && ln -sfn ${fwPkgs.vendor}/lib/firmware /lib/firmware
    '';

    hardware.firmware = [ fwPkgs.vendor ];
    environment.systemPackages = [ fwPkgs.vendor.bin ];

    nixpilot.units = {
      boot = "local-fs.target";
      wifi = "multi-user.target";
      uevent-helper = "multi-user.target";
    };

    systemd.services.wifi.path = [
      pkgs.coreutils
      config.systemd.package
    ];
  };
}
