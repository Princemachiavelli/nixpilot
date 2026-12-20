# Tonight's Tasks & Hardware Notes (Subaru Ascent 2023)

## 1. Stationary LH BSM Radar (`0x742`) UDS Reset Test

After a drive when the LH blind-spot radar has tripped `B2328` (`0x228` byte 2 latched to `0x68`, dash shows BSD/RCTA disabled), leave the engine idling in **Park** and test:

- `14 FF FF FF` (`ClearDiagnosticInformation`) to `0x742`
- `11 01` (`ECUReset - hardReset`) to `0x742`
- **Safe:** Neither command triggers `0x31` calibration (`B2329` is NOT wiped).
- **Check:**
  1. Does `0x742` accept `11 01` at `0 mph` (engine running), or return `NRC 0x22`?
  2. Does `0x228` byte 2 drop back `0x68 -> 0x48` (restoring `L_ADJACENT`/`L_APPROACHING`)?
  3. Does EyeSight's companion `B28BC` warning clear automatically or stay latched until key-off?
- *(Long-term fix remains squaring the bent LH rear-bumper radar bracket per `.worktrees/obd-probe/BSD_RADAR_DEBUG.md` — horizontal yaw offset `+77` vs RH `+8`.)*

## 2. Port `bsmUnavailable` with Verified `0x228` Bit 21 (`BSD_FAULT`)

- Confirmed across routes `00000005`, `0000002d`, and `0000002f`: `0x228` (`BSD_RCTA`) never times out on `B2328`; instead, **byte 2 bit 5 (DBC bit `21`, `0x48 -> 0x68`)** latches to `1` and silences `L_ADJACENT`/`L_APPROACHING` (while RH keeps working).
- Wire `SG_ BSD_FAULT : 21|1@1+ (1,0) [0|1] "" XXX` into `opendbc` + port `Princemachiavelli/{opendbc,openpilot}` `bsm-unavailable` branch so openpilot alerts *"Blindspot Unavailable — Check Mirrors"* when signaling left after dropout.

---

## 3. Dual-Bus `subaru_d` + 2nd Red Panda Schematic (`P/U1 CAN` Bus-1 Intercept)

### Goal

Leave **EyeSight 100% awake** (preserving stock **AEB** and **SecOC `0x22B` hydraulic braking to 0 mph + HOLD**) while cutting & relaying **Bus 1 (`P/U1 CAN`, pins 14/2)** on the 24-pin EyeSight mirror connector so openpilot can cleanly:

- Forward `0x220` + `0x22B` + `0x23B` (SecOC braking & AEB) straight through untouched at the STM32 MCU level (`< 0.2 ms`)
- Inject `0x040` gas tap on EyeSight's side of Bus 1 for **true SNG HOLD auto-resume**
- Replace `0x221` / `0x22C` / `0x222` in-line for **0 → 20 mph accel** and **`mapd` speed-limit/curve capping**

### Do I Really Need a 2nd Harness Box?

- **For daily driving: YES (strongly recommended — $50 from comma vs DIY relay risk).**
- **Why:** A Red Panda itself has **no internal relay** — it only has relay-driver GPIOs (`pin_relay_SBU1`/`SBU2` in `panda/board/boards/red.h`) that open/close the **normally-closed (NC) solid-state/DPDT relay** inside a comma **Harness Box** over an OBD-C cable.
  - **Without a relay/harness box:** You *could* wire Car-side `P/U1 CAN` -> Red Panda `CAN1` and EyeSight-side `P/U1 CAN` -> Red Panda `CAN3` directly for a bench/parking-lot test, **but** anytime the comma four or Red Panda is off, rebooting, or unplugged, `P/U1 CAN` is physically severed and the dash lights up with EyeSight/ACC/AEB/ABS/Transmission faults.
  - **With a standalone Harness Box #2 (or a 2nd `subaru_d` harness):** Zero custom PCB soldering, automatic `SBU1/SBU2` orientation detection by `harness.h`, and **instant fail-safe mechanical/SSR passthrough** whenever power drops or openpilot stops!
  - *(Note: You only need **1× Red Panda + 1× standalone Harness Box + short OBD-C cable + USB-C data cable**. You do NOT need a USB hub — the comma four has a second USB 3.1 Gen 2 USB-C port!)*

### Wiring Diagram (Exact `subaru_d` 24-Pin EyeSight Connector)

> **CRITICAL SAFETY WARNING:** Comma **OBD-C** cables use a USB-C connector shell carrying **unnegotiated +12V** on VBUS and raw CAN on TX/RX. **NEVER** plug an OBD-C cable into the comma four's USB 3.1 port or a phone/laptop — ONLY connect OBD-C between a **Harness Box** and a **Panda's OBD-C port**!

```text
                       24-PIN EYESIGHT CONNECTOR (ABOVE MIRROR)
                 [CAR SIDE]                                [EYESIGHT CAMERA]
                     |                                             |
   Pins 13/1 --------+-----> [ HARNESS BOX #1 (Stock) ] -----------+--------> Pins 13/1
   (Chassis CAN)     |          Relay #1 (NC fail-safe)            |          (Chassis CAN)
                     |                 |                           |
                     |            OBD-C cable                      |
                     |                 v                           |
                     |        [ COMMA FOUR ]                       |
                     |        Port 1: OBD-C (Internal Panda)       |
                     |          Bus 0 = Car Chassis CAN            |
                     |          Bus 1 = (unused / optional tap)    |
                     |          Bus 2 = EyeSight Chassis CAN       |
                     |                                             |
                     |        Port 2: USB 3.1 Gen 2 (Standard USB) |
                     |                 |                           |
                     |        Standard USB-C cable (5V + USB data) |
                     |                 v                           |
                     |        [ RED PANDA (External) ]             |
                     |          USB-A/C host -> Comma 4 Port 2     |
                     |          OBD-C port   -> Harness Box #2     |
                     |            Bus 4 (CAN1) = Car P/U1 CAN      |
                     |            Bus 6 (CAN3) = EyeSight P/U1 CAN |
                     |                 ^                           |
                     |            OBD-C cable                      |
                     |                 |                           |
   Pins 14/2 --------+-----> [ HARNESS BOX #2 (Relay #2) ] --------+--------> Pins 14/2
   (P/U1 ACC CAN)    |          Relay #2 (NC fail-safe)            |          (P/U1 ACC CAN)
                     |          +12V / GND tapped from Harness #1  |
                     |                                             |
   All other pins ---+=============================================+--------> All other pins
   (12V, GND, LIN, etc.)          Straight pass-through
```

### Two Physical Ways to Build It (Zero Factory Car Wires Cut!)

1. **Option 1 — Re-pinned 2nd `subaru_d` harness (zero soldering):**
   - Buy a 2nd `subaru_d` harness (includes Harness Box #2 + 24-pin M/F passthrough) and stack it in series with Harness #1.
   - Using a pin-extraction tool on Harness #2's 24-pin plugs, swap pins **13/1 ↔ 14/2** so Harness Box #2's relay cuts **pins 14/2 (`P/U1 CAN`)** while passing pins 13/1 straight through.
   - Leave Harness #2's OBD-II power connector disconnected (power Harness Box #2's relay coil via the existing 12V/IGN lines already in the 24-pin connector).
2. **Option 2 — Slim splice using standalone Harness Box #2 (fits cleaner under mirror cover):**
   - Buy just **1× standalone Harness Box** + **18-pin Molex pigtail** (`commaai/hardware/harness/v3/Harness_Box.pdf` & `Developer_Harness.pdf`).
   - Cut ONLY the two aftermarket `P/U1 CAN` pass-through wires (**Pin 14 = `P/U1 CAN_H`**, **Pin 2 = `P/U1 CAN_L`**) on your existing `subaru_d` harness:
     - Car-side Pin 14 / Pin 2 -> Harness Box #2 `CAN1_H` / `CAN1_L` (Car side of Relay #2)
     - EyeSight-side Pin 14 / Pin 2 -> Harness Box #2 `CAN3_H` / `CAN3_L` (Camera side of Relay #2)
     - Tap `12V`, `IGN`, and `GND` from Harness #1's Molex wires to Harness Box #2 so Relay #2 + `SBU` ignition detection work cleanly.

### Software Work Required (in `openpilot-nix`)

1. Restore 2-panda support in `openpilot/selfdrive/pandad/pandad.cc` (or run a small dedicated Panda #2 service) so Panda #1 = internal SPI (`buses 0–2`) and Panda #2 = external USB Red Panda (`buses 4–6`).
2. Add a `SUBARU_BUS1` safety mode in `opendbc/safety/modes/subaru.h` (flashed to the Red Panda):
   - Forward `0x220`, `0x22B`, `0x23B` straight through EyeSight -> Car at MCU level (`< 0.2 ms`, never blocked!).
   - Allow blocking/replacing `0x040` (Car -> EyeSight, for SNG HOLD auto-resume) and `0x221`/`0x22C`/`0x222` (EyeSight -> Car, for `0->20 mph` accel & `mapd` speed capping whenever EyeSight `Brake_Pressure == 0` and `AEB_Status == 0`).
