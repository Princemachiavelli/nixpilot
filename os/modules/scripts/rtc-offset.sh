# shellcheck shell=bash
# Software RTC offset for Qualcomm PM8998's read-only rtc-pm8xxx (/dev/rtc0, write_EE=1/TZ).
# PM8998's raw counter ticks continuously while on car 12V power; saving (rtc0_epoch, unix_time)
# once chronyd locks lets early boot restore wall time to ~1s accuracy even without Wi-Fi/LTE.
set -euo pipefail
RTC_EPOCH="/sys/class/rtc/rtc0/since_epoch"
STATE="/data/nixpilot/rtc-offset"
RESET_FLAG="/run/nixpilot-rtc/reset"
BOOT_TYPE_FILE="/run/nixpilot-rtc/boot-type"
MIN_VALID=1767225600 # 2026-01-01 UTC

case "${1:-}" in
# This runs in the busiest part of the boot, so it uses bash builtins where it can.
# RuntimeDirectory= makes /run/nixpilot-rtc.
restore)
  [ -r "$RTC_EPOCH" ] || exit 0
  if [ ! -r "$STATE" ]; then
    { printf 'cold-no-state\n' >"$BOOT_TYPE_FILE"; } 2>/dev/null || true
    { : >"$RESET_FLAG"; } 2>/dev/null || true
    exit 0
  fi
  read -r rtc_now 2>/dev/null <"$RTC_EPOCH" || exit 0
  read -r rtc_saved wall_saved <"$STATE" 2>/dev/null || exit 0
  [[ $rtc_now =~ ^[0-9]+$ && $rtc_saved =~ ^[0-9]+$ && $wall_saved =~ ^[0-9]+$ ]] || exit 0
  [ "$wall_saved" -ge "$MIN_VALID" ] || exit 0
  now=$EPOCHSECONDS
  if [ "$rtc_now" -ge "$rtc_saved" ] && [ $((rtc_now - rtc_saved)) -lt 31536000 ]; then
    delta=$((rtc_now - rtc_saved))
    target=$((wall_saved + delta))
    printf 'warm delta=%s\n' "$delta" >"$BOOT_TYPE_FILE" 2>/dev/null || true
    if [ $((target - now)) -gt 1 ] || [ $((now - target)) -gt 1 ]; then
      date -u -s "@$target" >/dev/null
      TZ=UTC printf 'nixpilot-rtc: restored wall clock from PM8998 rtc0 (+%ss since save -> %(%FT%T+00:00)T)\n' "$delta" -1
    fi
  else
    printf 'cold-rtc-reset rtc_now=%s rtc_saved=%s\n' "$rtc_now" "$rtc_saved" >"$BOOT_TYPE_FILE" 2>/dev/null || true
    if [ "$wall_saved" -gt "$now" ]; then
      date -u -s "@$wall_saved" >/dev/null
      TZ=UTC printf 'nixpilot-rtc: rtc0 reset (power loss); advanced clock floor to %(%FT%T+00:00)T\n' -1
    fi
    { : >"$RESET_FLAG"; } 2>/dev/null || true
  fi
  ;;
save)
  [ -r "$RTC_EPOCH" ] && [ -d /data ] || exit 0
  # Only persist once chronyd is actually synchronized (Leap status: Normal)
  if ! chronyc tracking 2>/dev/null | grep -q '^Leap status.*: Normal$'; then
    exit 0
  fi
  now=$(date +%s)
  [ "$now" -ge "$MIN_VALID" ] || exit 0
  rtc_now=$(cat "$RTC_EPOCH" 2>/dev/null || echo "")
  [[ $rtc_now =~ ^[0-9]+$ ]] || exit 0
  mkdir -p /data/nixpilot
  printf '%s %s\n' "$rtc_now" "$now" >"$STATE.tmp"
  sync "$STATE.tmp" 2>/dev/null || true
  mv -f "$STATE.tmp" "$STATE"
  if [ -d /var/lib/systemd/timesync ] && [ -w /var/lib/systemd/timesync ]; then
    touch /var/lib/systemd/timesync/clock 2>/dev/null || true
  fi
  ;;
*)
  echo "usage: nixpilot-rtc-offset restore|save" >&2
  exit 2
  ;;
esac
