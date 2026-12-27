{
  lib,
  stdenv,
  fetchurl,
  autoPatchelfHook,
  curl,
  runtimeShell,
}:

let
  version = "0.11.2";

  models = {
    impala-v1_3 = {
      name = "Impala Model v1.3 (December 17, 2026)";
      shortName = "IMV1.3";
      ref = "3ebd4a0ed5f61942aa27f1f69739547b371191b2";
      oid = "1c0b59d6b9e5a499cf491bdd7020303f30bd2b022a5fba68ca57d42f4cb2627d";
      size = 764143646;
      onnx = fetchurl {
        name = "impala-v1.3-big_driving_supercombo.onnx";
        url = "https://huggingface.co/commaai/openpilot_driving_models/resolve/579406b426fe1f98066f27a5463522ea980f9087/0468a55e-bf03-45c9-a32e-e5d05f42b412/24576/big_driving_supercombo.onnx";
        hash = "sha256-HAtZ1rnlpJnPSRvdcCAwPzC9KwIqX7poylfUL0yyYn0=";
      };
    };
  };
in
stdenv.mkDerivation {
  pname = "jetlink-server";
  inherit version;

  # Prebuilt Swift jetlink-server release for JetPack 7.2.1 (TensorRT 10.x) on aarch64.
  src = fetchurl {
    url = "https://github.com/zoompilot/jetlink/releases/download/v${version}/jetlink-server-${version}-linux-aarch64.tar.gz";
    hash = "sha256-UpY4tQXmsAq/OJ9aPRidyjL0mowAEoJFHGhmEX7Kf1g=";
  };

  nativeBuildInputs = [
    autoPatchelfHook
  ];

  buildInputs = [
    curl.out
    stdenv.cc.cc.lib
  ];

  dontConfigure = true;
  dontBuild = true;

  installPhase = ''
    runHook preInstall

    mkdir -p "$out/bin" "$out/lib/udev/rules.d" "$out/share/jetlink"
    install -m 0755 bin/jetlink-server "$out/bin/jetlink-server"
    # Status page resources must sit beside bin/jetlink-server so Bundle.module finds index.html.
    cp -r bin/JetlinkKit_JetlinkStatusPage.resources "$out/bin/"

    cp -r share/jetlink/* "$out/share/jetlink/"
    cp VERSION LICENSE "$out/share/jetlink/"

    substitute share/jetlink/udev/99-jetlink-host.rules "$out/lib/udev/rules.d/99-jetlink-host.rules" \
      --replace-fail "/bin/sh" "${runtimeShell}"

    runHook postInstall
  '';

  passthru = {
    inherit models;
  };

  meta = with lib; {
    description = "Jetlink external big-model inference server for openpilot (TensorRT)";
    homepage = "https://github.com/zoompilot/jetlink";
    license = licenses.mit;
    platforms = [ "aarch64-linux" ];
    mainProgram = "jetlink-server";
  };
}
