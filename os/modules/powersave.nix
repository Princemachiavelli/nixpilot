# CPU powersave / core-offlining override CLI (`nixpilot-powersave`) and udev/systemd enforcement hooks.
{
  config,
  pkgs,
  ...
}:
let
  nixpilotPowersave = pkgs.callPackage ../../pkgs/nixpilot-powersave { };
in
{
  environment.systemPackages = [ nixpilotPowersave ];

  systemd.services.nixpilot-powersave-boot = {
    description = "Restore persistent nixpilot-powersave disable lock on boot";
    after = [ "boot.service" ];
    wantedBy = [ "multi-user.target" ];
    unitConfig.ConditionPathExists = "/data/nixpilot/powersave-disabled";
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${nixpilotPowersave}/bin/nixpilot-powersave disable";
    };
  };

  systemd.services.nixpilot-powersave-enforce = {
    description = "Keep CPU cores 4-7 online while nixpilot-powersave is disabled";
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${nixpilotPowersave}/bin/nixpilot-powersave _enforce";
    };
  };

  services.udev.extraRules = ''
    SUBSYSTEM=="cpu", ACTION=="offline", TEST=="/run/nixpilot-powersave-disabled", RUN+="${config.systemd.package}/bin/systemctl start --no-block nixpilot-powersave-enforce.service"
  '';
}
