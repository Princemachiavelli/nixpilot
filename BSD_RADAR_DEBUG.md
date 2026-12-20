# Subaru Ascent 2023 — LH Blindspot Radar (`B2328`) Debug & Fix Plan

Findings from BLE ELM327 OBD-II scans (`~/obd-ascent-scan/`, 2026-12-15) using
`scripts/probe-subaru-obd` (`--id F2FEC676-160A-7C16-4043-E8AE6F35570E`).

---

## 1. Confirmed Diagnosis

| ECU | UDS tx/rx | Firmware (`F189`) | DTCs | Status |
|---|---|---|---|---|
| **RADAR ASSY B&S LH** (Master) | `0x742 / 0x74A` | `040100` | **`B2328-00`** (`A32800`) | Rear Radar Axis Misalignment — **confirmed root cause** |
| **RADAR ASSY B&S RH** (Slave) | `0x743 / 0x74B` | `040100` | None (`0`) | Healthy reference |
| **EyeSight** | `0x787 / 0x78F` | `05 21 08 1E 4C ...` | **`B28BC-00`** (`A8BC00`) | Companion code ("Rear Radar Abnormal") triggered by `0x742` |

### Live dropout capture (`bsd-drive.log`)

- Starts every drive active and detects cars normally (no startup lockout like `B2329`).
- At **poll #87** during steady straight driving, `19 02 AF` added a fresh **`B2328-00`** entry with status **`0xAF`** (`ACTIVE(testFailed)` + `failedThisCycle` + `pending` + `confirmed` + `failedSinceClear` + `WARNING_LAMP`), disabling SRVD/BSD for the rest of that ignition cycle.
- **No other DTCs occurred** (no power `B2300`, blockage `B2320`, internal circuit `B2327`, or comm `B2350` faults).

### LH vs RH SSM4 Data Monitor comparison (`bsd-ssm.json`)

| Signal | RH (`0x743`, healthy) | LH (`0x742`, faulting) | Takeaway |
|---|---|---|---|
| Supply voltage | `0x1031` = `0x71` (`113`) | `0x1032` = `0x70` (`112`) | Healthy (~0.1 V diff) — rules out power/ground drop |
| Internal temp | `0x1033` = `0x24` (`36`) | `0x1034` = `0x23` (`35`) | Healthy (1 count diff) — rules out thermal issue |
| Status flags | `0x1027/2B/2F` = `00, 00, 00` | `0x1028/2C/30` = `00, 00, 00` | Identical at rest |
| **Horizontal alignment offset** | **`0x103C` = `00 08 00 00`** (`+8`, `0`) | **`0x103B` = `00 4D 00 00`** (`+77`, `0`) | **~10× larger on LH (`+77` vs `+8`)**; 2nd word is `0` on both |

- The offset is **horizontal (left/right yaw)** — likely `~3.85°` (at `0.05°/bit`) or `~7.7°` (at `0.1°/bit`), vs RH at `~0.4°–0.8°`.
- `0x103B` stayed fixed at `00 4D 00 00` during the drive (did not stream live updates mid-drive).

---

## 2. Step 1 — Try Dealer Warranty First (Before Removing the Bumper)

Before touching any bolts or shims:

1. Check warranty eligibility (3 yr / 36k bumper-to-bumper or Subaru Added Security Gold Plus).
2. Confirm the rear-left bumper exterior has no visible impact/scuff marks (dealers often deny warranty if exterior impact is visible).
3. Report: **"Intermittent BSD/SRVD Disabled while driving — left rear radar (`RADAR ASSY B&S LH`) throws `B2328` (and EyeSight logs `B28BC`)."**
4. Ask for: bracket inspection + SSM4 static **Radar Axis Adjustment** (or warranty replacement of the LH radar unit if static calibration fails or immediately re-faults).

---

## 3. Step 2 — DIY Bumper-Off Inspection & Adjustment (If Warranty Is Declined)

### A. Baseline NVM check (Ignition ON, engine OFF)

Run `ssm-dump` once before touching anything to see whether `0x103B` changed from `00 4D 00 00` after your last drive's key-off:

```bash
./probe-subaru-obd --id F2FEC676-160A-7C16-4043-E8AE6F35570E \
  --log bsd-ssm-pre.log --json bsd-ssm-pre.json \
  ssm-dump --tx 0x742 --compare 0x743
```

### B. Physical inspection behind the rear-left bumper corner

Remove the rear bumper cover (or release both left and right rear corners so you can compare LH directly against the healthy RH side):

1. **Inspect the bumper fascia over the LH radar zone:**
   - Check inside and outside for cracked clips, thick repainting, body filler, mud buildup, or metallic stickers/films in front of the radar face.
2. **Inspect the LH radar mounting bracket & fasteners:**
   - Check all mounting bolts/nuts for looseness or stripped threads.
   - Check the stamped metal/plastic bracket and quarter-panel mounting tabs for even a **1–2 mm bend, twist, or micro-crack** (on a ~3" bracket, 2–4 mm of deflection is ~3°–6° of yaw).
3. **Measure LH vs RH symmetrically:**
   - Park on a level floor.
   - Use a **digital angle gauge (or phone inclinometer)** against the flat face of the RH radar, then compare against the LH radar:
     - **Vertical pitch (up/down):** should match RH within ~0.5°.
     - **Horizontal yaw (left/right):** should be an exact mirror image of RH relative to the rear body panel / chassis reference points (use a straightedge + tape measure from symmetric body seams/bolts on both sides).
4. **Square up the bracket:**
   - Straighten any visibly tweaked bracket tab (or replace the inexpensive OEM radar mounting bracket) so LH matches RH's mirror geometry.
   - If the bracket looks straight and you test a small shim/washer on one horizontal mounting stud, note which side you shimmed and by how much (e.g. 1 mm washer ≈ ~1°–1.5° yaw) so you can tell which direction reduces `0x103B`.

### C. Verification drive (triggers a fresh online alignment check)

Reinstall the bumper cover, then do a **5–10 minute steady straight drive at 30–50 mph** alongside continuous stationary roadside objects (guardrails, curbs, parked cars — avoid empty open lots):

```bash
./probe-subaru-obd --id F2FEC676-160A-7C16-4043-E8AE6F35570E \
  --log bsd-retest.log watch-ecu --tx 0x742 \
  --dids 103B,1036,1038,1039,103A,103D,103E --duration 900
```

- **Pass:** No fresh `B2328-00` entry with status **`0xAF`** (`ACTIVE` + `WARNING_LAMP`) appears during 5–10+ minutes of steady straight highway/arterial driving.
- **Check NVM after key-off:** Turn ignition OFF for at least **30 seconds** (so `0x742` sleeps and writes NVM), turn Ignition ON, and re-run:

```bash
./probe-subaru-obd --id F2FEC676-160A-7C16-4043-E8AE6F35570E \
  --log bsd-ssm-after.log --json bsd-ssm-after.json \
  ssm-dump --tx 0x742 --compare 0x743
```

- Compare `0x103B` against the baseline `00 4D 00 00` (`77`):
  - Dropped toward RH's `00 08 00 00` (`8`) → adjustment went the right way.
  - Climbed past `00 4D` → adjustment went the wrong way; reverse the direction.
- **Highway sanity check:** Verify on a multi-lane road that the **left** door-mirror blindspot LED turns on/off at roughly the same adjacent-vehicle position and distance as the healthy **right** side.

---

## 4. Step 3 — Static Calibration or Module Replacement (If Needed)

Take it to an **independent ADAS calibration / collision shop** (typically ~$150–$350 vs $500–$1,000+ at a dealer) if:

- The LH bracket measures 100% identical/mirror-symmetric to RH (not physically bent), **or**
- `B2328` (`0xAF`) still trips on straight drives after squaring the bracket, **or**
- `0x103B` never updates without running Subaru's static **Radar Axis Adjustment** (corner reflector target at STIS floor coordinates + SSM4/Autel).

If static calibration completes cleanly and `B2328` still returns immediately afterward, the LH radar module itself (`RADAR ASSY B&S LH`) has an internal drift/antenna fault and needs replacement + calibration.

> **WARNING — Do NOT run UDS `0x31` calibration routines without a physical corner reflector:**
> Triggering static radar calibration over UDS without a reflector positioned at exact Subaru STIS coordinates wipes the factory calibration and sets **`B2329` (*Axis Alignment Incomplete*)**, which permanently disables BSD/RCTA immediately at startup until a shop completes target calibration.
> *(Standard DTC clear `14 FF FF FF` via a scan tool is safe and does not trigger `B2329`, though it is not required to test whether `0xAF` re-trips.)*

---

## 5. Related OBD-II Findings (openpilot / comma 4 reference)

- **Central Gateway (`0x763`) blocks passive broadcast CAN at OBD-II:** `sniff.log` confirmed `0x11A`, `0x119`, `0x228`, `0x222`, `0x124`, and unfiltered `ATMA` are all filtered out at the OBD-II port; raw broadcast CAN requires the comma 4 on the EyeSight harness.
- **Physical max steering wheel angle confirmed on both locks (`~±485°–490°`, ~2.7 turns lock-to-lock):**
  - `ABS/VDC (0x7B0)` DID `0x1029` (`1.0°/bit`, `be_i16`): `481°–483°` at lock (`abs-ssm.json`, `abs-dids.log`).
  - `EPS (0x746)` DID `0x1041` (`0.1°/bit`, `be_i16`, opposite sign): `493.4°` at opposite lock (`eps-ssm.json`).
  - Validates the `450°` angle cap in the `ascent-2023` patchset (~35°–40° margin inside physical stops; StarPilot's `545°` and bravochar's `650°` exceed physical lock).
- **openpilot BSM caveat while `B2328` is unresolved:** openpilot reads `BSD_RCTA` (`0x228`) alert bits in `CarState` and does not currently decode an SRVD-disabled status bit. Before `B2328` trips, blindspot alerts work normally; once SRVD disables itself mid-drive, openpilot will see `leftBlindspot` / `rightBlindspot` as `False` (clear) rather than knowing BSM is offline.
