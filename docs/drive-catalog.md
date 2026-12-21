# Drive Catalog, Cloudflare R2 Storage & Drive Explorer

`nixpilot` includes a deterministic telemetry segment classifier, a **Cloudflare R2 + DuckDB Parquet** drive catalog, and an offline-capable **Drive Explorer** web frontend (`tools/drive-index/`, exposed as `nix run .#drive-index`), plus an opt-in on-device Wi-Fi uploader (`os/modules/r2-sync.nix`).

---

## Architecture & R2 Bucket Layout

Raw immutable 1-minute openpilot segments are stored using comma's native flat object-key convention so `LogReader`, `replay`, `cabana`, and `ui-replay` can consume them directly, while a ZSTD-compressed Apache Parquet table (`index/segments.parquet`) indexes every segment for instant DuckDB analytical queries ($0 egress on Cloudflare R2):

```text
r2://<bucket>/
  raw/<dongle_id>/<route_id>/<seg>/
    qlog.zst           # ~400 KB/min  (uploaded by default)
    rlog.zst           # ~5-12 MB/min (uploaded by default)
    qcamera.ts         # ~2-3 MB/min  (preview video; remuxed to MP4 in Drive Explorer)
    fcamera.hevc       # optional (--include-hevc / nixpilot.r2Sync.includeHevc)
    ecamera.hevc       # optional (--include-hevc / nixpilot.r2Sync.includeHevc)
  index/
    segments.parquet   # DuckDB ZSTD Parquet table (1 row per segment)
    catalog.json       # JSON mirror of the same catalog
```

### Segment Classification & Schema

Every segment is classified deterministically from real `qlog.zst` / `rlog.zst` telemetry (`tools/drive-index/classifier.py`):

- **Drive-type tags (`tags: VARCHAR[]`):** `freeway`, `urban_arterial`, `low_speed_residential`, `parked`, `off_ramp`, `on_ramp`, `right_turn`, `left_turn`, `tight_turn_eps_limit` (`|steer| >= 195°`), `lane_change`, `stop_and_go`, `parking_or_uturn`, `manual_override_in_turn`, `turn_exceeds_limit_alert`, `uturn`.
- **Location & maneuvers:** `start_lat`, `start_lon`, `end_lat`, `end_lon`, `distance_m`, `duration_s`, `streets` (`VARCHAR[]`), `maneuvers_json`.
- **Driving & control metrics:** `max_v_mph`, `mean_v_mph`, `high_speed_s`, `min_steer_deg`, `max_steer_deg`, `peak_abs_steer_deg`, `lat_active_pct`, `turn_override_events`, `turn_limit_alerts`.
- **Software & settings snapshot (`initData` + `carParams`):** `git_commit`, `git_branch`, `version`, `device_type`, `car_fingerprint`, `openpilot_longitudinal`, `params_json` (`EarlyE2ENavEnabled`, `EarlyE2EConfirmTurns`, `LongitudinalPersonality`, `AlwaysOnLateral`, `VasmEnabled`, `VisionSignsEnabled`, etc.).

---

## Quickstart (Workstation CLI & Drive Explorer Web UI)

### 1. Configure Cloudflare R2 Credentials

Create an R2 bucket (e.g. `nixpilot-drives`) and an R2 S3 API token in the Cloudflare dashboard, then export:

```bash
export R2_ACCOUNT_ID="<cloudflare-account-id>"
export R2_BUCKET="nixpilot-drives"
export R2_ACCESS_KEY_ID="<r2-access-key>"
export R2_SECRET_ACCESS_KEY="<r2-secret-key>"
export R2_DONGLE_ID="comma4"
```

### 2. Classify & Sync Drives to R2

Sync directly from a comma device over SSH (or pass `--dir <local-realdata>` for local segments). Existing objects and already-indexed segments are skipped automatically:

```bash
# Classify on-device over SSH, upload qlog.zst + rlog.zst + qcamera.ts, and update index/segments.parquet
nix run .#drive-index -- sync-r2 \
  --host comma@100.102.238.81 --ssh-key ~/.ssh/personal

# Optional flags:
#   --route 00000056     sync only a specific route prefix
#   --include-hevc       also upload fcamera.hevc and ecamera.hevc
#   --index-only         update index/segments.parquet without uploading raw blobs
```

To index locally without R2:

```bash
nix run .#drive-index -- scan-ssh \
  --host comma@100.102.238.81 --ssh-key ~/.ssh/personal \
  --out ~/segments.parquet
```

### 3. Launch the Interactive Drive Explorer Frontend

Opens a self-contained HTML5 dashboard with clickable drive-type tag chips, street/route/commit/steer/speed filters, a live **DuckDB SQL `WHERE` bar**, a clickable GPS route map, software/params/maneuver inspector, and an embedded `<video>` player (remuxing `qcamera.ts` to MP4 on the fly via `ffmpeg -c copy`):

```bash
# Backed directly by Cloudflare R2 (streams index/segments.parquet and qcamera.ts from R2)
nix run .#drive-index -- serve --r2 --open

# Or backed by a local Parquet/JSON catalog (+ optional local realdata directory for video)
nix run .#drive-index -- serve --index ~/segments.parquet --media-dir ~/realdata --open
```

### 4. Query with DuckDB SQL & CLI Filters

```bash
# Structured filter query against R2
nix run .#drive-index -- query --r2 \
  --tag right_turn --min-steer 180 --street Harbor

# Arbitrary DuckDB SQL against the `segments` view
nix run .#drive-index -- sql --r2 \
  "SELECT segment_id, round(max_v_mph, 1) AS mph, round(min_steer_deg, 1) AS min_deg, streets
   FROM segments
   WHERE list_contains(tags, 'right_turn') AND turn_override_events >= 1
   ORDER BY min_steer_deg ASC"

# Summary breakdown by drive-type tag, software commit, and route
nix run .#drive-index -- stats --r2
```

---

## Optional On-Device Wi-Fi Auto-Uploader (`nixpilot.r2Sync`)

Enable `nixpilot.r2Sync` in your NixOS device configuration (`os/modules/r2-sync.nix`) to automatically upload completed segments whenever the comma device is on Wi-Fi or Ethernet (cellular LTE is skipped by default unless `allowCellular = true`):

```nix
nixpilot.r2Sync = {
  enable = true;
  environmentFile = "/data/r2-sync.env"; # kept outside /nix/store (mode 0600)
  includeHevc = false;                   # true to also upload fcamera.hevc & ecamera.hevc
  allowCellular = false;                 # Wi-Fi / Ethernet only
  interval = "10min";
};
```

Create `/data/r2-sync.env` on the device (mode `0600`, owned by `comma`, using a **write-only** R2 token scoped to your drive bucket):

```dotenv
R2_ACCOUNT_ID=<cloudflare-account-id>
R2_BUCKET=nixpilot-drives
R2_ACCESS_KEY_ID=<write-only-r2-access-key>
R2_SECRET_ACCESS_KEY=<write-only-r2-secret-key>
R2_DONGLE_ID=comma4
```

Then periodically refresh `index/segments.parquet` from your workstation or CI with `nix run .#drive-index -- sync-r2 --index-only ...`.
