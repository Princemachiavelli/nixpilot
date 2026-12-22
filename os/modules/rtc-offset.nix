# Software RTC offset persistence for Qualcomm PM8998's read-only rtc-pm8xxx (/dev/rtc0, TrustZone write-protected).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  rtcOffsetScript = pkgs.writeShellScript "nixpilot-rtc-offset" (
    builtins.readFile ./scripts/rtc-offset.sh
  );
in
{
  config = lib.mkIf config.services.chrony.enable {
    systemd.services.nixpilot-rtc-offset = {
      description = "Restore and persist PM8998 read-only RTC offset across reboots";
      after = [
        "local-fs.target"
        "data.mount"
      ];
      before = [
        "sysinit.target"
        "chronyd.service"
        "time-sync.target"
        "tailscaled.service"
        "comma.service"
        "shutdown.target"
      ];
      conflicts = [ "shutdown.target" ];
      wantedBy = [ "sysinit.target" ];
      unitConfig = {
        DefaultDependencies = false;
        ConditionPathExists = "/sys/class/rtc/rtc0/since_epoch";
      };
      path = [
        pkgs.coreutils
        pkgs.gnugrep
        config.services.chrony.package
      ];
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        ExecStart = "${rtcOffsetScript} restore";
        ExecStop = "${rtcOffsetScript} save";
      };
    };

    systemd.services.nixpilot-rtc-save = {
      description = "Persist synced PM8998 RTC offset once chronyd locks";
      after = [ "chronyd.service" ];
      unitConfig.ConditionPathExists = "/sys/class/rtc/rtc0/since_epoch";
      path = [
        pkgs.coreutils
        pkgs.gnugrep
        config.services.chrony.package
      ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${rtcOffsetScript} save";
      };
    };

    systemd.timers.nixpilot-rtc-save = {
      description = "Periodically persist PM8998 RTC offset while chronyd is synchronized";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "60s";
        OnUnitActiveSec = "15min";
      };
    };
  };
}
