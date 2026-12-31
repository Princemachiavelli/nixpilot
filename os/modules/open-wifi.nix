# Join open Wi-Fi networks while offroad, and accept simple captive portals. Off by default.
#
# wlan0 is locked on each network without a password, also on one that the user saved: only replies, DHCP and
# Tailscale come in, so SSH works only through Tailscale. The lock is there before wpa_supplicant starts, and
# goes away only when wpa_supplicant reports an encrypted network (or when the hotspot of openpilot has wlan0).
#
# There is no standard for the click in a portal. ./scripts/open-wifi.py sends a form only when it has just
# buttons, hidden fields and checkboxes. It accepts the terms of the network without a person who reads them.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.openWifi;
  inherit (import ./lib/sandbox.nix { inherit lib; }) mkMainlineSandbox;
  nft = "${pkgs.nftables}/bin/nft";

  unlockRules = pkgs.writeText "nixpilot-open-wifi-unlock.nft" ''
    add table inet nixpilot-open-wifi
    delete table inet nixpilot-open-wifi
  '';
  # An accept here is not final: the packet then goes to the NixOS firewall
  lockRules = pkgs.writeText "nixpilot-open-wifi-lock.nft" ''
    add table inet nixpilot-open-wifi
    delete table inet nixpilot-open-wifi
    table inet nixpilot-open-wifi {
      chain input {
        type filter hook input priority -10; policy accept;
        iifname != "${cfg.interface}" accept
        ct state established,related accept
        meta l4proto ipv6-icmp accept
        udp dport { 68, 546 } accept
        ${lib.optionalString config.services.tailscale.enable "udp dport ${toString config.services.tailscale.port} accept"}
        drop
      }
      chain forward {
        type filter hook forward priority -10; policy accept;
        iifname != "${cfg.interface}" accept
        ct state established,related accept
        drop
      }
    }
  '';
in
{
  options.nixpilot.openWifi = {
    enable = lib.mkEnableOption "automatic use of open Wi-Fi networks (with simple captive portals) while offroad";
    interface = lib.mkOption {
      type = lib.types.str;
      default = "wlan0";
      description = "Wi-Fi interface. wpa_supplicant-<interface>.service must run on it.";
    };
    networkUnit = lib.mkOption {
      type = lib.types.str;
      default = "20-wlan0";
      description = "Name of the systemd.network.networks entry of the interface.";
    };
    minSignal = lib.mkOption {
      type = lib.types.int;
      default = -80;
      description = "Do not join an open network with a weaker signal (dBm).";
    };
    graceSeconds = lib.mkOption {
      type = lib.types.ints.unsigned;
      default = 60;
      description = "Time without a saved network before an open network is used.";
    };
    probeUrls = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [
        "http://connectivitycheck.gstatic.com/generate_204"
        # A portal cannot send a false answer to this one
        "https://www.gstatic.com/generate_204"
      ];
      description = "The internet works when each URL answers with status 204. The first must be http, so that a portal can redirect it.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = !config.networking.networkmanager.enable && config.networking.useNetworkd;
        message = "nixpilot.openWifi needs systemd-networkd and wpa_supplicant (nixpilot.kernel = \"agnos-mainline\"), not NetworkManager.";
      }
    ];

    systemd.services.nixpilot-open-wifi-lock = {
      description = "Block incoming connections on ${cfg.interface} until the network is known";
      wantedBy = [ "wpa_supplicant-${cfg.interface}.service" ];
      before = [ "wpa_supplicant-${cfg.interface}.service" ];
      unitConfig.DefaultDependencies = false;
      after = [ "local-fs.target" ];
      conflicts = [ "shutdown.target" ];
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        ExecStart = "${nft} -f ${lockRules}";
        ExecStop = "${nft} -f ${unlockRules}";
      };
    };

    systemd.services.nixpilot-open-wifi = {
      description = "Open Wi-Fi networks and captive portals while offroad";
      wantedBy = [ "multi-user.target" ];
      # A new lock starts locked, thus this service must look at the network again
      requires = [ "nixpilot-open-wifi-lock.service" ];
      after = [
        "nixpilot-open-wifi-lock.service"
        "systemd-networkd.service"
      ];
      path = [
        config.systemd.package
        pkgs.iproute2
        pkgs.nftables
      ];
      environment = {
        OPEN_WIFI_IFACE = cfg.interface;
        OPEN_WIFI_NETWORK_UNIT = cfg.networkUnit;
        OPEN_WIFI_MIN_SIGNAL = toString cfg.minSignal;
        OPEN_WIFI_GRACE_S = toString cfg.graceSeconds;
        OPEN_WIFI_PROBE_URLS = lib.concatStringsSep " " cfg.probeUrls;
        OPEN_WIFI_LOCK_RULES = "${lockRules}";
        OPEN_WIFI_UNLOCK_RULES = "${unlockRules}";
        SSL_CERT_FILE = "/etc/ssl/certs/ca-certificates.crt";
      };
      serviceConfig = {
        ExecStart = "${config.nixpilot.python}/bin/python3 ${./scripts/open-wifi.py}";
        Restart = "always";
        RestartSec = 5;
        RuntimeDirectory = "nixpilot-open-wifi";
        StateDirectory = "nixpilot-open-wifi";
        Nice = 10;
      }
      // mkMainlineSandbox {
        rwPaths = [ "/run/systemd/network" ];
        privateDevices = true;
        memoryDenyWriteExecute = true;
        addressFamilies = [
          "AF_UNIX"
          "AF_INET"
          "AF_NETLINK"
        ];
        caps = [
          "CAP_NET_ADMIN"
          "CAP_NET_RAW"
          "CAP_DAC_OVERRIDE"
        ];
      };
    };
    systemd.tmpfiles.rules = [ "d /run/systemd/network 0755 root root -" ];
  };
}
