# Zero-dependency native Rust 100 Hz control engine (`libnixpilot_controls.so`) for
# opt-in `nixpilot.lowLatency.nativeControls` (Fix 4) and Camera-CAN PLL math (Fix 3).
{
  stdenv,
  rustc,
}:
let
  doCheck = stdenv.buildPlatform.canExecute stdenv.hostPlatform;
in
stdenv.mkDerivation {
  pname = "nixpilot-controls";
  version = "0.1.0";
  src = ./src;

  nativeBuildInputs = [ rustc ];
  inherit doCheck;

  buildPhase = ''
    runHook preBuild
    rustc --edition=2021 --crate-type=cdylib -C opt-level=3 -C lto=thin \
      --target ${stdenv.hostPlatform.rust.rustcTarget} \
      -C linker=${stdenv.cc.targetPrefix}cc \
      -o libnixpilot_controls.so lib.rs
    runHook postBuild
  '';

  checkPhase = ''
    runHook preCheck
    rustc --edition=2021 --test -C opt-level=2 -o test_nixpilot_controls lib.rs
    ./test_nixpilot_controls
    runHook postCheck
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p $out/lib
    cp libnixpilot_controls.so $out/lib/
    runHook postInstall
  '';

  meta = {
    description = "Native Rust 100 Hz control engine and Camera-CAN PLL library for openpilot";
  };
}
