# Subaru Ascent 2023 — Dual-Bus `subaru_d` + Red Panda Harness Schematic

Architecture, wiring diagram, and parts list for intercepting **Bus 1 (`P/U1 CAN`, pins 14/2)** alongside the existing **Bus 0/2 (`Chassis CAN`, pins 13/1)** on the 24-pin EyeSight mirror connector.

## Why Two Pandas Are Required

- Confirmed in `panda/board/boards/cuatro.h`: the comma four's internal STM32H7 panda only has **3 hardware FDCAN peripherals** (`FDCAN1`, `FDCAN2`, `FDCAN3`; transceiver 4 is OBD-II muxed onto `FDCAN2`) and the OBD-C cable only carries 3 CAN pairs.
- Intercepting both Chassis CAN (`0x124` angle LKAS, `0x3C4` alert suppression) and Powertrain/ACC CAN (`P/U1 CAN`) simultaneously requires **4 simultaneous CAN transceivers + 2 fail-safe relays**.
- **No USB hub needed:** the comma four has **two USB-C ports** — Port 1 (`OBD-C`, internal panda) and Port 2 (`USB 3.1 Gen 2`, connects directly to an external STM32H7 **Red Panda**).
- **Red Panda (STM32H7) required:** modern openpilot 0.10 `panda` firmware dropped STM32F4 Black Panda (`panda/board/boards/` only supports `cuatro.h`, `tres.h`, and `red.h`).

## What This Unlocks (Leaving EyeSight 100% Awake)

- **Full stock EyeSight hydraulic braking to 0 mph + HOLD + AEB** untouched (`0x220` / `0x22B` SecOC / `0x23B` forwarded straight through at STM32 MCU speed `< 0.2 ms`).
- **True Gen2 SNG HOLD auto-resume:** inject `0x040` gas tap on EyeSight's side of Bus 1 when a stopped lead departs.
- **Hybrid openpilot accel (`0 -> 20+ mph`) & `mapd` speed-limit/curve capping:** replace `0x221` / `0x22C` / `0x222` in-line whenever EyeSight is not braking (`Brake_Pressure == 0` and `AEB_Status == 0`), yielding instantly to EyeSight if any brake or AEB request fires.

---

## Wiring Diagram (Mermaid)

```mermaid
flowchart LR
  subgraph CAR["Car Side (24-Pin EyeSight Plug)"]
    C13["Pins 13 / 1 (Chassis CAN)"]
    C14["Pins 14 / 2 (P/U1 ACC CAN)"]
    CPWR["12V / IGN / GND / Other Pins"]
  end

  subgraph HB1["Harness Box #1 (Existing Comma Stock)"]
    R1["Relay #1 (NC Fail-Safe)"]
  end

  subgraph HB2["Harness Box #2 (Konik 26-Pin)"]
    R2["Relay #2 (NC Fail-Safe)"]
  end

  subgraph C4["comma four"]
    P1["Port 1: OBD-C (Internal Panda: Bus 0/2)"]
    P2["Port 2: USB 3.1 Gen 2 (Standard USB-C)"]
  end

  subgraph RP["External Red Panda (STM32H7)"]
    RP_USB["USB-A Host Port (5V + Data)"]
    RP_OBDC["USB-C OBD-C Port (Bus 4=Car, Bus 6=ES)"]
  end

  subgraph ES["EyeSight Camera (24-Pin Plug)"]
    E13["Pins 13 / 1 (Chassis CAN)"]
    E14["Pins 14 / 2 (P/U1 ACC CAN)"]
    EPWR["12V / IGN / GND / Other Pins"]
  end

  C13 <--> R1
  R1 <--> E13
  R1 <-->|"OBD-C (12V + CAN)"| P1

  P2 <-->|"Standard USB-C to USB-A Data Cable"| RP_USB
  RP_OBDC <-->|"OBD-C (12V + CAN)"| R2

  C14 <--> R2
  R2 <--> E14
  CPWR <--> EPWR
```

## Wiring Diagram (ASCII Reference)

```text
                       24-PIN EYESIGHT CONNECTOR (ABOVE MIRROR)
                 [CAR SIDE]                                [EYESIGHT CAMERA]
                     |                                             |
   Pins 13/1 --------+-----> [ HARNESS BOX #1 (Comma) ] -----------+--------> Pins 13/1
   (Chassis CAN)     |          Relay #1 (NC fail-safe)            |          (Chassis CAN)
                     |                 |                           |
                     |            OBD-C cable                      |
                     |                 v                           |
                     |        [ COMMA FOUR ]                       |
                     |        Port 1: OBD-C (Internal Panda)       |
                     |          Bus 0 = Car Chassis CAN            |
                     |          Bus 2 = EyeSight Chassis CAN       |
                     |                                             |
                     |        Port 2: USB 3.1 Gen 2 (Standard USB) |
                     |                 |                           |
                     |      Standard USB-C <-> USB-A data cable    |
                     |                 v                           |
                     |        [ KONIK RED PANDA (STM32H7) ]        |
                     |          USB-A port -> Comma 4 Port 2       |
                     |          OBD-C port -> Harness Box #2       |
                     |            Bus 4 (CAN1) = Car P/U1 CAN      |
                     |            Bus 6 (CAN3) = EyeSight P/U1 CAN |
                     |                 ^                           |
                     |            OBD-C cable                      |
                     |                 |                           |
   Pins 14/2 --------+-----> [ HARNESS BOX #2 (Konik) ] -----------+--------> Pins 14/2
   (P/U1 ACC CAN)    |          Relay #2 (NC fail-safe)            |          (P/U1 ACC CAN)
                     |          +12V / IGN / GND from Harness      |
                     |                                             |
   All other pins ---+=============================================+--------> All other pins
   (12V, GND, LIN, etc.)          Straight pass-through
```

> [!CAUTION]
> Comma **OBD-C** cables use a USB-C connector shell carrying **unnegotiated +12V** on VBUS and raw CAN on TX/RX. **NEVER** plug an OBD-C cable into the comma four's Port 2 (USB 3.1) or into a phone/laptop. Only connect OBD-C between a **Harness Box** and a **Panda's OBD-C port**.

---

## Why a 2nd Harness Box Is Recommended

A Red Panda has **no internal relay** — it only has `SBU1`/`SBU2` relay-driver pins (`panda/board/boards/red.h`) that drive the normally-closed (NC) fail-safe relay inside a Harness Box. Without a fail-safe relay, anytime the comma four or Red Panda is powered off, rebooting, or unplugged, `P/U1 CAN` is severed and EyeSight/AEB/ABS/Transmission will fault on the dash.

## Konik.ai Shopping List (26-Pin Matching Set)

*(Note: Konik Harness Boxes use the pre-Oct 2024 **26-pin Molex** connector, whereas post-Oct 2024 comma Harness Boxes use 18-pin Molex. Keep Harness Box #2 and Harness Cable #2 from the same vendor — your existing comma Harness Box #1 + `subaru_d` stay untouched.)*

1. **1× [Konik Red Panda](https://konik.ai/shop/red-panda/)** (~349 zł / ~$90) — STM32H7 CAN/CAN-FD, built-in DFU button.
2. **1× [Konik Harness Box](https://konik.ai/shop/harness-box/)** (~112 zł / ~$28) — slim 26-pin Molex box with built-in fail-safe relay.
3. **1× Harness Cable (pick ONE):**
   - **Option A — Zero soldering:** **1× Konik Subaru D car harness cable** (26-pin Molex). Swap 4 pins (`13/1 <-> 14/2`) on its 24-pin EyeSight connectors using a terminal-extraction tool and stack inline with Harness #1 (leave Harness #2's OBD-II power plug unused).
   - **Option B — Slimmer mirror fit:** **1× [Konik Open Pinout car harness cable](https://konik.ai/shop/car-harness-cable/)** (26-pin Molex bare pigtail). Cut only the two aftermarket `P/U1 CAN` pass-through wires (**Pin 14 = `P/U1 CAN_H`**, **Pin 2 = `P/U1 CAN_L`**) on your existing `subaru_d` harness, route Car-side to Harness Box #2 `CAN1` and EyeSight-side to `CAN3`, and tap `12V`/`IGN`/`GND` from Harness #1.
4. **Cables (verify whether bundled with Konik's Red Panda before ordering extras):**
   - **1× short OBD-C cable (USB-C to USB-C, openpilot-rated)** → Konik Harness Box #2 ↔ Red Panda OBD-C port.
   - **1× short standard USB-A (male) to USB-C (male) data cable (1–2 ft)** → Red Panda USB-A host port ↔ comma four Port 2 (USB 3.1 Gen 2).

## Software Implementation Plan (in `openpilot-nix`)

1. Restore 2-panda support in `openpilot/selfdrive/pandad/pandad.cc` (or run a lightweight dedicated Panda #2 service) mapping Panda #1 (internal SPI) to buses `0–2` and Panda #2 (external USB Red Panda) to buses `4–6`.
2. Add a `SUBARU_BUS1` safety mode in `opendbc/safety/modes/subaru.h`:
   - Pass `0x220`, `0x22B`, `0x23B` straight through EyeSight → Car in STM32 `fwd_hook` (`< 0.2 ms`, never blocked).
   - Selectively intercept `0x040` (Car → EyeSight) for SNG HOLD auto-resume and `0x221`/`0x22C`/`0x222` (EyeSight → Car) for `0 -> 20 mph` accel & `mapd` speed-limit/curve capping when EyeSight is not braking.
