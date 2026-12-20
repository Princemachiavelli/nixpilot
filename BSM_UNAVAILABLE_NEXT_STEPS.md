# Next Steps: Testing & Finishing `bsmUnavailable` Handling on Comma 4 Hardware

Companion to [`BSD_RADAR_DEBUG.md`](./BSD_RADAR_DEBUG.md). Tracks the fork branches already pushed to personal GitHub and the remaining steps once comma 4 hardware is available.

---

## 1. Existing Fork Branches Ready to Test

| Repo | Branch | Commit | What's implemented |
|---|---|---|---|
| `Princemachiavelli/opendbc` | `bsm-unavailable` | `c9cf926` | `CarState.bsmUnavailable @62`, Subaru `BSD_RCTA` (`0x228`) timeout detection + `TODO(subaru-bsm)` hook for fault bit, unit tests |
| `Princemachiavelli/openpilot` | `bsm-unavailable` | `187bde0` | `EventName.bsmUnavailable @107`, standard & mici (comma 4) warning alerts, `selfdrived` pre-lane-change notice, unit test |
| `Princemachiavelli/StarPilot` | `bsm-unavailable` | `9b25e0d` | All of the above **plus** `DesireHelper` inhibits nudgeless Auto Lane Change (`auto_status = "manualRequired"`) while BSM is unavailable, unit tests |

Links:

- <https://github.com/Princemachiavelli/opendbc/tree/bsm-unavailable>
- <https://github.com/Princemachiavelli/openpilot/tree/bsm-unavailable>
- <https://github.com/Princemachiavelli/StarPilot/tree/bsm-unavailable>

---

## 2. Testing the Forks with Nix (`openpilot-nix`)

You can test these branches directly in this flake without editing `flake.nix` using `--override-input`:

### StarPilot fork (`bsm-unavailable`)

```bash
# Run opendbc car/safety/misra tests + panda firmware build against the fork
nix flake check \
  --override-input starpilot git+https://github.com/Princemachiavelli/StarPilot?ref=bsm-unavailable

# Build StarPilot host tools (cabana, replay, UI) from the fork
nix build .#openpilot-host-starpilot \
  --override-input starpilot git+https://github.com/Princemachiavelli/StarPilot?ref=bsm-unavailable

# Run the GPU container sim test on the demo route
nix run .#sim-test-starpilot \
  --override-input starpilot git+https://github.com/Princemachiavelli/StarPilot?ref=bsm-unavailable
```

### Upstream `openpilot` + `opendbc` forks (`bsm-unavailable`)

```bash
# Run opendbc car tests
nix build .#checks.x86_64-linux.opendbc-car-tests-upstream \
  --override-input opendbc git+https://github.com/Princemachiavelli/opendbc?ref=bsm-unavailable

# Build host openpilot with both forks wired together
nix build .#openpilot-host-upstream \
  --override-input openpilot git+https://github.com/Princemachiavelli/openpilot?ref=bsm-unavailable \
  --override-input opendbc git+https://github.com/Princemachiavelli/opendbc?ref=bsm-unavailable
```

*(Note: to combine `bsm-unavailable` with `ascent-2023`, cherry-pick `c9cf926` onto your `ascent-2023` `opendbc` branch and re-export via `scripts/export-patchset`.)*

---

## 3. Hardware Steps Once Comma 4 Arrives

### Step 1 — Capture `0x228` (`BSD_RCTA`) in Cabana across a BSD disable event

The OBD-II Central Gateway (`0x763`) blocks raw `0x228` frames, so the comma 4 on the EyeSight harness is needed to observe `0x228` directly:

1. **Quick stationary test (dashcam mode):** Record CAN while toggling BSD/RCTA **OFF** and **ON** via the Ascent's settings/switch.
2. **Real `B2328` dropout test (dashcam mode):** Record a ~5–10 minute straight drive at 30–50 mph until the LH radar (`0x742`) trips `B2328` (`0xAF`) and displays "BSD/RCTA Disabled" on the dash.
3. **Inspect `0x228` (`BO_ 552 BSD_RCTA`) in Cabana:**
   - Check whether `0x228` **stops transmitting** (already caught by `_bsd_unavailable()`'s timeout check) **or** **keeps transmitting with one of the 48 unmapped bits in bytes `1..7` flipped** to indicate SRVD off/faulted.
   - Confirm whether `L_ADJACENT` / `L_APPROACHING` / `R_ADJACENT` / `R_APPROACHING` stay `0` while disabled.

### Step 2 — Map the `0x228` fault/off bit in DBC & `CarState`

If `0x228` keeps transmitting with a status/fault bit set:

1. Add the verified signal(s) (e.g., `SRVD_OFF` / `SRVD_FAULT`) to `opendbc/dbc/generator/subaru/_subaru_global.dbc` under `BO_ 552 BSD_RCTA`.
2. Regenerate the generated Subaru DBCs (`opendbc/dbc/generator/generator.py`).
3. Update `CarState._bsd_unavailable()` in `opendbc/car/subaru/carstate.py` (in both `Princemachiavelli/opendbc` and `Princemachiavelli/StarPilot`, replacing the `TODO(subaru-bsm)` comment) to OR in the decoded DBC fault/off signal.
4. Add a unit test in `opendbc/car/subaru/tests/test_subaru.py` packing a fresh `BSD_RCTA` frame with the fault bit set and asserting `out.bsmUnavailable is True` and `out.leftBlindspot == out.rightBlindspot is False`.

### Step 3 — Replay & On-Car Verification

1. **Offline replay on your recorded Ascent route** (before deploying to live control):
   - Verify `bsmUnavailable` flips `False -> True` at the exact timestamp the dash shows "BSD/RCTA Disabled".
   - Verify `EventName.bsmUnavailable` fires on `preLaneChange` (and does **not** falsely fire `laneChangeBlocked`, red blindspot UI border, or loud blindspot chime).
   - On StarPilot, verify nudgeless **Auto Lane Change** drops to `manualRequired` once `bsmUnavailable` is `True`, while manual steering nudge still starts a lane change.
2. **Deploy to comma 4** (via `nix run .#deploy-starpilot` / `deploy-ascent-2023` or pointing the flake input at your tested branch/patchset) and confirm on a live drive:
   - Before dropout: BSM alerts and lane-change blocking match the door-mirror LEDs.
   - After dropout: `"Blindspot Unavailable / Check Mirrors"` appears on the comma 4 when signaling, and StarPilot requires a manual wheel nudge instead of auto-changing lanes.

### Step 4 — Optional Upstreaming

Once verified with real Ascent 2023 routes (and ideally a clean Cabana diff of `0x228`):

- Export final patches into `nixpilot`'s `patchsets/` (or merge into your personal default branch).
- Optionally open upstream PRs against `commaai/opendbc`, `commaai/openpilot`, and `StarPilotHQ/StarPilot` with the verified `0x228` route evidence.
