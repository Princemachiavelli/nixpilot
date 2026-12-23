#!/usr/bin/env python3
"""Patch AGNOS lte.sh for fast warm boot and explicit hard-reset recovery.

- `lte.sh start` becomes idempotent: if the Quectel modem (`0x2c7c`) is already
  enumerated on USB (warm reboot), exit 0 immediately (~30ms) instead of
  unconditionally toggling LTE_RST_N + LTE_PWRKEY (which wastes ~20s waiting
  for USB re-enumeration and LTE tower re-attachment). On cold 12V boot when
  the modem is off, pulse LTE_PWRKEY first (skipping the redundant initial reset)
  and only escalate to `reset` if it fails to come online.
- Adds `lte.sh reset` for bounded hard GPIO reset recovery (`lte-reset.service`,
  triggered automatically via `modem.service` `OnFailure=`).
"""

import pathlib
import sys

p = pathlib.Path(sys.argv[1])
src = p.read_text()

old_start = """  start)
    echo "Starting LTE..."

    reset
    power_button
    until is_online; do
      reset
      power_button
    done

    ;;"""

new_start = """  start)
    echo "Starting LTE..."

    if is_modem_up; then
      echo "  Modem already online, skipping reset."
      exit 0
    fi

    power_button
    until is_online; do
      reset
      power_button
    done

    ;;
  reset)
    echo "Hard-resetting LTE modem..."

    for _attempt in 1 2 3; do
      reset
      power_button
      if is_online; then
        exit 0
      fi
    done
    echo "lte.sh: modem failed to come online after 3 hard-reset attempts" >&2
    exit 1

    ;;"""

old_tlmm = """if ! detect_tlmm; then
  echo "lte.sh: could not detect TLMM (3400000.pinctrl) GPIO controller; refusing to toggle wrong GPIO" >&2
  exit 1
fi"""

new_tlmm = """for _tlmm_try in $(seq 1 40); do
  if detect_tlmm; then
    break
  fi
  sleep 0.05
done
if [ -z "$TLMM_CHIP" ] && [ -z "$TLMM_BASE" ]; then
  echo "lte.sh: could not detect TLMM (3400000.pinctrl) GPIO controller; refusing to toggle wrong GPIO" >&2
  exit 1
fi"""

assert old_tlmm in src, "lte.sh detect_tlmm block not found"
src = src.replace(old_tlmm, new_tlmm, 1)

assert old_start in src, "lte.sh start) case block not found"
src = src.replace(old_start, new_start, 1)

p.write_text(src)
