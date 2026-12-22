# Fastfetch system-info wrapper and /etc/fastfetch/config.jsonc for comma devices.
{
  config,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
  fastfetchPkg = pkgs.callPackage ../../pkgs/nixpilot-fastfetch {
    inherit (cfg) openpilot python;
    systemdVersion = config.systemd.package.version;
    profile = cfg.profile or "base";
    camera = cfg.camera or "none";
    device = cfg.device or "sim";
  };
in
{
  environment.etc."fastfetch/config.jsonc".source = fastfetchPkg.configFile;
  environment.systemPackages = [ fastfetchPkg ];
}
