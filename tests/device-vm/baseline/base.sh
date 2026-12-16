#!/usr/bin/env bash
# The measurements of the baseline test (baseline/default.nix) in the booted image, AGNOS or NixOS: the same script.
# It runs as a transient service after the boot (systemd.run= starts it); "nixpilot-base: KEY VALUES" lines go to the
# kernel log, compare.py compares the two images.
T=/run/base
# AGNOS lowers the console log level (stock-install.nix): show these lines (level 3) on the serial console
dmesg -n 8
say() { echo "<3>nixpilot-base: $*" >/dev/kmsg; }
lines() { while IFS= read -r l; do say "$1 $l"; done; }
exec 2> >(lines err)

# AGNOS: the background cpuset of /usr/comma/init
if [ -d /dev/cpusets/background ]; then image=agnos; else image=nixos; fi
say image "$image" kernel "$(uname -r)" "$(systemctl --version | head -1)"
# a command with the placement of the app units (openpilot): AGNOS run_in_app_group.sh, NixOS the settings of
# the app units (isolation.nix)
app() {
  if [ "$image" = agnos ]; then
    /usr/comma/run_in_app_group.sh "$@"
  else
    systemd-run -q --wait -P -E PATH --slice=app.slice -p CPUAffinity=0-7 -p Nice=0 -p IOSchedulingClass=best-effort \
      -p IOSchedulingPriority=4 -p LimitRTPRIO=100 -p LimitMEMLOCK=infinity "$@"
  fi
}
# processes without the kernel threads (kthreadd, PID 2, and its children)
user_pids() {
  for d in /proc/[0-9]*; do
    p=${d#/proc/}
    s=$(cat "$d"/stat 2>/dev/null) || continue
    # shellcheck disable=SC2086
    set -- ${s##*) }
    [ "$p" = 2 ] || [ "$2" = 2 ] && continue
    echo "$p"
  done
}
# PID, CPU ticks (user + system) and name of each process, kernel threads too
ticks() {
  for d in /proc/[0-9]*; do
    s=$(cat "$d"/stat 2>/dev/null) || continue
    c=${s#*(}
    c=${c%%) *}
    # shellcheck disable=SC2086
    set -- ${s##*) }
    echo "${d#/proc/} $((${12} + ${13})) ${c// /_}"
  done
}
# per CPU: busy and idle ticks
cpus() { awk '/^cpu[0-9]/ { print $1, $2 + $3 + $4 + $7 + $8 + $9, $5 + $6 }' /proc/stat; }

# --- boot: the end of the boot transaction (comma.service and the hardware units fail in both images)
say start
for _ in $(seq 300); do
  s=$(systemctl is-system-running 2>/dev/null)
  case $s in running | degraded) break ;; esac
  sleep 1
done
say state "$s"
# a boot that does not end: the jobs that hold it
systemctl list-jobs --no-legend --no-pager 2>/dev/null | lines job
# microseconds after the kernel start: the start of systemd, the end of the boot
say boot-us "$(systemctl show --value -p UserspaceTimestampMonotonic -p FinishTimestampMonotonic | tr '\n' ' ')"
systemd-analyze blame --no-pager 2>/dev/null | head -15 | lines blame
sleep 30

# --- resources after the boot
mt=$(awk '/^MemTotal/ { print $2 }' /proc/meminfo)
ma=$(awk '/^MemAvailable/ { print $2 }' /proc/meminfo)
say mem-kb total "$mt" available "$ma" used $((mt - ma))
systemctl list-units --type=service --state=running --no-legend --plain | awk '{ print $1 }' | lines unit
# placement: the processes that are not on the background CPUs 0,1
n=0
b=0
for p in $(user_pids); do
  c=$(awk '/^Cpus_allowed_list/ { print $2 }' "/proc/$p/status" 2>/dev/null)
  [ -n "$c" ] || continue
  n=$((n + 1))
  if [ "$c" = 0-1 ]; then
    b=$((b + 1))
  else
    comm=$(tr ' ' _ <"/proc/$p/comm" 2>/dev/null)
    say proc-cpus "$comm" "$c"
  fi
done
say procs total "$n" background "$b"

# --- idle: CPU use in 60 s
cpus >/run/cpus1
ticks >/run/ticks1
sleep 60
cpus >/run/cpus2
ticks >/run/ticks2
awk 'NR == FNR { b[$1] = $2; i[$1] = $3; next } { db = $2 - b[$1]; di = $3 - i[$1]; printf "%s %.1f\n", $1, (db + di) ? 100 * db / (db + di) : 0 }' \
  /run/cpus1 /run/cpus2 | lines idle-busy-pct
# the processes with the most CPU time in the 60 s, milliseconds (100 ticks per second)
awk 'NR == FNR { t[$1] = $2; next } ($1 in t) && $2 > t[$1] { print ($2 - t[$1]) * 10, $3 }' /run/ticks1 /run/ticks2 |
  sort -rn | head -10 | lines idle-proc-ms

# --- latency: SCHED_FIFO threads on the CPUs of openpilot's real-time processes (4: controls, 6: camera, 7: model),
# idle and with a load in a background service (8 busy loops and a write with fsync, as a system service starts)
app "$T/rtlat" 54 1000 30 4 6 7 | lines lat-idle
ld=/tmp
mountpoint -q /data && ld=/data
systemd-run -q --unit=nixpilot-load -E PATH -p RuntimeMaxSec=60 bash -c \
  "for i in 1 2 3 4 5 6 7 8; do (while :; do :; done) & done; dd if=/dev/zero of=$ld/nixpilot-load bs=1M count=512 conv=fsync status=none; rm -f $ld/nixpilot-load; wait"
sleep 2
load_pid=$(systemctl show --value -p MainPID nixpilot-load)
say load-cpus "$(awk '/^Cpus_allowed_list/ { print $2 }' "/proc/$load_pid/status")"
app "$T/rtlat" 54 1000 30 4 6 7 | lines lat-load
t0=$SECONDS
systemctl stop nixpilot-load
say load-stop-s $((SECONDS - t0))

say "done"
systemctl poweroff
