#!/usr/bin/env bash
# Toggle CPU core offlining (big cluster cpu4-7) & cpufreq powersave on comma devices.
# When disabled, creates /run/nixpilot-powersave-disabled (and optionally persists under /data)
# and a udev-triggered systemd oneshot blocks hardwared from re-offlining cores while parked.
set -euo pipefail

RUN_FLAG="/run/nixpilot-powersave-disabled"
PERSIST_FLAG="/data/nixpilot/powersave-disabled"

usage() {
  cat <<'EOF'
Usage: nixpilot-powersave <command> [options]

Commands:
  status                Show active spec, CPU online/offline state, governors, and override lock (default)
  disable [--persist]   Keep all CPU cores (0-7) online & block offroad powersave (--persist survives reboot)
  off [--persist]       Alias for disable
  enable [--force]      Re-enable powersave/core offlining and enter powersave now (refuses while onroad unless --force)
  on [--force]          Alias for enable
  auto                  Remove disable lock and sync state to current onroad/screen state (hardwared manages normally)
  -h, --help            Show this help
EOF
}

write_if_exists() {
  local val="$1" path="$2"
  if [ -w "$path" ]; then
    printf '%s' "$val" > "$path" 2>/dev/null || true
  fi
}

apply_perf() {
  local i pol avail gov
  for i in 4 5 6 7; do
    write_if_exists "1" "/sys/devices/system/cpu/cpu${i}/online"
  done
  for pol in 0 4; do
    local pdir="/sys/devices/system/cpu/cpufreq/policy${pol}"
    [ -d "$pdir" ] || continue
    avail=$(cat "$pdir/scaling_available_governors" 2>/dev/null || true)
    gov="schedutil"
    case " $avail " in
      *" schedutil "*) gov="schedutil" ;;
      *" performance "*) gov="performance" ;;
      *) gov=$(printf '%s' "$avail" | awk '{print $1}') ;;
    esac
    [ -n "$gov" ] && write_if_exists "$gov" "$pdir/scaling_governor"
    if [ "$gov" = "schedutil" ]; then
      write_if_exists "500" "$pdir/schedutil/rate_limit_us"
    fi
    write_if_exists "1689600" "$pdir/scaling_max_freq"
  done
  if [ -w /sys/class/devfreq/5000000.gpu/governor ]; then
    write_if_exists "simple_ondemand" /sys/class/devfreq/5000000.gpu/governor
  fi
}

apply_powersave() {
  local i avail gov
  for i in 4 5 6 7; do
    write_if_exists "0" "/sys/devices/system/cpu/cpu${i}/online"
  done
  local pdir="/sys/devices/system/cpu/cpufreq/policy0"
  if [ -d "$pdir" ]; then
    avail=$(cat "$pdir/scaling_available_governors" 2>/dev/null || true)
    case " $avail " in
      *" ondemand "*) gov="ondemand" ;;
      *" powersave "*) gov="powersave" ;;
      *" schedutil "*) gov="schedutil" ;;
      *) gov=$(printf '%s' "$avail" | awk '{print $1}') ;;
    esac
    [ -n "$gov" ] && write_if_exists "$gov" "$pdir/scaling_governor"
  fi
}

show_status() {
  local spec online offline gov0 gov4 max0 max4 gpu_gov mode
  spec=$(sed -n 's/^profile=//p' /run/current-system/nixpilot-meta 2>/dev/null || echo "base")
  online=$(cat /sys/devices/system/cpu/online 2>/dev/null || echo "?")
  offline=$(cat /sys/devices/system/cpu/offline 2>/dev/null || true)
  gov0=$(cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor 2>/dev/null || echo "n/a")
  gov4=$(cat /sys/devices/system/cpu/cpufreq/policy4/scaling_governor 2>/dev/null || echo "offline")
  max0=$(cat /sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq 2>/dev/null || echo "n/a")
  max4=$(cat /sys/devices/system/cpu/cpufreq/policy4/scaling_max_freq 2>/dev/null || echo "offline")
  gpu_gov=$(cat /sys/class/devfreq/5000000.gpu/governor 2>/dev/null || echo "n/a")

  if [ -n "$offline" ]; then
    mode="powersave-active (cores ${offline} offline)"
  elif [ -e "$PERSIST_FLAG" ]; then
    mode="disabled (persistent lock)"
  elif [ -e "$RUN_FLAG" ]; then
    mode="disabled (session lock)"
  else
    mode="auto (full cores online)"
  fi

  printf 'spec:      %s\n' "$spec"
  printf 'powersave: %s\n' "$mode"
  printf 'cpus:      online=%s offline=%s\n' "$online" "${offline:-none}"
  printf 'policy0:   gov=%s max_freq=%s\n' "$gov0" "$max0"
  printf 'policy4:   gov=%s max_freq=%s\n' "$gov4" "$max4"
  printf 'gpu:       gov=%s\n' "$gpu_gov"
}

require_root() {
  if [ "$(id -u)" -ne 0 ]; then
    exec sudo "$0" "$@"
  fi
}

cmd="${1:-status}"
shift || true

case "$cmd" in
  -h|--help|help)
    usage
    ;;
  status)
    show_status
    ;;
  disable|off)
    require_root "$cmd" "$@"
    persist=0
    for arg in "$@"; do
      case "$arg" in
        --persist|-p) persist=1 ;;
        *) echo "error: unknown option '$arg'" >&2; usage >&2; exit 2 ;;
      esac
    done
    touch "$RUN_FLAG"
    if [ "$persist" -eq 1 ]; then
      mkdir -p /data/nixpilot
      touch "$PERSIST_FLAG"
    fi
    apply_perf
    show_status
    ;;
  enable|on)
    require_root "$cmd" "$@"
    force=0
    for arg in "$@"; do
      case "$arg" in
        --force|-f) force=1 ;;
        *) echo "error: unknown option '$arg'" >&2; usage >&2; exit 2 ;;
      esac
    done
    rm -f "$RUN_FLAG" "$PERSIST_FLAG"
    if [ "$force" -eq 0 ] && [ -r /data/params/d/IsOnroad ] && [ "$(cat /data/params/d/IsOnroad 2>/dev/null || true)" = "1" ]; then
      echo "nixpilot-powersave: lock removed, but vehicle is onroad — not offlining CPU cores (pass --force to override)" >&2
    else
      apply_powersave
    fi
    show_status
    ;;
  auto)
    require_root "$cmd" "$@"
    rm -f "$RUN_FLAG" "$PERSIST_FLAG"
    onroad=$(cat /data/params/d/IsOnroad 2>/dev/null || echo "0")
    bright=$(cat /sys/class/backlight/*/brightness 2>/dev/null | head -n 1 || echo "1")
    if [ "$onroad" != "1" ] && [ "${bright:-1}" = "0" ]; then
      apply_powersave
    else
      apply_perf
    fi
    show_status
    ;;
  _enforce)
    # Internal udev/systemd hook: coalesce core offline burst from hardwared, then restore perf state
    [ -e "$RUN_FLAG" ] || [ -e "$PERSIST_FLAG" ] || exit 0
    sleep 0.25
    [ -e "$RUN_FLAG" ] || [ -e "$PERSIST_FLAG" ] || exit 0
    apply_perf
    ;;
  *)
    echo "error: unknown command '$cmd'" >&2
    usage >&2
    exit 2
    ;;
esac
