# Cruise switch interposer: to do before and after the order

Board: [hardware/cruise_switch_can](hardware/cruise_switch_can/README.md) (Rev 2.4, not built). Wiring
background: [CRUISE_SWITCH_INTERPOSER.md](CRUISE_SWITCH_INTERPOSER.md). Estimated order cost: $150
before coupons.

**Order only when step 1 passes, a second person finds no serious problem, and step 3 has no open item.**

> [!IMPORTANT]
> Do not use order files from before 2026-12-31. Their CPL file puts `D3` in reverse: no +5V, and `U8` is probably
> damaged. The correct CPL row is `D3,13.5000mm,-10.7000mm,Top,0`.

## 1. Manual resistor test in the car (no board necessary)

A resistor between two wires does the same as the board in tap mode. Keep the steering wheel
connected. Do not cut wires. Connector: EyeSight `Rf21` (`R137` in the 2023 Ascent
manual), pins 19 (`CR+`), 20 (`CRM`), 7 (`CRG`). Position of the pins on the wire side of the camera plug, with
the lock at the top:

```text
  lock side:  12  11  10   9   8  [7]  6   5   4   3   2   1
              24  23  22  21 [20][19] 18  17  16  15  14  13
```

Pins 9 and 10 have +12 V.

| Button | Connect between | Resistor | Expected | Measured: real button | Measured: resistor |
| --- | --- | --- | ---: | ---: | ---: |
| Idle, `CR+` | 19 and 7 | none | 2.2–2.4 V | | |
| Idle, `CRM` | 20 and 7 | none | approx. 2.3 V | | |
| `CRUISE` main | 20 and 7 | wire | 0–0.1 V | | |
| Lane centering | 20 and 7 | 820 Ω | approx. 1.13 V | | |
| `DIST+` | 19 and 7 | 820 Ω | 1.1–1.2 V | | |
| `DIST-` | 19 and 7 | wire | 0–0.1 V | | |
| `RES/+` | 19 and 7 | 2.2 kΩ + 120 Ω | 1.6–1.8 V | | |
| `SET/-` | 19 and 7 | 220 Ω + 47 Ω | 0.5–0.6 V | | |

Rules: in Park with the ignition on, never by hand while driving. Use insulated taps or clips and a
momentary push button in series with the resistor. Keep each press shorter than 1 s (a long press
can start a different function or set the stuck-button code B28B8). The connector also has 12 V and
CAN wires: do not touch other pins.

- [ ] Find pins 19, 20 and 7 by continuity, not by wire color.
- [ ] Measure the idle voltages. If they are not approx. 2.3 V, stop and examine the pins.
- [ ] Measure each real button.
- [ ] Connect the `CRUISE` main wire for approx. 0.5 s: the cruise light on the dash must change.
- [ ] Do the lane centering and distance tests: the dash must react as with the real buttons.
- [ ] Connect the `RES/+` and `SET/-` resistors and compare the voltages. In Park, probably only the
      voltage shows a result, because cruise cannot engage.
- [ ] Make sure that there is no EyeSight warning.
- [ ] Optional: do one `RES/+` and one `SET/-` press with the Arduino Nano breadboard version.

This proves the pins, the resistor values, and that EyeSight accepts a simulated press. It does not
test the timing, the firmware, CAN or in-line mode.

## 2. Design review

Done on 2026-12-31 (by Claude, from the manufacturer data sheets and not from the generator):

- [x] **Each of the 39 BOM part types against its data sheet**: part number, value, terminals in top view, land
      pattern, polarity mark, ratings. Facts: [datasheets.json](hardware/cruise_switch_can/datasheets.json).
      Result: one blocker (`D3` in reverse), corrected. No error in the copper, the netlist or the BOM.
- [x] **Circuit**: 12 V input, buck converter, +5V selection, LDO, MCU power/boot/USB/crystal pins, CAN transceiver,
      relay (polarized coil, NC = bypass), MOSFETs, switch ladder with tolerances.
- [x] **Independent tests of the files**: a bare-board test reads only `gerbers.zip`, the CPL and the BOM, and finds the
      same 62 nets as the design.
- [x] **Second source of the circuit in atopile**: written again from the data sheets by an author who did not see the
      schematic. 94 parts and all nets are equal to the KiCad schematic. 36 of 39 value ranges are in their limits with all
      tolerances; the other three are the known limits below. See the
      [board README](hardware/cruise_switch_can/README.md#second-source-of-the-circuit-atopile).
- [x] **The checks find errors**: wrong values, LCSC codes, pins, rotations, labels, tracks and old files were put in
      on purpose. Each one stops the build or the flake check.
- [x] **One source for each fact**: see the table in the
      [board README](hardware/cruise_switch_can/README.md#where-each-fact-comes-from).

To do by you:

- [ ] A second person with electronics experience compares the [schematic](hardware/cruise_switch_can/manufacturing/schematic.pdf)
      with the data sheets: 12 V input and buck converter, `K1` pinout, MCU power/boot/USB pins, CAN transceiver.
- [ ] Print the board at 1:1 and examine the size, the connectors and the mounting holes.

Known limits that do not stop this order (details in the board README, "Limits and open items"): no ESD parts on
USB and no clamp parts on the switch lines, `C1` and `C13` are rated 50 V (worst simulated pulse 55 V to 59 V for less
than 50 µs), `L1` has a lower current rating than the limit of `U8`, CAN with only USB power is not guaranteed
(+5V can be below the 4.5 V minimum of `U7`), `D7` clamps at 70 V (above the 58 V static limit of `U7`, below its
75 V limit for pulse 2a).

## 3. Order files and JLCPCB

Done on 2026-12-31:

- [x] `build.sh`: DRC with the rules of this board, schematic parity and ERC (0 errors, all warnings known), data sheets,
      atopile comparison, JLCPCB data, ngspice, bare-board test.
- [x] Flake check `cruise-switch-can-board-test`: a new build gives the same 38 design and order files.
- [x] Flake check `cruise-switch-can-checks-test`: the checks find each of the errors that the tests put into the board.
- [x] EasyEDA Pro project (`cruise_switch_can.epro2`) for the JLCPCB tools and coupons that need one. Examined with the
      real editor on 2027-01-01: see the [board README](hardware/cruise_switch_can/README.md#easyeda-pro-project).
- [x] Firmware: host tests (881 checks) and the Renode co-simulation (102 checks).
- [x] `verify_jlc.py --live`: the 39 parts in the catalog agree with the lock file.
- [x] Orientation of each polarized part, calculated from the CPL and the EasyEDA footprints.
- [x] Top, bottom, schematic and 3D pictures examined.

To do by you, on the order day:

- [ ] Run these commands. All must pass.

  ```bash
  nix build .#checks.x86_64-linux.cruise-switch-can-board-test .#checks.x86_64-linux.cruise-switch-can-firmware-test
  nix develop .#pcb -c python3 patchsets/vehicles/ascent-2023/hardware/cruise_switch_can/verify_jlc.py --live
  ```

- [ ] JLCDFM, before the order: upload `gerbers.zip`, `bom_jlcpcb.csv` and `cpl_jlcpcb.csv` to
      [dfm.jlcpcb.com](https://dfm.jlcpcb.com) (free). It examines the traces, mask, drills, silkscreen and assembly with
      the limits of JLCPCB. We found no proof that the order page does the same analysis, so do it as a separate step.
      Examine each error and warning. Expected warnings: silkscreen at the board edge (`J3`), `D4` near `D1`.
- [ ] Upload `gerbers.zip`, `bom_jlcpcb.csv` and `cpl_jlcpcb.csv` from
      [manufacturing/](hardware/cruise_switch_can/manufacturing/). Select 4 layers, 1.6 mm, 1 oz outer copper, green
      solder mask, tented vias, top side assembly. JLCPCB must show 45 × 40 mm and 4 layers.
- [ ] Select a single board without edge rails. If rails are necessary for assembly: mouse bites only, none on the left
      edge (`J3`), none near `C1`, `C3`, `C4`, `D4`, `SW1`, `LED1`, `R26`.
- [ ] **`D3` in the JLCPCB viewer: the cathode band must be on the right, toward `L1`.** This is the most important
      check, because it depends on how JLCPCB reads the rotation.
- [ ] Examine the other parts in the viewer. View: top side, `J3` at the left edge, `J2` at the right edge. The same
      marks are on the silkscreen.

  | Mark | Left | Right | Top | Bottom |
  | --- | --- | --- | --- | --- |
  | Cathode band (LED: cathode mark) | `D4` | `D1`, `D2`, `D3`, `D5`, `LED2` | `LED1` | `D6` |
  | Plus side of `C1` (the black segment is the minus side) | `C1` | | | |
  | Single lead of a 3-pin SOT-23 | `Q2`, `Q6` | `D7`, `U9`, `Q4`, `Q7` | `Q1`, `Q3`, `Q8`, `Q9` | `Q5` |

  Pin 1: `U7`, `U8`, `U10` at the lower right corner; `U9`, `K1` at the upper left corner; `J1`, `J2` at the
  upper right corner. The opening of `J3` points to the left, out of the board.

- [ ] Export the matched BOM and run `verify_jlc.py --export FILE`.
- [ ] Stock. Lowest on 2026-12-31: `U10` STM32G0B1RBT6 (`C5143679`), 525. Restock lead time is 30 to 52 weeks
      (undated distributor pages), and there is no better stocked drop-in part. Consider a pre-order of 5 to 10.
      Also examine `K1` (`C64399`): the LCSC shop showed 0, the JLCPCB catalog 12382.
- [ ] Make sure that the through-hole parts `J1`, `J2` and `JP1` are in the assembly, or plan to solder them. Do not
      put `K1` through a second reflow or an ultrasonic cleaner.
- [ ] Order the minimum quantity, with only two boards assembled if JLCPCB permits it.
- [ ] Measure the wire size and insulation of the Konik harness, then order the mating parts: Micro-Fit 43025-0400 and
      43025-0600, and contacts with spares. **43030-0007 is for 20–24 AWG and does not hold the 26 AWG harness wires.**
      Use your own 22/24 AWG leads with splices for 26 AWG, or contact 43030-0010. Make an insulated bypass plug.

## 4. After the boards arrive

- [ ] Examine `D3`, `C1`, `K1` and the joints of `L1` before the first power-on.
- [ ] First power-on: current-limited 12 V supply (100 mA), `J2` and CAN not connected. Measure the polarity at the `J1`
      plug before you connect it. Expected: +5V 5.0 V to 5.3 V, +3V3 3.3 V.
- [ ] First USB start: do not push `RESET` on the empty chip. If DFU does not start, remove all power and connect again.
      Keep an SWD probe ready. Use USB only when 12 V is off, and touch the metal shell first.
- [ ] Bench test, with a 4.02 kΩ dummy load. Use 12 V for relay tests: with weak USB power a hot
      relay possibly does not switch on.
- [ ] First start of the firmware on the bench (the option byte write was never run on a chip).
- [ ] Use tap mode first in the car. Do not cut wires until tap mode works.
- [ ] Permit the command frame `0x6E0` in the panda safety code. openpilot cannot operate the board
      before this.
- [ ] Before in-line mode: find how EyeSight reacts to the 2 ms to 4 ms open line when `K1` switches.

## Later revision

`K1` stays for Rev 2.4. Notes and parts for a solid-state bypass are in the
[board README](hardware/cruise_switch_can/README.md#possible-future-revision-solid-state-bypass). If
the board gets a new layout, also consider STM32G0B1CBT6 (`C2847904`, 48 pins, 2798 in stock on
2026-12-31): same family, but approx. five outputs must move. Its pinout was not compared with the
data sheet.

Other improvements for a new layout (no one is necessary for Rev 2.4): ESD parts on USB D+/D- and VBUS, a 1 kΩ
resistor from `USB_VBUS` to `GND`, clamp parts on the two sense lines and +3V3, 10 Ω to 22 Ω in series with `Q6` and
`Q7`, 33 kΩ for `R33`/`R41`, a 0 Ω resistor as `NT1`, 63 V parts for `C1` and `C13`, a 22 µH / 1.95 A inductor
(`C216197`) as `L1`.
