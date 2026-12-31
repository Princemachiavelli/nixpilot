# Keep a parked Subaru locked, through MySubaru remote services (subarulink). Off by default.
#
# Needs an active remote services subscription, a network connection, and one login on the device:
# `subarulink -i` asks for the account, the PIN and the 2FA code. These stay in configFile, outside /nix/store.
# Each check wakes the telematics unit of the car, which uses some of the 12 V battery.
{
  config,
  lib,
  ...
}:
let
  cfg = config.nixpilot.subaruAutoLock;
  inherit (config.nixpilot.pkgs) subarulink;
  inherit (import ./lib/sandbox.nix { inherit lib; }) mkMainlineSandbox;
in
{
  options.nixpilot.subaruAutoLock = {
    enable = lib.mkEnableOption "locking of a parked Subaru through MySubaru remote services";
    configFile = lib.mkOption {
      type = lib.types.str;
      default = "/data/subarulink/subarulink.cfg";
      description = "Config file of subarulink with the credentials. User comma must be able to read it.";
    };
    delaySeconds = lib.mkOption {
      type = lib.types.ints.unsigned;
      default = 60;
      description = "Time from the end of a drive to the first check.";
    };
    checkMinutes = lib.mkOption {
      type = lib.types.ints.positive;
      default = 30;
      description = "Time between checks while offroad.";
    };
    ntfyUrl = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "https://ntfy.sh/my-topic";
      description = "Send a message here when an unlocked car was locked, when a door or window is open, and when the 12 V battery is low. Everyone who knows an ntfy.sh topic can read it.";
    };
    lowBatteryVolts = lib.mkOption {
      type = lib.types.float;
      default = 12.0;
      description = "Send a message below this voltage of the 12 V battery (measured by the panda while offroad).";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ subarulink ];

    systemd.services.nixpilot-auto-lock = {
      description = "Keep the parked Subaru locked";
      wantedBy = [ "multi-user.target" ];
      after = [ "network.target" ];
      unitConfig.RequiresMountsFor = [ "/data" ];
      environment = {
        AUTO_LOCK_CONFIG = cfg.configFile;
        AUTO_LOCK_DELAY_S = toString cfg.delaySeconds;
        AUTO_LOCK_CHECK_S = toString (cfg.checkMinutes * 60);
        AUTO_LOCK_LOW_BATTERY_V = toString cfg.lowBatteryVolts;
        SSL_CERT_FILE = "/etc/ssl/certs/ca-certificates.crt";
      }
      // lib.optionalAttrs (cfg.ntfyUrl != null) { AUTO_LOCK_NTFY_URL = cfg.ntfyUrl; };
      serviceConfig = {
        ExecStart = "${subarulink.pythonEnv}/bin/python3 ${./scripts/subaru-auto-lock.py}";
        User = "comma";
        Restart = "always";
        RestartSec = 30;
        StateDirectory = "nixpilot-auto-lock";
        StateDirectoryMode = "0700";
        Nice = 15;
      }
      // mkMainlineSandbox {
        enable = config.nixpilot.isMainline or false;
        privateDevices = true;
        memoryDenyWriteExecute = true;
        addressFamilies = [
          "AF_UNIX"
          "AF_INET"
          "AF_INET6"
          "AF_NETLINK"
        ];
      };
    };
  };
}
