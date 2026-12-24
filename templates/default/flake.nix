{
  description = "Custom comma device NixOS configuration built on nixpilot";

  inputs = {
    nixpilot.url = "github:Princemachiavelli/nixpilot";
  };

  outputs =
    { nixpilot, ... }:
    let
      # Build a Native NixOS system for your comma device from any nixpilot patchset
      # ("upstream", "sunnypilot", "starpilot", "mainline", "mainline-camss", "mainline-pix").
      commaSystem = nixpilot.lib.mkCommaSystem {
        patchset = "upstream"; # works out of the box with 300+ upstream opendbc cars
        withModels = false; # set true when using a binary cache or qcom-gpu builder
        modules = [
          {
            nixpilot = {
              device = "mici"; # "mici" (comma four) or "tizi" (comma 3X)
              # For Linux 7.3 mainline + CAMSS VFE170 PIX on comma four (mici), set
              # `patchset = "mainline-pix"` above instead of overriding kernel/camera here.

              # Add your SSH public key(s) for device access
              sshKeys = [
                # "ssh-ed25519 AAAA... you@host"
              ];

              # Declarative openpilot /data/params/d/* defaults & enforced values
              params = {
                defaults = {
                  IsMetric = false;
                  LongitudinalPersonality = 1;
                };
              };

              # Optional services (all opt-in)
              tailscale.enable = false;
              mapd = {
                enable = false;
                # Leave region/tiles null for runtime downloads to /data/media/0/osm,
                # or pin offline 2-degree tiles via `tiles = { "36/-124" = "sha256-..."; };`.
              };
              blendful.enable = false;
            };
          }
        ];
      };
    in
    {
      nixosConfigurations.comma = commaSystem;

      packages.x86_64-linux = {
        default = commaSystem.config.system.build.toplevel;
        toplevel = commaSystem.config.system.build.toplevel;
      };
    };
}
