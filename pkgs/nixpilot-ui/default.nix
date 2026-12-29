# Native Rust drop-in replacement for openpilot's `mici` (comma four) Python/raylib UI.
# Uses tiny-skia (NEON SIMD CPU rasterizer) + fontdue + direct Linux DRM dumb-buffer
# handoff (/tmp/drmfd.sock) + evdev multitouch + pure-Rust msgq/VisionIPC/Cap'n Proto.
#
# Built with `crane` as a 2-stage cached build:
#   1. `cargoArtifacts` (`buildDepsOnly`): compiles all crates.io dependencies AND the
#      `nixpilot-cereal` workspace crate (generated `log_capnp.rs` / `car_capnp.rs` from
#      the 4-file `capnpSchemas` input).
#   2. `nixpilot-ui` (`buildPackage`): compiles only `src/*.rs` against `cargoArtifacts`,
#      so UI source edits skip all dependency and Cap'n Proto codegen/compilation, and
#      non-schema openpilot edits never invalidate `nixpilot-ui` at all.
{
  lib,
  pkgs,
  stdenv,
  crane,
  rust-deny,
  capnproto,
  capnpSchemas ? null,
  openpilotSrc ? null,
  openpilotAssets ? null,
}:
assert capnpSchemas != null || openpilotSrc != null;
let
  craneLib = crane.mkLib pkgs;
  schemas = if capnpSchemas != null then capnpSchemas else openpilotSrc;

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./Cargo.toml
      ./Cargo.lock
      ./crates
      ./src
    ];
  };

  depsSrc = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./Cargo.toml
      ./Cargo.lock
      ./crates/nixpilot-cereal
    ];
  };

  # Preserve the real `crates/nixpilot-cereal` crate in `dummySrc` so `buildDepsOnly`
  # caches both external crates and the large generated Cap'n Proto bindings.
  dummySrc = craneLib.mkDummySrc {
    src = depsSrc;
    extraDummyScript = ''
      rm -rf $out/crates/nixpilot-cereal
      cp -r --no-preserve=mode ${depsSrc}/crates/nixpilot-cereal $out/crates/nixpilot-cereal
      chmod -R u+w $out/crates/nixpilot-cereal
      mkdir -p $out/src
      if [ ! -e $out/src/main.rs ]; then
        printf 'fn main() {}\n' > $out/src/main.rs
      fi
    '';
  };

  doCheck = stdenv.buildPlatform.canExecute stdenv.hostPlatform;
  cargoVendorDir = craneLib.vendorCargoDeps { src = depsSrc; };

  commonArgs = {
    pname = "nixpilot-ui";
    version = "0.1.0";
    strictDeps = true;
    inherit doCheck cargoVendorDir;
    nativeBuildInputs = [ capnproto ];
    env = {
      NIXPILOT_CAPNP_DIR = "${schemas}";
    };
  };

  cargoArtifacts = craneLib.buildDepsOnly (
    commonArgs
    // {
      inherit dummySrc;
    }
  );
in
craneLib.buildPackage (
  commonArgs
  // {
    inherit src cargoArtifacts;
    preCheck = lib.optionalString doCheck ''
      export NIXPILOT_UI_ASSETS="${
        if openpilotAssets != null then
          openpilotAssets
        else if openpilotSrc != null then
          "${openpilotSrc}/openpilot/selfdrive/assets"
        else
          ""
      }"
    '';
    postInstall = lib.optionalString (openpilotAssets != null) ''
      mkdir -p $out/share/nixpilot-ui
      ln -s ${openpilotAssets} $out/share/nixpilot-ui/assets
    '';
    passthru = {
      inherit cargoArtifacts;
      clippy = craneLib.cargoClippy (
        commonArgs
        // {
          inherit src cargoArtifacts;
          cargoClippyExtraArgs = "--workspace --all-targets -- -D warnings";
        }
      );
      deny = rust-deny craneLib (commonArgs // { inherit src; });
    };
    meta = {
      description = "Native Rust drop-in replacement for openpilot mici UI on comma four";
      mainProgram = "nixpilot-ui";
    };
  }
)
