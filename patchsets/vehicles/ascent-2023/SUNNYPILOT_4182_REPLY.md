# Draft Reply — Sunnypilot Forum Topic 4182

Target thread: <https://community.sunnypilot.ai/t/attempting-to-enable-long-control-on-gen2-angle-steering-cars/4182>

> Note: push `main` to `origin` (`Princemachiavelli/nixpilot`) before posting so the GitHub links resolve.

---

Great write-up — I just went down this exact same rabbit hole on a **2023 Subaru Ascent (3-camera EyeSight 4, Global Gen2, `LKAS_ANGLE`)** and managed to get past the engagement hurdle all the way to a road test, where I hit the real longitudinal blocker. Sharing everything we found in case it helps you or someone looking into EyeSight 4 / SecOC / SSM5 firmware dumping.

## 1. Same `0x787` `0x28 0x03 0x01` engine-running block

Confirmed identical behavior on the 2023 Ascent:

- `0x28 0x03 0x01` returns `NRC 0x22` (`conditionsNotCorrect`) whenever `RPM > 0`.
- `0x28 0x01 0x01` (`disableTx`) returns `NRC 0x12` (`subFunctionNotSupported`) — `0x03` (`disableRxAndTx`) is the only supported sub-function.
- Sending `0x10 0x03` → `0x28 0x03 0x01` with ignition ON / engine OFF cleanly silences EyeSight on bus 0, bus 1, and bus 2, and `0x3E 0x80` TesterPresent keeps it silent through engine crank and driving.

### 2. Getting clean startup & zero dash faults (what was missing past `disable_ecu`)

Once EyeSight is silenced on 3-camera `LKAS_ANGLE`, we had to solve three things to get zero dash faults (`canValid=True`, `steerFaultPermanent=False`, `faults=[]`, `rxChecksInvalid=False`):

- **EPS / 3-camera keep-alives:** EPS throws `Steer_Error_1` (`LKAS Fault`) unless you also spoof neutral `0x122` (`ES_LKAS`) at 50 Hz plus the extra 3-camera bus-2 frames `0x324`, `0x326`, `0x327`, `0x3C5`, `0x3C6` at 10 Hz (on top of `0x121`, `0x22A`, `0x321`, `0x322`, `0x323`, `0x325`).
- **Bus-1 relay check:** `0x220`/`0x221`/`0x222` on bus 1 need `.check_relay = false` in `subaru.h` (bus 1 isn't broken by the harness relay).
- **Steering-wheel cruise buttons while EyeSight is silenced (`DID 0x1530`):** Since the cruise switches are wired directly into EyeSight and `0x240` `CruiseControl` doesn't carry `Cruise_On`/buttons on 3-camera cars, silencing EyeSight hides all button presses on CAN. We ran a full read-only UDS `0x22` DID sweep (`0x0000`–`0xFF00`) and found **`DID 0x1530`** (`03 22 15 30` on `0x787` bus 2 → single-frame `04 62 15 30 XX` on `0x78F`), which **stays live even after `0x28 0x03 0x01`**. Bitmask:
  - `0x01` = Main / Cancel
  - `0x02` = Set / -
  - `0x04` = Res / +

Polling `DID 0x1530` at 20 Hz with `pcmCruise = False` and button-triggered panda safety (`subaru.h`) worked cleanly on a road test: `SET/-` and `RES/+` engaged and adjusted set speed in 1 mph steps, `MAIN` cancelled, and openpilot steered smoothly down below 5 mph with zero faults.

### 3. Breakthrough & remaining blocker: Openpilot acceleration WORKS via `0x22C`, while hydraulic braking is gated by `0x22B` SecOC

Full 8-segment analysis of stock ACC logs vs disabled-EyeSight logs shows **two extra 20 Hz EyeSight frames on bus 1** absent on Gen1/older Gen2 (both stop when `03 28 03 01` silences EyeSight):

- **`0x22C`** — 20 Hz redundant mirror of `0x221` (`ES_Distance`, identical `Cruise_Throttle` bytes `2..3`, **standard Subaru additive checksum — NO SecOC**), with `byte1_hi=0x70`, `byte3 |= 0x20`, `byte4 = 0x80`, `byte5 = 0xFF`, and `byte7 = 0x90` when engaged.
- **`0x22B`** — **SecOC-authenticated brake frame (1:1 mirror of `0x220` `ES_Brake`, ZERO throttle/RPM):**
  - Byte `1`: exact `0x220` `Brake_Pressure` (`0x00` during 2,693/2,695 accel frames; matches `0x220` 1:1 during braking)
  - Byte `3`: bit 6 (`0x40`) = `Cruise_Brake_Active`, low nibble = 4-bit counter
  - Byte `4` top 2 bits: 2-bit freshness counter (`00`/`40`/`80`/`C0`); remaining 30 bits: rolling cryptographic MAC (across 8,646 stock frames: 8,646/8,646 unique, ~0.50 per-bit entropy, Hamming weight ~15.5/32 — textbook AUTOSAR SecOC)

**On-road verification (route `0000002c`, EyeSight 100% silenced in IG-ON before cranking):**

- **ECM/TCM acceleration WORKS natively with ZERO SecOC key!** Once we populated the stock `0x221` defaults (`Signal1=5`, `Signal2=1`, `Signal4=1`, `Close_Distance=255`) and added 20 Hz `0x22C`, ECM `0x240` stayed healthy (`a4 1a 08` vs `04 2a 08` faulted) and the Ascent accelerated cleanly under pure openpilot longitudinal control from **3.1 → 20.4 mph at up to `+1.41 m/s²`** with no pedals touched (`cmdAccel = +1.06 → aEgo = +1.01`, `+1.11 → +1.19`, `+0.83 → +0.88`, `+0.54 → +0.47`).
- **ABS/VDC hydraulic braking strictly requires `0x22B` SecOC:** Commanding `0x220 Brake_Pressure = 86..156` (`cmdAccel = -0.50..-0.91`) produced only `-0.15 m/s²` natural coasting drag (zero hydraulic braking). CVT engine braking (`Cruise_Throttle = 808` on `0x221`/`0x22C`) is unauthenticated, but full friction braking down to 0 mph needs `0x22B`.

So the **only** remaining piece for full openpilot longitudinal (including hydraulic braking) on 3-camera `LKAS_ANGLE` Subarus is the **`0x22B` brake SecOC MAC** — your SSM4 `0x27` SecurityAccess extraction is super interesting here if anyone can extend it to SSM5 / EyeSight 4 (Veoneer SVS350) / ABS-VDC. Everything else (IG-ON disable, 3-camera keep-alives, `DID 0x1530` buttons, `0x22C` throttle mirror, AHB `0x22A`, panda safety) is already built and verified on-road.

### Patches & tooling

- Full `DISABLE_EYESIGHT` + `DID 0x1530` + keep-alives + AHB patch (passes `opendbc` safety tests, car tests, and MISRA): <https://github.com/Princemachiavelli/nixpilot/blob/main/patchsets/features/subaru-gen2-long/opendbc/0001-Subaru-Gen2-longitudinal-and-AHB.patch>
- Read-only UDS DID discovery / `0x1530` probe script: <https://github.com/Princemachiavelli/nixpilot/blob/main/scripts/probe-subaru-uds>
- Full 2023 Ascent CAN / UDS / `0x22B` findings doc: <https://github.com/Princemachiavelli/nixpilot/blob/main/patchsets/vehicles/ascent-2023/CAN_FINDINGS.md>

(In the meantime, we're running stock ACC + SNG + MADS always-on lateral on top of `ES_DashStatus.Cruise_On` so we get hands-free steering down to 0 mph while keeping stock EyeSight ACC/AEB intact.)
