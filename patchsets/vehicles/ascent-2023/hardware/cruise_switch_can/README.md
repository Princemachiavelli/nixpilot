# Subaru Ascent 2023 — EyeSight CAN and In-Line Cruise Switch Interposer PCB (Rev 2.4)

A 4-layer, 45 × 40 mm board for JLCPCB assembly. The board connects to the `P/U1 CAN` bus and
goes in line with the steering-wheel cruise switch lines (`CR+`, `CRM`, `CRG`) of the EyeSight
connector `Rf21`. It can read the steering-wheel buttons and can simulate button presses to
EyeSight.

**Status: not built, not tested on a vehicle.** The fail-safe functions depend on the firmware,
which was tested only in simulation. Read [Limits and open items](#limits-and-open-items) before
you order boards.

## Function

| Block | Parts | Function |
| --- | --- | --- |
| MCU | `U10` STM32G0B1RBT6 (LQFP-64) | FDCAN1 on `PB8`/`PB9`, USB full speed on `PA11`/`PA12`, 16 MHz crystal |
| CAN | `U7` TJA1042T/3, `D7` PESD1CAN | 500 kbit/s `P/U1 CAN` (`Rf21` pins 14 and 2). `STB` has a pull-up: the transceiver is in standby until the firmware sets `CAN_STB` low |
| Bypass relay | `K1` HFD4/5-SR (DPDT), `Q1` | One relay for the two lines. Coil off: `CR+` and `CRM` of the wheel connect directly to EyeSight through the NC contacts. Coil on: the wheel connects to the sense inputs of the board, and the board is between the wheel and EyeSight |
| Idle resistors | `R13`–`R16`, `Q2`, `Q9` | 4.02 kΩ on each EyeSight line when the relay is on. One MCU pin controls the two MOSFETs |
| Button simulation | `Q3`–`Q8` AO3400A MOSFET + resistors | Connect a resistor in parallel with the 4.02 kΩ idle resistor (of the wheel or of the board) |
| Wheel button sense | `R11`, `R12` 1 kΩ to +3V3 | Ratiometric ADC measurement of the wheel ladder when the relay is on |
| EyeSight monitors | 100 kΩ / 100 kΩ dividers | ADC measurement of `ES_CR+` and `ES_CRM` (read-back of each simulated press) |
| Power | `F1` PTC, `D2` SMBJ33A, `D1` DSS34, `U8` LMR16006X (5.36 V), `D4`/`D5` DSS34 OR-ing, `U9` XC6206 (3.3 V) | 12 V ignition or USB-C 5 V |

Resistance that EyeSight sees for each simulated button (idle resistor in parallel, MOSFET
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

## Changes from Rev 2.3 to Rev 2.4

The board is 10 % smaller (45 × 40 mm, was 50 × 40 mm).

1. **One relay.** `K2`, `D8` and `R38` are removed. Each contact of `K1` now switches one wheel line
   between EyeSight (NC) and the sense input (NO). `Q2` and `Q9` connect the idle resistors. Each line
   has its own MOSFET: a shared MOSFET would connect the lines through 8 kΩ when it is off.
2. **One mode for the two lines.** Tap mode or in-line mode is the same for `CR+` and `CRM`. A fault on
   one line sets the two lines to tap mode. The firmware of Rev 2.3 does not operate this board
   correctly: pin `PC7` has a different function.
3. **Four M3 holes** at the corners, 3.5 mm from the edges. They have no connection to `GND`, and no
   copper within 3.2 mm of the center.
4. **Placement.** `J1` and `J3` moved up to make space for the holes. `C1` is not in front of the latch
   of `J2`. A rule in `cruise_switch_can.kicad_dru` examines this.
5. **Routing.** `route_board.sh --only NETS --no-vias` routes the USB and CAN tracks first and
   locks them. The router then connects the other nets.

## Changes from Rev 2.2 to Rev 2.3

The functions, the MCU pin map and the firmware interface are the same. The board is 69 %
smaller than Rev 2.2 (50 × 40 mm, was 98 × 66 mm).

1. **Four layers.** The inner layers are a full GND plane and a full +3V3 plane. All parts stay
   on the top side, so that JLCPCB Economic assembly is possible.
2. **Connectors.** `J1` and `J2` are vertical Molex Micro-Fit 3.0 headers with a latch (were
   3.81 mm screw terminals). The pin numbers have the same functions. The wires need crimp contacts.
3. **Button switches.** `Q3`–`Q8` AO3400A MOSFETs replace the PhotoMOS relays. They switch to
   `CRG`, which `NT1` connects to `GND`, so isolation had no function here. `R1`–`R6` are now
   10 kΩ gate pull-downs. A MOSFET has a body diode: a line below approx. -0.6 V conducts to
   `CRG`. `verify_spice.py` examines the gate drive, the unpowered board, fast edges and a
   negative pulse.
4. **Smaller parts.** Most resistors and 100 nF capacitors are 0402. `D1`, `D3`, `D4`, `D5`
   are SOD-123FL. `SW1` and `SW2` are smaller.
5. **Removed.** Two of the four M3 holes (Rev 2.4 has four again) and the SWD pin header `J4`. Five
   test pads on the bottom side (`TP1`–`TP5`, 2.54 mm pitch) have the SWD signals.
6. **Routing.** Freerouting makes the tracks. `layout.json` contains the placement and the
   tracks, and `generate_board.py` uses this file. After a change of the parts or the placement,
   run `route_board.sh`, then `build.sh`. The tracks of the crystal, +5V, USB and CAN and the ground
   vias of the buck converter are locked
   (`critical_tracks`): the router cannot change them. The rules in `cruise_switch_can.kicad_dru` stop
   the build if a critical net has a via or is too long, or if a via is in a pad. `verify_design.py`
   examines the resistance of +5V.
7. **USB connector.** The front of `J3` is 0.2 mm outside the left board edge, so that the plug goes
   fully in.
8. **Logo.** The top silkscreen has the DuckPilot logo. `make_logo.py` writes `logo.json`.

The changes from Rev 2.1 to Rev 2.2 are in the git history of this file. Do not build Rev 2.1:
its `SET/-` output was on while the ROM bootloader ran.

## Order from JLCPCB

All files are in [`manufacturing/`](manufacturing/). The selected board, assembly and customs options, and the text
fields that you must fill in, are in the [order sheet](JLCPCB_ORDER.md).

1. Upload [`manufacturing/gerbers.zip`](manufacturing/gerbers.zip): 45 × 40 mm, 4 layers, 1.6 mm FR-4, 1 oz outer copper.
   Layer order: `F_Cu`, `In1_Cu` (GND), `In2_Cu` (+3V3), `B_Cu`. **Green solder mask** (the smallest mask
   web is 0.10 mm; other colors need more), plugged vias, single board. If JLCPCB asks for edge rails, use mouse
   bites only (no V-cut), none on the left edge (`J3`) and none near `C1`, `C3`, `C4`, `D4`, `SW1`, `LED1`
   or `R26`.
2. Select **PCB Assembly**, top side only. Upload
   [`manufacturing/bom_jlcpcb.csv`](manufacturing/bom_jlcpcb.csv) and
   [`manufacturing/cpl_jlcpcb.csv`](manufacturing/cpl_jlcpcb.csv).
   Before the upload, run `verify_jlc.py --live`: it finds catalog changes after the last update.
   After the match, export the BOM from the order page and run `verify_jlc.py --export FILE`.
   Do not order until this check passes.
3. **Examine the position and rotation of each part in the JLCPCB placement viewer.** The CPL
   rotations and centroids were compared with the EasyEDA footprint of each LCSC part (all
   rows agree), but the JLCPCB viewer is the final authority. Look carefully at `D3`, `K1`,
   `U7`, `D7`, `J1`–`J3`, `C1` and the other diodes. **The cathode band of `D3` must be on the right
   (the side of `L1`).** The CPL files before 2026-12-31 had `D3` in reverse: do not use them. For `C1`
   (polarity) and `J3`, an older public rotation table gives other values, so the viewer must decide.
4. Select through-hole assembly for `J1`, `J2` and `JP1`, or solder them yourself. Hongfa does not
   recommend a second reflow or ultrasonic cleaning for `K1`: solder these parts by hand or wave.
5. Order the mating parts: Molex Micro-Fit 3.0 receptacles 43025-0400 (4 pins) and 43025-0600
   (6 pins), and female crimp contacts. **The comma harness wires are 26 AWG. The usual contact
   43030-0007 is for 20–24 AWG and is loose on them.** Recommended: make your own leads of 22 or 24 AWG
   with 43030-0007, and connect them to the harness with splices that are rated for 26 AWG. For a contact
   directly on a 26 AWG wire, use 43030-0010 (26–30 AWG, insulation 1.27 mm maximum). Measure the Konik
   wire first. Order spare contacts.

### EasyEDA Pro project

Some tools and coupons of JLCPCB need an EasyEDA Pro project. For these, use
[`manufacturing/cruise_switch_can.epro2`](manufacturing/cruise_switch_can.epro2). In the other cases, order with the
files above: they need no conversion.

1. In EasyEDA Pro: **File → Import → EasyEDA (Professional)**, and select the file.
2. Open the PCB and run the DRC. It must show no error. "Rebuild copper" is not necessary: the file has the same copper
   areas as the Gerber files.
3. Order from EasyEDA. The board options and the placement checks are the same as above. Compare the position of `J1`
   and `J2` carefully: EasyEDA includes the locating holes when it calculates the center of a part, so its CPL has a
   `Mid X` that is 0.47 mm smaller than in `cpl_jlcpcb.csv`. All other rows are equal. If the viewer shows these two
   parts at the wrong position, upload `cpl_jlcpcb.csv`.

Do not change the board in EasyEDA: the build makes this file again from the KiCad files.

## Terminals

The signal names are on the bottom side of the board, adjacent to each pin.

### `J1` — power and CAN (4 pins)

| Pin | Silk | Connection |
| ---: | --- | --- |
| 1 | `12V` | Switched +12 V (ignition), `Rf21` pin 9 |
| 2 | `GND` | Ground, `Rf21` pin 11 |
| 3 | `CANH` | `P/U1 CAN_H` (`Rf21` pin 14) |
| 4 | `CANL` | `P/U1 CAN_L` (`Rf21` pin 2) |

`JP1` (2 pins, 1.27 mm pitch) connects a 120 Ω termination. Keep it open on the vehicle. For a
bench test, put a 1.27 mm jumper cap on the pins. A 2.54 mm cap does not fit.

### `J2` — wheel and EyeSight switch lines (6 pins)

| Pin | Silk | In-line mode | Parallel-tap mode (no wire cut) |
| ---: | --- | --- | --- |
| 1 | `W+` | Wheel side of `Rf21` pin 19 (`CR+`) | Not connected |
| 2 | `WM` | Wheel side of `Rf21` pin 20 (`CRM`) | Not connected |
| 3 | `G` | Wheel side of `Rf21` pin 7 (`CRG`) | Not connected |
| 4 | `E+` | EyeSight side of pin 19 | Tap on pin 19 |
| 5 | `EM` | EyeSight side of pin 20 | Tap on pin 20 |
| 6 | `G` | EyeSight side of pin 7 | Tap on pin 7 |

`NT1` connects `CRG` to board `GND`. Pins 3 and 6 are the same net: one of them is sufficient.

### Wire side of the plugs

View of the receptacles from the side where the wires go in, with the latch up (Molex catalog). The
pins with the numbers 1 and 4 or 1 and 6 are also marked on the housing.

```text
J1 (43025-0400):   4 CANL   3 CANH          J2 (43025-0600):   6 G    5 EM   4 E+
                   2 GND    1 12V                              3 G    2 WM   1 W+
```

The pin drawing of the vehicle connector is in [HARNESS_SOURCES.md](HARNESS_SOURCES.md), section 2.

In parallel-tap mode, keep the relay off. The idle resistors are then also off, and the board can
only add a resistor in parallel with the wheel ladder.

## MCU pin map (STM32G0B1RBT6, LQFP-64)

| Pin | Port | Function | Net | Notes |
| ---: | --- | --- | --- | --- |
| 2 | `PC12` | Output | `LED_CAN` | Red LED, active high |
| 16 | `PC3` | Output | `CH_LKAS` | `Q8`, 820 Ω on `ES_CRM` |
| 17 | `PA0` | `ADC1_IN0` | `ADC_WHL_CRM` | Wheel `CRM` sense |
| 18 | `PA1` | `ADC1_IN1` | `ADC_ES_CRM` | `ES_CRM` / 2 |
| 21 | `PA4` | `ADC1_IN4` | `ADC_ES_CR_P` | `ES_CR+` / 2 |
| 22 | `PA5` | `ADC1_IN5` | `ADC_WHL_CR_P` | Wheel `CR+` sense |
| 25 | `PC4` | Output | `CH_DIST_UP` | `Q5`, 820 Ω on `ES_CR+` |
| 26 | `PC5` | Output | `CH_MAIN` | `Q7`, 0 Ω on `ES_CRM` |
| 27 | `PB0` | Output | `CH_SET` | `Q4`, 267 Ω on `ES_CR+` |
| 28 | `PB1` | Output | `CH_DIST_DN` | `Q6`, 0 Ω on `ES_CR+` |
| 29 | `PB2` | Output | `CH_RES` | `Q3`, 2320 Ω on `ES_CR+` |
| 38 | `PC6` | Output | `RELAY_EN` | `Q1` → `K1`. 10 kΩ gate pull-down |
| 39 | `PC7` | Output | `CH_IDLE` | `Q2`, `Q9`: idle resistors. 10 kΩ gate pull-down |
| 43, 44 | `PA11`, `PA12` | USB | `USB_DM`, `USB_DP` | USB-C, ROM DFU |
| 45, 46 | `PA13`, `PA14` | SWD | `SWDIO`, `SWCLK_BOOT0` | `TP2`, `TP3`. `SW1` pulls `PA14` high through 1 kΩ |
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
- **In-line mode:** cut the wires of pin 19 and pin 20. Crimp a Micro-Fit contact on each cut
  end (see the wire sizes in [Order from JLCPCB](#order-from-jlcpcb)) and put it into the `J2` receptacle: wheel side to `W+` / `WM`, EyeSight side to `E+` / `EM`.
  Do not use two taps and a cut: that gives four pierced joints for each line. If an end is
  too short, extend it with a crimped butt splice and heat-shrink tube. Do not cut pin 7: use
  one tap for `G`.
- **Bypass plug:** keep a spare 6-pin plug with `W+` bridged to `E+` and `WM` bridged to
  `EM`. With cut wires, the wheel buttons do not work when `J2` is unplugged.
- **Before you connect `J1`**, measure the polarity at the plug. If the two wires are exchanged, board
  `GND` is at +12 V, and `NT1` puts it on `CRG`, the switch ground of the EyeSight camera. `F1` is not in
  that path. Do the first power-on with `J2` and the CAN wires disconnected.
- **Before the first power-on with `J2`**, confirm the sides with a multimeter. Wheel side: approx.
  4.02 kΩ to pin 7 with the ignition off. EyeSight side: approx. 2.3 V with the wheel connected
  and the ignition on.

## Firmware requirements

The firmware is in [`../../firmware/cruise_switch_can`](../../firmware/cruise_switch_can/README.md).
**Open item:** the panda safety code must permit the command frame `0x6E0` before openpilot can
operate the board. This change is not made.
It obeys the rules below. A co-simulation (the firmware in Renode with an ngspice model of this
board) examines them. The firmware was not run on hardware.

The hardware is fail-safe only if the firmware obeys these rules:

1. Start the independent watchdog (IWDG) first (only the option byte write of rule 2 is before it:
   RM0444 permits no watchdog reset during this write). A reset releases all outputs: the button
   MOSFETs go off and the bypass relay connects the wheel directly to EyeSight.
2. Program the option byte `nBOOT_SEL = 0` on the first start. The factory value is 1, and
   then the `BOOT` button (`SW1`) has no effect. An empty chip starts the ROM DFU bootloader
   without the button.
3. Release all buttons, the relay and the idle resistors if no valid CAN command arrives for 250 ms.
4. Read back `ADC_ES_CR_P` and `ADC_ES_CRM` for each simulated press. If the value is not in
   the expected window, release all outputs.
5. Limit the time of one simulated press.
6. Switch the idle resistors on approx. 4 ms after the relay (its operate time is 3 ms maximum), and off
   together with the relay. If
   the wheel and the idle resistors are connected at the same time, EyeSight sees 2 kΩ (1.89 V),
   which is near `RES/+`.
7. Do the DFU update only when the board is not connected to the vehicle, or when the
   ignition is off. Two causes: the ROM bootloader controls the pins, and with 12 V the leakage of `D5`
   puts some volts on `USB_VBUS`, so that a USB-C host possibly does not connect.
8. If the 16 MHz crystal does not start, keep the CAN transceiver in standby. The internal oscillator
   (up to 1.75 % error) is not sufficient for CAN and can cause error frames on the vehicle bus.
9. After a CAN bus-off, clear `CCCR.INIT`: the controller does not start again without this.

First start of an empty chip: connect USB. The chip starts the DFU bootloader. Do not push `RESET` in
this state; if DFU does not start, remove all power and connect USB again (ST AN2606). Keep an SWD probe
ready for `TP1`–`TP5`: if the option byte write fails, the `BOOT` button has no effect. `TP1` (+3V3) is
only the voltage sense of the probe. Do not supply the board from `TP1`.

## Limits and open items

- **The button MOSFETs are on the EyeSight side of the bypass relay.** This permits the
  parallel-tap mode, but a MOSFET that stays on (part failure, or a firmware fault that the
  watchdog does not catch) still simulates a button when the bypass relay is off. The firmware finds
  this fault in in-line mode, but it cannot remove the resistor from the line.
  `DIST-` and `MAIN` have no series resistor. An idle MOSFET (`Q2`, `Q9`) that stays on gives 2 kΩ in
  tap mode. The firmware then does not use in-line mode, and reports a fault after 30 s.
- **`CR+` and `CRM` cannot have different modes.** If the `CRM` values of your vehicle are not as
  expected, use only tap mode.
- **Relay switching opens the EyeSight line for approx. 2 ms to 4 ms (2.9 V).** It is not known if
  EyeSight sets a diagnostic code (B28B8) for this. Change the mode only when parked until this is
  tested. If `K1` does not operate, EyeSight sees 1.89 V for approx. 30 ms before the firmware finds the
  fault.
- **The ladder values are from the 2023 Ascent service manual** (`CR+` and `CRM`). Other
  model years and models can be different (the 2020 Impreza is). Measure the vehicle first:
  see `HARNESS_SOURCES.md`, section 5.
- **`CRG` is connected to supply ground on the board (`NT1`).** The supply return current
  can add an offset to the EyeSight switch measurement if the `J1` ground wire has resistance.
  Use a short ground wire of sufficient cross section.
- **USB-only supply (4.75 V or less) is for bench work.** The relay possibly does not close
  when hot, and the CAN transceiver supply is below its 4.5 V minimum in the worst case.
- **USB has no ESD parts.** Touch the metal shell before you connect a cable. Use a USB-C to USB-C cable
  or a usual 1 m cable: a short thick USB-A cable can give a +5V peak above 7 V (simulation).
- **Switch lines have no clamp parts.** A wheel wire that touches 12 V while the relay is on can damage
  `R11`/`R12` and the MCU. Use an insulated bypass plug, and a current-limited supply for the first tests.
- **Supply input limits.** The board does not survive an unsuppressed load dump (79 V to
  101 V). The PTC `F1` is rated 30 V. With an ISO 7637-2 pulse 2a of +50 V, the simulated
  peak at `U8` is 35 V or less. With +112 V and a cold `C1` the simulation gives 55 V
  (up to 59 V with other model values) for less than 50 µs. This is below the 60 V rating and the 65 V
  limit of `U8`, but above the 50 V rating of `C1` and `C13`. With reverse battery, `D2` conducts until
  `F1` trips. This is correct only if `J2` and CAN are not connected (see [Harness connection](#harness-connection)).
- **Temperature.** Use the board up to approx. 75 °C ambient (estimate). `F1`, `U9`, `U10`, `K1` and the X5R
  capacitors are rated to 85 °C, `J3` and the buttons to 80 °C. Keep it away from sun and heater ducts.
- **Light load.** The LMR16006X goes into ECO mode (pulse skipping) at light load. The data
  sheet gives no ripple value for this mode. Measure the output ripple on the prototype.
- **Low battery voltage.** At 6 V and 0.4 A the buck converter is in dropout and the output is
  approx. 5.0 V. The relay then possibly releases, which is the bypass (safe) state.
- **Relay pick-up voltage when hot.** The HFD4/5 coil needs 3.75 V at 23 °C, which is
  approx. 4.7 V at a coil temperature of 85 °C (estimate). The +5V rail is 4.87 V minimum from
  the buck converter (approx. 4.76 V at -40 °C), which is sufficient to approx. 99 °C coil temperature. The
  atopile calculation has all tolerances at their worst value: 4.72 V, sufficient to approx. 89 °C. A
  coil that was on is hotter than the air. If the relay does not operate, the board stays in bypass. Hongfa recommends the 4.5 V coil for a 5 V transistor drive; JLCPCB does
  not stock the HFD4/4.5-SR.
- **`L1` is rated 1.0 A.** The LMR16006X limits at 1.2 A typical (1.7 A maximum). A continuous
  short circuit on +5V can saturate `L1`. The PTC `F1` (0.5 A hold) limits the input current.
- **`L1` land pattern.** The KiCad pads (1.5 mm × 2.2 mm) are smaller than the JLCPCB land
  pattern for this part (2.3 mm × 2.5 mm). The solder fillet on the outer edge is smaller.
  Examine the joints on the first boards.
- **Use the four mounting holes.** The wires must not carry the weight of the board: apply strain
  relief. Use M3 screw heads, washers and posts with a diameter of 6.4 mm or less.
- **The schematic is generated.** It has one block for each function, and net labels connect the parts.

## Possible future revision: solid-state bypass

**Decision (2026-12-31): keep `K1`.** Nothing in this section is designed, simulated or tested.
Examine this option again if `K1` shows contact problems in tests and permanent in-line mode is
necessary. In tap mode with no cut wires, `K1` is not in the signal path.

**Reason to change:** no moving contacts that can stick, no coil, no pick-up voltage limit when hot.
**Reasons not to change now:** the contacts of `K1` are gold plated and switch only a few milliamps,
so the risk is probably low. A PhotoMOS is easier to damage with a voltage spike and can fail as a
short or open circuit. The change needs a new layout, new firmware timing and a new simulation.

### Preferred circuit: one package with two normally-closed switches (2 Form B)

- The two switches replace the NC contacts of `K1`: wheel `CR+` and `CRM` to EyeSight. They conduct
  without power, so the fail-safe function stays. Usual MOSFETs and 1 Form A parts are open without
  power and cannot do this.
- The NO contacts are not replaced. The wheel lines stay connected to the sense inputs, and small
  transistors connect the 1 kΩ pull-ups (`R11`, `R12`) only in in-line mode.
- The LED of the part is on in in-line mode only.

Alternatives: two packages with 1 Form A + 1 Form B each (Panasonic AQW612S type) replace all four
contact paths of `K1`. One such package is sufficient if only `CR+` goes in line and `CRM` stays a tap.

### Parts

JLCPCB stock and prices on 2026-12-31. Check them again before use.

| Part | LCSC | Type | Stock | Price (1 / 10) | Notes |
| --- | --- | --- | ---: | ---: | --- |
| SUPSiC GAQW412S | `C7435125` | 2 Form B, 60 V, 1 Ω, SOP-8 | 57 | $2.66 / $2.25 | Best match, low stock |
| SUPSiC GAQW412G1EH | `C56307761` | SMD-8, type not confirmed | 200 | $2.17 / $1.85 | Catalog gives few specifications |
| Hongfa HFD4/5-SR (`K1`) | `C64399` | Mechanical DPDT | 12382 | $1.45 / $1.31 | Current part |

Not suitable: GAQW414S (`C7435124`, 20 Ω) and CPC1117N (up to 16 Ω in distributor data). The
resistance is in series with the wheel buttons and adds an error to `SET/-` (250 Ω) and `DIST-`
(< 1 Ω). Toward AH70S (60 V, 2 Form B) is not in the JLCPCB catalog.

60 V is not a requirement: the lines are at 0 V to 3 V. At least 40 V gives margin for a short to
battery voltage.

Board area with pads and clearance: `K1` 98 mm², one SOP-8 package approx. 75 mm² (estimate), plus
the transistors. Height: approx. 2 mm, was 5.65 mm.

### Examine before the design

1. Maximum on-resistance when hot, from the data sheet.
2. Load of the sense inputs on the wheel lines when the board has no power (ADC pin clamp diodes).
3. Surge and ESD protection of the switch lines.
4. Switch timing: the part has no break-before-make function, so the firmware must control the order of
   the bypass, the pull-ups and the idle resistors.
5. Detection of a switch that stays closed or open.

## Build and checks

```bash
nix develop .#pcb -c patchsets/vehicles/ascent-2023/hardware/cruise_switch_can/build.sh   # make all files
nix build .#checks.x86_64-linux.cruise-switch-can-board-test                            # are they current?
nix build .#checks.x86_64-linux.cruise-switch-can-checks-test                           # do the checks find errors?
```

`build.sh` does these steps and stops on the first failure:

1. `generate_board.py`: schematic (`generate_schematic.py`), PCB (`generate_pcb.py`), BOM, CPL. The scripts draw
   with the official Python interface of KiCad ([kicad-python](https://docs.kicad.org/kicad-python-main/)), and
   KiCad writes the files. The footprints, nets and pin names of the PCB come from the schematic (*Update PCB
   from Schematic*). Then KiCad ERC. A net with only one label is an error.
2. KiCad DRC with `--schematic-parity`: it compares the parts, values, footprints and nets of the schematic
   with the PCB. The rules of this board are in `cruise_switch_can.kicad_dru`: width of the supply tracks,
   length and vias of the critical nets, vias in pads, screw heads, position of `J3`, space at the
   `J2` latch. The KiCad board editor uses the same rules.
   Then `kicad_libs.py check`: the build stops on each DRC or ERC warning that is not in its list
   of known warnings. `build.sh` connects the KiCad libraries in a temporary configuration.
3. `verify_design.py`: the checks that KiCad and atopile cannot do. ST pin data, the bootloader pin rule,
   input protection, buck converter values, distance from capacitors to their pins, ground vias,
   wire names on the board and in the harness drawings, document versions.
   Then `verify_jlc.py`: JLCPCB package names, land patterns and rotations (see below), and
   `verify_datasheets.py`: each part against the manufacturer data sheet (see below).
4. `atopile/`: the second source of the circuit (see below). `build.py` examines its value ranges and
   `compare.py` compares its parts, values and nets with the KiCad schematic.
5. `verify_spice.py`: ngspice analysis of the ladder, the sense inputs, the power tree and
   the supply input pulse.
6. Gerber and drill export. Then `verify_gerber.py`, a bare-board test: it reads only `gerbers.zip`, the
   CPL and the BOM, finds the connected copper, and compares it with the design. It also measures the
   gaps, holes, mask and paste, and puts each part on the board at its CPL position.
   Then `verify_copper.py`: the resistance of all nets, of the button paths and of the two planes, and the
   temperature rise of the supply tracks at the trip current of `F1` or the current limit of `U8`.
   Then the EasyEDA Pro project: `kicad-to-easyeda` makes it and `easyeda/check.py` examines it (see below).
7. PDF and picture export.
8. Harness drawings: [WireViz](https://github.com/wireviz/WireViz) makes them from `harness/*.yml`.

The KiCad files have the format of KiCad 11, and KiCad 10 and 11.0.0-rc1 cannot open them. On macOS, use a
[nightly build](https://downloads.kicad.org/kicad/macos/explore/nightlies) of 2026-12-29 or later. This command
makes a copy for KiCad 10: `kicad-cli project downgrade --target 10.0 --force -o DIR cruise_switch_can.kicad_pro`
(two rules of `cruise_switch_can.kicad_dru` become comments).

`kicad.nix` builds KiCad 11 and `kicad-python` from source, because there is no release yet. The first build takes
approx. 45 minutes. Two builds of the same source give the same files. The flake check builds the board again and
compares 37 design and order files with the repository, so an old file is an error.

`tests/` examines the checks: each test puts one error into a copy of the board (an exchanged pin, a reversed
diode, a cut track, a missing mask opening, an old order file), and the check must find it. Add a test for each new
check. The flake check `cruise-switch-can-checks-test` runs them.

### Where each fact comes from

| Fact | Source | Used by |
| --- | --- | --- |
| Parts, values, LCSC numbers, pin → net | `generate_board.py` (`COMPONENTS`) | all files and checks, the ngspice models, the Renode co-simulation |
| The same circuit, second source | `atopile/interposer.ato`, `atopile/parts/parts.ato` | only `atopile/compare.py` |
| Design rules of this board | `cruise_switch_can.kicad_dru` | KiCad DRC (build and board editor) |
| Placement, tracks, vias, board size | `layout.json` (`route_board.sh` writes the tracks) | `generate_board.py` |
| Board revision | `BOARD_REV` in `generate_board.py` | silkscreen, schematics, 3D viewer; `verify_design.py` compares the documents |
| Wire names at `J1` and `J2` | `WIRE_NAMES` in `generate_board.py` | silkscreen; `verify_design.py` compares them with the pins and with the harness drawings |
| Pins and wires of the harnesses | `harness/*.yml` | harness drawings; `verify_design.py` compares `J1` and `J2` with the board |
| EyeSight and wheel values, voltage windows | `circuit.py` | `verify_spice.py`, the co-simulation |
| Data sheet facts | `datasheets.json` | `verify_datasheets.py` |
| EasyEDA and JLCPCB data | `jlc_parts.json` (`verify_jlc.py --update`) | BOM, `verify_jlc.py`, `verify_datasheets.py` |
| MCU pin functions | `st_pins.json` (`verify_design.py --update-st-pins`) | `verify_design.py` |
| Tool versions | `tools.nix`, `kicad.nix`, `atopile/package.nix`, `easyeda/package.nix` and `flake.lock` | `nix develop .#pcb`, the flake checks |
| Firmware pins and thresholds | `pins.h`, `logic.h` | `tools/check_board.py` compares them with the board and `circuit.py` |

### Second source of the circuit (atopile)

`atopile/interposer.ato` describes the full circuit a second time, in the language of
[atopile](https://atopile.io). The author (a separate Claude agent) had only the function, the terminal tables,
the MCU pin map, the part list and the data sheets, and did not see `generate_board.py` or the schematic.
`compare.py` compares the parts, LCSC numbers, footprints, values and nets with the KiCad schematic. The
39 value ranges (for example the buck output, the switch resistances that EyeSight sees and the coil voltage) are
calculated with all tolerances.

- **If you change the circuit, change the two sources by hand**, from the data sheet. Do not copy one from the
  other: then the comparison finds nothing.
- The connections, pin functions and equations are independent. The list of parts, the references and the
  MCU pin map are not: an error there is in the two sources.
- atopile makes no placement and no tracks here. The layout comes only from `layout.json`.
- `KNOWN` in `atopile/build.py` has the three ranges that are not in their limits, with the reasons.

### See one part and its traces

Use KiCad on the desktop. The KiCanvas web viewer can show the files, but it does not read the nets of a
KiCad 10 board (examined on 2026-12-31; not examined with KiCad 11), so it cannot highlight a trace.

```bash
nix develop .#pcb -c kicad patchsets/vehicles/ascent-2023/hardware/cruise_switch_can/cruise_switch_can.kicad_pro
```

1. Open the schematic editor and the PCB editor from the project window. A part that you select in one
   editor is also shown in the other. The schematic shows the pin names and the net of each pin.
2. In the PCB editor, click a pad. The bar at the bottom shows the pin name and the net.
3. Put the cursor on the pad and push the backtick key to highlight the full net. `~` clears it.
4. For all nets of one part: in the selection filter, select only *Pads*. Drag a box around the part,
   right-click, then *Net Inspection Tools* > *Highlight Net*.
5. Push `H` to dim or hide the other layers.

### 3D model

![Board with part labels](3d/cruise_interposer_3d.png)

- **GitHub:** open [`3d/cruise_interposer_3d.stl`](3d/cruise_interposer_3d.stl). GitHub shows this file
  in 3D, without colors.
- **Browser:** download [`3d/cruise_interposer_3d.html`](3d/cruise_interposer_3d.html) and open it. It
  has colors and part labels. Click a part to see the part number.
- **KiCad:** open `cruise_switch_can.kicad_pcb` and start the 3D viewer. This needs the 3D model
  library of KiCad.

`3d/build_3d.sh [OUTDIR]` builds the HTML and STL files again, and writes STEP and GLB files to
`OUTDIR`. The KiCad library has no models for `J1`, `J2`, `J3` and `L1`. `3d/make_models.py` makes
simple models with the correct outline and height, but without small details. The relay uses the
model of the Omron G6K-2F-Y.

### JLCPCB part data

[`jlc_parts.json`](jlc_parts.json) is a lock file with the JLCPCB package name and the EasyEDA
pads of each LCSC part. The BOM footprint column comes from this file, so it is the same text that
JLCPCB compares. `verify_jlc.py` puts the EasyEDA pads on the board at the CPL position and
compares them with the KiCad pads. It stops on a wrong land pattern, rotation or pad number.

The pad numbers of a diode are not sufficient: EasyEDA calls the anode pad 1 in some parts (`D3`) and the
cathode in others (`D1`). `PAD_ALIAS` in `verify_jlc.py` has these parts. The lock file also has the
EasyEDA pin names, and `verify_datasheets.py` compares them with the data sheet.

After you add or change a part, run `verify_jlc.py --update`, review the diff of the lock file, and
run `build.sh`. `verify_jlc.py` needs `python3` and the KiCad footprint
library, and `curl` for `--update` and `--live`.

### EasyEDA Pro conversion

`kicad-to-easyeda` is [our fork](https://github.com/Princemachiavelli/kicad-to-easyeda-eprj3/tree/nixpilot-main) of the
KiCad converter of EasyEDA ([kicad-to-easyeda-eprj3](https://github.com/easyeda/kicad-to-easyeda-eprj3), version 1.0.9,
Apache-2.0). The original is not sufficient for this board. For example, it opens `NT1`, makes round holes from the slots
of `J3`, and puts the copper areas 0.1 mm too near to other copper. It also has random IDs and the time of the conversion
in its output. In the fork, the same KiCad files always give the same project.

Our commits are on the branch `nixpilot-main`
([list](https://github.com/easyeda/kicad-to-easyeda-eprj3/compare/v1.0.9...Princemachiavelli:kicad-to-easyeda-eprj3:nixpilot-main)).
Each commit has one correction or one option with its tests, and contains nothing about this board.
`easyeda/package.nix` gets one revision of the fork and runs all its tests.

- **To change the fork:** change or add commits on `nixpilot-main`, push the branch, and write the new revision and hash in
  `package.nix` (`nix flake prefetch github:Princemachiavelli/kicad-to-easyeda-eprj3/REVISION` shows the hash).
- **To use a new version of the original:** do a `git rebase` of `nixpilot-main` on the new version. Delete the commits
  that the original has accepted.
- **To send a correction to the original:** make a branch from its `main` branch and use `git cherry-pick`. The first
  commit (the test helper) is necessary for all others. These commits also need the commits in the second column. The
  numbers are the sequence in `git log --reverse v1.0.9..nixpilot-main`:

  | Commit | Needs |
  | --- | --- |
  | 5 mask and paste | 4 corner radius |
  | 12 no-connect, 13 sheet size, 16 linked parts | 2 NUL separator |
  | 14 format check | 4, 5 |
  | 15 title block, 17 command line | 9 copper fills |
  | 19 `--bom` | 2, 9, 16, 17 |
  | 21 `--cpl`, 22 `--kicad-cli`, 23 reproducible output, 24 `.epro2` | in this sequence, after 18, 19 and 20 |
  | 25 circles | 7 filled shapes |

  The others need only the first commit.

`easyeda/check.py` does not use code of the converter. It draws each layer from the EasyEDA records and compares it with
`gerbers.zip`. It compares the objects and nets with the KiCad files
([EasyEDA_conv](https://github.com/fireostendere/EasyEDA_conv), a reader by a different author), and the part data with
the BOM and the CPL. It also runs the format check of EasyEDA, and looks for two faults that only the editor shows: a net
symbol without a wire, and a wrong part number (`Channel ID`).

The build cannot run the EasyEDA editor. On 2027-01-01 the project was examined with EasyEDA Pro 4.1.148 for Linux: DRC
without errors, no open connection, also after "Rebuild copper". The Gerber files, the netlist and the BOM from the editor
were equal to ours. Do this again after a change of the converter. The schematic check of the editor
gives the warning "object outside sheet" for parts that are in the frame. It has no effect on the board.

### Data sheets

[`datasheets.json`](datasheets.json) has the terminals (top view), land pattern, polarity mark and ratings of
all 39 BOM parts, written from the manufacturer drawings and not from this design. `verify_datasheets.py`
puts these terminals on the KiCad pads and on the EasyEDA pads. It permits a rotation but not a mirror. It
also compares the function of each terminal with its net (for example: cathode of `D3` = `BUCK_SW`) and
the values with the limits of the data sheets.

What these checks do not show: the EyeSight input values are a fit to the service manual, and the
JLCPCB placement viewer was not examined. The checks do not replace a second person, a prototype test,
or a measurement on the vehicle.
