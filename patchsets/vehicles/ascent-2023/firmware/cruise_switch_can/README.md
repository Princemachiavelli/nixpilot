# Cruise switch interposer firmware (STM32G0B1RBT6, board Rev 2.4)

Firmware for the board in [`../../hardware/cruise_switch_can`](../../hardware/cruise_switch_can/README.md).
It receives press commands on CAN and simulates the steering-wheel cruise buttons of the
2023 Subaru Ascent at the EyeSight switch inputs.

**Status: simulated only.** No board exists at this time. The firmware was not run on hardware.

> **Open item: panda safety change.** The comma device cannot send the command frame `0x6E0`
> until the panda safety code for this vehicle permits this ID on the bus that the board
> connects to. This change is not made. Without it, the board gives its status (`0x6E1`) but
> does not receive commands from openpilot.

## Function

There are two modes. One relay switches the two lines (`CR+` and `CRM`), so the lines always have the same
mode. The host selects the mode in the command frame.

| Mode | Relay | Function |
|---|---|---|
| Tap (default) | Off | The wheel is connected directly to EyeSight. For a simulated press, one MOSFET channel puts a resistor in parallel with the 4.02 kΩ idle resistor of the wheel. |
| In-line | On | The wheel is connected to the sense inputs of the board. EyeSight sees only the board: its idle resistors and the MOSFET channels. The firmware copies each wheel button to EyeSight (delay 12 ms to 14 ms in the simulation). |

Safety rules of the firmware:

1. The independent watchdog starts first (100 ms; only the option byte write at the first start is
   before it). The main loop feeds it one time for each 1 ms tick. A reset releases all outputs: the wheel is then connected directly to EyeSight.
2. Without a valid command frame for 250 ms, all MOSFET channels, the relay and the idle resistors go off.
3. A command frame is valid only with the correct ID, length, magic byte, CRC-8 and a rolling
   counter that changed. The first frame of a new link cannot start a press.
4. One simulated press at a time. Press time 40 ms to 1200 ms. 80 ms minimum between presses.
5. The driver has priority. A wheel button stops a simulated press, and new presses are refused
   for 1500 ms. In in-line mode this is always true. In tap mode the firmware sees the wheel
   only as a change of the line voltage, and there are cases that it cannot see (see the limits).
6. The firmware reads back the EyeSight line voltage for each press. If the voltage is not in
   the service manual window of the button (±50 mV) for 30 ms, or if the line is not idle when
   no channel is closed (50 ms), or if the ADC gives no result, the line gets a latched fault:
   channel off, relay off. The relay is common, so the two lines go to tap mode. The other line
   continues to accept presses. The host must send the clear flag.
7. The relay closes only when the two lines are idle, and opens immediately on a fault or a lost
   link. The idle resistors come on 4 ms after the relay (its operate time is 3 ms maximum) and go off
   together with it. Thus EyeSight does not see the wheel and the idle resistor in parallel (2 kΩ, near
   `RES/+`). If the wheel input is open from the start (the relay did not operate, or in-line mode with
   a tap harness), the parallel time is 30 ms maximum and the line gets a fault.
8. In tap mode, a line that is at the level of `RES/+` for 30 s gets a fault: an idle MOSFET
   possibly stays closed.
9. If the 16 MHz crystal does not start, the CAN transceiver stays in standby and the board stays in
   bypass. The internal oscillator is not accurate enough for CAN. The host sees no status frame.
10. After a CAN bus-off, the firmware starts the CAN controller again after 100 ms.
11. The default build is a normal CAN node: it acknowledges frames and sends the status frame.
    Build with `CAN_TX_ENABLE=0` for a firmware that only listens (no acknowledge bit, no error
    frame, no status frame).

## CAN protocol

Classic CAN, 500 kbit/s, standard identifiers. See [`src/protocol.h`](src/protocol.h) for the
byte layout.

| ID | Direction | Period | Content |
|---|---|---|---|
| `0x6E0` | Host → board | 100 ms or less (50 ms recommended) | Mode flags, button, press sequence number, press time, magic byte, counter, CRC-8 |
| `0x6E1` | Board → host | 50 ms | Relay state, link, driver activity, faults, simulated button, EyeSight line voltages, wheel levels, result of the last press |

The two IDs are not in the Subaru DBC files of opendbc and not in the ID lists of the CAN notes
in this directory (`../../CAN_FINDINGS.md` and related files). A complete log of the bus that
the board connects to was not examined: do this before the first use. The comma device cannot
send `0x6E0` until the panda safety code permits this ID. That change is not part of this work.

## Build

```bash
nix develop .#pcb -c make -C patchsets/vehicles/ascent-2023/firmware/cruise_switch_can all test
```

- `make`: `build/cruise_switch_can.elf` and `.bin` (approx. 4 KB), with the status frame.
- `make CAN_TX_ENABLE=0`: listen-only.
- `make PROGRAM_NBOOT_SEL=0`: do not program the option bit (see below).
- `make test`: host tests of the control logic (`tests/test_logic.c`) with an ideal model of
  the switch lines. The tests also calculate the CAN bit timing (500 kbit/s, sample point 87.5 %).

Flash an empty board with USB DFU (the ROM bootloader starts automatically on an empty chip):
`dfu-util -a 0 -s 0x08000000:leave -D build/cruise_switch_can.bin`. On its first start the
firmware clears the option bit `nBOOT_SEL`, so that the `BOOT` button works for later updates.
Do the update only when the board is not connected to the vehicle, or when the ignition is off.

## Co-simulation (Renode + ngspice)

```bash
nix develop .#pcb -c patchsets/vehicles/ascent-2023/firmware/cruise_switch_can/sim/run.sh
```

The same test is a flake check: `nix build .#checks.x86_64-linux.cruise-switch-can-firmware-test`.

How it works:

1. `sim/analog_model.py` reads the component list of the board generator
   (`generate_board.py`) and makes an ngspice netlist: all resistors, the MOSFET outputs,
   the relay contacts, the EyeSight input (2.915 V, 1075 Ω, fitted to the service manual) and
   the wheel switch. The vehicle values and the voltage windows are in `circuit.py` of the board; the
   ngspice analysis of the board uses the same file. ngspice solves 720 operating points (relay state × closed channels × wheel
   resistance). The same script reads the MCU pin map from the board netlist and the KiCad
   symbol. `tools/check_board.py` compares it with `src/pins.h`. It also compares the thresholds in
   `src/logic.h`, the read-back windows in `src/logic.c` and the constants of the host test with the board
   and the service manual.
2. Renode runs the unmodified firmware ELF on a model of the STM32G0B1
   (`sim/cruise_switch_can.repl`: Cortex-M0+, GPIO, ADC, FDCAN, independent watchdog).
3. `sim/cosim.py` connects the two. Each simulated millisecond it reads the MCU output pins,
   applies the component delays (relay 3 ms, with all contacts open during the change-over, or with the
   old contact closed until the end), looks up the node voltages, applies the RC filters of the ADC inputs and sets
   the ADC input voltages. A host model sends the CAN frames.
4. `sim/report.py` writes `build/sim/measurements.md` and `build/sim/eyesight_pin_voltage.png`.

The pass criteria are the voltage windows of the Subaru service manual and the rules above.
They are not taken from the firmware source.

Result of the last run (102 checks, 0 failed). The complete table is in
[`sim/results/measurements.md`](sim/results/measurements.md).

![Simulated voltage at the EyeSight pins](sim/results/eyesight_pin_voltage.png)

The short 2.9 V pulses are the relay change-overs (the line is open for 2 ms to 4 ms).

| Measurement | Simulated | Expected |
|---|---|---|
| Idle voltage at the EyeSight pin (bypass and in-line) | 2.290 V | 2.2 V to 2.4 V |
| `RES/+` | 1.679 V | 1.6 V to 1.8 V |
| `DIST+` and lane centering | 1.128 V | 1.1 V to 1.2 V |
| `SET/-` | 0.550 V | 0.5 V to 0.6 V |
| `DIST-` and `CRUISE` main | 0.001 V | 0 V to 0.1 V |
| Length of a 120 ms press at the EyeSight pin | 119 ms | 116 ms to 124 ms |
| In-line mode: delay from the wheel button to EyeSight | 12 ms to 14 ms | 25 ms maximum |
| Driver override of a simulated press (in-line) | 13 ms | 25 ms maximum |
| MOSFET that does not close: line released after | 50 ms | 70 ms maximum |
| MOSFET that stays closed: relay off after | 55 ms | 90 ms maximum |
| CAN link lost: all outputs off after | 250 ms | 255 ms maximum |
| Firmware hang: all outputs off after (watchdog) | 100 ms | 105 ms maximum |
| Relay change-over to in-line mode: EyeSight line open (2.90 V) for | 4 ms | 5 ms maximum |
| Relay change-over to tap mode: EyeSight line open for | 2 ms | 3 ms maximum |
| Relay change-over: lowest voltage (no false button) | 2.289 V | 2.2 V to 2.4 V |
| Idle MOSFET that does not close: relay off after | 80 ms | 100 ms maximum |
| Crystal does not start: CAN frames sent, and no reset loop | 0 | 0 |
| CAN bus-off: the controller runs again after | less than 150 ms | 150 ms maximum |
| Listen-only build (`CAN_TX_ENABLE=0`): CAN frames sent | 0 | 0 |

Fault injection that the tests use: a MOSFET that does not close, a MOSFET that stays
closed, an idle MOSFET that does not close or stays closed, a relay that does not operate (host test),
a relay with a slow contact, a host that stops, an endless loop in the firmware, a CAN controller that
stops (bus-off), a crystal that does not start, an open wheel connector (host test), in-line mode with a
tap harness (host test), a host that repeats one frame (host test).

### What the simulation does not prove

- **Tap mode cannot always give the driver priority.** A simulated button and a wheel button
  are in parallel. In 15 of the 24 combinations the voltage leaves the window and the firmware
  stops the press in approx. 50 ms. In 9 combinations EyeSight sees the simulated button until
  the press ends (1.2 s maximum): a simulated `DIST-` or `CRUISE` main (a short circuit hides
  each wheel button), and a simulated `SET/-` while the driver pushes `RES/+`. The host test
  `test_tap_driver_combinations` records this. In-line mode does not have this limit.

- **The Renode peripheral models are not the silicon.** The FDCAN model is the model of the
  STM32L5 at the addresses of the G0 (same register layout). The RCC and flash interface are
  small stubs. The clock setup, the ADC calibration and sample time, and the real CAN bit
  timing are not tested. The bit timing is only calculated in the host test.
- **The option byte write (`nBOOT_SEL`) is not simulated.** The code did not run on a chip.
  Do the first start on the bench.
- **Register definitions.** `src/stm32g0b1.h` was compared with the ST device header
  (`stm32g0b1xx.h`: bases, offsets, bit positions) and the ST HAL (flash keys, FDCAN message
  RAM layout). The pin functions (AF3 on PB8/PB9) agree with the data sheet. The sequences
  (clock switch, ADC start, option byte write) were not compared with a reference.
- **The watchdog reset flag** in the status frame is not simulated.
- **USB DFU** is a function of the ROM bootloader and is not simulated.
- **The analog model is DC** with fixed delays. It does not model contact bounce, the MOSFET
  output capacitance, or the real EyeSight input (the model is a fit to four voltages).
- **The reaction of EyeSight** is not modeled: the debounce time, the reaction to the 2 ms to 4 ms open
  line at each relay change-over, and the fault detection time (DTC B28B8/B28B9).
- A MOSFET that stays closed cannot be removed from the line by the firmware. The firmware
  reports the fault and goes to bypass, but EyeSight continues to see that button.

Measure these items on the first board before you connect it to the vehicle.
