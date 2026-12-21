# Subaru Ascent 2023 — EyeSight Cruise Switch Interposer (ATmega328P + Omron `G3VM-61A1`)

Hardware wiring, firmware, and bench/road test runbook for actuating Subaru Gen2 EyeSight's steering-wheel cruise buttons directly at the **24-pin EyeSight plug (`Rf21`) above the rearview mirror** (no steering-wheel, airbag, or clockspring disassembly required).

## Why This Exists

- **Standalone (no 2nd CAN harness / no Red Panda needed):**
  - Unlocks **true Gen2 Stop-and-Go `HOLD` auto-resume** (`RES/+` pulse flips `0x221` `Cruise_Resume = 1`).
  - Unlocks **`mapd` speed-limit and curve speed control down to 20 mph** with **100% OEM hydraulic braking** by pacing `SET/-` taps slightly below `vEgo`, with zero `Wheel_Speeds` spoofing and zero AEB/TTC risk.
- **Combined with [DUAL_BUS_HARNESS.md](DUAL_BUS_HARNESS.md) (Red Panda `CAMERA_BRAKE`):**
  - Solves both limitations of `CAMERA_BRAKE`: `RES/+` taps raise EyeSight's cluster set-speed ceiling whenever openpilot wants to accelerate higher, and `SET/-` taps smoothly recruit OEM hydraulic braking for non-lead deceleration above 20 mph without touching `0x13A` wheel speeds.

---

## 24-Pin EyeSight (`Rf21`) Switch Pinout & Factory Resistance Spec

Verified against the Gen2 Subaru Factory Service Manual (`s936497a10`, `s036524a08`, `s036521ej2` / `B28B8`) and `commaai/hardware#18`. All three wires are already pass-through lines inside the comma `subaru_d` harness:

| `Rf21` Pin | `subaru_d` Wire | Subaru Label | Role |
| ---: | --- | --- | --- |
| **Pin 7** | `PT2` (white) | `CRG` | Cruise Switch Ground (supplied by EyeSight, `< 1 Ω` to chassis GND) |
| **Pin 19** | `PT10` (green/white) | `CR+` | **Switch 1:** `RES/+`, `SET/-`, `DIST+`, `DIST-` |
| **Pin 20** | `PT9` (purple/white) | `CRM` | **Switch 2:** `CRUISE MAIN`, `LANE CENTERING`, `LIM` *(optional)* |

### Factory Resistance & Voltage Windows (`Pin 19 CR+` ↔ `Pin 7 CRG`)

| Button | Wheel Resistance (`CR+` ↔ `CRG`) | EyeSight Voltage (IG-ON) | Parallel Resistor `R_btn` (Zero-Cut Tap) |
| --- | ---: | ---: | ---: |
| **ALL OFF (idle)** | **~4,020 Ω** | **2.2 V – 2.4 V** | *(all PhotoMOS relays OPEN)* |
| **`RES / +`** | **~1,470 Ω** | **1.6 V – 1.8 V** | **`2.32 kΩ`** 1% *(or `2.2 kΩ` → `1,422 Ω`)* |
| **`DIST +`** | **~680 Ω** | **1.1 V – 1.2 V** | **`820 Ω`** 1% *(→ `681 Ω`)* |
| **`SET / -`** | **~250 Ω** | **0.5 V – 0.6 V** | **`267 Ω`** 1% *(or `270 Ω` → `253 Ω`)* |
| **`DIST -`** | **< 1 Ω** | **0.0 V – 0.1 V** | **`0 Ω`** wire *(PhotoMOS `R_on ≈ 1 Ω`)* |

*(Always confirm the `~2.3 V / ~1.7 V / ~0.55 V` voltages on your 2023 Ascent `subaru_d` harness at IG-ON with a multimeter before connecting.)*

---

## Circuit Schematic (ATmega328P + Omron `G3VM-61A1` PhotoMOS)

**Zero-cut parallel tap** — if the MCU loses power, reboots, or crashes, all PhotoMOS relays open and EyeSight sees the steering wheel's native `4,020 Ω` idle bias (impossible to cause an open-circuit `B28B8` fault).

```text
ATmega328P (Arduino Nano/Uno/Pro Mini)    Omron G3VM-61A1 (DIP-4, top view)      subaru_d Harness (Parallel Tap)
                                          ┌───────────────────────────┐
  D2 (RES)   ──[ R_led ]─────────────────▶│ 1 (Anode +)   4 (Drain)   │──[2.32 kΩ]──┬─▶ Pin 19 (CR+, PT10 grn/wht)
  GND        ◀────────────────────────────│ 2 (Cathode -) 3 (Drain)   │─────────────┼─▶ Pin 7  (CRG, PT2 white)
                                          └───────────────────────────┘             │
  D3 (SET)   ──[ R_led ]──▶ [G3VM-61A1 #2] ──[ 267 Ω ]──────────────────────────────┘
  D4 (DIST+) ──[ R_led ]──▶ [G3VM-61A1 #3] ──[ 820 Ω ]──────────────────────────────┘ (optional)
  D5 (DIST-) ──[ R_led ]──▶ [G3VM-61A1 #4] ──[  0 Ω  ]──────────────────────────────┘ (optional)

  Optional human-press sense (only if sharing GND with chassis/Pin 7 CRG):
  Pin 19 (CR+) ──[ 100 kΩ ]──▶ A0
```

- **`R_led`:** **`470 Ω`** on a **5 V** ATmega328P (`~8.2 mA`), or **`330 Ω`** on a **3.3 V** board (`~6.5 mA`). `G3VM-61A1` triggers by `3 mA` max (`V_F ≈ 1.15 V`, `R_on ≈ 1 Ω`).
- **Safe boot pins:** Uses `D2–D7` (High-Z on reset; avoids `D0/D1` UART and `D13` bootloader LED blink).
- **Hardware safety invariants in [`firmware/cruise_switch_avr/cruise_switch_avr.ino`](firmware/cruise_switch_avr/cruise_switch_avr.ino):**
  - `WDTO_250MS` hardware watchdog (any hang resets MCU → all relays OPEN within 250 ms).
  - Strictly one channel energized at a time.
  - Hard pulse duration clamp `40..1200 ms` (cannot trigger EyeSight's stuck-button `B28B8` fault).
  - Mandatory `80 ms` idle cooldown between consecutive pulses.
  - Optional `A0` sense (`SENSE 1`) with `1500 ms` human-override holdoff.
- **Alternative (`UM232H` FT232H zero-firmware bench option):** Wire `G3VM-61A1` LEDs **active-low** (`3V3` → `330 Ω` → Pin 1 Anode, Pin 2 Cathode → `AC0`/`AC1`) because FT232H powers up `TriSt-PU` to 3.3 V.

---

## Flashing & Testing

### 1. Flash ATmega328P firmware

- Sketch: [`firmware/cruise_switch_avr/cruise_switch_avr.ino`](firmware/cruise_switch_avr/cruise_switch_avr.ino) (zero external libraries).
- With `arduino-cli` (Nano example; use `arduino:avr:uno` for Uno or `arduino:avr:nano:cpu=atmega328old` for old-bootloader Nano clones):

```bash
arduino-cli compile --fqbn arduino:avr:nano \
  patchsets/vehicles/ascent-2023/firmware/cruise_switch_avr
arduino-cli upload -p /dev/ttyUSB0 --fqbn arduino:avr:nano \
  patchsets/vehicles/ascent-2023/firmware/cruise_switch_avr
```

### 2. Run host unit tests (offline, no hardware required)

```bash
pytest patchsets/vehicles/ascent-2023/scripts/test_cruise_switch_test.py
```

### 3. Bench check with multimeter (before plugging into the car)

Clip a `4.02 kΩ` dummy resistor (or `3.9 kΩ`) across `CR+` and `CRG`, attach your multimeter in Ohms mode, and run:

```bash
patchsets/vehicles/ascent-2023/scripts/cruise-switch-test bench
```

Verify each step matches the resistance table above (`~4,020 Ω` idle → `~1,470 Ω` `RES` → `~250 Ω` `SET`).

### 4. In-car bring-up (IG-ON parked first)

1. Confirm IG-ON resting voltage on `subaru_d` `PT10` (`Pin 19`) ↔ `PT2` (`Pin 7`) is `2.2–2.4 V` and pressing the real wheel `RES/+` and `SET/-` buttons reads `~1.7 V` and `~0.55 V`.
2. Connect the bench-verified PhotoMOS board in parallel across `PT10` and `PT2`.
3. Verify zero EyeSight warnings on IG-ON and verify live `0x321` `Cruise_Set_Speed` / `0x221` button flags respond cleanly to single pulses:
   ```bash
   # Verify link & status:
   patchsets/vehicles/ascent-2023/scripts/cruise-switch-test status

   # Dry-run a 65 -> 45 mph ramp plan (4x 5 mph SET taps):
   patchsets/vehicles/ascent-2023/scripts/cruise-switch-test step-speed --current-mph 65 --target-mph 45

   # Test single standstill HOLD auto-resume pulse:
   patchsets/vehicles/ascent-2023/scripts/cruise-switch-test sng-resume
   ```

---

## Staged Integration Plan (Roadmap)

### Phase 1 — Bench & Standalone Bring-Up (No 2nd CAN Harness Needed)
1. **Bench validate** ATmega328P + `G3VM-61A1` PhotoMOS board (`470 Ω` @ 5 V or `330 Ω` @ 3.3 V LED resistors; `2.32 kΩ` `RES/+`, `267 Ω` `SET/-`) with `cruise-switch-test bench` against a `4.02 kΩ` dummy load.
2. **Verify 2023 Ascent `subaru_d` voltages** at IG-ON (`PT10` Pin 19 `CR+` ↔ `PT2` Pin 7 `CRG`: `~2.3 V` idle, `~1.7 V` `RES/+`, `~0.55 V` `SET/-`).
3. **Tap `PT10` & `PT2` in parallel** (zero-cut Posi-Taps) and plug ATmega328P into comma 4 Port 2 (confirm `cdc_acm` / `ch341` / `ftdi_sio` kernel driver enabled in `nixpilot`).
4. **Wire into openpilot/nixpilot daemon** for immediate standalone gains:
   - **True Gen2 SNG `HOLD` auto-resume:** send one `PULSE RES 140` when `ES_DashStatus.Cruise_State == 3` (`HOLD`) and lead departs.
   - **Closed-loop `mapd` / curve speed control (`>= 20 mph`):** read live `ES_DashStatus.Cruise_Set_Speed` (`0x321`, 10 Hz) and `ES_Brake.Brake_Pressure` (`0x220`, 20 Hz), pacing `SET/-` taps just below `vEgo` for smooth OEM hydraulic slowing and `RES/+` taps to restore set speed after the curve/limit clears.

### Phase 2 — Hybrid Integration with Dual-Bus Red Panda (`CAMERA_BRAKE`)
Combine this interposer with the inline Bus-1 Red Panda bridge in [DUAL_BUS_HARNESS.md](DUAL_BUS_HARNESS.md):
- **Eliminate fixed set-speed ceiling:** Openpilot taps `RES/+` to move EyeSight's cluster set speed upward whenever openpilot wants to accelerate higher, preventing EyeSight downhill overspeed braking from fighting openpilot's `0x221`/`0x22C` throttle.
- **Safe OEM-native non-lead hydraulic braking (`>= 20 mph`):** When openpilot requests deceleration stronger than CVT engine braking (and no lead car is tracked), step `SET/-` slightly below `vEgo` (`v_set = v_ego - Δv`) to recruit EyeSight's own hydraulic brakes smoothly—zero `Wheel_Speeds` spoofing and zero AEB/TTC corruption.
- **Keep optional `A0` sense (`SENSE 1`) or upgrade to full inline interpose** (NC fail-safe relay cutting `PT10`) if we later want openpilot to own/remap physical steering-wheel `RES/+` and `SET/-` clicks independently of EyeSight's cluster set speed.

### Phase 3 — Optional Hardware Upgrades & Alternatives
| Controller / Relay Option | Role | Notes |
| --- | --- | --- |
| **ATmega328P + Omron `G3VM-61A1`** *(on hand, primary)* | In-car build | Hardware `250 ms` WDT + hard pulse clamp + `A0` 5 V ADC; `R_on ≈ 1 Ω`, 100% silent |
| **`UM232H` (FT232H) + `G3VM-61A1`** *(on hand)* | Zero-firmware bench / USB-UART | Drive active-low on `AC0–AC3` (`3V3 → 330 Ω → Pin 1`) via `pyftdi`; no onboard WDT |
| **Seeed `XIAO ESP32-C3` / `S3` + `TLP241A` (or `MIKROE-3319` Opto 3 Click)** | Compact wireless upgrade | 21 × 18 mm, native USB-C CDC (`/dev/ttyACM0`, proper CC resistors), Wi-Fi OTA + BLE + TWAI CAN |
| **`Yocto-Relay-C` / `Yocto-MaxiCoupler-V2-C`** | Zero-firmware commercial | Native USB-C HID + hardware `pulse(ms)` timer (`MaxiCoupler` uses 8× `G3VM-61GR2` PhotoMOS) |

