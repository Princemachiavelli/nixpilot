# /usr/comma/init of AGNOS: CPU and IRQ isolation before systemd. Stage 2 runs boot.postBootCommands before it
# starts systemd. The order is the one of AGNOS: cgroup2 on /sys/fs/cgroup first, or systemd sees the v1 hierarchy
# in use and falls back to hybrid mode. On 4.9, systemd uses v2 only for memory; the CPU policy is the separate
# v1 cpuset hierarchy on /dev/cpusets.
# PID 1, not $$: stage 2 runs these commands in a child shell; PID 1 is stage 2, which then execs systemd (AGNOS:
# init moves itself, then execs systemd). Everything that systemd starts inherits the background group.
{ lib, ... }:
{
  boot.postBootCommands = lib.mkBefore ''
    mountpoint -q /sys/fs/cgroup || mount -n -t cgroup2 -o nosuid,nodev,noexec cgroup2 /sys/fs/cgroup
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
    echo 1 > "$BACKGROUND/cgroup.procs"
    echo 3 > /proc/irq/default_smp_affinity
    for irq in /proc/irq/*/smp_affinity; do echo 3 2> /dev/null > "$irq"; done
    ionice -c idle -p 1
  '';
}
