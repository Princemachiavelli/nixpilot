---
name: comma-tailscale-drive-analysis
description: >-
  Connect to a comma device running nixpilot over Tailscale to inspect deployed
  builds, check calibration and params, and analyze recent drive logs (qlog,
  rlog, and qcamera frames) for lateral/longitudinal control, Early E2E turns,
  and MADS behavior. Use when the user asks to connect to comma4/comma, inspect
  a recent drive, or debug on-road steering, nav, or turn behavior.
---

# Comma Tailscale Drive Analysis

Run analysis directly on the comma device over Tailscale using its installed
`nixpilot-python` environment so you never transfer hundreds of megabytes of
`rlog.zst` files over LTE/Wi-Fi.

## 1. Discover and Connect Over Tailscale

1. Check Tailscale peer status and resolve the comma device hostname/IP:

   ```bash
   tailscale status | grep -i comma
   ```

   Look for the tagged comma peer (for example `comma-f5cd3186` / `100.102.238.81`).

2. Connect with SSH using keepalives and `ControlPath=none`:

   ```bash
   SSH_KEY="/run/secrets/ssh/personal"
   [ -f "$SSH_KEY" ] || SSH_KEY="$HOME/.ssh/personal"
   SSH_OPTS="-i $SSH_KEY -o ControlPath=none -o ServerAliveInterval=10 -o ServerAliveCountMax=3 -o BatchMode=yes -o ConnectTimeout=5"
   TARGET="comma@100.102.238.81" # or comma@comma-f5cd3186 (LAN fallback: comma@192.168.4.26)

   ssh $SSH_OPTS "$TARGET" 'hostname; uptime; readlink -f /run/current-system'
   ```

   Always pass `-o ControlPath=none -o ServerAliveInterval=10`: comma devices
   switch between Wi-Fi/LTE and offline big CPU cores when going offroad, which
   can hang or drop multiplexed `ControlMaster` sockets with exit code `255`.

## 2. Inspect Deployed Build, Params, and Calibration

On native NixOS (`nixpilot`), the running openpilot tree lives in `/nix/store`
and is on `PYTHONPATH` inside `nixpilot-python` (not `/data/openpilot`).

```bash
ssh $SSH_OPTS "$TARGET" '
readlink -f /run/current-system
for p in CurrentRoute GitBranch GitCommit AlwaysOnLateral EarlyE2ENavEnabled EarlyE2EConfirmTurns; do
  [ -f "/data/params/d/$p" ] && printf "%s = %s\n" "$p" "$(cat /data/params/d/$p)"
done
nixpilot-python -c "
from openpilot.common.params import Params
from openpilot.cereal import log
from openpilot.selfdrive.controls.lib import desire_helper as dh
print(\"desire_helper:\", dh.__file__)
p = Params()
for k in (\"CalibrationParams\", \"LiveParametersV2\", \"LiveDelay\"):
    b = p.get(k)
    if b:
        with log.Event.from_bytes(b) as ev:
            print(k, ev)
"
'
```

## 3. List Recent Routes and Run Baseline Triage

Drive logs live in `/data/media/0/realdata/<route-prefix>--<seg>/`. Each
segment is ~60 seconds and contains `qlog.zst` (~300 KB), `rlog.zst` (~6-8 MB),
`qcamera.ts`, `fcamera.hevc`, and `ecamera.hevc`.

1. List the newest routes with segment counts and UTC timestamps:

   ```bash
   ssh $SSH_OPTS "$TARGET" "nixpilot-python -u -" <<'PY'
   import datetime
   from pathlib import Path

   realdata = Path("/data/media/0/realdata")
   routes = {}
   for d in sorted(realdata.glob("0000*--*--*")):
       pref = "--".join(d.name.split("--")[:2])
       seg = int(d.name.split("--")[2])
       mt = d.stat().st_mtime
       if pref not in routes:
           routes[pref] = [seg, seg, mt, mt, 1]
       else:
           r = routes[pref]
           r[0], r[1] = min(r[0], seg), max(r[1], seg)
           r[2], r[3] = min(r[2], mt), max(r[3], mt)
           r[4] += 1

   for pref, (s0, s1, t0, t1, n) in sorted(routes.items())[-10:]:
       dt0 = datetime.datetime.fromtimestamp(t0).strftime("%Y-%m-%d %H:%M:%S")
       dt1 = datetime.datetime.fromtimestamp(t1).strftime("%H:%M:%S")
       print(f"{pref}: {n:2d} segs ({s0}..{s1})  {dt0} -> {dt1} UTC")
   PY
   ```

2. For a fast longitudinal / CAN / alert / fault overview, run the repo helper
   [`scripts/analyze-route`](../../../scripts/analyze-route):

   ```bash
   SSH_OPTS="-i /run/secrets/ssh/personal -o ControlPath=none -o BatchMode=yes" \
     scripts/analyze-route latest "$TARGET"
   ```

## 4. Two-Stage Drive Analysis (qlog First, rlog Second)

Never decompress all `rlog.zst` segments of a long route sequentially on the
device (80 segments takes several minutes). Always split analysis into two
stages and run `nixpilot-python -u -` (unbuffered output keeps SSH alive and
shows progress).

### Stage 1: Route-Wide Scan with `qlog.zst`

Use `qlog.zst` (~20x smaller; ~30s for 80 segments) to list:

- `carParams` fingerprint and steer ratio
- `selfdriveState` alerts and `onroadEvents` counts
- `carState` steering faults, speed profile, and high-angle segments (`abs(steeringAngleDeg) > 45`)
- `navInstruction` maneuver transitions (`maneuverType`, `maneuverModifier`, `maneuverPrimaryText`, `maneuverDistance`)

**Schema gotcha:** `qlog.zst` omits `modelV2`. Do not key a `qlog.zst` scan on
`modelV2`; key it on `carState`, `navInstruction`, `onroadEvents`, and
`selfdriveState`.

### Stage 2: Full-Resolution Deep Dive with `rlog.zst`

Read `rlog.zst` only for the specific segments identified in Stage 1 (~3-5s per
segment).

#### Important Cereal Schema & Sign Conventions

- `actuatorsOutput` lives on `ev.carOutput.actuatorsOutput` (not `ev.carControl`).
- `ev.modelV2.meta` provides `desireState`, `desirePrediction`,
  `laneChangeState`, and `laneChangeDirection` (there is no `modelV2.meta.desire`).
- `desireState` indices: `1=turnLeft`, `2=turnRight`, `3=laneChangeLeft`,
  `4=laneChangeRight`, `5=keepLeft`, `6=keepRight`.
- Reconstruct plan curvature to compare against `modelV2.action.desiredCurvature`:

  ```python
  from openpilot.selfdrive.controls.lib.drive_helpers import get_curvature_from_plan
  from openpilot.selfdrive.modeld.constants import ModelConstants

  plan_k = float(
      get_curvature_from_plan(
          np.array(m.orientation.z, dtype=float),
          np.array(m.orientationRate.z, dtype=float),
          ModelConstants.T_IDXS,
          cs.vEgo,
          lat_delay + 0.3,
      )
  )
  ```

- **Sign convention (openpilot / Subaru Ascent):**
  - **Left turn:** `steeringAngleDeg > 0`, `steeringTorque > 0`, `desiredCurvature < 0`, `position.y < 0`
  - **Right turn:** `steeringAngleDeg < 0`, `steeringTorque < 0`, `desiredCurvature > 0`, `position.y > 0`
  - Opposing driver fight during a right turn shows `steeringTorque > 0` while `cmd < 0`.

#### Replaying `DesireHelper` Against a Segment

Because `modelV2.meta.desireState` reflects the model's recurrent state (which
can remain latched at `1.00` after `DesireHelper` clears its desire), replay
`DesireHelper` from the start of the target segment to distinguish
`DesireHelper` triggers/cancellations from model persistence:

```python
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper

dh = DesireHelper(early_e2e_nav=True, confirm_nav_turns=True)
# Feed each modelV2 frame in chronological order:
lc_prob = ds[3] + ds[4]
dh.update(cs, cc.latActive, lc_prob, nav_instruction=nav, desire_state=ds)
```

Log transitions of `dh.desire`, `cc.latActive`, `onroadEvents`, raw vs.
dead-reckoned `maneuverDistance` (`and - max(vEgo, 0.0) * dh.nav_dist_extrap_t`),
`dh.nav_turn_in_progress`, `dh.nav_turn_executed`, `dh.nav_turn_done`, and
`dh.nav_suppressed`.

## 5. Visual Verification with `qcamera.ts` Frames

When diagnosing early turn-ins, curb cuts, or missed triggers, extract single
JPEG frames (~15-20 KB each) directly on the comma device using `ffmpeg` and
copy them locally to view.

**Timestamp gotcha:** Do not use the first event in `qlog.zst` (`initData`) as
segment start time `t0` — its timestamp is boot time. Use the first `carState`
event in that segment's `qlog.zst`, then compute `offset = t_event - t0`:

```bash
ssh $SSH_OPTS "$TARGET" "nixpilot-python -u -" <<'PY'
import subprocess, zstandard
from pathlib import Path
from openpilot.cereal import log

realdata = Path("/data/media/0/realdata")
prefix = "0000004c--1b48ea5775"
picks = [("event_name", 77, 5689.5)]  # (label, seg_idx, logMonoTime_sec)

seg_t0 = {}
for _, seg, _ in picks:
    if seg not in seg_t0:
        data = zstandard.ZstdDecompressor().stream_reader(
            open(realdata / f"{prefix}--{seg}" / "qlog.zst", "rb")
        ).read()
        for ev in log.Event.read_multiple_bytes(data):
            if ev.which() == "carState":
                seg_t0[seg] = ev.logMonoTime * 1e-9
                break

for name, seg, t_abs in picks:
    off = max(0.0, t_abs - seg_t0[seg])
    qcam = realdata / f"{prefix}--{seg}" / "qcamera.ts"
    subprocess.run(
        ["ffmpeg", "-y", "-ss", f"{off:.2f}", "-i", str(qcam), "-frames:v", "1", "-q:v", "4", f"/tmp/{name}.jpg"],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    print(f"extracted {name}: seg={seg} off={off:.2f}s")
PY
scp -o ControlPath=none -i "$SSH_KEY" "$TARGET:/tmp/event_name.jpg" ./
ssh $SSH_OPTS "$TARGET" 'rm -f /tmp/event_name.jpg'
```

## 6. Validation Checklist

Before concluding an analysis:

- Confirm the deployed `/run/current-system` and `desire_helper`/`modeld` code
  match the patches you expect.
- Check `steerFaultTemporary` / `steerFaultPermanent` counts across the whole
  route via `qlog.zst`.
- Cite exact route ID, segment numbers, timestamps, `maneuverDistance`,
  commanded vs. actual steering angles, driver torque, and `latActive` state for
  every finding.
- Remove any temporary JPEGs created in `/tmp` on the comma device.
