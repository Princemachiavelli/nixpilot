# Example comma four configuration for the `nixpilot` patchset, without personal settings. The checks and VM
# tests use it too (extraModulesFor in flake/pkgs.nix).
#
# In your own flake, give a module like this one to `nixpilot.lib.mkCommaSystem`, with your SSH keys, splash
# image, map region and binary caches.
_: {
  nixpilot = {
    uefiBoot.enable = true;
    # U-Boot shows the splash until magic starts (DISPLAY.md)
    uefiBoot.splash = true;
    driverCameraIrMaxPercent = 15;
    experimentalLongitudinal = false;
    earlyE2e = false;

    # Mainline-only NixOS closure on Linux 7.3 `agnos-mainline` + CAMSS PIX (no legacy AGNOS 4.9):
    # Short names fit cleanly on the comma four's 536x240 profile carousel:
    # - `e2e-rt`: default active spec — Phases 1-4 constant-time stack (Rust controls + Rust Subaru CAN TX,
    #   mlockall/mallopt, 4 Hz DM, 2.48 GHz Gold cap, cameraCanPll=false, Bluefy BLE + Model Debug HUD)
    # - `e2e-rust`: backup #1 — Fixes 1-4 Rust controlsd + fused (Python CarController, cameraCanPll=false)
    # - `e2e-stock`: backup #2 — stock Python openpilot controls baseline
    profiles =
      let
        sngE2eBase = {
          kernel = "agnos-mainline";
          camera = "camss-pix";
          experimentalLongitudinal = false;
          navigationEnabled = true;
          earlyE2e = true;
          navBridge = true;
          navBridgeBle = true;
          wifiAp = false;
          blendful = true;
          vasm = true;
          visionSigns = true;
          jetlink = true;
          jetlinkMode = "wifi";
        };
      in
      {
        e2e-rt = sngE2eBase // {
          lowLatency = {
            syncCarControlTx = true;
            fusedControls = true;
            # Disabled on comma four os04c10: external 20 Hz (50.0 ms) FSYNC makes VBLANK phase-shifting
            # impossible; any VTS > 2360 (>50.0 ms) misses every other FSYNC edge and drops all 3 cameras to 10 FPS.
            cameraCanPll = false;
            # Method 2: phase-lock comma four panda STM32H7 TIM1/TIM8 FSYNC via shadow-buffered 0xe9 (50.0..50.6 ms).
            pandaFsyncPll = true;
            nativeControls = true;
            nativeSubaruCan = true;
            rtMemlock = true;
            # Option 1: 0-latency /dev/shm futex TDMA phase-lock right after modeld copy_outputs() (~21 ms idle window vs 15.8 ms dm_fused).
            dmGpuPhaseLock = true;
            # Option 2 (opt-in feature flag): split dm_fused into 2 balanced ~7.8 ms GPU chunks across consecutive modeld idle windows.
            dmGpuChunked = true;
            # Raise onroad Gold cluster (CPUs 4-7) cap from 1.69 GHz -> 2.48 GHz (+47% CPU clock for
            # fused_controlsd Core 4, nixpilot-ui Core 5, camerad/plannerd Core 6, modeld Core 7).
            goldMaxFreqKhz = 2476800;
          };
        };
        e2e-rust = sngE2eBase // {
          lowLatency = {
            syncCarControlTx = true;
            fusedControls = true;
            cameraCanPll = false;
            nativeControls = true;
            nativeSubaruCan = false;
            rtMemlock = false;
            dmGpuPhaseLock = false;
          };
        };
        e2e-stock = sngE2eBase;
      };
  };
}
