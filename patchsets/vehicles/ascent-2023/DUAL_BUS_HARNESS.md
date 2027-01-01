# Subaru Ascent 2023 — Dual-Bus `subaru_d` + Red Panda Harness Schematic

Architecture, wiring diagram, and parts list for intercepting **Bus 1 (`P/U1 CAN`, pins 14/2)** alongside the existing **Bus 0/2 (`Chassis CAN`, pins 13/1)** on the 24-pin EyeSight mirror connector.

## Why Two Pandas Are Required

- Confirmed in `panda/board/boards/cuatro.h`: the comma four's internal STM32H7 panda only has **3 hardware FDCAN peripherals** (`FDCAN1`, `FDCAN2`, `FDCAN3`; transceiver 4 is OBD-II muxed onto `FDCAN2`) and the OBD-C cable only carries 3 CAN pairs.
- Intercepting both Chassis CAN (`0x124` angle LKAS, `0x3C4` alert suppression) and Powertrain/ACC CAN (`P/U1 CAN`) simultaneously requires **4 simultaneous CAN transceivers + 2 fail-safe relays**.
- **Red Panda (STM32H7) required:** modern openpilot 0.10 `panda` firmware dropped STM32F4 Black Panda (`panda/board/boards/` only supports `cuatro.h`, `tres.h`, and `red.h`).
- **Two software topologies share the same inline 2-harness hardware:**
  1. **Standalone CAN-bridged Red Panda (recommended — proven in `mpurnell1/sunnypilot` `subaru-gen2-long-aeb`):** No USB cable between comma and Red Panda while driving. The Red Panda runs standalone bridge firmware powered by Harness Box #2 and talks to the comma's internal panda **over Bus 1 (`alt`) CAN** (`0x223`–`0x227`, `0x229`, `0x22E` heartbeat, `0x22F` status), failing Harness Box #2's NC relay closed to stock pass-through within **250 ms** on any heartbeat/echo loss. The Red Panda's USB-A port is only plugged into comma Port 2 **offroad** for flashing.
  2. **USB-attached 2-panda (`pandad`):** Plug Red Panda USB-A into comma four Port 2 (`USB 3.1 Gen 2`) while driving and map Panda #2 to buses `4–6` in `pandad.cc`. Higher software maintenance (`pandad` patches + extra runtime cable), though it gives openpilot direct raw Bus 4/6 access without custom bridge firmware changes when prototyping new Bus-1 experiments (such as speed spoofing).

## What This Unlocks (Leaving EyeSight 100% Awake)

- **Full stock EyeSight hydraulic braking to 0 mph + HOLD + AEB** untouched (`0x220` / `0x22B` SecOC / `0x23B` forwarded straight through at STM32 MCU speed `< 0.2 ms`).
- **True Gen2 SNG HOLD auto-resume:** inject `0x040` `Throttle_Pedal = 5` (with matching `Throttle_Combo = 5`) into EyeSight's echoed `0x040` stream on Bus 1 when a stopped lead departs and openpilot commands throttle.
- **Smooth openpilot acceleration & CVT modulation (`0 -> Cruise_Set_Speed`) + `mapd`/curve slowing below set speed:** replace `0x221` (`ES_Distance`), `0x22C` (`ES_Distance_2`), and `0x222` (`ES_Status`) in-line while echoing synthetic `0x040` (`Throttle_Cruise`) and `0x13C` (`Brake_Status`) back to EyeSight (`CameraCopiesController`) so EyeSight never faults on the mismatch, yielding immediately to `Cruise_Throttle = 808` whenever EyeSight commands `Brake_Pressure > 0` or AEB fires.
- **Experimental non-lead deceleration tracks (detailed below):**
  1. Elevated `Cruise_RPM` (`0x222`) + `Cruise_Throttle = 808` CVT engine braking.
  2. Bounded closed-loop "virtual downhill" speed spoofing (`0x13A` ± `0x139`) to coax smooth proportional hydraulic braking out of EyeSight's hill-control overspeed loop.

---

## Inline Wiring Order (`mpurnell1` CAN-Bridged Layout + Cruise Switch Interposer)

> [!WARNING]
> **The harness order in this section is obsolete. Do not install the harnesses in this order.** With the `mpurnell1`
> bridge firmware the correct order is: EyeSight camera → **stock** comma harness with the Red Panda → **swapped**
> Konik harness with the comma four → vehicle. In the other order the comma and the Red Panda are not connected and
> openpilot cannot steer. Use [HARNESS_SOURCES.md, section 3](hardware/cruise_switch_can/HARNESS_SOURCES.md) and
> [system_architecture.pdf](hardware/cruise_switch_can/manufacturing/system_architecture.pdf). Other corrections:
>
> - In the Konik harness, pin 7 (`CRG`) goes through the harness box (26-pin connector, pins 17 and 11). It is open
>   when the box is unplugged.
> - The Konik `P/U1 CAN_H` wire is black, not pink.
> - The isolation of `CRG` applies only to the BB400 version. The cruise switch PCB connects `CRG` to `GND` (`NT1`).

Reference: [`mpurnell1/sunnypilot` `docs/SUBARU_GEN2_INSTALL.md`](https://github.com/mpurnell1/sunnypilot/blob/subaru-gen2-long-aeb/docs/SUBARU_GEN2_INSTALL.md) and [CRUISE_SWITCH_INTERPOSER.md](CRUISE_SWITCH_INTERPOSER.md).

![Complete Dual-Harness + Red Panda + Cruise Switch Interposer Wiring](full_system_wiring.svg)

Chain both Subaru D harnesses in series between the EyeSight camera and the vehicle roof harness, and parallel-tap the BB400 cruise-switch interposer onto the pass-through cruise switch wires (`Rf21` Pins `19`, `7`, `20`). **The series order matters for CAN-bridged mode:**

```text
  [EyeSight Camera (24-pin Rf21)]
         |
   [Harness #2: Swapped Konik v1 Subaru D (26-pin)] ---> [v1 Harness Box #2] <--- OBD-C / full-pin USB-C ---> [Red Panda USB-C (OBD-C)]
         |  • Breaks P/U1 CAN (14/2) across Relay #2      (NC fail-safe relay)                                 • Standalone bridge FW
         |  • Passes Chassis CAN (13/1) & Cruise (19/20/7)                                                     • USB-A unplugged driving
         |  • Leave extra OBD-II power plug UNUSED                                                             • Offroad flash via Port 2
         |
         +==[Zero-cut Posi-Taps on Harness #2 pass-through wires]==> [BB400 Cruise Switch Interposer (Nano + 6× G3VM-61A1)]
         |     • Pin 19 CR+ (PT10 grn/wht) -> BB400 L+                  ▲
         |     • Pin 7  CRG (PT2 white)    -> BB400 L-                  | Standard USB-C data cable
         |     • Pin 20 CRM (PT9 purp/wht) -> BB400 A24 (opt)           | (5V ONLY — NEVER OBD-C!)
         |                                                              ▼
   [Harness #1: Stock comma Subaru D] -----------------> [Stock Harness Box #1] <--- comma OBD-C cable ------> [comma 4 Port 1 (OBD-C)]
         |  • Breaks Chassis CAN (13/1) across Relay #1   (NC fail-safe relay)                                 [comma 4 Port 2 (USB-C)]
         |  • Taps car-side P/U1 CAN (14/2) on Bus 1                                                             (dedicated to BB400 Nano;
         |  • Passes Cruise (19/20/7) straight through                                                            no USB hub needed!)
  [Vehicle Wiring Harness (24-pin roof plug)]
```

### Why All Three Subsystems Coexist Cleanly

1. **Exact series order (`Camera → Harness #2 → Harness #1 → Vehicle`):**
   - Harness #2 + Red Panda sit **closest to the EyeSight camera** and break `P/U1 CAN` (Pins `14/2`) across Relay #2.
   - Harness #1 + comma four sit on the **car side** of the Red Panda so the comma intercepts Chassis/Steering CAN (Pins `13/1`) on Bus 0/2 while tapping car-side `P/U1 CAN` on Bus 1, where both pandas exchange bridge frames (`0x223`–`0x227`, `0x229`, `0x22E`, `0x22F`).
2. **Zero USB port conflict on comma four:**
   - Because the Red Panda communicates over **Bus 1 CAN** (its USB-A port stays unplugged while driving), **comma four Port 2 (USB-C 3.1 Gen 2)** is completely free for the BB400 Arduino Nano over a standard 5 V USB-C data cable—no USB hub needed.
   - To reflash Red Panda firmware **offroad**, simply unplug the Nano from Port 2, plug the Red Panda's USB-A→USB-C cable into Port 2, flash, and reconnect the Nano.
   - *(If using the alternative USB-attached 2-panda `pandad` topology below, add a compact USB-C hub on Port 2 to share Port 2 between the Red Panda and Nano.)*
3. **Where to tap `Pin 19 (CR+)`, `Pin 7 (CRG)`, and `Pin 20 (CRM)`:**
   - The 4-pair Konik 26-pin pin swap only moves the two CAN pairs (`green/orange` ↔ `blue/pink`); Pins `7`, `19`, and `20` pass straight through **both** harnesses untouched.
   - Tapping **Harness #2 (Konik v1)** with zero-cut Posi-Taps keeps your stock comma Harness #1 completely unmodified (and unplugging Harness #2 reverts the car to stock comma Harness #1 in seconds). Always beep continuity to `Rf21` Pins `7`, `19`, `20` before tapping in case third-party wire colors differ.
4. **Unified fail-safe across all three modules:**
   - On comma crash or key-off: Relay #1 closes (Chassis CAN straight-through), Red Panda loses `0x22E` heartbeat within **250 ms** and closes Relay #2 (`P/U1 CAN` straight-through), and Nano's `WDTO_250MS` + `MAX_PULSE_MS` opens all 6× `G3VM-61A1` PhotoMOS relays (returning EyeSight to the steering wheel's native `4,020 Ω`).
   - Keep BB400 `L-` (Car `CRG`) and `R-` (MCU `GND`) galvanically isolated so zero ground-loop noise enters Bus 1 CAN or Port 2 USB.

### Konik 26-Pin v1 Harness-Box Pin Swap (Center Connector of the Y)

Instead of depinning the 24-pin EyeSight plugs, `mpurnell1`'s guide swaps 8 wires on the **26-pin Molex `501646-2600` harness-box plug** of Harness #2 so `P/U1 CAN` crosses the relay instead of Chassis CAN (verify wire colors before depinning):

| Swap | Wire | From | Trades with | From |
| --- | --- | --- | --- | --- |
| 1 | green | top 2 (pin 24) | blue | top 4 (pin 20) |
| 2 | orange | top 3 (pin 22) | pink | top 5 (pin 18) |
| 3 | pink | top 10 (pin 8) | orange | top 12 (pin 4) |
| 4 | green | top 11 (pin 6) | blue | top 9 (pin 10) |

> Orientation: wire side toward you, row holding orange/green/pink/blue on top, black wire at left; positions count 1..13 from left.

---

## Alternative Wiring Diagram (USB-Attached 2-Panda Topology)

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
   - **Option A — Zero soldering:** **1× Konik Subaru D car harness cable** (26-pin Molex). Perform the 8-wire swap on the **26-pin harness-box connector** (table above, matching `mpurnell1`'s guide—leaves both 24-pin car/camera plugs untouched) and stack inline with Harness #1 in the **Camera → Stock Harness #1 (Red Panda) → Swapped Harness #2 (comma four) → Car** order (leave Harness #2's OBD-II power plug unused).
   - **Option B — Slimmer mirror fit:** **1× [Konik Open Pinout car harness cable](https://konik.ai/shop/car-harness-cable/)** (26-pin Molex bare pigtail). Cut only the two aftermarket `P/U1 CAN` pass-through wires (**Pin 14 = `P/U1 CAN_H`**, **Pin 2 = `P/U1 CAN_L`**) on your existing `subaru_d` harness, route Car-side to Harness Box #2 `CAN1` and EyeSight-side to `CAN3`, and tap `12V`/`IGN`/`GND` from Harness #1.
4. **Cables (verify whether bundled with Konik's Red Panda before ordering extras):**
   - **1× short OBD-C cable** (or passive full-pin USB 3.1/3.2 Gen 2 / USB4 cable explicitly rated for video / DP Alt Mode, 0.5–1.5 ft) → Konik Harness Box #2 ↔ Red Panda USB-C (OBD-C) port.
   - **1× short standard USB-A (male) to USB-C (male) data cable (1–2 ft)** → Red Panda USB-A host port ↔ comma four Port 2 (offroad flashing in CAN-bridged mode, or runtime link in USB 2-panda mode).

---

## Hydraulic Braking Integration & Non-Lead Deceleration Plan (2023 Ascent `CAMERA_BRAKE`)

### Baseline `CAMERA_BRAKE` Behavior & Constraints

- **Why EyeSight keeps `0x220` / `0x22B`:** ABS/VDC hydraulic braking requires `0x22B` SecOC CMAC authentication ([CAN_FINDINGS.md](CAN_FINDINGS.md)). On a D-harness Ascent (`CAMERA_BRAKE`), EyeSight's `0x220` (`ES_Brake`), `0x22B`, and `0x23B` pass straight through to the car while openpilot replaces `0x221` (`ES_Distance`), `0x22C` (`ES_Distance_2`), and `0x222` (`ES_Status`), synced to EyeSight's rolling counter.
- **Zero gas-vs-brake fighting (`mirror_cam`):** Whenever EyeSight requests `Brake_Pressure > 0` (except during standstill `HOLD` departure), openpilot immediately clamps `Cruise_Throttle = 808` (`THROTTLE_MIN`) and `Cruise_RPM = RPM_MIN` so openpilot never pushes against EyeSight's hydraulic brakes.
- **Camera echo (`CameraCopiesController`):** Openpilot echoes synthetic `0x040` (`Throttle`, matching EyeSight's requested `Cruise_Throttle` via the Ascent lookup table `[0, 1, 14, 35, 40, 46, 51, 52, 60, 73, 95]`) and `0x13C` (`Brake_Status`, matching `Cruise_Brake_Active`) back to EyeSight so EyeSight never trips its ~0.5 s mismatch `Cruise_Fault`. Real driver pedal presses are always passed through untouched.
- **Why cluster `Cruise_Set_Speed` is a hard ceiling by default:** EyeSight still reads real `Wheel_Speeds` (`0x13A`) and regulates against cluster `Cruise_Set_Speed`. Going **below** `Cruise_Set_Speed` (0→20 mph launch, curve/speed-limit capping) does not trigger EyeSight braking, whereas exceeding `Cruise_Set_Speed` by ~2–4 mph triggers EyeSight's downhill overspeed hydraulic brake. Steering-wheel `SET/-` and `RES/+` buttons are wired directly to EyeSight as an analog resistor ladder on `Rf21` `Pin 19 (CR+)` ↔ `Pin 7 (CRG)` (not on CAN) — see **[CRUISE_SWITCH_INTERPOSER.md](CRUISE_SWITCH_INTERPOSER.md)** for the zero-cut PhotoMOS switch interposer (ATmega328P + Omron `G3VM-61A1`) that lets openpilot safely adjust EyeSight's set speed upward/downward and auto-resume from `HOLD` without spoofing `Wheel_Speeds`.
- **Baseline flat-road Ascent closed-throttle drag is very weak (`0.0` to `-0.25 m/s²`):**
  - `mpurnell1/opendbc` `_ASCENT_2023_LONG` measured `THE_DECEL_V = [0.25, 0.21, 0.0, 0.0, 0.0, -0.05, -0.05, -0.10, -0.15, -0.20, -0.25] m/s²` across `0..28 m/s`.
  - Our own `subaru-gen2-long` patch (`0001-Subaru-Gen2-longitudinal-and-AHB.patch`) clamped `apply_rpm` flat at `1200 RPM` on `actuators.accel < 0`, yielding only **`-0.15 m/s²`** coasting drag on route `0000002c`.

To bridge the gap between `-0.15 m/s²` coasting drag and full lead-car hydraulic braking, we will empirically test **both** deceleration tracks below.

### Track 1: Elevated `Cruise_RPM` CVT Engine Braking (`0x222` + `Cruise_Throttle = 808`)

- **Hypothesis:** Both `subaru-gen2-long` (`apply_rpm` clamped at `1200` for `accel < 0`) and `mpurnell1` (`RPM_GAIN_DOWN` dropping RPM on decel) keep the Lineartronic TR690 CVT in a tall ratio while decelerating. Commanding **higher `Cruise_RPM`** on `0x222` while `Cruise_Throttle = 808` (closed throttle) may command CVT ratio downshifting (analogous to pulling the left paddle / grade-logic engine braking) for smooth, zero-fault deceleration beyond `-0.25 m/s²` without touching hydraulics or spoofing EyeSight.
- **Can be tested before the 2nd harness arrives** on `mainline-pix-long` (EyeSight disabled) on an open flat/downhill road, or later on the dual-panda setup:
  1. Sweep `Cruise_RPM` steps (`1200 → 1800 → 2400 → 3000 → 3400` within `subaru.h`'s `3600` ceiling, rate-limited at `<= 1000–2000 RPM/s`) while holding `Cruise_Throttle = 808` across `20–65 mph`.
  2. Log actual `0x040` `Engine_RPM`, `0x048` `Transmission` state, `aEgo` (grade-corrected via `orientationNED` pitch), and TCM response latency to verify whether the TCM honors elevated `Cruise_RPM` under closed throttle (`808`).
  3. **X-MODE / HDC findings (`00000057`, [CAN_FINDINGS.md](CAN_FINDINGS.md)):** Empirical X-MODE / downhill HDC testing proved that HDC hydraulic braking (`0x328 b4=0x10`, `0x139 b4=0x0e`, `0x13C b1_hi=0x40`, `0x138` pressure `1..6`) runs **100% internally inside ABS/VDC (`0x7B0`)** with zero `0x220`/`0x22B` or external CAN brake-request frame, soft-disables EyeSight ACC (`0x221 Cruise_Soft_Disable = 1`), and does not raise low-speed off-pedal CVT RPM (`~990–1125 RPM` at `5–15 mph`, matching normal coasting). During Track 1 `mainline-pix-long` sweeps, optionally test whether plain-checksum `0x393` X-MODE (`b3=0x30`) changes `Cruise_RPM` downshift responsiveness below `20 mph`.
  4. If effective, fit a speed- and decel-indexed `RPM_DECEL` table (with smooth slew limits and NVH cap) as Tier-1 non-lead braking before requesting hydraulic braking.

### Track 2: Bounded Closed-Loop "Virtual Downhill" Speed Spoofing to EyeSight (`0x13A` ± `0x139`)

- **Hypothesis:** Subaru EyeSight's downhill overspeed speed-control loop is smooth and flexible when real speed exceeds `Cruise_Set_Speed` by a few mph. Because the inline Red Panda intercepts Car → EyeSight `P/U1 CAN`, we can test whether feeding EyeSight a **small, closed-loop positive overspeed offset** `v_fake = v_set + Δv` (when openpilot wants `a_req` stronger than CVT engine braking) elicits smooth, proportional hydraulic braking on `0x220`/`0x22B`—even if valid only over a bounded speed and deceleration envelope (e.g., `25–75 mph`, `-0.3` to `-1.2 m/s²`), that would be a major gain over zero non-lead brake authority.
- **Why closed-loop `Δv` avoids aggressive braking:** Never feed raw target speed error (e.g., 55 mph vs 0 mph target). Treat `Δv` (`0` up to a tight cap, e.g., `+1..+8 mph` above `v_set`) as an **inner actuator control variable** regulated by a slow PI/feedforward loop watching EyeSight's resulting `0x220` `Brake_Pressure` (read live via bridge `0x223`) and achieved `aEgo`.
- **Mandatory safety envelope & hard gates (never relaxed):**
  - **Only spoof upward (`v_fake >= v_real`) when requesting deceleration; never spoof downward below `v_real`** (downward spoofing would delay/weaken AEB and TTC calculations).
  - **Clear-road / no-lead gate:** Disable and slew `Δv → 0` immediately whenever a lead is detected (`leadVisible` or `Close_Distance < 0xFF`), so EyeSight sees 100% true wheel speeds whenever tracking a lead vehicle.
  - **Zero-AEB / zero-FCW latch:** Immediately zero `Δv` and pass real frames through on any `stockFcw`, `AEB_Status != 0`, `LKAS_Alert in (1, 2, 5)`, `LKAS_Alert_Msg == 6`, or driver brake/gas press.
  - **Speed-band floor:** Gate active band to `v_real >= 25 mph` (safely above EyeSight's 20 mph set-speed floor; never expect downhill overspeed braking to stop to 0 mph or enter `HOLD`).
- **Empirical validation checklist (empty road, staged increments):**
  1. **Plausibility & cross-bus check:** First inject small `Δv` steps (`+1, +2, +4, +6, +8 mph`) on Bus 1 `0x13A` (`Wheel_Speeds`, all 4 wheels scaled uniformly) + Bus 1 `0x139` (`Brake_Pedal.Speed`) while keeping Chassis Bus 0/2 `0x139` untouched. Check whether EyeSight tolerates the Bus-1-only offset or trips `Cruise_Fault` / VDC plausibility DTCs against Bus 2 `0x139` (if Bus 2 `0x139` cross-checks, test synchronized spoofing of `0x139` on Bus 2 via the comma's internal panda as well). Also check maximum duration before optical-flow / `Engine_RPM` / steering-yaw plausibility reacts.
  2. **Downhill brake curve characterization:** Measure exact `Δv` engagement deadband (`0x220 Brake_Pressure > 0`), brake-light trigger threshold, steady-state gain (`Brake_Pressure` counts and grade-corrected `m/s²` per mph of `Δv`), onset/release lag, and max non-AEB deceleration authority across `25–70 mph`.
  3. **False-FCW / AEB audit:** Confirm zero spurious `AEB_Status`, `LKAS_Alert` (`1/2/5`), or `Cruise_Fault` frames across repeated ramps, transitions onto/off curves, and lead appearances.

---

## Software Implementation Plan (in `nixpilot`)

1. **Dual-panda integration (pick primary architecture):**
   - **Preferred (CAN-bridged, `mpurnell1` protocol):** Port `mpurnell1/opendbc`'s `DUAL_PANDA` + `CAMERA_BRAKE` + `CameraCopiesController` support (`0x223`–`0x227`, `0x229`, `0x22E`, `0x22F` on Bus 1 `alt`) and Red Panda bridge firmware into `nixpilot` so no runtime USB cable or `pandad` 2-panda patch is needed.
   - **Prototyping option (USB-attached 2-panda):** If iterating rapidly on Track 2 (`0x13A`/`0x139` spoofing) without reflashing Red Panda firmware on every tweak, either expose a dedicated bridge spoof-offset command in `0x22E` (preferred, keeps fail-safe relay & 250 ms timeout intact) or temporarily use USB 2-panda `pandad` on comma Port 2.
2. **Safety mode (`opendbc/safety/modes/subaru.h`):**
   - Pass `0x220`, `0x22B`, `0x23B` straight through EyeSight → Car in STM32 `fwd_hook` (`< 0.2 ms`, never blocked).
   - Enforce `subaru_ascent` speed-dependent gas ceiling (`2618 → 3600 → 5000`), `CameraCopiesController` pedal-echo checks (real driver pedals preserved except `< 2.0 m/s` `Throttle_Pedal == 5` HOLD release tap), and `CAMERA_BRAKE` heartbeat invariants.
3. **Deceleration controller & VDC/HDC guards:**
   - Decode `0x393` (X-MODE selector), `0x328` (`VDC_OFF` / `X_MODE_ACTIVE` / `HDC_ACTIVE`), `0x139 b4` (`0x01`/`0x02`), and `0x13C b1_hi=0x40` (ABS hydraulic hold/HDC) in `subaru_global_2017.dbc` / `carstate.py` so openpilot longitudinal (`mainline-pix-long` and `CAMERA_BRAKE`) immediately clamps throttle/disengages if HDC is actively braking or VDC is switched off.
   - First validate **Track 1** (elevated `Cruise_RPM` under `Cruise_Throttle = 808`, plus optional `0x393` X-MODE comparison `< 20 mph`) on `mainline-pix-long` and dual-panda.
   - Next run the staged **Track 2** (`0x13A` ± `0x139` virtual-downhill closed-loop `Δv`) tests inside the strict safety gates above, blending CVT engine braking first and closed-loop `Δv` hydraulic braking only when requested decel exceeds CVT capacity.
