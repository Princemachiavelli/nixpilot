# Subaru Ascent 2023 — EyeSight CAN and In-Line Cruise Switch Interposer PCB (Rev 2.2)

A 2-layer, 98 × 66 mm board for JLCPCB assembly. The board connects to the `P/U1 CAN` bus and
goes in line with the steering-wheel cruise switch lines (`CR+`, `CRM`, `CRG`) of the EyeSight
connector `Rf21`. It can read the steering-wheel buttons and can simulate button presses to
EyeSight.

**Status: not built, not tested on a vehicle. No STM32G0B1 firmware is in this repository.**
The fail-safe functions that follow depend on firmware that is not written yet. Read
[Limits and open items](#limits-and-open-items) before you order boards.

## Function

| Block | Parts | Function |
| --- | --- | --- |
| MCU | `U10` STM32G0B1RBT6 (LQFP-64) | FDCAN1 on `PB8`/`PB9`, USB full speed on `PA11`/`PA12`, 16 MHz crystal |
| CAN | `U7` TJA1042T/3, `D7` PESD1CAN | 500 kbit/s `P/U1 CAN` (`Rf21` pins 14 and 2). `STB` has a pull-up: the transceiver is in standby until the firmware sets `CAN_STB` low |
| Bypass relays | `K1`, `K2` HFD4/5-SR (DPDT) | Coil off: the wheel lines connect directly to the EyeSight lines through the NC contacts. Coil on: the board is between the wheel and EyeSight. `K1` = `CR+`, `K2` = `CRM`. Each relay has its own driver |
| Button simulation | `U1`–`U6` GAQY212GS PhotoMOS + resistors | Connect a resistor in parallel with the 4.02 kΩ idle resistor |
| Wheel button sense | `R11`, `R12` 1 kΩ to +3V3 | Ratiometric ADC measurement of the wheel ladder when the relays are on |
| EyeSight monitors | 100 kΩ / 100 kΩ dividers | ADC measurement of `ES_CR+` and `ES_CRM` (read-back of each simulated press) |
| Power | `F1` PTC, `D2` SMBJ33A, `D1` SS34, `U8` LMR16006X (5.36 V), `D4`/`D5` SS34 OR-ing, `U9` XC6206 (3.3 V) | 12 V ignition or USB-C 5 V |

Resistance that EyeSight sees for each simulated button (idle resistor in parallel, PhotoMOS
on-resistance included):

| Button | Line | Parts | Nominal | FSM value |
| --- | --- | --- | ---: | ---: |
| Idle | `CR+`, `CRM` | 4.02 kΩ | 4020 Ω | approx. 4 kΩ |
| `RES/+` | `CR+` | 2.2 kΩ + 120 Ω | 1471 Ω | approx. 1.47 kΩ |
| `DIST+` | `CR+` | 820 Ω | 681 Ω | approx. 680 Ω |
| `SET/-` | `CR+` | 220 Ω + 47 Ω | 251 Ω | approx. 250 Ω |
| `DIST-` | `CR+` | 0 Ω | < 1 Ω | < 1 Ω |
| `MAIN` (CRUISE) | `CRM` | 0 Ω | < 1 Ω | < 1 Ω |
| `LKAS` (lane centering) | `CRM` | 820 Ω | 681 Ω | approx. 680 Ω |

## Changes from Rev 2.1 to Rev 2.2

Rev 2.1 had defects that made it unsafe or not functional. Do not build Rev 2.1.

1. **Simulated `SET/-` during DFU.** The ROM bootloader of the STM32G0B1 drives `PA6` to 3.3 V
   (AN2606). Rev 2.1 had `CH_SET` on `PA6`, so the `SET/-` PhotoMOS was on while the bootloader
   ran. Rev 2.2 uses no pin that the bootloader drives or pulls, and no pin with a UCPD
   dead-battery pull-down, for a PhotoMOS, relay or CAN function. `verify_design.py` examines
   this rule.
2. **`LED1` on `PC13`.** `PC13` cannot supply LED current. `LED_STAT` is now on `PD6`.
3. **MCU decoupling.** The 100 nF capacitor is now 2.5 mm from the VDD pin (was 10 mm or more).
   One 10 µF bulk capacitor replaces three capacitors.
4. **Buck converter.** `U8` is the TI LMR16006X (was TPS5430): 4 V to 60 V input, 65 V
   absolute maximum, 700 kHz, internal compensation. The TPS5430 has a 40 V absolute maximum
   and needs an external compensation network for ceramic output capacitors. The catch diode
   `D3` is SS210 (100 V). The output is 5.36 V (`R36` 12 kΩ, `R37` 2 kΩ). The bootstrap
   capacitor `C20` is 100 nF. A 10 µF 50 V ceramic capacitor (`C13`) is at the VIN pin.
5. **Buck converter output.** The 100 µF electrolytic capacitor (no ESR specification) is
   replaced by 2 × 10 µF 50 V ceramic capacitors. `L1` is 47 µH, 1.0 A.
6. **Independent relay drivers.** `K1` and `K2` each have a MOSFET, a gate pull-down and a
   flyback diode. The firmware can keep `CRM` in bypass and operate only `CR+`.
7. **Wheel sense.** The pull-ups go to +3V3 (the ADC reference), not to +5V. The measurement
   is ratiometric and the ADC input cannot go above VDDA. The 10 kΩ / 10 kΩ dividers are removed.
8. **`ES_CRM` monitor.** Added (Rev 2.1 monitored only `ES_CR+`).
9. **Supply input.** `D2` is SMBJ33A (was SMBJ18A) and is now before `D1`. `C1` is a
   100 µF 50 V low-ESR part (was 35 V). This is the usual practice for 12 V vehicle
   electronics: the TVS breakdown voltage (36.7 V minimum) is above the 24 V to 26 V jump
   start and above the 35 V suppressed load dump, and the parts after it tolerate 35 V. The
   TVS clamps only the fast pulses. SMBJ18A can start to conduct at 20 V, so a jump start
   from a 24 V vehicle can destroy it. `D2` before `D1` also clamps the negative pulses.
10. **Footprints.** PhotoMOS: `SO-4_4.4x4.3mm_P2.54mm` (the data sheet land pattern). Terminal
    blocks: 1.4 mm holes (were 1.2 mm; the KF2EDGR pins need 1.4 mm). `D6`/`D8`: larger
    SOD-323 pads. Relays: the pads cover the Hongfa and the Omron land patterns.
11. **CAN pins.** `PB8`/`PB9` (were `PD0`/`PD1`, which the bootloader uses).
12. **Silkscreen.** Signal names are adjacent to each terminal of `J1` and `J2`.
13. **Crystal load capacitors.** 12 pF (were 15 pF) for the 9 pF load capacitance of the crystal.
14. **Placement file.** By the EasyEDA footprint comparison, Rev 2.1 had wrong rotations for
    `K1`, `K2`, `U1`–`U7`, `D7`, `J3` and `C1` (reversed polarity), and the `J1`/`J2` centroids
    were 3.4 mm off. The file now agrees with the EasyEDA footprints.
15. **Checks.** `verify_spice.py` uses an EyeSight input model that agrees with the FSM voltage
    table (approx. 2.9 V through 1.1 kΩ) and the FSM voltage windows are hard limits.
    `build.sh` runs all steps and stops on the first failure.

## Order from JLCPCB

All files are in [`manufacturing/`](manufacturing/).

1. Upload [`manufacturing/gerbers.zip`](manufacturing/gerbers.zip): 98 × 66 mm, 2 layers, 1.6 mm FR-4, 1 oz copper.
2. Select **PCB Assembly**, top side only. Upload
   [`manufacturing/bom_jlcpcb.csv`](manufacturing/bom_jlcpcb.csv) and
   [`manufacturing/cpl_jlcpcb.csv`](manufacturing/cpl_jlcpcb.csv).
   Before the upload, run `verify_jlc.py --live`: it finds catalog changes after the last update.
   After the match, export the BOM from the order page and run `verify_jlc.py --export FILE`.
   Do not order until this check passes.
3. **Examine the position and rotation of each part in the JLCPCB placement viewer.** The CPL
   rotations and centroids were compared with the EasyEDA footprint of each LCSC part (all
   rows agree), but the JLCPCB viewer is the final authority. Look carefully at `K1`, `K2`,
   `U1`–`U7`, `D7`, `J3` and `C1`: the Rev 2.1 placement file did not agree with the EasyEDA
   footprints for these parts. For `C1` (polarity) and `J3`, an older public rotation table
   agrees with the Rev 2.1 values, so the viewer must decide for these two parts.
4. Select through-hole assembly for `J1` and `J2`, or solder them yourself.
5. Order the mating plugs: KF2EDGK-3.81-4P (LCSC `C440909`) and KF2EDGK-3.81-6P (LCSC `C440911`).

## Terminals

### `J1` — power and CAN (4 pins, left edge)

| Pin | Silk | Connection |
| ---: | --- | --- |
| 1 | `12V` | Switched +12 V (ignition) |
| 2 | `GND` | Ground |
| 3 | `H` | `P/U1 CAN_H` (`Rf21` pin 14) |
| 4 | `L` | `P/U1 CAN_L` (`Rf21` pin 2) |

`JP1` connects a 120 Ω termination. Keep it open on the vehicle.

### `J2` — wheel and EyeSight switch lines (6 pins, right edge)

| Pin | Silk | In-line mode | Parallel-tap mode (no wire cut) |
| ---: | --- | --- | --- |
| 1 | `W+` | Wheel side of `Rf21` pin 19 (`CR+`) | Not connected |
| 2 | `WM` | Wheel side of `Rf21` pin 20 (`CRM`) | Not connected |
| 3 | `G` | Wheel side of `Rf21` pin 7 (`CRG`) | Not connected |
| 4 | `E+` | EyeSight side of pin 19 | Tap on pin 19 |
| 5 | `EM` | EyeSight side of pin 20 | Tap on pin 20 |
| 6 | `G` | EyeSight side of pin 7 | Tap on pin 7 |

`NT1` connects `CRG` to board `GND`.

In parallel-tap mode, keep the relays off and do not use the idle resistor: the board can
only add a resistor in parallel with the wheel ladder.

## MCU pin map (STM32G0B1RBT6, LQFP-64)

| Pin | Port | Function | Net | Notes |
| ---: | --- | --- | --- | --- |
| 2 | `PC12` | Output | `LED_CAN` | Red LED, active high |
| 16 | `PC3` | Output | `CH_LKAS` | `U6`, 820 Ω on `ES_CRM` |
| 17 | `PA0` | `ADC1_IN0` | `ADC_WHL_CRM` | Wheel `CRM` sense |
| 18 | `PA1` | `ADC1_IN1` | `ADC_ES_CRM` | `ES_CRM` / 2 |
| 21 | `PA4` | `ADC1_IN4` | `ADC_ES_CR_P` | `ES_CR+` / 2 |
| 22 | `PA5` | `ADC1_IN5` | `ADC_WHL_CR_P` | Wheel `CR+` sense |
| 25 | `PC4` | Output | `CH_DIST_UP` | `U3`, 820 Ω on `ES_CR+` |
| 26 | `PC5` | Output | `CH_MAIN` | `U5`, 0 Ω on `ES_CRM` |
| 27 | `PB0` | Output | `CH_SET` | `U2`, 267 Ω on `ES_CR+` |
| 28 | `PB1` | Output | `CH_DIST_DN` | `U4`, 0 Ω on `ES_CR+` |
| 29 | `PB2` | Output | `CH_RES` | `U1`, 2320 Ω on `ES_CR+` |
| 38 | `PC6` | Output | `RELAY_EN_CRP` | `Q1` → `K1`. 10 kΩ gate pull-down |
| 39 | `PC7` | Output | `RELAY_EN_CRM` | `Q2` → `K2`. 10 kΩ gate pull-down |
| 43, 44 | `PA11`, `PA12` | USB | `USB_DM`, `USB_DP` | USB-C, ROM DFU |
| 45, 46 | `PA13`, `PA14` | SWD | `SWDIO`, `SWCLK_BOOT0` | `J4`. `SW1` pulls `PA14` high through 1 kΩ |
| 56 | `PD6` | Output | `LED_STAT` | White LED, active high |
| 59 | `PB5` | Output | `CAN_STB` | Low = normal mode. 10 kΩ pull-up |
| 62 | `PB8` | `FDCAN1_RX` (AF3) | `CAN_RX` | |
| 63 | `PB9` | `FDCAN1_TX` (AF3) | `CAN_TX` | |
| 10, 11 | `PF0`, `PF1` | HSE | `OSC_IN`, `OSC_OUT` | 16 MHz |

Wheel button codes (12 bit, ratiometric, 1 kΩ pull-up): see the output of `verify_spice.py`.

## Harness connection

Make the connection on the second (Konik) harness, not on the vehicle harness.

- **Tap mode only (no cut):** one tap for each line. Pin 19 (`CR+`) to `E+`, pin 20 (`CRM`) to
  `EM`, pin 7 (`CRG`) to `G`. Leave `W+` and `WM` open. Do the first tests in this configuration.
- **In-line mode:** cut the wires of pin 19 and pin 20. Put the cut ends directly into the
  screw terminals with ferrules: wheel side to `W+` / `WM`, EyeSight side to `E+` / `EM`.
  Do not use two taps and a cut: that gives four pierced joints for each line. If an end is
  too short, extend it with a crimped butt splice and heat-shrink tube. Do not cut pin 7: use
  one tap for `G`.
- **Bypass plug:** keep a spare 6-pin plug with `W+` bridged to `E+` and `WM` bridged to
  `EM`. With cut wires, the wheel buttons do not work when `J2` is unplugged.
- **Before the first power-on**, confirm the sides with a multimeter. Wheel side: approx.
  4.02 kΩ to pin 7 with the ignition off. EyeSight side: approx. 2.3 V with the wheel connected
  and the ignition on.

## Firmware requirements

The firmware is in [`../../firmware/cruise_switch_can`](../../firmware/cruise_switch_can/README.md).
**Open item:** the panda safety code must permit the command frame `0x6E0` before openpilot can
operate the board. This change is not made.
It obeys the rules below. A co-simulation (the firmware in Renode with an ngspice model of this
board) examines them. The firmware was not run on hardware.

The hardware is fail-safe only if the firmware obeys these rules:

1. Start the independent watchdog (IWDG) first. A reset releases all outputs: the PhotoMOS
   relays go off and the bypass relays connect the wheel directly to EyeSight.
2. Program the option byte `nBOOT_SEL = 0` on the first start. The factory value is 1, and
   then the `BOOT` button (`SW1`) has no effect. An empty chip starts the ROM DFU bootloader
   without the button.
3. Release all buttons and the relays if no valid CAN command arrives for 250 ms.
4. Read back `ADC_ES_CR_P` and `ADC_ES_CRM` for each simulated press. If the value is not in
   the expected window, release all outputs.
5. Limit the time of one simulated press.
6. Do the DFU update only when the board is not connected to the vehicle, or when the
   ignition is off.

## Limits and open items

- **The PhotoMOS relays are on the EyeSight side of the bypass relays.** This permits the
  parallel-tap mode, but a PhotoMOS that stays on (part failure, or a firmware fault that the
  watchdog does not catch) still simulates a button when the bypass relays are off.
  `DIST-` and `MAIN` have no series resistor.
- **Relay switching opens the EyeSight line for approx. 1 ms to 3 ms.** It is not known if
  EyeSight sets a diagnostic code (B28B8) for this. Switch the relays only when cruise is off
  until this is tested.
- **The ladder values are from the 2023 Ascent service manual** (`CR+` and `CRM`). Other
  model years and models can be different (the 2020 Impreza is). Measure the vehicle first:
  see `HARNESS_SOURCES.md`, section 5.
- **`CRG` is connected to supply ground on the board (`NT1`).** The supply return current
  can add an offset to the EyeSight switch measurement if the `J1` ground wire has resistance.
  Use a short ground wire of sufficient cross section.
- **USB-only supply (4.75 V or less) is for bench work.** The relays possibly do not close
  when hot, and the CAN transceiver supply is below its 4.5 V minimum in the worst case.
- **Supply input limits.** The board does not survive an unsuppressed load dump (79 V to
  101 V). The PTC `F1` is rated 30 V. With an ISO 7637-2 pulse 2a of +50 V, the simulated
  peak at `U8` is 35 V or less. With +112 V and a cold `C1` the simulation gives 48 V to
  53 V for less than 50 µs. This is below the 60 V rating of `U8`, but above the 50 V rating
  of `C1` and `C13`. The maximum clamp voltage of SMBJ33A is 53.3 V. With reverse battery,
  `D2` conducts until `F1` trips.
- **Light load.** The LMR16006X goes into ECO mode (pulse skipping) at light load. The data
  sheet gives no ripple value for this mode. Measure the output ripple on the prototype.
- **Low battery voltage.** At 6 V and 0.4 A the buck converter is in dropout and the output is
  approx. 5.0 V. The relays then possibly release, which is the bypass (safe) state.
- **Relay pick-up voltage when hot.** The HFD4/5 coil needs 3.75 V at 23 °C, which is
  approx. 4.7 V at a coil temperature of 85 °C (estimate). The +5V rail is 4.87 V minimum from
  the buck converter. Hongfa recommends the 4.5 V coil for a 5 V transistor drive; JLCPCB does
  not stock the HFD4/4.5-SR.
- **`L1` is rated 1.0 A.** The LMR16006X limits at 1.2 A typical (1.7 A maximum). A continuous
  short circuit on +5V can saturate `L1`. The PTC `F1` (0.5 A hold) limits the input current.
- **`L1` land pattern.** The KiCad pads (1.5 mm × 2.2 mm) are smaller than the JLCPCB land
  pattern for this part (2.3 mm × 2.5 mm). The solder fillet on the outer edge is smaller.
  Examine the joints on the first boards.
- **A PhotoMOS that stays closed is a button that stays pushed.** The PhotoMOS bank is always
  on the EyeSight line (tap connection). The firmware detects this fault in in-line mode and
  goes to bypass, but it cannot remove the resistor from the line.
- **Relay change-over.** The EyeSight line is open for approx. 2 ms (2.9 V) each time a relay
  changes. The reaction of EyeSight to this pulse is not known. Change the mode only when
  parked until this is measured.
- **Screw terminals in a vehicle** can become loose with vibration. Use ferrules and apply
  strain relief.
- **The schematic file is generated** as a grid of symbols with net labels. It is correct for
  ERC and netlist comparison, but it is not easy to read.

## Build and checks

```bash
nix shell nixpkgs#kicad-small nixpkgs#python3 nixpkgs#ngspice nixpkgs#librsvg nixpkgs#zip nixpkgs#poppler-utils -c \
  patchsets/vehicles/ascent-2023/hardware/cruise_switch_can/build.sh
```

`build.sh` does these steps and stops on the first failure:

1. `generate_board.py`: PCB, schematic, BOM, CPL.
2. KiCad DRC (`manufacturing/drc_errors.txt`; all warnings are in `manufacturing/drc_all.txt`).
3. `verify_design.py`: pin names against the ST pin data, polarity, fail-safe nets, the
   bootloader pin rule, input protection, buck converter values and loop estimate, capacitor
   distances.
   Then `verify_jlc.py`: JLCPCB package names, land patterns and rotations (see below).
4. `verify_erc.py`: KiCad ERC and schematic-to-PCB netlist comparison.
5. `verify_spice.py`: ngspice analysis of the ladder, the sense inputs, the power tree and
   the supply input pulse.
6. Gerber, drill, PDF and picture export.
7. `generate_harnesses.py`: harness schematics, ERC, PDF and PNG.

### JLCPCB part data

[`jlc_parts.json`](jlc_parts.json) is a lock file with the JLCPCB package name and the EasyEDA
pads of each LCSC part. The BOM footprint column comes from this file, so it is the same text that
JLCPCB compares. `verify_jlc.py` puts the EasyEDA pads on the board at the CPL position and
compares them with the KiCad pads. It stops on a wrong land pattern, rotation or pad number. The
flake check `cruise-switch-can-jlc-test` does the same test.

After you add or change a part, run `verify_jlc.py --update`, review the diff of the lock file, and
run `build.sh`. `verify_jlc.py` needs `python3` and the KiCad footprint
library, and `curl` for `--update` and `--live`.

What these checks do not show: the generator, the checkers and the expected values come from
the same source, so a wrong assumption passes all checks. The checks do not replace a review
of the data sheets, a prototype test, or a measurement on the vehicle.
