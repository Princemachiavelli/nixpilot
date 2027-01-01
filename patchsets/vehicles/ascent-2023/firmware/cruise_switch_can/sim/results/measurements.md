# Co-simulation measurements

## Firmware build: default (status frame on)

Simulated time 18.9 s, 362 CAN frames sent by the firmware.

| Check | Measured | Expected | Result |
|---|---|---|---|
| Bypass idle voltage, CR+ | 2.289 V | 2.200 to 2.400 V | PASS |
| Bypass idle voltage, CRM | 2.289 V | 2.200 to 2.400 V | PASS |
| All outputs off | yes | yes | PASS |
| Status frame period | 50.0 ms | 49.0 to 51.0 ms | PASS |
| Status: CRC correct, no link, crystal clock | yes | yes | PASS |
| Status: measured CR+ voltage | 2.269 V | 2.200 to 2.400 V | PASS |
| Tap RES: EyeSight pin voltage | 1.678 V | 1.600 to 1.800 V | PASS |
| Tap RES: press length at the EyeSight pin | 119 ms | 116 to 124 ms | PASS |
| Tap RES: the other line stays idle | yes 2.289 to 2.289 V | yes | PASS |
| Tap SET: EyeSight pin voltage | 0.550 V | 0.500 to 0.600 V | PASS |
| Tap SET: press length at the EyeSight pin | 118 ms | 116 to 124 ms | PASS |
| Tap SET: the other line stays idle | yes 2.289 to 2.289 V | yes | PASS |
| Tap DIST_UP: EyeSight pin voltage | 1.128 V | 1.100 to 1.200 V | PASS |
| Tap DIST_UP: press length at the EyeSight pin | 119 ms | 116 to 124 ms | PASS |
| Tap DIST_UP: the other line stays idle | yes 2.289 to 2.289 V | yes | PASS |
| Tap DIST_DN: EyeSight pin voltage | 0.000 V | 0.000 to 0.100 V | PASS |
| Tap DIST_DN: press length at the EyeSight pin | 119 ms | 116 to 124 ms | PASS |
| Tap DIST_DN: the other line stays idle | yes 2.289 to 2.289 V | yes | PASS |
| Tap MAIN: EyeSight pin voltage | 0.000 V | 0.000 to 0.100 V | PASS |
| Tap MAIN: press length at the EyeSight pin | 119 ms | 116 to 124 ms | PASS |
| Tap MAIN: the other line stays idle | yes 2.289 to 2.289 V | yes | PASS |
| Tap LKAS: EyeSight pin voltage | 1.128 V | 1.100 to 1.200 V | PASS |
| Tap LKAS: press length at the EyeSight pin | 119 ms | 116 to 124 ms | PASS |
| Tap LKAS: the other line stays idle | yes 2.289 to 2.289 V | yes | PASS |
| Relay and idle resistors stayed off | yes | yes | PASS |
| Driver RES reaches EyeSight directly | 1.678 V | 1.600 to 1.800 V | PASS |
| Driver RES length at the EyeSight pin | 300 ms | 299 to 301 ms | PASS |
| No MOSFET channel closed | yes | yes | PASS |
| Status: press result (5 = refused, driver) | 5 | 5 to 5 | PASS |
| A command 100 ms after the driver is refused (hold-off) | yes | yes | PASS |
| Relay on, idle resistors on | yes | yes | PASS |
| Relay change-over: time with the EyeSight line open (crp) | 4 ms | 0 to 5 ms | PASS |
| Relay change-over: voltage of the open line (crp) | 2.897 V | 2.400 to 3.000 V | PASS |
| Relay change-over: lowest voltage, no false button (crp) | 2.289 V | 2.200 to 2.400 V | PASS |
| In-line idle voltage from the board resistor (crp) | 2.289 V | 2.200 to 2.400 V | PASS |
| Relay change-over: time with the EyeSight line open (crm) | 4 ms | 0 to 5 ms | PASS |
| Relay change-over: voltage of the open line (crm) | 2.898 V | 2.400 to 3.000 V | PASS |
| Relay change-over: lowest voltage, no false button (crm) | 2.290 V | 2.200 to 2.400 V | PASS |
| In-line idle voltage from the board resistor (crm) | 2.290 V | 2.200 to 2.400 V | PASS |
| Status: relay on, idle resistors on, wheel idle on both lines | yes | yes | PASS |
| Copy RES: EyeSight pin voltage | 1.678 V | 1.600 to 1.800 V | PASS |
| Copy RES: delay wheel to EyeSight | 12 ms | 0 to 25 ms | PASS |
| Copy RES: press length at the EyeSight pin | 300 ms | 290 to 310 ms | PASS |
| Copy SET: EyeSight pin voltage | 0.550 V | 0.500 to 0.600 V | PASS |
| Copy SET: delay wheel to EyeSight | 13 ms | 0 to 25 ms | PASS |
| Copy SET: press length at the EyeSight pin | 300 ms | 290 to 310 ms | PASS |
| Copy DIST_UP: EyeSight pin voltage | 1.128 V | 1.100 to 1.200 V | PASS |
| Copy DIST_UP: delay wheel to EyeSight | 13 ms | 0 to 25 ms | PASS |
| Copy DIST_UP: press length at the EyeSight pin | 300 ms | 290 to 310 ms | PASS |
| Copy DIST_DN: EyeSight pin voltage | 0.000 V | 0.000 to 0.100 V | PASS |
| Copy DIST_DN: delay wheel to EyeSight | 14 ms | 0 to 25 ms | PASS |
| Copy DIST_DN: press length at the EyeSight pin | 300 ms | 290 to 310 ms | PASS |
| Copy MAIN: EyeSight pin voltage | 0.000 V | 0.000 to 0.100 V | PASS |
| Copy MAIN: delay wheel to EyeSight | 14 ms | 0 to 25 ms | PASS |
| Copy MAIN: press length at the EyeSight pin | 300 ms | 290 to 310 ms | PASS |
| Copy LKAS: EyeSight pin voltage | 1.128 V | 1.100 to 1.200 V | PASS |
| Copy LKAS: delay wheel to EyeSight | 13 ms | 0 to 25 ms | PASS |
| Copy LKAS: press length at the EyeSight pin | 300 ms | 290 to 310 ms | PASS |
| No fault | yes | yes | PASS |
| In-line RES: EyeSight pin voltage | 1.678 V | 1.600 to 1.800 V | PASS |
| In-line RES: press length at the EyeSight pin | 119 ms | 116 to 124 ms | PASS |
| In-line RES: the other line stays idle | yes 2.290 to 2.290 V | yes | PASS |
| Override: delay until EyeSight sees the driver's SET | 13 ms | 0 to 25 ms | PASS |
| Override: EyeSight pin voltage | 0.550 V | 0.500 to 0.600 V | PASS |
| Override: the RES press did not continue | yes | yes | PASS |
| Status: press result (5 = stopped by the driver) | 5 | 5 to 5 | PASS |
| Time until the CR+ line is released (relay off, channel off) | 50 ms | 0 to 70 ms | PASS |
| Status: CR+ fault code (2 = read-back) | 2 | 2 to 2 | PASS |
| The two lines are in tap mode, no fault on CRM | yes | yes | PASS |
| CR+ voltage after the release (wheel connected directly) | 2.289 V | 2.200 to 2.400 V | PASS |
| After the clear command: no fault, relay on again | yes | yes | PASS |
| Time until relay K1 is off | 55 ms | 0 to 90 ms | PASS |
| Status: CR+ fault code (3 = line not idle) | 3 | 3 to 3 | PASS |
| After the clear command: no fault, relay on again | yes | yes | PASS |
| Relay change-over to tap mode: lowest voltage, no false button (crp) | 2.289 V | 2.200 to 2.400 V | PASS |
| Relay change-over to tap mode: open line (crp) | 2 ms | 0 to 3 ms | PASS |
| Time until relay K1 is off | 80 ms | 0 to 100 ms | PASS |
| Status: CRM fault code (3 = line not idle) | 3 | 3 to 3 | PASS |
| After the clear command: no fault, relay on again | yes | yes | PASS |
| Time from the last frame until all outputs are off (rule: 250 ms) | 250 ms | 200 to 255 ms | PASS |
| Relay released (bypass) | yes | yes | PASS |
| CR+ voltage in bypass | 2.289 V | 2.200 to 2.400 V | PASS |
| Status: no link | yes | yes | PASS |
| Before the hang: relay on and SET closed | yes | yes | PASS |
| Time from the hang until all outputs are off (watchdog 100 ms) | 100 ms | 0 to 105 ms | PASS |
| CR+ voltage after the reset (bypass) | 2.289 V | 2.200 to 2.400 V | PASS |
| The firmware runs again (status frames) | yes | yes | PASS |
| The relay operated and released | yes | yes | PASS |
| The wheel and the idle resistors are never parallel (2 kOhm, 1.9 V) | yes lowest voltage 2.289 V | yes | PASS |
| Stopped after 50 ms | yes | yes | PASS |
| Started again after 150 ms | yes | yes | PASS |
| Status frames continue, link is good | yes | yes | PASS |
| With the crystal: CAN transceiver in normal mode | yes | yes | PASS |
| Frames sent without the crystal | 0 frames | 0 to 0 frames | PASS |
| CAN transceiver in standby | yes | yes | PASS |
| The firmware runs (1 ms counter), no reset loop | 575 ms | 500 to 600 ms | PASS |
| All outputs stay off, also after a command | yes | yes | PASS |
| CR+ voltage (bypass) | 2.289 V | 2.200 to 2.400 V | PASS |

Test steps:

- 0.0 s: 1. Power-on without a host: bypass
- 0.3 s: 2. Tap mode (relay off): simulated presses, 120 ms each
- 3.0 s: 3. Tap mode: the driver pushes RES; a SET command at the same time is refused
- 5.1 s: 4. In-line mode: relay on, idle resistors on
- 5.5 s: 5. In-line mode: the firmware copies each wheel button to EyeSight (300 ms each)
- 10.0 s: 6. In-line mode: host press RES 120 ms, then a 1000 ms press that the driver overrides
- 12.7 s: 7. Fault: the SET MOSFET does not close (read-back)
- 13.4 s: 8. Fault: the RES MOSFET stays closed (stuck)
- 14.2 s: 8b. Fault: the idle MOSFET of CRM does not close
- 15.2 s: 9. The host stops during a 1200 ms press (CAN link lost)
- 15.8 s: 10. Firmware hang during a press in in-line mode (watchdog)
- 16.9 s: 11. Slow relay: the wheel contact opens at the end of the operate time (worst case)
- 17.8 s: 12. CAN bus-off: the controller stops and the firmware starts it again
- 18.2 s: 13. The crystal does not start: CAN stays off, bypass

## Firmware build: listen only (CAN_TX_ENABLE=0)

Simulated time 1.0 s, 0 CAN frames sent by the firmware.

| Check | Measured | Expected | Result |
|---|---|---|---|
| Tap mode RES: EyeSight pin voltage | 1.678 V | 1.600 to 1.800 V | PASS |
| Tap mode RES: press length at the EyeSight pin | 119 ms | 116 to 124 ms | PASS |
| Tap mode RES: the other line stays idle | yes 2.289 to 2.289 V | yes | PASS |
| Frames sent by the firmware | 0 frames | 0 to 0 frames | PASS |

Test steps:

- 0.0 s: Listen-only firmware (CAN_TX_ENABLE=0): no CAN transmission
