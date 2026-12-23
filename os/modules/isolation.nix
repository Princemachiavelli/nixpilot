# The CPU and I/O placement of AGNOS (/usr/comma/init, /usr/comma/run_in_app_group.sh), as systemd settings.
#
# AGNOS: init puts PID 1 into a v1 cpuset "background" (CPUs 0,1, cpu.shares 64, no RT budget), sends all IRQs to
# CPUs 0,1 and sets idle I/O, then execs systemd: every service inherits this. The app units (comma, magic, boot,
# adbd) and SSH sessions (pam_exec) start through run_in_app_group.sh, which moves them to the root cpuset (all
# CPUs) with best-effort I/O 4. openpilot's processes then pin themselves (config_realtime_process: cores 3, 4, 6, 7,
# SCHED_FIFO; comma.service has LimitRTPRIO=100). The kernel command line has isolcpus=6,7 (boot-img.nix).
#
# Here: systemd 258 and newer support only cgroup2, and on 4.9 cgroup2 has no cpuset or cpu controller. So the
# policy uses process attributes, which work on both kernels:
#   background cpuset 0,1        CPUAffinity=0-1 of the manager (PID 1; every service inherits it)
#   cpu.shares 64                Nice=10 for every service (drop-in service.d/10-agnos-background.conf)
#   no RT budget                 DefaultLimitRTPRIO=0
#   idle I/O                     IOSchedulingClass=idle for every service (same drop-in)
#   IRQs on CPUs 0,1             irqaffinity=0-1 on the kernel command line (boot-img.nix)
#   run_in_app_group.sh          the app units: CPUAffinity=0-7, Nice=0, best-effort I/O 4 (comma-userspace.nix
#                                removes the wrapper from their ExecStart); sshd too, its sessions inherit it
# The unit drop-ins (overrides.conf) sort after 10-agnos-background.conf, so the app settings win.
# Differences: a service can widen its own affinity (a cpuset prevents that; no comma service does); the sshd
# daemon has the app placement, in AGNOS only its sessions.
#
# The app units of AGNOS have Slice=app.slice already (only a cgroup there, on 4.9 no CPU controller).
# nixpilot.cgroupCpus (the vamOS mainline kernel, cgroup2 with the cpuset controller): also AllowedCPUs=0,1 on
# system.slice, enforced by the kernel; sshd in app.slice too, which has all CPUs.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
  appUnits = [
    "comma"
    "magic"
    "boot"
    "adbd"
    "sshd"
  ];
in
{
  options.nixpilot.cgroupCpus = lib.mkOption {
    type = lib.types.bool;
    default = false;
    description = "the kernel has the cgroup2 cpuset controller (mainline): enforce the background CPUs with system.slice";
  };

  config = lib.mkMerge [
    {
      systemd.settings.Manager = {
        CPUAffinity = "0-1";
        DefaultLimitRTPRIO = 0;
      };
      systemd.packages = [
        (pkgs.writeTextDir "lib/systemd/system/service.d/10-agnos-background.conf" ''
          # AGNOS' background group (isolation.nix): the app units override it
          [Service]
          Nice=10
          IOSchedulingClass=idle
        '')
        # Per-unit drop-ins sort after service.d/10-agnos-background.conf for NixOS-generated
        # units that sit on the early-boot critical path or answer interactive UI socket calls.
        (pkgs.writeTextDir "lib/systemd/system/nixpilot-rtc-offset.service.d/20-priority.conf" ''
          [Service]
          Nice=0
          IOSchedulingClass=best-effort
          IOSchedulingPriority=4
        '')
        (pkgs.writeTextDir "lib/systemd/system/nixpilot-tetherd@.service.d/20-priority.conf" ''
          [Service]
          Nice=0
          IOSchedulingClass=best-effort
          IOSchedulingPriority=4
        '')
      ];
      systemd.services = lib.genAttrs appUnits (_: {
        serviceConfig = {
          CPUAffinity = "0-7";
          Nice = 0;
          IOSchedulingClass = "best-effort";
          IOSchedulingPriority = 4;
        };
      });
    }
    (lib.mkIf cfg.cgroupCpus {
      systemd.slices.system.sliceConfig.AllowedCPUs = "0,1";
      systemd.slices.app.description = "openpilot and the comma units of AGNOS' app group";
      systemd.services = lib.genAttrs appUnits (_: {
        serviceConfig.Slice = "app.slice";
      });
    })
  ];
}
