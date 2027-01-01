# Verified Primary Sources: Subaru Gen2 EyeSight (`Rf21`), Harnesses & Cruise Switch Ladder

This document provides the primary-source verification trail for the KiCad 10 symbol library ([`subaru_eyesight_harness.kicad_sym`](subaru_eyesight_harness.kicad_sym)) and the three ERC-verified harness schematics:

| File | Scope | ERC / Net Check |
| --- | --- | --- |
| [`subaru_eyesight_harness.kicad_sym`](subaru_eyesight_harness.kicad_sym) + [`sym-lib-table`](sym-lib-table) | 7 reusable KiCad 10 symbols: actual 24-pin EyeSight `Rf21` Plug (`TE 1318917-1`) & Cap (`TE 1376103-1`), Comma v3 18P (`Molex 501646-1800`), Konik v1 26P (`Molex 501646-2600`), Steering Cruise Switch Ladder, Interposer PCB Rev 2.4, OBD-C port | Valid KiCad 10 symbol lib |
| [`harness_comma_subaru_d_v3.kicad_sch`](harness_comma_subaru_d_v3.kicad_sch) ([PDF](manufacturing/harness_comma_subaru_d_v3.pdf), [PNG](manufacturing/harness_comma_subaru_d_v3.png)) | **Variant A:** Comma `Subaru D` (New Gen2 / v3 — 18-pin Molex `501646-1800`) + `Rf21` + Interposer Rev 2.4 + Cruise Ladder | **0 ERC errors**, 29 multi-pin nets, 0 orphans |
| [`harness_konik_subaru_d_v1_swapped.kicad_sch`](harness_konik_subaru_d_v1_swapped.kicad_sch) ([PDF](manufacturing/harness_konik_subaru_d_v1_swapped.pdf), [PNG](manufacturing/harness_konik_subaru_d_v1_swapped.png)) | **Variant B:** Konik `Subaru D` (Gen1 / v1 — 26-pin Molex `501646-2600` w/ 4-Pair CAN Swap) + `Rf21` + Interposer Rev 2.4 + Cruise Ladder | **0 ERC errors**, 33 multi-pin nets, 0 orphans |
| [`system_architecture.kicad_sch`](system_architecture.kicad_sch) ([PDF](manufacturing/system_architecture.pdf), [PNG](manufacturing/system_architecture.png)) | **End-to-End System:** Actual EyeSight `Rf21` Camera → Stock Comma v3 (Red Panda) → Swapped Konik v1 (comma 4) → Interposer PCB Rev 2.4 → Vehicle Roof Cap → Steering Wheel Ladder | **0 ERC errors**, 35 multi-pin nets, 0 orphans |

---

## 1. Primary Sources Cited

1. **Comma.ai Official Harness Schematics (`commaai/hardware`):**
   - **v3 (New Gen2, 18-pin) Subaru D:** [`harness/v3/Subaru_D_Harness.pdf`](https://github.com/commaai/hardware/blob/master/harness/v3/Subaru_D_Harness.pdf) *(rev 2025-03-07)* — confirms `TE 1318917-1` / `1376103-1`, `Molex 501646-1800`, 24-pin wire colors, `40 mm` Grey Bus-0 `120 Ω` loopback (`P3 ↔ P5`), and direct `PT1–PT12` pass-throughs.
   - **v3 Open Pinout & Harness Box:** [`harness/v3/open_pinout.pdf`](https://github.com/commaai/hardware/blob/master/harness/v3/open_pinout.pdf) *(2025-03-07)* and [`harness/v3/Harness_Box.pdf`](https://github.com/commaai/hardware/blob/master/harness/v3/Harness_Box.pdf) *(2024-08-20)* — confirms `Molex 501876-1840` receptacle, 2× Vishay `DG419LEDY-T1-GE4` solid-state NC relays breaking `CAN0 ↔ CAN2`, passive straight-through `CAN1`, and `DX07S024XJ1R1100` OBD-C port.
   - **v1 (Gen1 / Konik, 26-pin) Subaru D & Open Pinout:** [`harness/v1/Subaru_D_Harness.sch.pdf`](https://github.com/commaai/hardware/blob/master/harness/v1/Subaru_D_Harness.sch.pdf) *(2023-04-03)* and [`harness/v1/open_pinout.sch.pdf`](https://github.com/commaai/hardware/blob/master/harness/v1/open_pinout.sch.pdf) *(2019-11-13)* — confirms `Molex 501646-2600` (contacts `501647-1000`), routing of **`PT1–PT4` (including `PT2` = `CRG` Pin 7)** through the 26-pin connector (`Pins 11 ↔ 17`), and direct routing of `PT5–PT12`.
2. **Subaru FSM `Rf21` 24-Pin Cross-Check:**
   - [`commaai/hardware#18`](https://github.com/commaai/hardware/issues/18) — cross-references the 2022 Subaru Outback BT/BW Factory Service Manual `Rf21` 24-pin table against Comma's Subaru D harness (confirms `(H)_A/S` CAN on 13/1, `P/U1` CAN on 14/2, `CRG`/`CR+`/`CRM` on 7/19/20, and Pin 6 empty on USDM vs `LIN` on JDM/AU).
3. **Konik 26-Pin 4-Pair Swap & Verified Dual-Harness Series Order:**
   - [`mpurnell1/sunnypilot` `docs/SUBARU_GEN2_INSTALL.md`](https://github.com/mpurnell1/sunnypilot/blob/subaru-gen2-long-aeb/docs/SUBARU_GEN2_INSTALL.md) (Steps 3 & 4) — exact 4-pair swap table on Konik's 26-pin Molex `501646-2600` (including Konik's **Black** wire for `CAN1_H` where Comma v1 PDF specifies **Pink**) and the mandatory series installation order for `mpurnell1`'s Red Panda bridge firmware.
4. **Subaru Factory Service Manual — Cruise Switch Continuity, Resistance & Voltage Specs:**
   - Subaru FSM EyeSight Diagnostics: **DTC `B28B8`** (*EyeSight Steering Switch 1*, `Cruise Control SW Voltage (Port 19)`) and **DTC `B28B9`** (*EyeSight Steering Switch 2*, `Cruise Control SW Voltage (Port 20)`), plus Steering Switch Inspection (`s936497a10`, `s036524a08`) — indexed on `jdmfsm.info` and `lemon-manuals.la` (and archived in [`../../CRUISE_SWITCH_INTERPOSER.md`](../../CRUISE_SWITCH_INTERPOSER.md)).

---

## 2. Actual 24-Pin Subaru Gen2 EyeSight Connector (`Rf21`)

### Connector Hardware BOM (Directly from `commaai/hardware` v1 & v3 PDFs)

| Position | Manufacturer & MPN | Series / Pitch | Crimp Contacts | KiCad Symbol (`subaru_eyesight_harness.kicad_sym`) |
| --- | --- | --- | --- | --- |
| **Camera Plug (mates to EyeSight camera)** | **TE Connectivity `1318917-1`** | AMP TH/.025 (0.64 mm), 24-pos, 2.20 mm pitch | TE `1123343-1` | `Subaru_EyeSight_Rf21_24P_Plug` |
| **Vehicle Cap (mates to car roof harness)** | **TE Connectivity `1376103-1`** | AMP TH/.025 (0.64 mm), 24-pos, 2.20 mm pitch | TE `1376109-1` | `Subaru_EyeSight_Rf21_24P_Cap` |

### Position of the pins

The 2023 Ascent service manual calls this connector `R137`.

```text
Camera plug TE 1318917-1 (goes into the camera), WIRE side, lock at the top:

  lock side:  12  11  10   9   8  [7]  6   5   4   3   2   1
              24  23  22  21 [20][19] 18  17  16  15  14  13

Pin 7 (CRG) is the 6th from the left in the lock row. Pin 19 (CR+) is directly below pin 7.
Pin 20 (CRM) is directly to the left of pin 19. Pins 9 and 10 have +12 V: do not touch them.
Mating face of the same plug: mirror image (1 at the left).
```

Sources: connector view of `R137` in the 2023 Ascent manual, and the comma v3 and v1 PDFs ("Looking at the
back of the connector" = wire side). The lock side of the car-side cap 1376103-1 is not confirmed: use the
molded numbers and a continuity check there.

### Verified 24-Pin `Rf21` Pinout Table

| `Rf21` Pin | Subaru FSM Label | Comma D Wire Color | Konik v1 Color Note | Comma v3 (18P) Path | Konik v1 (26P) Path | Circuit Role |
| ---: | --- | --- | --- | --- | --- | --- |
| **1** | `(H)_A/S CAN_L` | Green | Green | Molex 18 (Cam) / 6 (Car) | Molex 20 (Cam) / 10 (Car) *(post-swap)* | Advanced safety CAN Low |
| **2** | `P/U1 CAN_L` | Blue | Blue | Molex 11 (Cam) / 7 (Car) | Molex 24 (Cam) / 6 (Car) *(post-swap)* | Powertrain / ACC CAN Low |
| **3** | *(NC)* | Empty | Empty | — | — | Unused cavity |
| **4** | `PT11` | Blue/White | Blue/White | Direct Plug↔Cap | Direct Plug↔Cap | Pass-through `PT11` |
| **5** | `HRLY` (`PT4`) | Purple | Purple | Direct Plug↔Cap | **Through Molex 21 ↔ 7** | Heater relay control / `PT4` |
| **6** | `LIN` *(JDM/AU)* | Empty (USDM) | Empty (USDM) | — | — | Empty USDM (`commaai/hardware#18`) |
| **7** | **`CRG` (`PT2`)** | **White** | **White** | Direct Plug↔Cap | **Through Molex 17 ↔ 11** | **Cruise Switch Ground (`< 1 Ω` to Roll Conn Pin 4 & GND)** |
| **8** | `GND` (`PT1`) | Grey | Grey | Direct Plug↔Cap | **Through Molex 15 ↔ 13** | EyeSight signal/shield GND (`PT1`) |
| **9** | `IG` (`IGN`) | Brown | Brown | Molex 14 / 2 | Molex 16 / 2 | Switched `+12 V` Ignition (`IGN`) |
| **10** | `+B` (`12VIN`) | Red | Red | Molex 12 / 10 | Molex 14 / 12 | Constant `+12 V` Battery (`+B`) |
| **11** | `GND` | Black | Black | Molex 17 / 1 | Molex 26 / 1 | Main Chassis Ground |
| **12** | `HTHR` (`PT3`) | Yellow | Yellow | Direct Plug↔Cap | **Through Molex 19 ↔ 9** | Heater thermistor / `PT3` |
| **13** | `(H)_A/S CAN_H` | Orange | Orange | Molex 16 (Cam) / 4 (Car) | Molex 18 (Cam) / 8 (Car) *(post-swap)* | Advanced safety CAN High |
| **14** | `P/U1 CAN_H` | Pink | **Black** *(verify!)* | Molex 9 (Cam) / 8 (Car) | Molex 22 (Cam) / 4 (Car) *(post-swap)* | Powertrain / ACC CAN High |
| **15** | *(NC)* | Empty | Empty | — | — | Unused cavity |
| **16** | `PT12` | Grey/White | Grey/White | Direct Plug↔Cap | Direct Plug↔Cap | Pass-through `PT12` |
| **17** | *(NC)* | Empty | Empty | — | — | Unused cavity |
| **18** | *(NC)* | Empty | Empty | — | — | Unused cavity |
| **19** | **`CR+` (`PT10`)** | **Green/White** | **Green/White** | Direct Plug↔Cap | Direct Plug↔Cap | **Cruise Switch Ladder 1 (`RES/+`, `SET/-`, `DIST+`, `DIST-`) → Roll Pin 11** |
| **20** | **`CRM` (`PT9`)** | **Purple/White** | **Purple/White** | Direct Plug↔Cap | Direct Plug↔Cap | **Cruise Switch Ladder 2 (`MAIN`, `LKAS`) → Roll Pin 12** |
| **21** | `IG` (`PT8`) | Brown/Black | Brown/Black | Direct Plug↔Cap | Direct Plug↔Cap | Secondary IG / `PT8` |
| **22** | `GND` (`PT7`) | Red/Black | Red/Black | Direct Plug↔Cap | Direct Plug↔Cap | Secondary GND / `PT7` |
| **23** | `+B` (`PT6`) | Purple/Brown | Purple/Brown | Direct Plug↔Cap | Direct Plug↔Cap | Secondary `+B` / `PT6` |
| **24** | `THRG` (`PT5`) | White/Black | White/Black | Direct Plug↔Cap | Direct Plug↔Cap | Thermistor GND / `PT5` |

---

## 3. Harness Variant Comparison & Critical Series-Order Note

### Variant A: Comma `Subaru D` (New Gen2 / v3 — 18-Pin Molex `501646-1800`)

- **Harness-box plug:** Molex `501646-1800` (18-pos iGrid 2.0 mm, contacts `501648-1000`), mates to `501876-1840` on `v3/Harness_Box.pdf`.
- **Bus 0 termination:** `40 mm` Grey loopback wire factory-installed between `P3 ↔ P5` (enables the Harness Box's `120 Ω` Bus-0 termination resistor).
- **Relay function:** Breaks `(H)_A/S` Chassis CAN (`Rf21` 13/1) across 2× `DG419LEDY-T1-GE4` NC relays (`CAN2` Cam ↔ `CAN0` Car); passes `P/U1` CAN (`Rf21` 14/2) passively through `CAN1` (`P9/11 ↔ P8/7`).
- **Pass-throughs:** All 12 pass-through wires (`PT1–PT12`) run directly between `TE 1318917-1` ↔ `TE 1376103-1` without entering the 18-pin connector.

### Variant B: Konik `Subaru D` (Gen1 / v1 — 26-Pin Molex `501646-2600` w/ 4-Pair Swap)

- **Harness-box plug:** Molex `501646-2600` (26-pos iGrid 2.0 mm, contacts `501647-1000`).
- **Important structural difference vs v3:** Pass-throughs **`PT1–PT4` — specifically including `Rf21 Pin 7` (`CRG`, `PT2` White!) — route THROUGH the 26-pin Harness Box (`Pins 17 ↔ 11`)** before continuing to the other `Rf21` connector. `PT5–PT12` (including `Pin 19 CR+` and `Pin 20 CRM`) bypass the 26-pin connector directly between `TE 1318917-1` ↔ `TE 1376103-1`.
- **Exact 4-Pair CAN Swap (`mpurnell1/sunnypilot` Step 3, cross-checked against `v1/open_pinout.sch.pdf`):**
  - *Orientation:* Hold the 26-pin Molex wire-side facing you, with the even-pin CAN row (orange/green/blue/black) on top, counting positions `1..13` left → right (= Molex pins `26, 24, 22, 20, 18, 16, 14, 12, 10, 8, 6, 4, 2`):

| Swap | First Wire (Konik / Comma v1 Color) | Position (Molex Pin) | Second Wire (Konik / Comma v1 Color) | Position (Molex Pin) | Net Effect |
| ---: | --- | --- | --- | --- | --- |
| **1** | Green (`Cam A/S CAN_L`) | Top 2 (`Pin 24`) | Blue (`Cam P/U1 CAN_L`) | Top 4 (`Pin 20`) | Moves `Cam P/U1_L` onto `CAN2_L` (Relay Cam) |
| **2** | Orange (`Cam A/S CAN_H`) | Top 3 (`Pin 22`) | **Black** *(Pink on Comma v1)* (`Cam P/U1 CAN_H`) | Top 5 (`Pin 18`) | Moves `Cam P/U1_H` onto `CAN2_H` (Relay Cam) |
| **3** | **Black** *(Pink on Comma v1)* (`Car P/U1 CAN_H`) | Top 10 (`Pin 8`) | Orange (`Car A/S CAN_H`) | Top 12 (`Pin 4`) | Moves `Car P/U1_H` onto `CAN0_H` (Relay Car) |
| **4** | Green (`Car A/S CAN_L`) | Top 11 (`Pin 6`) | Blue (`Car P/U1 CAN_L`) | Top 9 (`Pin 10`) | Moves `Car P/U1_L` onto `CAN0_L` (Relay Car) |

> [!WARNING]
> **Critical Dual-Harness Series Order (`mpurnell1` Verified Step 4 vs Earlier `DUAL_BUS_HARNESS.md`):**
> Per [`mpurnell1/sunnypilot` `docs/SUBARU_GEN2_INSTALL.md` Step 4](https://github.com/mpurnell1/sunnypilot/blob/subaru-gen2-long-aeb/docs/SUBARU_GEN2_INSTALL.md#4-install-both-harnesses), **`mpurnell1`'s Red Panda bridge firmware REQUIRES**:
>
> ```text
> EyeSight Camera (TE 1318917-1)
>        │
>   [Stock Comma v3 (18P)] ─── Harness Box ─── OBD-C ───► Red Panda (breaks A/S Chassis CAN 13/1)
>        │
>   [Swapped Konik v1 (26P)] ─ Harness Box ─── OBD-C ───► comma 4 Port 1 (breaks P/U1 ACC CAN 14/2)
>        │
> Vehicle Roof Cap (TE 1376103-1)
> ```
>
> **Why:** In `mpurnell1`'s architecture, **comma 4** directly owns `P/U1` Longitudinal CAN (`Bus 0/2` of the swapped harness) and bridges Steering to **Red Panda** over shared Car-side `(H)_A/S` Chassis CAN (`comma Bus 1 ↔ Red Panda Bus 0`). Reversing the two harnesses (`Camera → Swapped → Stock → Car`, as previously sketched in `DUAL_BUS_HARNESS.md`) will **not** connect comma 4 to Red Panda under `mpurnell1` firmware — that reversed order only applies if running a custom Red Panda firmware that bridges `P/U1` instead of `A/S`.
>
> **Interposer PCB Rev 2.4 compatibility:** Tapping Interposer `J1.3/J1.4` onto **Car-side `P/U1 CAN`** (`Rf21` 14/2 on the vehicle side of the stack) connects directly to comma 4's internal panda in **both** standalone stock-harness mode (`comma Bus 1`) AND `mpurnell1` dual-harness mode (`comma Bus 0`).

---

## 4. Steering-Wheel Cruise Switch Ladder & Pull-Up Values

### Wiring Path (Subaru FSM DTC `B28B8` / `B28B9`)

| Steering Switch Line | Switch Connector Terminals | Roll Connector (`i95`/`i72`) Pin | EyeSight `Rf21` Pin | `subaru_d` Wire | Interposer PCB Rev 2.4 (`J2`) |
| --- | --- | ---: | ---: | --- | --- |
| **Cruise Ground (`CRG`)** | Term `9` (common) | **Pin 4** (`< 1 Ω` to `Rf21` & GND) | **Pin 7** | `PT2` (White) | `J2.3` (`CRG_WHL`) & `J2.6` (`CRG_ES`) |
| **Switch 1 (`CR+`, Port 19)** | Term `3 ↔ 9` | **Pin 11** (`< 1 Ω` to `Rf21`) | **Pin 19** | `PT10` (Green/White) | `J2.1` (`WHL_CR+`) → `K1` → `J2.4` (`ES_CR+`) |
| **Switch 2 (`CRM`, Port 20)** | Term `4 ↔ 9` | **Pin 12** (`< 1 Ω` to `Rf21`) | **Pin 20** | `PT9` (Purple/White) | `J2.2` (`WHL_CRM`) → `K1` → `J2.5` (`ES_CRM`) |

### Verified Resistance, Voltage & Interposer Synthesis Table (`Rf21 Pin 19 CR+ ↔ Pin 7 CRG`)

| Button State | Subaru FSM Resistance (`CR+ ↔ CRG`) | EyeSight IG-ON Voltage (Port 19) | Interposer MITM Synthesis (`R13+R14 = 4,020 Ω` base) | Resulting `R_eq` | Isolated Wheel ADC (`R11 = 1 kΩ` to `+3V3`, ratiometric)  |
| --- | ---: | ---: | --- | ---: | ---: |
| **All OFF (Idle)** | **~4,020 Ω** | **2.2 – 2.4 V** | Button MOSFETs OFF, `Q2` ON (`R13 3.9k + R14 120R`) | **4,020 Ω** | **2.64 V** |
| **`RES / +`** | **~1,470 Ω** | **1.6 – 1.8 V** | `Q3` (`AO3400A`) + `R7(2.2k) + R8(120R) = 2,320 Ω` | **1,471 Ω** | **1.96 V** |
| **`DIST +`** | **~680 Ω** | **1.1 – 1.2 V** | `Q5` (`AO3400A`) + `R17(820 Ω)` | **681 Ω** | **1.34 V** |
| **`SET / -`** | **~250 Ω** | **0.5 – 0.6 V** | `Q4` (`AO3400A`) + `R9(220R) + R10(47R) = 267 Ω` | **250 Ω** | **0.66 V** |
| **`DIST -`** | **< 1 Ω** | **0.0 – 0.1 V** | `Q6` (`AO3400A`, `R_on ≈ 0.03 Ω` direct) | **0.03 Ω** | **0.00 V** |
| *Open circuit (fault)* | *`≥ 3 MΩ` (`OL`)* | *`~3.3–5.0 V` (`B28B8`)* | *2 ms to 4 ms at each relay change-over, and when `J2` is unplugged with cut wires* | — | **3.30 V** *(detected)* |

### Pull-Up Circuit Analysis (Why Two Regimes Exist)

1. **Stock / Fail-Safe Bypass Mode (`K1` de-energized):**
   - EyeSight's own internal analog front-end provides the pull-up on `Rf21 Pin 19 (CR+)` and `Pin 20 (CRM)`. Fitting the FSM voltage-vs-resistance table (`2.3 V @ 4,020 Ω`, `1.7 V @ 1,470 Ω`, `1.15 V @ 680 Ω`, `0.55 V @ 250 Ω`, `0.0 V @ < 1 Ω`) yields an effective EyeSight Thevenin source of approximately **`2.9 V` through `1.1 kΩ`** (least-squares fit; this source is in all four FSM voltage windows, and `verify_spice.py` uses it). The open-circuit fault voltage in the table above (`3.3–5.0 V`) is not confirmed by a measurement.
   - **Rule:** **Never add an external pull-up resistor onto the EyeSight-facing side (`ES_CR+` / `ES_CRM`)** — an external pull-up would raise the voltage at EyeSight and shift button detection thresholds or trigger `B28B8`/`B28B9`.
2. **Active MITM Mode (`K1` energized):**
   - `K1` disconnects the physical steering wheel from EyeSight. `Q2`/`Q9` connect our onboard `4,020 Ω` + MOSFET ladder to `ES_CR+`/`ES_CRM` (EyeSight biases it with its own internal pull-up). `K1` also routes `WHL_CR+`/`WHL_CRM` to our STM32 ADC sense network.
   - Because the steering wheel is now isolated from EyeSight's pull-up, **Interposer PCB Rev 2.4 supplies the steering-wheel pull-up through `R11 = R12 = 1 kΩ` to `+3V3`** (`3.3 mA` maximum contact current), then a `10 kΩ` series resistor (`R28`, `R30`) and a `100 nF` filter capacitor (`C16`, `C17`). The pull-up rail is the ADC reference, so the measurement is ratiometric and the ADC input cannot go above `VDDA`, also with an open wire. The smallest distance between two button states is approximately `0.6 V`.

---

## 5. Mandatory 30-Second Pre-Install Multimeter Verification (2023 Ascent)

Before depinning the Konik 26-pin harness or enabling Active MITM on `CRM` (`Pin 20`), perform these three quick checks on the vehicle:

1. **Konik `CAN1_H` wire color check:** Beep continuity from `Rf21 Pin 14` (`P/U1 CAN_H`) to Konik 26-pin Molex `Pin 8` (top pos 10) and `Pin 18` (top pos 5) to confirm whether your harness uses **Black** (Konik) or **Pink** (Comma v1) before performing the 4-pair swap.
2. **Cruise Switch `CR+` (`Pin 19 ↔ Pin 7`) check:** With ignition ON (parked), confirm resting voltage is **`2.2–2.4 V`**, `RES/+` drops to **`~1.7 V`**, `DIST+` drops to **`~1.15 V`**, `SET/-` drops to **`~0.55 V`**, and `DIST-` drops to **`< 0.1 V`**.
3. **Cruise Switch `CRM` (`Pin 20 ↔ Pin 7`) check:**
   - The 2023 Ascent service manual ("Cruise Control Command Switch > Inspection", switch terminals `4 ↔ 9`, and "Control Module I/O Signal > Stereo camera"; read from a third-party copy at lemon-manuals.la) gives for switch 2: all OFF **approx. `4,020 Ω`** (`2.2–2.4 V`), `CRUISE` (main) ON **less than `1 Ω`** (`0–0.1 V`), lane centering ON **approx. `680 Ω`** (`1.1–1.2 V`). These values agree with the interposer (`R15 + R16 = 4,020 Ω`, `Q7` direct, `Q8` + `820 Ω`).
   - Measure your vehicle before you use in-line mode. If the idle value is not approx. `4,020 Ω`, use only tap mode (`K1` switches the two lines together).
   - The manual does not give the detection time of DTC `B28B8` / `B28B9` ("circuit is open" / "stays ON"). Operate the relay the first time with the vehicle parked, then read the EyeSight codes.

---

## 6. Independent check of the pin tables (Rev 2.2 review)

The pin tables in `generate_harnesses.py` were compared again with the comma hardware PDFs (v3 and v1), comma hardware issue 18, the 2023 Ascent service manual pages and the dual-harness install document. All pin numbers, wire colors and the H/L assignment of the two CAN pairs agree. The signal names of pins 1, 5, 12 and 13 were corrected to the service manual names.

Items that the sources do not confirm:

- The connector name `Rf21` and the roll connector name `i95`. The 2023 Ascent manual uses `R137` and `i72`.
- The pairing of `B28B8` with port 19 and `B28B9` with port 20, and the detection time of these codes.
- The EyeSight pull-up values (approx. 2.9 V / 1.1 kΩ). These are a fit to the voltage table.
- The position-to-pin mapping of the 26-pin CAN pair swap (derived, not stated in the install document) and that the Konik harness has the comma v1 pinout. The continuity check in section 5 covers this.
- That the v1 harness box connects the pass-through pairs (7–21, 9–19, 11–17, 13–15) internally.
- On the 2023 Ascent, pins 4 and 16 are a third CAN pair (`LOCAL CAN2`). The two harnesses pass these pins straight through.
