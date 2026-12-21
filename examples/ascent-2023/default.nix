# Example personal comma four configuration for a 2023 Subaru Ascent (Global Gen2).
#
# Demonstrates how personal regional settings (offline Southern California OSM tiles),
# brand utilities (subarulink), private remote QCOM build infrastructure (oci-hub + R2 cache),
# custom boot splash, Tailscale, and multi-profile NixOS specialisations compose cleanly on top
# of nixpilot's generic modules without leaking personal constants into core defaults.
_:
let
  baseNixosModule =
    { pkgs, ... }:
    {
      nixpilot = {
        splashImage = ./duckpilot-splash.png;
        tailscale.enable = true;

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
          hub = "http://oci-hub:7437";
          extraSubstituters = [
            "http://oci-hub:5751"
            "https://cache.mentalmolo.ch"
          ];
          extraTrustedPublicKeys = [
            "cache.mentalmolo.ch-1:xAtzb8lXueKiuSvI06tV83SYrSW9PMcAyLWn+KtAJU8="
          ];
        };
      };

      environment.systemPackages = [ pkgs.subarulink ];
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

        # Multi-profile NixOS specialisations bundled into one immutable closure:
        # - Same-kernel (AGNOS 4.9): `base`, `sng`, `long` live-switch in ~7s
        # - Cross-kernel (Linux 7.3): `mainline-pix*` flashes boot_<slot> + arms 2-boot rollback
        profiles = {
          sng = {
            openpilot = opOf stacks.example-ascent-2023-sng;
            experimentalLongitudinal = false;
            earlyE2e = false;
            blendful = true;
          };
          long = {
            openpilot = opOf stacks.example-ascent-2023-long;
            experimentalLongitudinal = true;
            earlyE2e = false;
          };
          mainline-pix = {
            kernel = "agnos-mainline";
            camera = "camss-pix";
            openpilot = opOf stacks.example-ascent-2023-mainline-pix;
            experimentalLongitudinal = false;
            earlyE2e = false;
          };
          mainline-pix-sng = {
            kernel = "agnos-mainline";
            camera = "camss-pix";
            openpilot = opOf stacks.example-ascent-2023-mainline-pix-sng;
            experimentalLongitudinal = false;
            earlyE2e = false;
            blendful = true;
          };
          mainline-pix-sng-e2e = {
            kernel = "agnos-mainline";
            camera = "camss-pix";
            openpilot = opOf stacks.example-ascent-2023-mainline-pix-sng;
            experimentalLongitudinal = false;
            navigationEnabled = true;
            earlyE2e = true;
            navBridge = true;
            wifiAp = false;
            blendful = true;
            vasm = true;
            visionSigns = true;
          };
          mainline-pix-long = {
            kernel = "agnos-mainline";
            camera = "camss-pix";
            openpilot = opOf stacks.example-ascent-2023-mainline-pix-long;
            experimentalLongitudinal = true;
            earlyE2e = false;
          };
        };
      };
    };

  # Personal fork owner for the example-ascent-2023* deploy apps
  fork = "Princemachiavelli";
}
