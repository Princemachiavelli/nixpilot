# Example personal comma four configuration for a 2023 Subaru Ascent (Global Gen2).
#
# Demonstrates how personal regional settings (offline Southern California OSM tiles),
# brand utilities (subarulink), private remote QCOM build infrastructure (oci-hub + R2 cache),
# custom boot splash, Tailscale, and multi-profile NixOS specialisations compose cleanly on top
# of nixpilot's generic modules without leaking personal constants into core defaults.
_:
let
  baseNixosModule =
    { config, ... }:
    {
      nixpilot = {
        splashImage = ./duckpilot-splash.png;
        tailscale.enable = true;
        driverCameraIrMaxPercent = 15;

        mapd = {
          enable = true;
          region = "southern-california";
        };

        # Calibrated from live 1344x760 comma four cabin frame (center mount, 5cm below EyeSight)
        vasm = {
          frameWidth = 1344;
          frameHeight = 760;
          leftPolygon = [
            [
              108
              472
            ]
            [
              104
              412
            ]
            [
              152
              345
            ]
            [
              218
              278
            ]
            [
              305
              236
            ]
            [
              402
              224
            ]
            [
              370
              372
            ]
            [
              242
              424
            ]
          ];
          rightPolygon = [
            [
              964
              234
            ]
            [
              1060
              244
            ]
            [
              1148
              290
            ]
            [
              1214
              358
            ]
            [
              1252
              426
            ]
            [
              1234
              470
            ]
            [
              1135
              428
            ]
            [
              1004
              384
            ]
          ];
        };

        qcomBuilder = {
          enable = true;
          hub = "https://oci-hub:7437";
          auth = "mtls";
          extraSubstituters = [
            "http://oci-hub:5751"
            "https://cache.mentalmolo.ch"
          ];
          extraTrustedPublicKeys = [
            "cache.mentalmolo.ch-1:xAtzb8lXueKiuSvI06tV83SYrSW9PMcAyLWn+KtAJU8="
          ];
        };
      };

      environment.systemPackages = [ config.nixpilot.pkgs.subarulink ];
    };
in
{
  inherit baseNixosModule;

  # Personal NixOS device module applied to the multi-profile `example-ascent-2023` closure.
  mkNixosModule =
    {
      stacks,
      withModels ? false,
    }:
    let
      opOf =
        s:
        if withModels then (s.openpilot-device-with-models or s.openpilot-device) else s.openpilot-device;
    in
    {
      imports = [ baseNixosModule ];

      nixpilot = {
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
              openpilot = opOf stacks.example-ascent-2023-mainline-pix-sng;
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
              jetlinkMode = "ios";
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
                dmGpuChunked = false;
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
    };

  # Personal fork owner for the example-ascent-2023* deploy apps
  fork = "Princemachiavelli";
}
