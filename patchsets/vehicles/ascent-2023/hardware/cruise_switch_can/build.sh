#!/usr/bin/env bash
# Build all outputs of the cruise_switch_can board and run all checks.
# Usage (from the repository root or from this directory):
#   nix develop .#pcb -c patchsets/vehicles/ascent-2023/hardware/cruise_switch_can/build.sh
# The flake check cruise-switch-can-board-test does the same and finds output files that are old.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

mfg=manufacturing
gerbers="$mfg/gerbers"
mkdir -p "$gerbers"

echo "== 0. Connect the KiCad libraries (temporary configuration)"
KICAD_CONFIG_HOME="$(mktemp -d)"
export KICAD_CONFIG_HOME
trap 'rm -rf "$KICAD_CONFIG_HOME"' EXIT
python3 kicad_libs.py setup "$KICAD_CONFIG_HOME"

echo "== 1. Generate the PCB, the schematic, the BOM and the CPL"
python3 generate_board.py
# Save in the file format of the installed KiCad
kicad-cli sch upgrade --force cruise_switch_can.kicad_sch >/dev/null

echo "== 1b. KiCad ERC"
kicad-cli sch erc --severity-all -o "$mfg/erc_report.txt" cruise_switch_can.kicad_sch >/dev/null

echo "== 2. KiCad DRC with the rules of cruise_switch_can.kicad_dru, and the comparison of the"
echo "      schematic with the PCB (errors stop the build; zones are filled and saved)"
kicad-cli pcb drc --schematic-parity --refill-zones --save-board --severity-error \
  --exit-code-violations \
  -o "$mfg/drc_errors.txt" cruise_switch_can.kicad_pcb
# Full report with warnings, for review (does not stop the build)
kicad-cli pcb drc --schematic-parity --severity-all -o "$mfg/drc_all.txt" \
  cruise_switch_can.kicad_pcb >/dev/null
python3 kicad_libs.py uuids cruise_switch_can.kicad_pcb

echo "== 2b. All DRC and ERC warnings are known, and the DRC rules name real nets and parts"
python3 kicad_libs.py check

echo "== 3. MCU pins, input protection, buck converter, placement and documents"
python3 verify_design.py

echo "== 3b. JLCPCB package names, land patterns and placement (offline, against jlc_parts.json)"
python3 verify_jlc.py

echo "== 3c. Manufacturer data sheets: terminals, functions, values, polarity (datasheets.json)"
python3 verify_datasheets.py

echo "== 4. Second source: the circuit in atopile, written from the data sheets, against the schematic"
netlist="$KICAD_CONFIG_HOME/atopile.json"
footprints="$(python3 -c 'import generate_board; print(generate_board.FP_ROOT)')"
atopile-python atopile/build.py --footprints "$footprints" --out "$netlist"
python3 atopile/compare.py "$netlist"

echo "== 5. ngspice DC analysis"
python3 verify_spice.py

echo "== 6. Gerbers, drill files and the zip for the PCB manufacturer"
rm -f "$gerbers"/* "$mfg/gerbers.zip"
kicad-cli pcb export gerbers -o "$gerbers/" \
  --layers F.Cu,In1.Cu,In2.Cu,B.Cu,F.Paste,B.Paste,F.SilkS,B.SilkS,F.Mask,B.Mask,Edge.Cuts \
  cruise_switch_can.kicad_pcb >/dev/null
# Plated and not plated holes in separate files. No drill map: JLCPCB could read it as a layer.
kicad-cli pcb export drill -o "$gerbers/" --format excellon --excellon-separate-th \
  cruise_switch_can.kicad_pcb >/dev/null
rm -f "$gerbers"/*.gbrjob
(cd "$gerbers" && zip -q -X ../gerbers.zip ./*)

echo "== 6b. Bare-board test of the order files (gerbers.zip and the CPL)"
python3 verify_gerber.py

echo "== 6c. The board as an EasyEDA Pro project, and its comparison with KiCad and with the order files"
# The converter reads all KiCad files of a directory: give it only the board.
easyeda="$KICAD_CONFIG_HOME/easyeda"
mkdir "$easyeda"
cp cruise_switch_can.kicad_pcb cruise_switch_can.kicad_sch cruise_switch_can.kicad_pro "$easyeda"
# bom_jlcpcb.csv with one more column, the part number of the manufacturer
python3 - >"$easyeda/bom.csv" <<'EOF'
import csv, json, sys

parts = json.load(open("jlc_parts.json", encoding="utf-8"))
rows = list(csv.DictReader(open("manufacturing/bom_jlcpcb.csv", encoding="utf-8", newline="")))
out = csv.DictWriter(sys.stdout, [*rows[0], "Manufacturer Part"])
out.writeheader()
out.writerows(row | {"Manufacturer Part": parts[row["JLCPCB Part #"]]["mfr"]} for row in rows)
EOF
# SOURCE_DATE_EPOCH (2026-01-01): no clock and no random IDs, so the same board gives the same file
SOURCE_DATE_EPOCH=1767225600 kicad-to-easyeda convert "$easyeda" "$mfg/cruise_switch_can.epro2" \
  --project-name cruise_switch_can --bom "$easyeda/bom.csv" --cpl "$mfg/cpl_jlcpcb.csv" --kicad-cli kicad-cli \
  2>&1 | tee "$easyeda/log"
if grep "warn:" "$easyeda/log"; then
  echo "The converter did not convert all of the board" >&2
  exit 1
fi
easyeda-python easyeda/check.py "$mfg/cruise_switch_can.epro2"

echo "== 7. Schematic PDF and board pictures"
kicad-cli sch export pdf -o "$mfg/schematic.pdf" cruise_switch_can.kicad_sch >/dev/null
kicad-cli pcb export svg -o "$mfg/board_top.svg" --layers F.Cu,F.SilkS,Edge.Cuts \
  --mode-single --page-size-mode 2 --exclude-drawing-sheet cruise_switch_can.kicad_pcb >/dev/null
kicad-cli pcb export svg -o "$mfg/board_bottom.svg" --layers B.Cu,B.SilkS,Edge.Cuts --mirror \
  --mode-single --page-size-mode 2 --exclude-drawing-sheet cruise_switch_can.kicad_pcb >/dev/null
rsvg-convert -w 1800 -b white "$mfg/board_top.svg" -o "$mfg/board_top.png"
rsvg-convert -w 1800 -b white "$mfg/board_bottom.svg" -o "$mfg/board_bottom.png"

echo "== 8. Harness schematics (symbol library, ERC, PDF, PNG)"
python3 generate_harnesses.py
# Save in the file format of the installed KiCad
kicad-cli sym upgrade --force subaru_eyesight_harness.kicad_sym >/dev/null
for name in harness_comma_subaru_d_v3 harness_konik_subaru_d_v1_swapped system_architecture; do
  kicad-cli sch upgrade --force "$name.kicad_sch" >/dev/null
  kicad-cli sch erc --severity-error --exit-code-violations -o "$mfg/erc_$name.rpt" "$name.kicad_sch" >/dev/null
  kicad-cli sch export pdf -o "$mfg/$name.pdf" "$name.kicad_sch" >/dev/null
  pdftoppm -png -r 100 -singlefile "$mfg/$name.pdf" "$mfg/$name"
done

echo "== Done: all checks passed, outputs are in $mfg/"
