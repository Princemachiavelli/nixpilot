# Use LTE (the next default route) while Wi-Fi is connected but has no internet. Off by default.
#
# The routes come from systemd-networkd; ./scripts/wifi-fallback.py adds one with a better metric. Local
# addresses on the Wi-Fi network stay reachable.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.wifiFallback;
  inherit (import ./lib/sandbox.nix { inherit lib; }) mkMainlineSandbox;
in
{
  options.nixpilot.wifiFallback = {
    enable = lib.mkEnableOption "the use of LTE while Wi-Fi is connected without internet";
    interface = lib.mkOption {
      type = lib.types.str;
      default = "wlan0";
      description = "Wi-Fi interface.";
    };
  };

  config = lib.mkIf cfg.enable {
    systemd.services.nixpilot-wifi-fallback = {
      description = "Use LTE while ${cfg.interface} has no internet";
      wantedBy = [ "multi-user.target" ];
      after = [ "systemd-networkd.service" ];
      path = [ pkgs.iproute2 ];
      environment = {
        WIFI_FALLBACK_IFACE = cfg.interface;
        SSL_CERT_FILE = lib.mkDefault "/etc/ssl/certs/ca-certificates.crt";
      };
      serviceConfig = {
        ExecStart = "${config.nixpilot.python}/bin/python3 ${./scripts/wifi-fallback.py}";
        Restart = "always";
        RestartSec = 5;
        Nice = 10;
      }
      // mkMainlineSandbox {
        privateDevices = true;
        memoryDenyWriteExecute = true;
        addressFamilies = [
          "AF_INET"
          "AF_NETLINK"
        ];
        caps = [
          "CAP_NET_ADMIN"
          "CAP_NET_RAW"
        ];
      };
    };
  };
}
