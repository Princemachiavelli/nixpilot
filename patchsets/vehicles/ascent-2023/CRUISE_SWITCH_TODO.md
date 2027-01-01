# Cruise switch interposer: to do before and after the order

Board: [hardware/cruise_switch_can](hardware/cruise_switch_can/README.md) (Rev 2.4, not built). Wiring
background: [CRUISE_SWITCH_INTERPOSER.md](CRUISE_SWITCH_INTERPOSER.md). Estimated order cost: $150
before coupons.

**Order only when step 1 passes, a second person finds no serious problem, and step 3 is clean.**

## 1. Manual resistor test in the car (no board necessary)

A resistor between two wires does the same as the board in tap mode. Keep the steering wheel
connected. Do not cut wires. Connector: EyeSight `Rf21`, pins 19 (`CR+`), 20 (`CRM`), 7 (`CRG`).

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

- [ ] A second person with electronics experience compares the schematic with the data sheets: 12 V
      input and buck converter, `K1` pinout, MCU power/boot/USB pins, CAN transceiver.
- [ ] Data sheet review by Claude (not done; does not replace the second person).
- [ ] Print the board at 1:1 and examine the size, the connectors and the mounting holes.
- [ ] Optional for a permanent installation: 63 V or higher parts for `C1` and `C13` (simulated worst
      case 52.6 V for less than 50 µs, rated 50 V).

## 3. Order files and JLCPCB

- [x] `build.sh`, firmware tests (878 checks), co-simulation (96 checks) and `verify_jlc.py --live`
      pass (2026-12-31). The saved Gerbers, BOM and CPL agree with a new build.
- [x] All DRC and ERC warnings examined. `build.sh` now stops on a new one.
- [x] All 39 BOM part types are in stock (2026-12-31).
- [ ] Do the stock check again on the order day. Lowest: `U10` STM32G0B1RBT6 (`C5143679`), 525 in
      stock. Restock lead time is 30 to 52 weeks (undated distributor pages), and there is no better
      stocked drop-in part. Consider a pre-order of 5 to 10.
- [ ] Upload `gerbers.zip`, `bom_jlcpcb.csv` and `cpl_jlcpcb.csv` from
      [manufacturing/](hardware/cruise_switch_can/manufacturing/). Select 4 layers, 1.6 mm, top side
      assembly.
- [ ] Examine all rotations in the JLCPCB viewer, mainly `K1`, `U7`, `D7`, `J1`–`J3`, `C1` and the diodes.
- [ ] Export the matched BOM and run `verify_jlc.py --export FILE`.
- [ ] Make sure that `J1` and `J2` are in the assembly, or plan to solder them.
- [ ] Order the minimum quantity, with only two boards assembled if JLCPCB permits it.
- [ ] Order the mating parts (stock not examined): Micro-Fit 43025-0400 and 43025-0600, crimp contacts
      43030-0007 with spares. Make a bypass plug.

## 4. After the boards arrive

- [ ] Bench test first, with a 4.02 kΩ dummy load. Use 12 V for relay tests: with weak USB power a hot
      relay possibly does not switch on.
- [ ] First start of the firmware on the bench (the option byte write was never run on a chip).
- [ ] Use tap mode first in the car. Do not cut wires until tap mode works.
- [ ] Permit the command frame `0x6E0` in the panda safety code. openpilot cannot operate the board
      before this.
- [ ] Before in-line mode: find how EyeSight reacts to the 1 ms to 3 ms open line when `K1` switches.

## Later revision

`K1` stays for Rev 2.4. Notes and parts for a solid-state bypass are in the
[board README](hardware/cruise_switch_can/README.md#possible-future-revision-solid-state-bypass). If
the board gets a new layout, also consider STM32G0B1CBT6 (`C2847904`, 48 pins, 2798 in stock on
2026-12-31): same family, but approx. five outputs must move. Its pinout was not compared with the
data sheet.
