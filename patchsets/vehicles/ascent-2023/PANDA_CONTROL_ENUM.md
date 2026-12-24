# Panda Control Enumeration Plan (2023 Subaru Ascent / comma 4)

Runbook for enumerating every CAN bus, UDS ECU, and controllable body/comfort actuator (windows, power rear lift-gate, HVAC, door locks, lighting, etc.) reachable from the comma 4 internal panda on a 2023 Subaru Ascent (`subaru_d` harness + comma power OBD-II).

No custom panda firmware flash is required for enumeration: stock panda firmware's `SAFETY_ELM327` mode leaves the EyeSight intercept relay open and allows 8-byte ISO 15765-4 frames (`0x600–0x7FF`) across:

| Logical bus | Panda bus | `SAFETY_ELM327` `param` | Physical bus on `subaru_d` | Available while openpilot runs? |
| --- | ---: | ---: | --- | --- |
| `main` | `0` | `1` (`CAN_MODE_NORMAL`) | Chassis / powertrain | Yes (needs `subaru.h` TX allowlist) |
| `alt` | `1` | `1` (`CAN_MODE_NORMAL`) | Gen2 EyeSight / ABS | Yes (needs `subaru.h` TX allowlist) |
| `camera` | `2` | `1` (`CAN_MODE_NORMAL`) | Intercepted EyeSight | Yes (needs `subaru.h` TX allowlist) |
| `obd` | `1` | `0` (`CAN_MODE_OBD_CAN2`) | OBD-II port / gateway | **No** (muxed onto bus 1; off while driving) |

## Prerequisites (when ready to test in the car)

- Vehicle parked in **Park (`P`)**, ignition **ON** (accessory/engine-on both work; some HVAC/PRG ECUs require ignition ON).
- comma 4 reachable over SSH (`comma@<ip>`).
- Tools live in:
  - Device script: [panda-enum-control](scripts/panda-enum-control)
  - Host SSH wrapper: [device-panda-enum](../../../examples/ascent-2023/scripts/device-panda-enum)

## Step 1: Passive check while openpilot is running (zero disruption)

Check whether operating physical HVAC, window, or rear lift-gate controls changes any CAN bits on the openpilot harness buses (`0`, `1`, `2`):

```bash
examples/ascent-2023/scripts/device-panda-enum comma@<ip> diff-live --label hvac --window 10
examples/ascent-2023/scripts/device-panda-enum comma@<ip> diff-live --label window --window 10
examples/ascent-2023/scripts/device-panda-enum comma@<ip> diff-live --label liftgate --window 10
```

If nothing changes on `0,1,2`, those controls live strictly behind the gateway on the body/infotainment CAN/LIN buses.

## Step 2: Passive bus inventory + non-actuating UDS ECU sweep

`--stop-openpilot` stops `comma.service` (`pandad`) while probing and automatically restarts `comma.service` on exit.

```bash
# 2a. Passive CAN ID inventory on main, alt, obd, and camera buses:
examples/ascent-2023/scripts/device-panda-enum comma@<ip> --stop-openpilot --pull ./panda-enum-results \
  scan-buses --duration 3

# 2b. Non-actuating UDS ECU + control-service discovery across obd, main, and alt:
examples/ascent-2023/scripts/device-panda-enum comma@<ip> --stop-openpilot --pull ./panda-enum-results \
  scan-ecus --buses obd,main,alt
```

`scan-ecus` sweeps `0x700–0x7F7` (add `--include-6xx` to also check `0x600–0x6FF`), reads standard identification DIDs (`0xF182`, `0xF187`, `0xF188`, `0xF189`, `0xF190`, `0xF197`, `0xF100`), tests Default (`0x01`) and Extended (`0x03`) sessions, and probes support for `0x2F` (`InputOutputControlByIdentifier`), `0x30` (KWP2000 IOControl), `0x31` (`RoutineControl`), `0x2E` (`WriteDataByIdentifier`), and `0x27` (`SecurityAccess`) using safe 1-byte length checks (zero actuation and zero SecurityAccess lockout risk).

The generated Markdown table highlights:

- Which ECUs respond on **`main`/`alt`** (potentially controllable while openpilot is running) vs **`obd`-only**.
- Which ECUs expose `0x2F`, `0x30`, `0x31`, or `0x2E`.

## Step 3: Non-actuating IOControl / Routine / DID enumeration per body ECU

For each non-safety ECU discovered in Step 2 that supports `0x2F`, `0x30`, or `0x31` (e.g., BIU/BCM, HVAC/Auto A/C, Power Rear Gate, Meter):

```bash
# UDS 0x2F IOControl discovery via 0x00 returnControlToECU (non-actuating):
examples/ascent-2023/scripts/device-panda-enum comma@<ip> --stop-openpilot --pull ./panda-enum-results \
  scan-io --bus obd --addr 0x752 --mode io

# Fast 256-ID KWP2000 0x30 IOControl discovery (~5 seconds):
examples/ascent-2023/scripts/device-panda-enum comma@<ip> --stop-openpilot --pull ./panda-enum-results \
  scan-io --bus obd --addr 0x752 --mode kwp-io

# Read-only RoutineControl discovery (0x31 0x03 requestRoutineResults):
examples/ascent-2023/scripts/device-panda-enum comma@<ip> --stop-openpilot --pull ./panda-enum-results \
  scan-io --bus obd --addr 0x752 --mode routines

# Optional: interactive CAN diff on the OBD bus while pressing physical buttons:
examples/ascent-2023/scripts/device-panda-enum comma@<ip> --stop-openpilot \
  diff-can --bus obd --label hvac --window 10
```

Known safety-critical ECUs (`0x780` SRS/Airbag, `0x7B0` ABS, `0x746` EPS, `0x787` EyeSight, `0x7A2`/`0x7E0` ECM, `0x7A3`/`0x7E1` TCM) are blocked by default in `scan-io` and `actuate`.

## Step 4: Parked-only single-shot actuation verification

Once Step 3 returns concrete `SUPPORTED` (or `SUPPORTED_NEEDS_EXTRA_BYTES`) DIDs on a body/HVAC/lift-gate ECU, test a single DID while parked:

```bash
examples/ascent-2023/scripts/device-panda-enum comma@<ip> --stop-openpilot \
  actuate --bus obd --addr 0x752 --did 0xXXXX --state 01 --hold 2.0 --i-am-parked
```

`actuate` checks live `Wheel_Speeds` (`0x13A` on `alt`) == 0 km/h before sending `0x2F <DID> 0x03 <state>`, and unconditionally sends `0x2F <DID> 0x00` (`returnControlToECU`) + `0x10 0x01` in a `finally` / `SIGINT` handler.

## Step 5: Surgical changes (only after enumeration results)

- **If target ECUs/CAN IDs are reachable on `main` (bus 0) or `alt` (bus 1):** add only those exact TX CAN IDs to `SUBARU_LKAS_ANGLE_GEN2_TX_MSGS` in `opendbc/safety/modes/subaru.h` (with a `safety.vehicle_moving == false` check in `subaru_tx_hook` for any lift-gate or parked-only ID).
- **If target ECUs are `obd`-only:** a single panda cannot simultaneously stay on `alt` (required for Gen2 wheel speeds / `ES_Status` while driving) and mux bus 1 to OBD-II. Live-while-driving control would then require either an external second CAN/OBD interface or tapping the body/infotainment CAN bus.
