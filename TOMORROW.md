# Tomorrow's Test Plan — 2023 Subaru Ascent (comma four, Native NixOS)

**Live device state (`comma@192.168.4.26` / `comma@100.102.238.81`):**

- **Slot `_a` (active):** Native NixOS 27.05 at commit `7a60ea3` (`profile=base`, `/sbin/init` -> `base`)
- **Slot `_b` (untouched fallback):** Stock AGNOS + `scons` at `/data/openpilot`
- **Unified closure size:** `3.9 GiB` (down from `5.7 GiB` via `opendbc` + `panda-fw` thin overlays in `9f303c8`)
- **Root disk:** `/dev/root` `7.5G / 12G` (`3.4G` free; ~2.5 GB of old pre-overlay store paths can be pruned later)
- **Wi-Fi profiles saved:** Garage Wi-Fi + iPhone Personal Hotspot (auto-connects while driving)
- **All 3 specialisations live-verified (`base` → `sng` → `long` → `base`):** ~6.7–7.0s per switch, auto-flashes matching STM32H7 panda firmware over SPI, `mapd.service` + `comma.service` + `ui.ui` + `pandad` all healthy.

---

## How to Switch Profiles on the Comma Four

- **Touchscreen UI:** Open **Settings** → **NixOS Profiles** (first card in the carousel, offroad-only, slide-to-confirm; red slider warning on `long`). Home screen 2nd line shows `nix:<profile> (7a60ea3)`.
- **CLI over SSH:**

  ```bash
  nixpilot-profile list
  sudo nixpilot-profile <base|sng|long> [--boot]
  ```

---

## Test 1 — `base` + Offline `mapd` (SoCal OSM)

- **Profile:** `base` (`AlphaLongitudinalEnabled=0`, stock EyeSight ACC + AEB/RAB, elkoled angle LKAS)
- **What to check:**
  1. Home screen shows `nix:base (7a60ea3)` and Settings → **NixOS Profiles** card opens and lists `base`, `sng`, `long`.
  2. Once GPS locks on road, HUD displays the **MUTCD speed-limit sign** and **road name** from offline Southern California OSM tiles (`mapd.service`, zero internet required).
  3. Confirm zero HUD red flashes and normal angle-steering engagement.

---

## Test 2 — `sng` (Subaru Gen2 Stop-and-Go Auto-Resume)

- **Switch while parked:** Settings → **NixOS Profiles** → `sng` (takes ~7s, flashes `DEV-2ac5253d-66b40028-ascent-2023-sng-DEBUG`).
- **Profile:** `sng` (`AlphaLongitudinalEnabled=0`, **keeps stock EyeSight ACC + AEB/RAB**).
- **What to check:**
  1. Come to a full stop behind a lead car until EyeSight enters `HOLD`.
  2. When the lead car pulls away, verify openpilot automatically sends the bus-2 `0x040` throttle tap to EyeSight and resumes cleanly without touching the pedal or RES button.
  3. Verify tapping the brake or gas immediately suppresses SNG and behaves normally.
  4. Verify no EyeSight faults or warnings on the dash.

---

## Test 3 — `long` (Full Openpilot Longitudinal + `0x22A` Auto High Beam)

> **IMPORTANT — TEST PARKED FIRST BEFORE DRIVING!**
> On the 2023 Ascent, `0x240` (`CruiseControl`) stays `0x00` and steering-wheel cruise buttons go directly into EyeSight, so `long` polls them via UDS DID `0x1130` (`0x787` → `0x78F`). Verify dash behavior and button responses while parked first!

- **Switch while parked:** Settings → **NixOS Profiles** → `long` (takes ~7s, flashes `DEV-2ac5253d-66b40028-ascent-2023-long-DEBUG`, sets `AlphaLongitudinalEnabled=1` and clears stale `CarParamsPersistent`).
- **Step 3a — Parked ignition-ON check (stay in Park, foot on brake):**
  1. Start engine (stay in **P**). Confirm `openpilot` boots cleanly onroad and note any dash indicators (expected: EyeSight disabled indicator while `DISABLE_EYESIGHT` is active; confirm no unexpected powertrain/ABS/EPB faults).
  2. Press each steering-wheel cruise button (`MAIN/CRUISE`, `SET/-`, `RES/+`, `CANCEL`, follow distance) slowly (~1s apart) so `0x78F` UDS DID `0x1130` responses are captured cleanly in the rlog.
  3. Shut off engine and pull the rlog over SSH to verify `0x78F` button decoding + `CarParams.openpilotLongitudinalControl == True` before road driving!
- **Step 3b — Low-speed road test (only after Step 3a checks out):**
  1. Test low-speed (<20 mph) engagement, smooth stopping, stop-and-go hold & resume, and `mapd` speed-limit / curve-speed capping in `longitudinal_planner.py`.
  2. At night (or in dark garage/road >22 mph with no lead), verify `0x22A` Auto High Beam (`0x3C` high-beam request vs `0x0C` standby).
- **Switch back when done:** Settings → **NixOS Profiles** → `base` (with `--boot` if switching via CLI) so next boot defaults back to `base`.

---

## Quick Post-Drive Analysis & Cleanup Reminders

- Pull & inspect new drive logs on `comma@192.168.4.26` (or `comma@100.102.238.81`) from `/data/media/0/realdata/` (every rlog `initData` now records `/BUILD` + exact Nix store paths in `git_src_commit`).
- Optional disk cleanup once happy with `7a60ea3`: prune ~2.5 GB of old pre-overlay `/nix/store` paths on `/dev/root` (keeping active `7a60ea3` closure intact).
- Future follow-ups:
  - Test `0x78F` UDS DID `0x1130` button bitmask on 2023 Ascent (adjust `carstate.py` if byte/bit offsets differ from older Gen2).
  - Add network/Wi-Fi/Tailscale + Nix generation status indicator on the main HUD/settings bar.
  - Stop sign / red light detection feature module on top of `long`.
