# Options that need a change in the openpilot source. Each patchset declares what its source has
# (`provides` in patchsets/default.nix). An option without its source change fails here at evaluation. Without
# this check, the option does nothing on the device, or the service does not start.
{ config, lib, ... }:
let
  cfg = config.nixpilot;
  ll = cfg.lowLatency;
  has = c: cfg.openpilotProvides == null || lib.elem c cfg.openpilotProvides;
  requires = capability: option: enabled: {
    assertion = enabled -> has capability;
    message = "${option} needs an openpilot source with \"${capability}\". This one has: ${
      lib.concatStringsSep ", " (
        if cfg.openpilotProvides == [ ] then [ "none" ] else cfg.openpilotProvides
      )
    }. See `provides` in patchsets/default.nix.";
  };
in
{
  options.nixpilot.openpilotProvides = lib.mkOption {
    type = lib.types.nullOr (
      lib.types.listOf (
        lib.types.enum [
          "agnos-mainline"
          "blendful"
          "driver-ir-cap"
          "early-e2e"
          "external-ui"
          "jetlink"
          "low-latency-controls"
          "sd-notify"
          "vamos"
        ]
      )
    );
    default = null;
    description = "Features of the openpilot source that OS modules need (null: not known, no checks).";
  };

  options.nixpilot.allowUnsupportedKernel = lib.mkOption {
    type = lib.types.bool;
    default = false;
    description = "Permit a mainline kernel that the openpilot source does not support. Only for tests of the OS: openpilot has no camera and cannot drive.";
  };

  config.assertions = [
    # The camera, encoder, GPU and hardware code of openpilot is different for each mainline kernel. Without this
    # check, a source for AGNOS 4.9 evaluates on `agnos-mainline` with camera "none".
    (requires cfg.kernel "nixpilot.kernel = \"${cfg.kernel}\"" (
      cfg.kernel != "agnos" && !cfg.allowUnsupportedKernel
    ))
    (requires "external-ui" "nixpilot.rustUi.enable" cfg.rustUi.enable)
    (requires "sd-notify" "nixpilot.commaNotify" cfg.commaNotify)
    (requires "blendful" "nixpilot.blendful" (cfg.blendful.enable || cfg.blendful.cameraOffset != 0.0))
    (requires "early-e2e" "nixpilot.earlyE2e" (cfg.earlyE2e == true))
    (requires "driver-ir-cap" "nixpilot.driverCameraIrMaxPercent" (
      cfg.driverCameraIrMaxPercent != null
    ))
    (requires "jetlink" "nixpilot.jetlink.enable" cfg.jetlink.enable)
    (requires "low-latency-controls" "nixpilot.lowLatency" (
      ll.syncCarControlTx
      || ll.fusedControls
      || ll.cameraCanPll
      || ll.pandaFsyncPll
      || ll.nativeControls
      || ll.nativeSubaruCan
      || ll.rtMemlock
      || ll.dmGpuPhaseLock
      || ll.dmGpuChunked
    ))
  ];
}
