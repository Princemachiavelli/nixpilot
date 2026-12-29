# Zero-dependency native Rust 100 Hz control engine (`libnixpilot_controls.so`) for
# opt-in `nixpilot.lowLatency.nativeControls` (Fix 4) and Camera-CAN PLL math (Fix 3).
{
  lib,
  pkgs,
  stdenv,
  crane,
  rust-deny,
}:
let
  craneLib = crane.mkLib pkgs;
  commonArgs = {
    pname = "nixpilot-controls";
    version = "0.1.0";
    src = lib.fileset.toSource {
      root = ./.;
      fileset = lib.fileset.unions [
        ./Cargo.toml
        ./Cargo.lock
        ./src
      ];
    };
    strictDeps = true;
    cargoArtifacts = null; # no dependencies
    doCheck = stdenv.buildPlatform.canExecute stdenv.hostPlatform;
  };
in
craneLib.buildPackage (
  commonArgs
  // {
    passthru = {
      clippy = craneLib.cargoClippy (
        commonArgs // { cargoClippyExtraArgs = "--all-targets -- -D warnings"; }
      );
      deny = rust-deny craneLib commonArgs;
    };
    meta = {
      description = "Native Rust 100 Hz control engine and Camera-CAN PLL library for openpilot";
    };
  }
)
