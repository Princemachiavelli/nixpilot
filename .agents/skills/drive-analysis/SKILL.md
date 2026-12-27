---
name: drive-analysis
description: >-
  Analyze openpilot drive rlogs, qlogs, route segments, CAN traffic, and Cloudflare R2 / DuckDB
  drive catalogs. Use this skill when the user asks to inspect a drive, investigate an alert,
  disengagement, steering fault, CAN anomaly, or GPU/camera timing regression, compare two routes,
  pull logs from a comma device, query drives in R2, or render route UI frames.
---

# Drive Log & Telemetry Analysis

Runbook for safely acquiring and analyzing openpilot drive data (`rlog.zst`, `qlog.zst`, `can`/`sendcan`, `qcamera.ts`, `fcamera.hevc`/`ecamera.hevc`, and Cloudflare R2 + DuckDB catalogs).

## Mandatory Safety Rules (Live Moving Vehicle)

Before touching a live comma device over SSH:

1. **Never decompress `rlog.zst` or run heavy Python/capnp readers on a moving comma device.** Decompressing a 300+ MB `rlog` on a 3.6 GB no-swap SDM845 triggers direct memory reclaim, Low Memory Alerts, and CAN TX stalls.
2. **Pull compressed logs to the host workstation for analysis.** Use `nix run .#drive-analyze -- pull`, which automatically checks live `carState.vEgo` and refuses to pull `rlog.zst` / video while moving unless `--qlog-only` (~1 MB) is passed.
3. **If the vehicle is moving**, only list segments (`--list`) or pull tiny `qlog.zst` (`--qlog-only`) to the host; wait until parked/offroad before pulling full `rlog.zst` or `.hevc` files.

## Workflow

### 1. Discover & Acquire Drive Data

- **From a comma device over SSH (moving-vehicle-safe):**

  ```bash
  # List recent segments and sizes without downloading
  nix run .#drive-analyze -- pull --host comma@<ip> --list --limit 15

  # Pull a specific route (refuses rlog.zst if vehicle is moving)
  nix run .#drive-analyze -- pull --host comma@<ip> --route <route-prefix> --out /tmp/drives

  # Safe while moving: pull only tiny qlog.zst (~400 KB-1 MB per segment)
  nix run .#drive-analyze -- pull --host comma@<ip> --route <route-prefix> --qlog-only --out /tmp/drives
  ```

- **From Cloudflare R2 or a local DuckDB Parquet catalog (`tools/drive-index`):**

  ```bash
  # Catalog breakdown by drive-type tags, commits, and routes
  nix run .#drive-index -- stats --r2

  # Filter segments by tag, street, peak steer angle, speed, commit, or DuckDB SQL
  nix run .#drive-index -- query --r2 --tag right_turn --min-steer 180
  nix run .#drive-index -- sql --r2 \
    "SELECT segment_id, round(max_v_mph, 1) AS mph, round(min_steer_deg, 1) AS min_deg, tags
     FROM segments WHERE turn_override_events >= 1 ORDER BY route_id DESC LIMIT 20"
  ```

### 2. Run First-Pass Diagnostic Summary

Start every investigation with `summary` on a segment directory, route directory, or single `rlog.zst` / `qlog.zst` file (wrapper: [`scripts/analyze-drive`](../../../scripts/analyze-drive)):

```bash
nix run .#drive-analyze -- summary /path/to/route-or-segment
# Machine-readable JSON or time-windowed slice:
nix run .#drive-analyze -- summary /path/to/segment --start 10 --end 45 --json
```

Review the **ANOMALIES** section first, then inspect:

- **Timing & Cameras:** `drops > 0`, `modelV2` p95/p99 `> 45 ms` (50 ms frame budget at 20 Hz), or `driverStateV2` spikes.
- **Controls & CAN:** `canTimeout > 0`, `canValid=False`, `steerFaultPermanent`/`Temporary`, `panda safetyTxBlocked` / `safetyRxInvalid` / `spiErrorCount > 0`, or CAN `busOff` / `errorPassive`.
- **Device Resources:** `mem_pct` peak `>= 85%`, high CPU/GPU temps, thermal throttling, or `errorLogMessage` tracebacks.

### 3. Drill Down Into Specific Failure Modes

- **Alerts, disengagements, faults, and state transitions:**

  ```bash
  nix run .#drive-analyze -- events /path/to/route --start 0 --end 120
  nix run .#drive-analyze -- events /path/to/route --kind alert --kind state --kind panda_tx_blocked
  ```

- **Dropped or stalled daemons (inter-arrival dt percentiles per cereal topic):**

  ```bash
  nix run .#drive-analyze -- topics /path/to/segment
  ```

- **Inspect arbitrary cereal signals over a time window (table, CSV, or JSONL):**

  ```bash
  nix run .#drive-analyze -- timeseries /path/to/segment \
    --fields carState.vEgo,carState.steeringAngleDeg,carControl.actuators.steeringAngleDeg,modelV2.modelExecutionTime \
    --start 20 --end 35 --step 0.1
  ```

- **Inspect raw CAN RX (`can`) or TX (`sendcan`) frames by bus and hex address:**

  ```bash
  nix run .#drive-analyze -- can /path/to/segment --topic sendcan --addr 0x124,0x122 --dump 25 --changes-only
  nix run .#drive-analyze -- can /path/to/segment --bus 0,2 --start 25 --end 30
  ```

- **Compare before/after routes, segments, or saved summary JSONs:**

  ```bash
  nix run .#drive-analyze -- compare /path/to/baseline /path/to/candidate
  ```

For common cereal field paths, Subaru Gen2 CAN IDs, and DuckDB SQL snippets, read [references/cereal-and-can-reference.md](./references/cereal-and-can-reference.md).

### 4. Visual Inspection & Replay (When Needed)

- **Render an exact video frame + HUD overlay from `rlog.zst` + `.hevc`:**
  Use [`scripts/render-route-ui.py`](../../../scripts/render-route-ui.py) (`--rlog`, `--video`, `--time`, `--ui-bin`, `--out`).
- **Interactive web Drive Explorer (filters, GPS map, remuxed `qcamera.ts` playback):**
  `nix run .#drive-index -- serve --r2 --open` (or `--index <file> --media-dir <dir>`).
- **Full openpilot UI replay:**
  `nix run .#ui-replay-<patchset> -- --web` (see `docs/reference.md`).

## Reporting Findings

When reporting a drive analysis to the user, include:

1. Route/segment ID(s), log type (`rlog.zst` vs `qlog.zst`), software commit/branch, and vehicle fingerprint.
2. Exact timestamps (`t_s`) for every anomaly, alert, disengagement, or fault.
3. Quantitative before/after or percentile numbers (`p50`/`p95`/`p99`/`max`) rather than qualitative guesses.
4. Whether any further verification (e.g., closed-loop sim, Renode safety test, or on-device health check) is recommended before deploying a fix.
