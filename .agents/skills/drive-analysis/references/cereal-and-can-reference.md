# Cereal Signals, CAN Addresses & DuckDB Query Reference

Quick reference for deep drive debugging with `nix run .#drive-analyze` and `nix run .#drive-index`.

## Key Cereal Field Paths (`drive-analyze timeseries --fields ...`)

| Subsystem | Useful Dotted Fields |
|---|---|
| Ego motion & steering | `carState.vEgo`, `carState.aEgo`, `carState.steeringAngleDeg`, `carState.steeringTorque`, `carState.steeringPressed`, `carState.steerFaultTemporary`, `carState.steerFaultPermanent` |
| Pedals & cruise | `carState.gasPressed`, `carState.brakePressed`, `carState.standstill`, `carState.cruiseState.available`, `carState.cruiseState.enabled`, `carState.cruiseState.speed` |
| Controls output | `carControl.enabled`, `carControl.latActive`, `carControl.longActive`, `carControl.actuators.steeringAngleDeg`, `carControl.actuators.curvature`, `carControl.actuators.accel`, `carControl.actuators.torque` |
| Selfdrive state | `selfdriveState.state`, `selfdriveState.alertStatus`, `selfdriveState.alertText1`, `selfdriveState.alertText2` |
| Model & DM timing | `modelV2.frameId`, `modelV2.modelExecutionTime`, `modelV2.frameDropPerc`, `driverStateV2.modelExecutionTime`, `driverMonitoringState.faceDetected`, `driverMonitoringState.awarenessStatus` |
| Device health | `deviceState.gpuUsagePercent`, `deviceState.memoryUsagePercent`, `deviceState.powerDrawW`, `deviceState.thermalStatus`, `deviceState.freeSpacePercent` |
| Panda safety | `pandaStates.0.controlsAllowed`, `pandaStates.0.safetyTxBlocked`, `pandaStates.0.safetyRxInvalid`, `pandaStates.0.spiErrorCount`, `pandaStates.0.voltage` |
| Navigation & mapd | `navInstruction.maneuverType`, `navInstruction.maneuverModifier`, `navInstruction.maneuverDistance`, `navInstruction.maneuverPrimaryText`, `mapdOut.tileLoaded`, `mapdOut.suggestedSpeed` |
| DSP vision features | `nixpilotVisionSigns.active`, `nixpilotVisionSigns.speedLimitValid`, `nixpilotVisionSigns.speedLimitMps`, `nixpilotVasmState.active` |

## Expected Nominal Rates (comma four / NixPilot)

| Topic | Nominal Hz | Notes |
|---|---|---|
| `carState`, `carControl`, `controlsState`, `selfdriveState` | 100 Hz | `dt_p99` should stay well below 20 ms |
| `narrowRoadCameraState` / `roadCameraState`, `wideRoadCameraState`, `cabinCameraState` | 20 Hz | `drops` should be `0` |
| `modelV2`, `plannerd` (`longitudinalPlan`), `radarState` | 20 Hz | `modelV2` exec time should stay `< 45 ms` p99 (50 ms budget) |
| `driverStateV2`, `driverMonitoringState` | 10–20 Hz | Check for GPU contention spikes against `modelV2` |
| `pandaStates`, `deviceState` | 2 Hz | Watch `txBlocked`, `rxInvalid`, `spiErrorCount`, `memoryUsagePercent` |

## Common Subaru Gen2 / Ascent 2023 CAN IDs (`drive-analyze can`)

| Bus | Addr | Signal / Meaning |
|---|---|---|
| `0` | `0x119` | `Steering_Torque` (EPS angle & driver torque) |
| `0` | `0x139` | `Brake_Pedal` / wheel speeds |
| `0` | `0x13a` | `Wheel_Speeds` |
| `0` | `0x13b` | `Cruise_Buttons` |
| `0` | `0x040` | `Throttle` |
| `0` | `0x240` | `CruiseControl` |
| `2` / `0` | `0x122` | `ES_LKAS_State` (EyeSight LKAS state / alert) |
| `2` / `0` | `0x124` | `ES_LKAS_ANGLE` (Angle-LKAS steering request; TX on `sendcan`, stock EyeSight on bus `2`) |
| `2` / `0` | `0x221` | `ES_DashStatus` |
| `2` / `0` | `0x322` | `ES_LKAS_State` / EyeSight status |

## Useful DuckDB SQL Queries (`nix run .#drive-index -- sql --r2 "..."`)

- **Find tight turns with manual overrides or EPS limit alerts:**

  ```sql
  SELECT segment_id, git_commit, round(max_v_mph, 1) AS mph,
         round(min_steer_deg, 1) AS min_deg, round(max_steer_deg, 1) AS max_deg,
         turn_override_events, turn_limit_alerts, streets
  FROM segments
  WHERE peak_abs_steer_deg >= 180
    AND (turn_override_events > 0 OR turn_limit_alerts > 0)
  ORDER BY route_id DESC, segment ASC;
  ```

- **Compare average engagement (`lat_active_pct`) per software commit:**

  ```sql
  SELECT git_commit, count(*) AS segs,
         round(avg(lat_active_pct), 1) AS avg_lat_pct,
         sum(turn_override_events) AS overrides,
         sum(turn_limit_alerts) AS limit_alerts
  FROM segments
  WHERE max_v_mph >= 10
  GROUP BY git_commit
  ORDER BY segs DESC;
  ```
