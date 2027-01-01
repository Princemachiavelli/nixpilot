#!/usr/bin/env bash
# Build the firmware, solve the analog network with ngspice and run the co-simulation in Renode.
# Usage: sim/run.sh [output directory]
# Tools: arm-none-eabi-gcc, make, python3 (with matplotlib for the plot), ngspice, renode.
#   nix develop .#pcb -c patchsets/vehicles/ascent-2023/firmware/cruise_switch_can/sim/run.sh
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fw="$(dirname "$here")"
out="$(mkdir -p "${1:-$fw/build/sim}" && cd "${1:-$fw/build/sim}" && pwd)"
hw="${CRUISE_SWITCH_HARDWARE_DIR:-$fw/../../hardware/cruise_switch_can}"

echo "== 1. Firmware (two builds: the default with the status frame, and the listen-only build)"
make -s -C "$fw" BUILD="$out/fw_tx" CAN_TX_ENABLE=1
make -s -C "$fw" BUILD="$out/fw_listen" CAN_TX_ENABLE=0

echo "== 2. Analog network: ngspice operating points from the board netlist"
CRUISE_SWITCH_HARDWARE_DIR="$hw" python3 "$here/analog_model.py" --out "$out/analog_table.json"
python3 "$fw/tools/check_board.py" "$out/analog_table.json" "$fw"

run_renode() {
  local mode="$1" elf="$2"
  cat >"$out/run_$mode.resc" <<EOF
mach create "interposer"
machine LoadPlatformDescription @$here/cruise_switch_can.repl
macro reset
"""
    sysbus LoadELF @$elf
"""
runMacro \$reset
# The ADC model has no CCRDY flag (channel selection ready, bit 13 of ADC_ISR)
sysbus SetHookAfterPeripheralRead sysbus.adc "if offset == 0: value |= 1 << 13"
emulation SetGlobalQuantum "0.0001"
logLevel 3
python """
COSIM_TABLE = r"$out/analog_table.json"
COSIM_OUT_DIR = r"$out"
COSIM_MODE = "$mode"
"""
include @$here/cosim.py
quit
EOF
  rm -f "$out/results_$mode.json"
  HOME="$out" renode --disable-gui --plain --console --config "$out/renode.cfg" \
    "$out/run_$mode.resc" 2>&1 | tee "$out/renode_$mode.log" | grep -v -e '^$' -e 'WARNING' || true
  test -s "$out/results_$mode.json" || {
    echo "The co-simulation did not finish (see $out/renode_$mode.log)" >&2
    exit 1
  }
}

echo "== 3. Renode co-simulation: default firmware (status frame on)"
run_renode main "$out/fw_tx/cruise_switch_can.elf"
echo "== 4. Renode co-simulation: listen-only firmware"
run_renode listen_only "$out/fw_listen/cruise_switch_can.elf"

echo "== 5. Report"
python3 "$here/report.py" "$out"
