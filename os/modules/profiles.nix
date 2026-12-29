# Declarative multi-profile NixOS specialisations builder for comma devices.
#
# Each entry in `nixpilot.profiles.<name>` compiles into a NixOS `specialisation.<name>`
# bundled inside one immutable closure, switchable via `sudo nixpilot-profile <name> [--boot]`
# or the on-device `nixos-profiles-ui` menu.
{
  config,
  lib,
  ...
}:
let
  inherit (lib) mkOption types;
  cfg = config.nixpilot.profiles;
in
{
  options.nixpilot.profiles = mkOption {
    default = { };
    description = "Declarative switchable NixOS driving profiles (generated as NixOS specialisations).";
    type = types.attrsOf (
      types.submodule {
        options = {
          openpilot = mkOption {
            type = types.nullOr types.package;
            default = null;
            description = "Optional openpilot package override for this profile.";
          };
          kernel = mkOption {
            type = types.nullOr (
              types.enum [
                "agnos"
                "vamos"
                "agnos-mainline"
              ]
            );
            default = null;
            description = "Optional kernel override for this profile (a switch to a different kernel type needs a reboot).";
          };
          camera = mkOption {
            type = types.nullOr (
              types.enum [
                "none"
                "spectra"
                "camss"
                "camss-pix"
              ]
            );
            default = null;
            description = "Optional camera driver override matching `kernel`.";
          };
          experimentalLongitudinal = mkOption {
            type = types.nullOr types.bool;
            default = null;
            description = "Override AlphaLongitudinalEnabled for this profile.";
          };
          navigationEnabled = mkOption {
            type = types.nullOr types.bool;
            default = null;
            description = "Override NavigationEnabled for this profile.";
          };
          earlyE2e = mkOption {
            type = types.nullOr types.bool;
            default = null;
            description = "Override EarlyE2ENavEnabled for this profile.";
          };
          blendful = mkOption {
            type = types.nullOr types.bool;
            default = null;
            description = "Enable or disable nixpilot.blendful in this profile.";
          };
          navBridge = mkOption {
            type = types.nullOr types.bool;
            default = null;
            description = "Enable or disable nixpilot.navBridge in this profile.";
          };
          navBridgeBle = mkOption {
            type = types.nullOr types.bool;
            default = null;
            description = "Enable or disable nixpilot.navBridge.bluetooth (BLE GATT for Bluefy offline HUD) in this profile.";
          };
          wifiAp = mkOption {
            type = types.nullOr types.bool;
            default = null;
            description = "Enable or disable nixpilot.wifiAp in this profile.";
          };
          dsp = mkOption {
            type = types.nullOr types.bool;
            default = null;
            description = "Enable or disable nixpilot.dsp in this profile.";
          };
          vasm = mkOption {
            type = types.nullOr types.bool;
            default = null;
            description = "Enable or disable nixpilot.vasm (DSP blind-spot monitor) in this profile.";
          };
          visionSigns = mkOption {
            type = types.nullOr types.bool;
            default = null;
            description = "Enable or disable nixpilot.visionSigns (DSP speed-limit & STOP sign detection) in this profile.";
          };
          jetlink = mkOption {
            type = types.nullOr types.bool;
            default = null;
            description = "Enable or disable nixpilot.jetlink (external big-model inference over USB-C / iOS) in this profile.";
          };
          jetlinkMode = mkOption {
            type = types.nullOr (
              types.enum [
                "off"
                "usb"
                "ios"
                "wifi"
              ]
            );
            default = null;
            description = "Override nixpilot.jetlink.mode (off, usb, ios, wifi) for this profile.";
          };
          rustUi = mkOption {
            type = types.nullOr types.bool;
            default = null;
            description = "Override nixpilot.rustUi.enable for this profile.";
          };
          lowLatency = mkOption {
            type = types.submodule {
              options = {
                syncCarControlTx = mkOption {
                  type = types.nullOr types.bool;
                  default = null;
                  description = "Fix 1: same-tick carControl wait in card.py before sendcan.";
                };
                fusedControls = mkOption {
                  type = types.nullOr types.bool;
                  default = null;
                  description = "Fix 2: single-process fused card+selfdrived+controlsd loop.";
                };
                cameraCanPll = mkOption {
                  type = types.nullOr types.bool;
                  default = null;
                  description = "Fix 3 (legacy VBLANK): phase-lock camera VBLANK to 100 Hz CAN/carState grid.";
                };
                pandaFsyncPll = mkOption {
                  type = types.nullOr types.bool;
                  default = null;
                  description = "Fix 3b: phase-lock comma four STM32H7 TIM1/TIM8 FSYNC via 0xe9 (50.0..50.8 ms, ARPE-buffered).";
                };
                nativeControls = mkOption {
                  type = types.nullOr types.bool;
                  default = null;
                  description = "Fix 4: native Rust libnixpilot_controls.so 100 Hz control kernel.";
                };
                nativeSubaruCan = mkOption {
                  type = types.nullOr types.bool;
                  default = null;
                  description = "Phase 4: native zero-alloc Rust Subaru Gen2 100 Hz angle CAN TX fast path.";
                };
                rtMemlock = mkOption {
                  type = types.nullOr types.bool;
                  default = null;
                  description = "Constant-time PoC: mlockall + glibc mallopt arena lock + stack prefault.";
                };
                dmGpuPhaseLock = mkOption {
                  type = types.nullOr types.bool;
                  default = null;
                  description = "Option 1: 0-latency /dev/shm futex GPU TDMA phase-lock for dmonitoringmodeld right after modeld GPU completion.";
                };
                dmGpuChunked = mkOption {
                  type = types.nullOr types.bool;
                  default = null;
                  description = "Option 2 (feature flag): 2-chunk GPU TDMA dmonitoringmodeld (~7.8 ms per chunk) for strict zero GPU overlap.";
                };
                goldMaxFreqKhz = mkOption {
                  type = types.nullOr types.int;
                  default = null;
                  description = "Onroad Gold cluster (policy4) max CPU frequency cap in kHz (QCOM_GOLD_MAX_FREQ).";
                };
              };
            };
            default = { };
            description = "Opt-in low-latency control loop & camera-CAN PLL feature flags for this profile.";
          };
          extraConfig = mkOption {
            type = types.attrs;
            default = { };
            description = "Arbitrary extra NixOS configuration merged into this specialisation.";
          };
        };
      }
    );
  };

  config = lib.mkIf (cfg != { }) {
    specialisation = lib.mapAttrs (name: p: {
      configuration = lib.mkMerge [
        {
          nixpilot = {
            profile = lib.mkForce name;
            isSpecialisation = lib.mkForce true;
          }
          // lib.optionalAttrs (p.openpilot != null) { openpilot = lib.mkForce p.openpilot; }
          // lib.optionalAttrs (p.kernel != null) { kernel = lib.mkForce p.kernel; }
          // lib.optionalAttrs (p.camera != null) { camera = lib.mkForce p.camera; }
          // lib.optionalAttrs (p.experimentalLongitudinal != null) {
            experimentalLongitudinal = lib.mkForce p.experimentalLongitudinal;
          }
          // lib.optionalAttrs (p.navigationEnabled != null) {
            navigationEnabled = lib.mkForce p.navigationEnabled;
          }
          // lib.optionalAttrs (p.earlyE2e != null) { earlyE2e = lib.mkForce p.earlyE2e; }
          // lib.optionalAttrs (p.blendful != null) { blendful.enable = lib.mkForce p.blendful; }
          // lib.optionalAttrs (p.navBridge != null || p.navBridgeBle != null) {
            navBridge =
              lib.optionalAttrs (p.navBridge != null) { enable = lib.mkForce p.navBridge; }
              // lib.optionalAttrs (p.navBridgeBle != null) {
                bluetooth.enable = lib.mkForce p.navBridgeBle;
              };
          }
          // lib.optionalAttrs (p.wifiAp != null) { wifiAp.enable = lib.mkForce p.wifiAp; }
          // lib.optionalAttrs (p.dsp != null) { dsp.enable = lib.mkForce p.dsp; }
          // lib.optionalAttrs (p.vasm != null) { vasm.enable = lib.mkForce p.vasm; }
          // lib.optionalAttrs (p.visionSigns != null) { visionSigns.enable = lib.mkForce p.visionSigns; }
          // lib.optionalAttrs (p.jetlink != null || p.jetlinkMode != null) {
            jetlink =
              lib.optionalAttrs (p.jetlink != null) { enable = lib.mkForce p.jetlink; }
              // lib.optionalAttrs (p.jetlinkMode != null) { mode = lib.mkForce p.jetlinkMode; };
          }
          // lib.optionalAttrs (p.rustUi != null) { rustUi.enable = lib.mkForce p.rustUi; }
          //
            lib.optionalAttrs
              (
                p.lowLatency.syncCarControlTx != null
                || p.lowLatency.fusedControls != null
                || p.lowLatency.cameraCanPll != null
                || p.lowLatency.pandaFsyncPll != null
                || p.lowLatency.nativeControls != null
                || p.lowLatency.nativeSubaruCan != null
                || p.lowLatency.rtMemlock != null
                || p.lowLatency.dmGpuPhaseLock != null
                || p.lowLatency.dmGpuChunked != null
                || p.lowLatency.goldMaxFreqKhz != null
              )
              {
                lowLatency =
                  lib.optionalAttrs (p.lowLatency.syncCarControlTx != null) {
                    syncCarControlTx = lib.mkForce p.lowLatency.syncCarControlTx;
                  }
                  // lib.optionalAttrs (p.lowLatency.fusedControls != null) {
                    fusedControls = lib.mkForce p.lowLatency.fusedControls;
                  }
                  // lib.optionalAttrs (p.lowLatency.cameraCanPll != null) {
                    cameraCanPll = lib.mkForce p.lowLatency.cameraCanPll;
                  }
                  // lib.optionalAttrs (p.lowLatency.pandaFsyncPll != null) {
                    pandaFsyncPll = lib.mkForce p.lowLatency.pandaFsyncPll;
                  }
                  // lib.optionalAttrs (p.lowLatency.nativeControls != null) {
                    nativeControls = lib.mkForce p.lowLatency.nativeControls;
                  }
                  // lib.optionalAttrs (p.lowLatency.nativeSubaruCan != null) {
                    nativeSubaruCan = lib.mkForce p.lowLatency.nativeSubaruCan;
                  }
                  // lib.optionalAttrs (p.lowLatency.rtMemlock != null) {
                    rtMemlock = lib.mkForce p.lowLatency.rtMemlock;
                  }
                  // lib.optionalAttrs (p.lowLatency.dmGpuPhaseLock != null) {
                    dmGpuPhaseLock = lib.mkForce p.lowLatency.dmGpuPhaseLock;
                  }
                  // lib.optionalAttrs (p.lowLatency.dmGpuChunked != null) {
                    dmGpuChunked = lib.mkForce p.lowLatency.dmGpuChunked;
                  }
                  // lib.optionalAttrs (p.lowLatency.goldMaxFreqKhz != null) {
                    goldMaxFreqKhz = lib.mkForce p.lowLatency.goldMaxFreqKhz;
                  };
              };
        }
        p.extraConfig
      ];
    }) cfg;
  };
}
