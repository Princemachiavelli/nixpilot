# openpilot-nix Agent Rules

## Pre-Deploy Verification (Mandatory VM & Integration Testing)

Before deploying any change to a live comma device — especially kernel, boot, systemd, RT/CPU pinning, or control-loop (`card`, `selfdrived`, `controlsd`, `fused_controlsd`, `pandad`, `camerad`) changes — **always run the corresponding VM and full-stack integration tests** in addition to unit tests:

1. **Kernel / boot / cmdline / watchdog / systemd changes**:
   - Run the aarch64 device boot VM test to catch early boot, kernel panic, watchdog, or systemd regressions before flashing `boot.img`:
     - `nix build --no-link .#legacyPackages.x86_64-linux.vms.device-tcg.example-ascent-2023-mainline-pix-sng.boot`
     - (or `.#legacyPackages.x86_64-linux.vms.os-matrix.agnos-mainline-camss-pix`)
2. **Control-loop / openpilot daemon / `process_config` / `msgq` wiring changes**:
   - Never rely solely on mocked `SubMaster` unit tests (which can hide real socket/topic mismatches such as `SelfdriveD` using `car_state_sock` rather than `sm['carState']`).
   - Run the full-stack live simulation container (`systemd-nspawn` on the demo route) and/or real-daemon integration tests so every daemon (`manager`, `fused_controlsd` / `card` + `selfdrived` + `controlsd`, `plannerd`, `radard`, `modeld`) actually starts, initializes, and exchanges real `msgq`/`cereal` messages:
     - `nix build --no-link .#legacyPackages.x86_64-linux.vms.sim.example-ascent-2023-mainline-pix-sng.cpu`
   - Run host checks covering the touched subsystem (`low-latency-controls-test`, `controlsd-mads-card-test`, `driving-stack-tier1-test`, `driving-stack-tier2-test`, `ascent-route-replay-test`, `nixpilot-ui-test`, `jetlink-nixos-check`).
3. **Never deploy untested `boot.img` or daemon-wiring changes** to a vehicle; verify the full OS closure (`os-toplevel-with-models-example-ascent-2023`) and VM/sim tests pass first.

## Live Moving-Vehicle Safety (Mandatory)

1. **Never decompress `rlog.zst` or run heavy Python/capnp log readers on a live moving comma device.** Decompressing a 300+ MB `rlog` on a 3.6 GB no-swap SDM845 triggers direct memory reclaim, Low Memory Alerts, and CAN TX stalls (Subaru EyeSight LKAS Fault). Always wait until parked or pull only tiny `qlog.zst` (~1 MB) to the desktop host for analysis.
2. **Never stop/restart `comma.service` while moving** unless `cruiseState.available == False` (Main CC OFF), `cruiseState.enabled == False`, `controlsAllowed == False`, and `cc.enabled == False` — always use `scripts/deploy-device --wait-disengaged`.
3. **Never flash new panda STM32H7 firmware while moving** — wait until parked (ignition off or parked with Main CC off).
