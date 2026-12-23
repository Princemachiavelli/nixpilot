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
  gnssTimesyncScript = pkgs.writeScript "nixpilot-gnss-timesync" ''
    #!${config.nixpilot.python}/bin/python3
    ${builtins.readFile ./scripts/gnss-timesync.py}
  '';
  isMainline = config.nixpilot.isMainline;
  mainlineSandbox = lib.optionalAttrs isMainline {
    ProtectSystem = "strict";
    ReadWritePaths = [
      "-/data"
      "-/run/chrony"
    ];
    ProtectHome = true;
    PrivateTmp = true;
    ProtectKernelModules = true;
    ProtectControlGroups = true;
    RestrictNamespaces = true;
    LockPersonality = true;
  };
in
{
  config = lib.mkIf config.services.chrony.enable {
    systemd.services.nixpilot-rtc-offset = {
      description = "Restore and persist PM8998 read-only RTC offset across reboots";
      after = lib.optionals (!isMainline) [ "local-fs.target" ] ++ [ "data.mount" ];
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
        # Runs Before=comma.service and sysinit.target; override 10-agnos-background.conf
        # (Nice=10 / IOSchedulingClass=idle) so ProtectSystem=strict setup finishes in ~25ms.
        Nice = 0;
        IOSchedulingClass = "best-effort";
        IOSchedulingPriority = 4;
        RuntimeDirectory = "nixpilot-rtc";
        RuntimeDirectoryPreserve = "yes";
        ExecStart = "${rtcOffsetScript} restore";
        ExecStop = "${rtcOffsetScript} save";
      }
      // (builtins.removeAttrs mainlineSandbox [ "PrivateTmp" ])
      // lib.optionalAttrs isMainline {
        # Omit PrivateTmp so systemd does not inject After=systemd-tmpfiles-setup.service ->
        # systemd-journal-flush.service (~390ms) into comma.service's critical chain.
        CapabilityBoundingSet = [ "CAP_SYS_TIME" ];
      };
    };

    # Cold-12V RTC reset recovery: powers on u-blox briefly (~1-2s warm, 5s cap) to acquire exact
    # UTC in parallel with offroad startup (never blocks comma.service/UI; bails out immediately
    # if IsOnroad=1 so it never contends with pigeond). 0ms no-op on normal warm boots.
    systemd.services.nixpilot-gnss-timesync = lib.mkIf isMainline {
      description = "Acquire early u-blox GNSS UTC time after cold 12V RTC reset";
      after = [
        "nixpilot-rtc-offset.service"
        "boot.service"
      ];
      wantedBy = [ "multi-user.target" ];
      unitConfig = {
        DefaultDependencies = false;
        ConditionPathExists = "/run/nixpilot-rtc/reset";
      };
      environment = {
        PYTHONDONTWRITEBYTECODE = "1";
        PYTHONPATH = "${config.nixpilot.openpilot}:${config.nixpilot.openpilot}/msgq_repo:${config.nixpilot.openpilot}/opendbc_repo";
      };
      serviceConfig = {
        Type = "oneshot";
        Nice = 0;
        IOSchedulingClass = "best-effort";
        IOSchedulingPriority = 4;
        ExecStart = "${gnssTimesyncScript}";
        SupplementaryGroups = [ "chrony" ];
        CapabilityBoundingSet = [ "CAP_SYS_TIME" ];
        ProtectSystem = "strict";
        ReadWritePaths = [
          "/run/nixpilot-rtc"
          "-/run/chrony"
        ];
        ProtectHome = true;
        PrivateTmp = true;
        ProtectKernelModules = true;
        ProtectControlGroups = true;
        RestrictNamespaces = true;
        LockPersonality = true;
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
      }
      // mainlineSandbox
      // lib.optionalAttrs isMainline {
        # Needs CAP_DAC_OVERRIDE to write /data/nixpilot/rtc-offset.tmp inside comma-owned /data/nixpilot
        CapabilityBoundingSet = [ "CAP_DAC_OVERRIDE" ];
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
