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
# nixpilot.cgroupCpus (the mainline kernels, cgroup2 with the cpuset controller): also AllowedCPUs=0,1 on
# system.slice, enforced by the kernel; sshd in app.slice too, which has all CPUs. On agnos-mainline,
# isolcpus=4,5,6,7 keeps unpinned threads off all four Kryo Gold cores (4: pandad/controls, 5: UI,
# 6: camerad/plannerd/radard, 7: modeld).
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
    "sshd@"
  ]
  ++ lib.optional (cfg.rustUi.enable or false) "nixpilot-ui";
  # Early-boot one-shot/hotplug units that sit on the critical path before openpilot UI starts.
  # Unthrottling them to Nice=0 / best-effort (and app.slice on mainline cgroup2) lets udev coldplug,
  # tmpfiles, module loading, and userborn use big Kryo Gold cores (4-5) while steady-state
  # background daemons remain strictly isolated in system.slice (AllowedCPUs=0,1, Nice=10, idle I/O).
  earlyBootUnits = [
    "systemd-udevd"
    "systemd-udev-trigger"
    "systemd-tmpfiles-setup"
    "systemd-tmpfiles-setup-dev"
    "systemd-tmpfiles-setup-dev-early"
    "systemd-modules-load"
    "systemd-sysctl"
    "userborn"
    "nixpilot-boot-gate"
    # local-fs.target waits for these through systemd-tmpfiles-setup-dev-early and userborn
    "kmod-static-nodes"
    "systemd-remount-fs"
  ];
  mkPriorityDropin =
    {
      unit,
      appSlice ? false,
    }:
    pkgs.writeTextDir "lib/systemd/system/${unit}.service.d/20-priority.conf" (
      ''
        [Service]
        Nice=0
        IOSchedulingClass=best-effort
        IOSchedulingPriority=4
      ''
      + lib.optionalString appSlice ''
        CPUAffinity=0-7
        Slice=app.slice
      ''
    );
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
        # On mainline (cfg.cgroupCpus), system.slice AllowedCPUs=0,1 isolates background daemons
        # post-boot so PID 1 can use big cores (0-5) during early boot; on AGNOS 4.9 (no cgroup2
        # cpuset), PID 1 inherits CPUAffinity=0-1 to emulate AGNOS's v1 background cpuset.
        CPUAffinity = lib.mkIf (!cfg.cgroupCpus) "0-1";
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
        (mkPriorityDropin {
          unit = "nixpilot-rtc-offset";
          appSlice = cfg.cgroupCpus;
        })
        (mkPriorityDropin { unit = "nixpilot-tetherd@"; })
        # All early units wait for its start. It stays on the background CPUs.
        (mkPriorityDropin { unit = "systemd-journald"; })
        (mkPriorityDropin {
          unit = "sshd@";
          appSlice = cfg.cgroupCpus;
        })
      ]
      ++ map (
        u:
        mkPriorityDropin {
          unit = u;
          appSlice = cfg.cgroupCpus;
        }
      ) earlyBootUnits;
      systemd.services = lib.genAttrs appUnits (_: {
        serviceConfig = {
          CPUAffinity = "0-7";
          Nice = 0;
          IOSchedulingClass = "best-effort";
          IOSchedulingPriority = 4;
          LimitMEMLOCK = "infinity";
        };
      });
    }
    (lib.mkIf cfg.cgroupCpus {
      systemd.slices.system.sliceConfig.AllowedCPUs = "0,1";
      systemd.slices.app = {
        description = "openpilot and the comma units of AGNOS' app group";
        unitConfig.DefaultDependencies = false;
      };
      systemd.services =
        (lib.genAttrs appUnits (_: {
          serviceConfig.Slice = "app.slice";
        }))
        // {
          # Constant-time RT IRQ & kernel-thread tuning on mainline SDM845:
          # - Promotes `spi0` pump kthread from FF 1 -> FF 56 (above pandad FF 55 and FF 50
          #   thermal/USB/modem IRQ threads) to eliminate SPI priority inversion.
          # - Promotes `drm_sched` / `msm` GPU kthreads (if present) to FF 54 (matching modeld).
          # - Separates Panda SPI (`880000.spi`) & camera (`camss`) IRQs onto CPU 1 while keeping
          #   UFS flash writeback (`ufshcd`) isolated on CPU 0.
          nixpilot-rt-irq = {
            description = "Tune RT priorities for Panda SPI, DRM GPU schedulers, and sensor IRQs";
            wantedBy = [ "multi-user.target" ];
            after = [
              "systemd-udevd.service"
              "local-fs.target"
            ];
            before = [ "comma.service" ];
            serviceConfig = {
              Type = "oneshot";
              RemainAfterExit = true;
              Slice = "app.slice";
              CPUAffinity = "0-7";
              Nice = 0;
              LimitRTPRIO = 100;
            };
            path = [
              pkgs.util-linux
              pkgs.procps
              pkgs.gawk
              pkgs.gnugrep
            ];
            script = ''
              set -u
              # 1. Promote spi0 pump kthread (default SCHED_FIFO 1) above pandad (55) & irq/* (50)
              for pid in $(pgrep -x spi0 2>/dev/null || true); do
                chrt -f -p 56 "$pid" 2>/dev/null || true
                taskset -pc 3 "$pid" 2>/dev/null || true
              done

              # 2. Promote drm_sched / msm GPU submit kthreads (if present) to match modeld (FF 54)
              for pid in $(pgrep -f '^(drm_sched|msm_gpu|gfx)' 2>/dev/null || true); do
                chrt -f -p 54 "$pid" 2>/dev/null || true
                taskset -pc 2-3 "$pid" 2>/dev/null || true
              done

              # 3. Isolate UFS flash IRQs on CPU 0; steer Panda SPI & CAMSS sensor IRQs to CPU 1
              if [ -r /proc/interrupts ]; then
                while read -r irq rest; do
                  irq="''${irq%:}"
                  case "$irq" in
                    *[!0-9]*|"") continue ;;
                  esac
                  aff="/proc/irq/$irq/smp_affinity_list"
                  [ -w "$aff" ] || continue
                  case "$rest" in
                    *ufshcd*)
                      echo 0 > "$aff" 2>/dev/null || true
                      ;;
                    *880000.spi*|*camss*)
                      echo 1 > "$aff" 2>/dev/null || true
                      ;;
                  esac
                done < /proc/interrupts
              fi
            '';
          };
        };
    })
  ];
}
