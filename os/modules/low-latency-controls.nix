# Opt-in low-latency 100 Hz control loop & Camera-CAN phase PLL feature flags.
#
# All flags default to `false` so existing profiles preserve stock upstream scheduling/behavior.
# Enable individually or together in a NixOS specialisation (e.g. `mainline-pix-sng-e2e-ll`):
#   - `syncCarControlTx` (Fix 1): card.py waits <=6 ms for same-tick carControl before sendcan
#   - `fusedControls`    (Fix 2): fuse card + selfdrived + controlsd in one core-4 100 Hz process
#   - `cameraCanPll`     (Fix 3): phase-lock os04c10/ox03c10 VBLANK to 100 Hz CAN/carState grid
#   - `nativeControls`   (Fix 4): native Rust `libnixpilot_controls.so` 100 Hz control kernel
{
  config,
  lib,
  ...
}:
let
  cfg = config.nixpilot.lowLatency;
  npPkgs = config.nixpilot.pkgs;
in
{
  options.nixpilot.lowLatency = {
    syncCarControlTx = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Fix 1: wait up to syncTxTimeoutMs in card.py for same-tick carControl before emitting sendcan.";
    };
    syncTxTimeoutMs = lib.mkOption {
      type = lib.types.number;
      default = 6.0;
      description = "Maximum bounded wait (ms, clamped [1.0, 8.0]) in card.py for same-tick carControl.";
    };
    fusedControls = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Fix 2: run card + selfdrived + controlsd in one core-4 100 Hz process (fused_controlsd).";
    };
    cameraCanPll = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Fix 3 (legacy VBLANK): phase-lock sensor VBLANK in camerad (do NOT enable on external-FSYNC os04c10).";
    };
    pandaFsyncPll = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Fix 3b (cuatro hardware FSYNC): phase-lock STM32H7 TIM1/TIM8 FSYNC via 0xe9 (50.0..50.8 ms, ARPE-buffered).";
    };
    pllTargetLeadMs = lib.mkOption {
      type = lib.types.number;
      default = 2.5;
      description = "Target lead time (ms) for modelV2 arrival ahead of the 100 Hz carState tick.";
    };
    pllPeriodMs = lib.mkOption {
      type = lib.types.number;
      default = 10.0;
      description = "CAN/control grid period (ms) to phase-lock 20 Hz camera frames against (10.0 ms = 100 Hz).";
    };
    nativeControls = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Fix 4: accelerate 100 Hz controlsd/fused_controlsd math via native Rust libnixpilot_controls.so.";
    };
    nativeSubaruCan = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Phase 4: native zero-alloc Rust Subaru Gen2 100 Hz angle controller & 0x124/0x3C4 CAN TX fast path.";
    };
    rtMemlock = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Constant-time PoC: mlockall + glibc mallopt arena lock + stack prefault on RT daemons and nixpilot-ui.";
    };
    dmGpuPhaseLock = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Option 1: 0-latency /dev/shm futex GPU TDMA phase-lock for dmonitoringmodeld right after modeld GPU copy_outputs().";
    };
    dmGpuChunked = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Option 2 (feature flag): split dm_fused into 2 balanced GPU chunks (~7.8 ms each) gated across consecutive modeld idle windows for strict zero GPU overlap.";
    };
    goldMaxFreqKhz = lib.mkOption {
      type = lib.types.nullOr lib.types.int;
      default = null;
      description = "Optional onroad Gold cluster (policy4, CPUs 4-7) max frequency cap in kHz (QCOM_GOLD_MAX_FREQ; default null keeps stock 1689600).";
    };
  };

  config = {
    environment.systemPackages = lib.optionals (cfg.nativeControls || cfg.nativeSubaruCan) [
      npPkgs.nixpilot-controls
    ];

    nixpilot.extraEnv =
      lib.optionalAttrs cfg.syncCarControlTx {
        NIXPILOT_CARD_SYNC_TX = "1";
        NIXPILOT_CARD_SYNC_TX_TIMEOUT_MS = toString cfg.syncTxTimeoutMs;
      }
      // lib.optionalAttrs cfg.fusedControls {
        NIXPILOT_FUSED_CONTROLS = "1";
      }
      // lib.optionalAttrs cfg.cameraCanPll {
        NIXPILOT_CAM_CAN_PLL = "1";
        NIXPILOT_CAM_CAN_PLL_LEAD_MS = toString cfg.pllTargetLeadMs;
        NIXPILOT_CAM_CAN_PLL_PERIOD_MS = toString cfg.pllPeriodMs;
      }
      // lib.optionalAttrs cfg.pandaFsyncPll {
        NIXPILOT_PANDA_FSYNC_PLL = "1";
        NIXPILOT_PANDA_FSYNC_PLL_LEAD_MS = toString cfg.pllTargetLeadMs;
        NIXPILOT_PANDA_FSYNC_PLL_PERIOD_MS = toString cfg.pllPeriodMs;
      }
      // lib.optionalAttrs cfg.nativeControls {
        NIXPILOT_NATIVE_CONTROLS = "1";
        NIXPILOT_CONTROLS_LIB = "${npPkgs.nixpilot-controls}/lib/libnixpilot_controls.so";
      }
      // lib.optionalAttrs cfg.nativeSubaruCan {
        NIXPILOT_NATIVE_SUBARU_CAN = "1";
        NIXPILOT_CONTROLS_LIB = "${npPkgs.nixpilot-controls}/lib/libnixpilot_controls.so";
      }
      // lib.optionalAttrs cfg.rtMemlock {
        NIXPILOT_RT_MEMLOCK = "1";
      }
      // lib.optionalAttrs cfg.dmGpuPhaseLock {
        NIXPILOT_DM_PHASE_LOCK = "1";
      }
      // lib.optionalAttrs cfg.dmGpuChunked {
        NIXPILOT_DM_GPU_CHUNKED = "1";
      }
      // lib.optionalAttrs (cfg.goldMaxFreqKhz != null) {
        QCOM_GOLD_MAX_FREQ = toString cfg.goldMaxFreqKhz;
      };
  };
}
