# Native Rust drop-in replacement for openpilot's `mici` (comma four) Python/raylib UI.
# Uses tiny-skia (NEON SIMD CPU rasterizer) + fontdue + direct Linux DRM dumb-buffer
# handoff (/tmp/drmfd.sock) + evdev multitouch + pure-Rust msgq/VisionIPC/Cap'n Proto.
{
  lib,
  rustPlatform,
  capnproto,
  openpilotSrc,
  openpilotAssets ? null,
}:
rustPlatform.buildRustPackage {
  pname = "nixpilot-ui";
  version = "0.1.0";
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./Cargo.toml
      ./Cargo.lock
      ./build.rs
      ./src
    ];
  };
  cargoLock.lockFile = ./Cargo.lock;
  nativeBuildInputs = [ capnproto ];
  env = {
    NIXPILOT_OPENPILOT_SRC = "${openpilotSrc}";
  };
  preCheck = ''
    export NIXPILOT_UI_ASSETS="${
      if openpilotAssets != null then openpilotAssets else "${openpilotSrc}/openpilot/selfdrive/assets"
    }"
  '';
  postInstall = lib.optionalString (openpilotAssets != null) ''
    mkdir -p $out/share/nixpilot-ui
    ln -s ${openpilotAssets} $out/share/nixpilot-ui/assets
  '';
  meta = {
    description = "Native Rust drop-in replacement for openpilot mici UI on comma four";
    mainProgram = "nixpilot-ui";
  };
}
