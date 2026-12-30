# Subaru Ascent 2023 — EyeSight CAN + Full In-Line Cruise Switch Interposer PCB (`v2.1`)

Turnkey, zero-soldering **JLCPCB-ready** PCB (`98 × 66 mm`, 2-layer, **`-40°C ~ +85°C`+ rated across all active parts**, formally verified via **ST official XML + KiCad 10 real-symbol ERC + KiCad PCB DRC + `ngspice` analog simulation**):

1. **CAN FD / CAN 2.0B Control (`500 kbps` Bus 1 `P/U1 CAN`, `Rf21` Pins 14/2)** — zero USB cable to comma 4 while driving! Uses **NXP `TJA1042T/3/1J`** (`C132227`, AEC-Q100 `-40..+150°C`, 5 Mbps, 5 V `VCC` + 3.3 V `VIO`, built-in TXD dominant timeout, boot-safe `STB` pull-up) + **`PESD1CAN`** (`C2687121`, `24 V` `12 pF` automotive CAN ESD diode surviving 14.4 V short-to-battery!).
2. **Full In-Line MITM + Dual Hardware Fail-Safe Relays (`2× Hongfa HFD4/5-SR DC5`, `C64399`, `-40..+85°C`, pin-compatible with Omron `G6K-2F-Y`)** — breaks both `Pin 19 (CR+)` and `Pin 20 (CRM)` with automatic metal-to-metal copper pass-through on power-off, MCU reset, or `> 250 ms` CAN heartbeat loss. Also supports **zero-cut parallel-tap mode** in software (leave `K1`/`K2` off).
3. **STM32G0B1RBT6 (`C5143679`, LQFP-64)** — modern 2021 Cortex-M0+ (`64 MHz`, `128 KB` Flash, `144 KB` RAM), **2× FDCAN** (`FDCAN1` on dedicated `PD0/PD1` with zero USB/BOOT0 conflict), and native **factory ROM USB-C DFU bootloader (`PA11/PA12`)**: blank chips from JLCPCB auto-boot directly into USB-C DFU on first plug-in (zero programmer required!). `SW1` (`BOOT0`) includes a `1 kΩ` series protection resistor (`R35`) so pressing it can never short ST-Link `SWCLK`.
4. **6× SUPSiC `GAQY212GS` PhotoMOS Relays (`C7435107`, `R_on ≈ 0.24 Ω`, `2.5 kV`, `-40..+85°C`)** + 1% JLCPCB Basic resistors matching the exact Subaru Gen2 FSM ladder (`4,020 Ω` idle, `1,470 Ω` `RES/+`, `680 Ω` `DIST+`/`LKAS`, `250 Ω` `SET/-`, `< 1 Ω` `DIST-`/`MAIN`).
5. **Automotive `12 V → 5.04 V → 3.30 V` Power Tree:**
   - `F1` **`JK-nSMD050-30`** (`C720075`, `500 mA / 30 V` PTC resettable fuse) → `D1` `SS34` reverse-polarity Schottky + `D2` `SMBJ18A` 600 W load-dump TVS (`C19077573`, Preferred).
   - `U8` **TI `TPS5430DDAR`** (`C9864`, **JLCPCB Basic**, 500 kHz, 5.5–36 V, `-40..+125°C`) set to **`5.29 V`** (`10 kΩ / 3.0 kΩ`) so after the `D4` `SS34` OR-ing diode, **`+5V = 5.04 V` dead-on** (giving `TJA1042T/3` `+0.54 V` UVLO margin and `HFD4/5-SR` coils full `5.0 V` nominal drive!).
   - `U9` **Torex `XC6206P332MR-G`** (`C5446`, **JLCPCB Basic**, `0.20 V` dropout, `200 mA`, `-40..+85°C`) giving **`> 0.95 V` headroom** even on sagging `4.75 V` USB-C power.
6. **Pluggable `3.81 mm` Screw Terminals (`J1` 4-pin + `J2` 6-pin)** — keyed differently so Power/CAN can never be swapped with Steering/EyeSight; zero soldering or crimping on install.

---

## Instant Quote & Turnkey Assembly on JLCPCB (or PCB Unlimited)

All manufacturing files are pre-generated and formally verified (`0` DRC errors, `0` unconnected pads, `0` ERC electrical errors, `0` schematic-to-PCB mismatches) in [`manufacturing/`](manufacturing/):

1. Go to **[JLCPCB Quote](https://cart.jlcpcb.com/quote)** (or PCB Unlimited).
2. **Upload Gerbers:** upload [`manufacturing/gerbers.zip`](manufacturing/gerbers.zip).
   - Board size auto-detects as **`98 × 66 mm`**, **2-Layer**, **1.6 mm FR-4** (fits inside JLCPCB's `< 100 × 100 mm` `$2` base PCB tier).
   - Recommended options: `1 oz` copper, `HASL (Lead-Free)` or `ENIG` finish.
3. **Enable "PCB Assembly":**
   - Assembly Side: **Top Side only** (100% of SMT and THT parts are on the top side!).
   - Upload:
     - **BOM file:** [`manufacturing/bom_jlcpcb.csv`](manufacturing/bom_jlcpcb.csv)
     - **CPL (Pick & Place) file:** [`manufacturing/cpl_jlcpcb.csv`](manufacturing/cpl_jlcpcb.csv) *(includes housing-centroid offsets for `J1`/`J2` and `+180°` rotation offset for `J3` `C165948`)*
   - Enable **Standard THT Assembly** so JLCPCB solders `J1` and `J2` too (100% zero soldering on your end!).
4. **Add the 2 Matching Wire-Side Screw Plugs** (LCSC / DigiKey / Amazon):
   - **1× `KF2EDGK-3.81-4P`** (LCSC **`C440909`**) — 4-pin `3.81 mm` pluggable screw plug for `J1`
   - **1× `KF2EDGK-3.81-6P`** (LCSC **`C440911`**) — 6-pin `3.81 mm` pluggable screw plug for `J2`

---

## Terminal Block Wiring Pinout

### `J1` — Power & CAN Bus (`4-Pin 3.81 mm`, Left Edge)

| Pin | Label | Vehicle / Harness #2 Connection |
| ---: | --- | --- |
| **1** | `+12V_IGN` | Switched `+12 V` Ignition (protected by `F1` 500 mA PTC + `D1` + `D2`) |
| **2** | `GND` | Chassis / Harness Ground |
| **3** | `CAN_H` | `P/U1 CAN_H` (`Rf21` Pin 14, Bus 1, 500 kbps; `PESD1CAN` ESD protected) |
| **4** | `CAN_L` | `P/U1 CAN_L` (`Rf21` Pin 2, Bus 1, 500 kbps; `PESD1CAN` ESD protected) |

- **`JP1` (`CAN_120R`):** Open by default (vehicle `P/U1 CAN` is already terminated). Bridge with solder only for point-to-point bench testing.

### `J2` — Steering-Wheel & EyeSight Switch Lines (`6-Pin 3.81 mm`, Right Edge)

| Pin | Label | Full In-Line MITM Mode | Zero-Cut Parallel-Tap Mode |
| ---: | --- | --- | --- |
| **1** | `WHL_CR+` | Steering-wheel side of `Rf21` Pin 19 (`CR+`, `PT10`) | *(leave unconnected)* |
| **2** | `WHL_CRM` | Steering-wheel side of `Rf21` Pin 20 (`CRM`, `PT9`) | *(leave unconnected)* |
| **3** | `CRG` | Steering-wheel side of `Rf21` Pin 7 (`CRG`, `PT2`) | *(optional / tied to Pin 6)* |
| **4** | `ES_CR+` | EyeSight camera side of `Rf21` Pin 19 (`CR+`, `PT10`) | Parallel tap to `Rf21` Pin 19 (`CR+`) |
| **5** | `ES_CRM` | EyeSight camera side of `Rf21` Pin 20 (`CRM`, `PT9`) | Parallel tap to `Rf21` Pin 20 (`CRM`) |
| **6** | `CRG` | EyeSight camera side of `Rf21` Pin 7 (`CRG`, `PT2`) | Parallel tap to `Rf21` Pin 7 (`CRG`) |

- **`NT1` (`CRG_GND`):** Star-ground copper net-tie joining `CRG` to board `GND`.

---

## STM32G0B1RBT6 Firmware Pin Map (LQFP-64)

| STM32 Pin | Function | Circuit Net | Notes |
| --- | --- | --- | --- |
| `PA0` (Pin 17) | `ADC1_IN0` | `ADC_WHL_CRM` | Wheel `CRM` sense (`3.9 kΩ` pull-up + `10k/10k` divider, `< 2.0 V` max) |
| `PA1` (Pin 18) | `ADC1_IN1` | `ADC_ES_CR_P` | EyeSight `CR+` high-Z monitor (`100k/100k` divider) |
| `PA2` (Pin 19) | `ADC1_IN2` | `ADC_WHL_CR_P` | Wheel `CR+` sense (`3.9 kΩ` pull-up + `10k/10k` divider, `< 2.0 V` max) |
| `PA3` (Pin 20) | `GPIO_OUT` | `CH_LKAS` | `U6` (`GAQY212GS`) → `820 Ω` on `ES_CRM` (`681 Ω` parallel) |
| `PA4` (Pin 21) | `GPIO_OUT` | `CH_DIST_UP` | `U3` (`GAQY212GS`) → `820 Ω` (`679 Ω` parallel) |
| `PA5` (Pin 22) | `GPIO_OUT` | `CH_MAIN` | `U5` (`GAQY212GS`) → `0 Ω` direct on `ES_CRM` (`~0.24 Ω`) |
| `PA6` (Pin 23) | `GPIO_OUT` | `CH_SET` | `U2` (`GAQY212GS`) → `220 Ω + 47 Ω = 267 Ω` (`250.3 Ω` parallel) |
| `PA7` (Pin 24) | `GPIO_OUT` | `CH_DIST_DN` | `U4` (`GAQY212GS`) → `0 Ω` direct (`~0.24 Ω`) |
| `PB0` (Pin 27) | `GPIO_OUT` | `CH_RES` | `U1` (`GAQY212GS`) → `2.2 kΩ + 120 Ω = 2,320 Ω` (`1,460 Ω` parallel) |
| `PB1` (Pin 28) | `GPIO_OUT` | `RELAY_EN` | Drives `Q1` (`AO3400A`) → `K1` + `K2` (`10 kΩ` fail-safe pull-down) |
| `PC12` (Pin 2) | `GPIO_OUT` | `LED_CAN` | Red `CAN/MITM` LED (`C2286` Basic, `1 kΩ`, `1.30 mA`, active-HIGH) |
| `PC13` (Pin 3) | `GPIO_OUT` | `LED_STAT` | White `STAT` LED (`C2290` Basic, `220 Ω`, `1.36 mA`, active-HIGH) |
| `PD0` (Pin 50) | `FDCAN1_RX` (AF3) | `CAN_RX` | `TJA1042T/3/1J` Pin 4 (500 kbps Bus 1 `P/U1 CAN`) |
| `PD1` (Pin 51) | `FDCAN1_TX` (AF3) | `CAN_TX` | `TJA1042T/3/1J` Pin 1 |
| `PD2` (Pin 52) | `GPIO_OUT` | `CAN_STB` | `TJA1042T/3/1J` Pin 8 (`10 kΩ` pull-up -> silent standby at boot; drive LOW to enable TX) |
| `PA11/PA12` (43/44) | `USB_DM/DP` | `USB_DM/DP` | Native USB-C FS + Factory ROM DFU bootloader |
| `PA13/PA14` (45/46) | `SWDIO` / `SWCLK-BOOT0` | `SWDIO` / `SWCLK_BOOT0` | `10 kΩ` pull-down + `SW1` via `1 kΩ` `R35` (`3.0 V` BOOT0, short-safe) |
| `PF0/PF1` (10/11) | `HSE_IN/OUT` | `OSC_IN/OUT` | `16 MHz` ±20 ppm quartz (`C13738` Basic) + `15 pF` (`C1644` Basic) |

---

## Running the Full Formal Verification Suite

```bash
nix shell --inputs-from . nixpkgs#kicad-small nixpkgs#python3 nixpkgs#ngspice -c bash -c '
  cd patchsets/vehicles/ascent-2023/hardware/cruise_switch_can
  python3 generate_board.py
  kicad-cli pcb drc --refill-zones --save-board --severity-error --exit-code-violations -o manufacturing/drc_errors.txt cruise_switch_can.kicad_pcb
  python3 verify_design.py
  python3 verify_erc.py
  python3 verify_spice.py
'
```
