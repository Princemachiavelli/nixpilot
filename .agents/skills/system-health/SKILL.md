---
name: system-health
description: >-
  Check current system health status across the nixpilot stack: live comma device (Native NixOS or
  stock AGNOS), OBD-C USB-C harness / CAN buses, Jetson Orin NX Jetlink companion, and local host.
  Use this skill when the user asks for system status, device health, live telemetry, modem/Tailscale
  connectivity, systemd failures, RT/IRQ health, boot rollback status, or pre-deploy safety checks.
---

# System Health Check

Runbook for inspecting the live health of a comma device (`mici` / `tizi`), its OBD-C harness and CAN buses, an optional Jetson Orin NX companion (`jetlink-server`), and the local NixOS workstation.

## Quick Commands

- **Comma device full health check (read-only cereal telemetry, systemd, LTE/CDC-ECM, Tailscale, memory/PSI, bootctl, verdict):**

  ```bash
  scripts/device-health-check comma@<ip> 5
  # Include RT scheduler / spi0 priority / major page-fault audit and boot journal warning counts:
  scripts/device-health-check --host comma@<ip> --duration 5 --rt --journal-warn
  # Machine-readable JSON output (with --strict for non-zero exit on FAIL):
  scripts/device-health-check --host comma@<ip> --json --strict
  ```

- **Unified multi-target system health check (comma + optional harness + Jetson Orin NX + local host):**

  ```bash
  # Check comma device + OBD-C harness + Jetson Orin NX companion + local workstation
  scripts/system-health-check --comma comma@<ip> --harness --orin jhoffer@<orin-ip> --host

  # Check local workstation only (Nix daemon, disk, Tailscale, repo status)
  scripts/system-health-check --host

  # Combined JSON output across targets
  scripts/system-health-check --comma comma@<ip> --orin jhoffer@<orin-ip> --json
  ```

- **Focused read-only hardware diagnostics (when triaging specific subsystems):**
  - **OBD-C USB-C harness, SBU1/SBU2 voltage & live CAN frames/sec by bus:**
    `ssh comma@<ip> bash -s < scripts/check-comma-harness`
  - **Standardized 30 s camera & model benchmark (Markdown table row):**
    `scripts/device-camera-bench comma@<ip> 30`

## What to Check & How to Interpret Verdicts

Every health check ends with a deterministic verdict (`PASS`, `WARN`, or `FAIL`). Always verify these core invariants:

### 1. Live Moving-Vehicle Safety Gate (Check First)

`scripts/device-health-check` prints a `LIVE MOVING-VEHICLE SAFETY` line derived from `deviceState.started`, `carState.vEgo`, `carState.cruiseState`, `carControl.enabled`, and `pandaStates[0].controlsAllowed`:

- **`MOVING` (`vEgo >= 0.1 m/s`)**: Do **not** decompress `rlog.zst` on the device (`drive-analyze pull` is permitted) and do **not** flash Panda STM32H7 firmware.
- **`MOVING | ENGAGED/ARMED`**: Do **not** stop or restart `comma.service`; use `scripts/deploy-device --wait-disengaged` for any switch.

### 2. Comma Device Health Thresholds

- **Systemd & Boot Rollback:** Expect `0` failed units and confirmed boot status (`nixpilot-bootctl status`). If a cross-kernel trial is still unconfirmed, confirm only after verifying boot/camera/CAN health (`sudo nixpilot-bootctl confirm`).
- **Disk & Memory (3.6 GB no-swap SDM845):** Warn at `>= 85%` disk used or `< 550 MB` available RAM; fail at `>= 95%` disk used or `< 300 MB` available RAM. Watch `/proc/pressure/memory` (PSI) for memory reclaim stalls.
- **Network / LTE / Tailscale:** Mainline `agnos-mainline` uses Quectel CDC-ECM (`cdc_ether` + `systemd-networkd` DHCP, no `pppd`); legacy AGNOS uses `ppp0`. Verify default route, `/dev/shm/modem`, and `tailscale` `Running` / `online=True`.
- **Real-Time & `spi0` Hierarchy (`--rt`):** Confirm `spi0` runs at `FF >= 55` (NOT `FF 1`, which causes Panda SPI priority inversion behind `FF 50` peripheral IRQs) and RT daemons (`pandad`, `fused_controlsd`, `modeld`, `camerad`, `nixpilot-ui`) have zero/minimal `majflt`.
- **Cameras, Models & Panda/CAN:**
  - When onroad: all 3 cameras near `20 Hz` with `drops=0`, `modelV2` near `20 Hz` with `max_ms < 45 ms`.
  - Panda: `faultStatus=none`, `faults=[]`, `txBlocked=0`, `rxInvalid=0`, `spiErr=0`, CAN0/1/2 `busOff=False` and `errorPassive=False`.
  - Car state: `canValid=True`, `canTimeout=False`, `steerFaultPerm=False`, `steerFaultTemp=False`.
- **Benign Mainline Kernel/Journal Warnings:** Cross-check any priority `<= 4` boot messages against [`ERRORS.md`](../../../ERRORS.md) before flagging known benign hardware warnings (e.g., `ITS: No ITS available`, `cdsprpcd.farf`, `no longer affine to cpu5` while offroad).

### 3. Jetson Orin NX Companion (`--orin`)

- `0` failed systemd units, rootfs `< 85%`, adequate free RAM (`> 512 MB`), temperatures `< 85 C`.
- `jetlink-server.service=active`, TCP `:5599` listening, TensorRT `.plan` engine(s) cached, and `17000000.gpu` devfreq governor/clock healthy.
- Wireless AP / Bluetooth / `waydroid-container.service` / Tailscale and USB link to comma4 present when connected.

## Reporting Format

Summarize health status concisely with:

1. Overall verdict (`PASS` / `WARN` / `FAIL`) per checked target (`comma`, `orin`, `host`).
2. Live safety gate state (`PARKED/OFFROAD` vs `MOVING`, `DISENGAGED` vs `ENGAGED`).
3. Key live numbers (kernel/version, disk/RAM, camera Hz/drops, `modelV2` ms, Panda/CAN status, network/Tailscale, Orin `jetlink-server` if checked).
4. Any `FAIL` / `WARN` items and concrete next steps.
