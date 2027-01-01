# openpilot-nix Agent Rules

## Pre-Deploy Verification (Mandatory VM & Integration Testing)

Before deploying any change to a live comma device — especially kernel, boot, systemd, RT/CPU pinning, or control-loop (`card`, `selfdrived`, `controlsd`, `fused_controlsd`, `pandad`, `camerad`) changes — **always run the corresponding VM and full-stack integration tests** in addition to unit tests:

1. **Kernel / boot / cmdline / watchdog / systemd changes**:
   - Run the aarch64 device boot VM test to catch early boot, kernel panic, watchdog, or systemd regressions before flashing `boot.img`:
     - `nix build --no-link .#legacyPackages.x86_64-linux.vms.device-tcg.nixpilot.boot`
     - (or `.#legacyPackages.x86_64-linux.vms.os-matrix.agnos-mainline-camss-pix`)
2. **Control-loop / openpilot daemon / `process_config` / `msgq` wiring changes**:
   - Never rely solely on mocked `SubMaster` unit tests (which can hide real socket/topic mismatches such as `SelfdriveD` using `car_state_sock` rather than `sm['carState']`).
   - Run the full-stack live simulation container (`systemd-nspawn` on the demo route) and/or real-daemon integration tests so every daemon (`manager`, `fused_controlsd` / `card` + `selfdrived` + `controlsd`, `plannerd`, `radard`, `modeld`) actually starts, initializes, and exchanges real `msgq`/`cereal` messages:
     - `nix build --no-link .#legacyPackages.x86_64-linux.vms.sim.nixpilot.cpu`
   - Run host checks covering the touched subsystem (`low-latency-controls-test`, `controlsd-mads-card-test`, `driving-stack-tier1-test`, `driving-stack-tier2-test`, `ascent-route-replay-test`, `nixpilot-ui-test`, `jetlink-nixos-check`).
3. **Never deploy untested `boot.img` or daemon-wiring changes** to a vehicle; verify the full OS closure (`os-toplevel-with-models-nixpilot`) and VM/sim tests pass first.

## Live Moving-Vehicle Safety (Mandatory)

1. **Never decompress `rlog.zst` or run heavy Python/capnp log readers on a live moving comma device.** Decompressing a 300+ MB `rlog` on a 3.6 GB no-swap SDM845 triggers direct memory reclaim, Low Memory Alerts, and CAN TX stalls (Subaru EyeSight LKAS Fault). Copy the compressed files to the desktop host and analyze them there: `nix run .#drive-analyze -- pull` works at any time, also while driving (low priority, limited rate).
2. **Never stop/restart `comma.service` directly while driving.** Use `nixpilot-switch` (or `scripts/deploy-device`, `nixos-rebuild switch`): `nixpilot-disengaged.service` waits until Main CC is off, openpilot is off, and `controlsAllowed == False`, and `nixpilot-updating.target` keeps openpilot stopped. This is permitted while driving. `NIXOS_NO_CHECK=1` skips the wait: only in Park.
   - After a change to `os/modules/live-switch.nix` or `os/modules/scripts/live-switch.py`, run `nix build --no-link .#legacyPackages.x86_64-linux.vms.os-matrix.nixos-live-switch`. After a change to `os/modules/boot-health.nix` or `uefi-boot.nix`, run `...vms.os-matrix.uefi-boot`.
3. **Never flash new panda STM32H7 firmware while moving** — wait until parked (ignition off or parked with Main CC off).
