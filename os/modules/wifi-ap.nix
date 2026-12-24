# Local Wi-Fi Access Point (hostapd + DHCP-only dnsmasq) on a dedicated virtual
# interface (ap0) for high-bandwidth local links to an in-car Jetson Orin NX or iPhone
# companion HUD, while keeping wlan0 free for simultaneous home Wi-Fi STA connectivity
# on comma four (mainline ath10k_snoc WCN3990 supports dual-channel AP + STA concurrency).
#
# Note on 5 GHz vs 2.4 GHz: WCN3990 factory EEPROM uses world-roaming country 99, which
# marks all 5 GHz channels NO-IR under upstream mainline ath10k. Defaults to 2.4 GHz
# 802.11n HT40+ (2x2 MIMO, 300 Mbps PHY / ~150 Mbps TCP at a few feet), which works
# unconditionally everywhere without kernel regdom patches.
#
# Security: WPA2-PSK passphrase is stored exclusively on device at /data/nixpilot/wifi-ap-psk
# (chmod 600, auto-generated on first boot if absent; never written to git or /nix/store).
# Routing: Advertises no default gateway by default (dhcp-option=3) so clients (iPhone / Orin NX)
# keep their own cellular/Tailscale internet while reaching the comma four directly at 10.42.0.1.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.wifiAp;
  inherit (import ./lib/sandbox.nix { inherit lib; }) mkMainlineSandbox;
  hostapdStart = pkgs.writeShellScript "nixpilot-wifi-ap-start" ''
        set -euo pipefail
        IFACE=${lib.escapeShellArg cfg.interface}
        BASE=${lib.escapeShellArg cfg.baseInterface}
        PSK_FILE=${lib.escapeShellArg cfg.pskFile}
        RUN_DIR=/run/nixpilot-wifi-ap
        CONF="$RUN_DIR/hostapd.conf"

        mkdir -p "$RUN_DIR" "$(dirname "$PSK_FILE")"
        if [ ! -s "$PSK_FILE" ]; then
          umask 077
          head -c 64 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | cut -c1-24 > "$PSK_FILE"
          chmod 600 "$PSK_FILE"
        fi
        PSK=$(tr -d '\r\n' < "$PSK_FILE")

        # Wait briefly for base wireless PHY (wlan0) to appear on boot
        for _ in $(seq 1 30); do
          if [ -d "/sys/class/net/$BASE" ]; then
            break
          fi
          sleep 0.5
        done
        if [ ! -d "/sys/class/net/$BASE" ]; then
          echo "base wireless interface $BASE not found" >&2
          exit 1
        fi

        # Ensure kernel regulatory.db is loaded and apply configured country code so 5 GHz
        # UNII-1/UNII-3 channels are not stuck in NO-IR world-regdom mode.
        ${lib.optionalString (cfg.countryCode != null) ''
          ${pkgs.iw}/bin/iw reg reload 2>/dev/null || true
          ${pkgs.iw}/bin/iw reg set ${lib.escapeShellArg cfg.countryCode} || true
          sleep 0.5
        ''}

        # Derive a deterministic locally-administered unicast MAC distinct from BASE
        # (ath10k/ath11k rejects bringing up ap0 if its MAC matches wlan0: ENOTUNIQ).
        BASE_MAC=$(tr '[:upper:]' '[:lower:]' < "/sys/class/net/$BASE/address")
        FIRST_OCTET=$(( (0x''${BASE_MAC%%:*} | 0x02) & 0xfe ))
        AP_MAC=$(printf '%02x:%s' "$FIRST_OCTET" "''${BASE_MAC#*:}")
        if [ "$AP_MAC" = "$BASE_MAC" ]; then
          FIRST_OCTET=$(( (FIRST_OCTET ^ 0x04) & 0xfe ))
          AP_MAC=$(printf '%02x:%s' "$FIRST_OCTET" "''${BASE_MAC#*:}")
        fi

        if [ ! -d "/sys/class/net/$IFACE" ]; then
          ${pkgs.iw}/bin/iw dev "$BASE" interface add "$IFACE" type __ap addr "$AP_MAC"
        fi

        ${pkgs.iproute2}/bin/ip link set "$IFACE" up
        ${pkgs.iproute2}/bin/ip addr replace ${lib.escapeShellArg "${cfg.address}/${toString cfg.prefixLength}"} dev "$IFACE"

        # Pick 5 GHz VHT80 when permitted by the kernel regdomain (ATH_USER_REGD=y + US regdb),
        # or fall back gracefully to 2.4 GHz HT40+ on unpatched world-regdom kernels.
        BAND=${lib.escapeShellArg cfg.band}
        USE_5G=0
        if [ "$BAND" = "5g" ]; then
          USE_5G=1
        elif [ "$BAND" = "auto" ]; then
          PHY=$(basename "$(readlink -f "/sys/class/net/$BASE/phy80211")")
          if ${pkgs.iw}/bin/iw phy "$PHY" channels | ${pkgs.gawk}/bin/awk -v ch="[${toString cfg.channel5g}]" '
            /\* [0-9]+ MHz \[/ {
              active = (index($0, ch) > 0)
              if (active) ok = ($0 !~ /(No IR|disabled|Radar)/)
              next
            }
            active && /(No IR|disabled|Radar)/ { ok = 0 }
            END { exit (ok ? 0 : 1) }
          '; then
            USE_5G=1
          fi
        fi

        umask 077
        if [ "$USE_5G" -eq 1 ]; then
          cat > "$CONF" <<EOF
    interface=$IFACE
    driver=nl80211
    ssid=${cfg.ssid}
    hw_mode=a
    channel=${toString cfg.channel5g}
    beacon_int=${toString cfg.beaconInterval}
    dtim_period=${toString cfg.dtimPeriod}
    ieee80211n=1
    ieee80211ac=1
    wmm_enabled=1
    ht_capab=[HT40+][SHORT-GI-20][SHORT-GI-40]
    vht_oper_chwidth=1
    vht_oper_centr_freq_seg0_idx=${toString cfg.vhtCenterChannel}
    auth_algs=1
    wpa=2
    wpa_key_mgmt=WPA-PSK
    rsn_pairwise=CCMP
    wpa_passphrase=$PSK
    EOF
        else
          cat > "$CONF" <<EOF
    interface=$IFACE
    driver=nl80211
    ssid=${cfg.ssid}
    hw_mode=g
    channel=${toString cfg.channel2g}
    beacon_int=${toString cfg.beaconInterval}
    dtim_period=${toString cfg.dtimPeriod}
    ieee80211n=1
    wmm_enabled=1
    ht_capab=[HT40+][SHORT-GI-20][SHORT-GI-40]
    auth_algs=1
    wpa=2
    wpa_key_mgmt=WPA-PSK
    rsn_pairwise=CCMP
    wpa_passphrase=$PSK
    EOF
        fi

        exec ${pkgs.hostapd}/bin/hostapd "$CONF"
  '';

  hostapdStopPost = pkgs.writeShellScript "nixpilot-wifi-ap-stop" ''
    set -euo pipefail
    IFACE=${lib.escapeShellArg cfg.interface}
    rm -f /run/nixpilot-wifi-ap/hostapd.conf
    if [ -d "/sys/class/net/$IFACE" ]; then
      ${pkgs.iw}/bin/iw dev "$IFACE" del || true
    fi
  '';

  dnsmasqConf = pkgs.writeText "nixpilot-wifi-ap-dnsmasq.conf" ''
    interface=${cfg.interface}
    bind-dynamic
    port=0
    dhcp-range=${cfg.dhcpRangeStart},${cfg.dhcpRangeEnd},255.255.255.0,12h
    dhcp-option=3
    dhcp-option=6
    dhcp-leasefile=/run/nixpilot-wifi-ap/dnsmasq.leases
    no-hosts
  '';
in
{
  options.nixpilot.wifiAp = {
    enable = lib.mkEnableOption "Local 5 GHz Wi-Fi AP (ap0) for Orin NX / companion HUD";

    baseInterface = lib.mkOption {
      type = lib.types.str;
      default = "wlan0";
      description = "Underlying wireless interface whose PHY hosts the virtual AP interface.";
    };

    interface = lib.mkOption {
      type = lib.types.str;
      default = "ap0";
      description = "Dedicated virtual AP interface name (left unmanaged by NetworkManager).";
    };

    ssid = lib.mkOption {
      type = lib.types.str;
      default = "nixpilot-ap";
      description = "Wi-Fi SSID broadcast by the comma device.";
    };

    band = lib.mkOption {
      type = lib.types.enum [
        "auto"
        "5g"
        "2g"
      ];
      default = "auto";
      description = ''
        Wi-Fi band for ap0: "auto" (default) uses 5 GHz 802.11ac VHT80 when the kernel
        regdomain permits AP beaconing (e.g. CONFIG_ATH_USER_REGD=y + US regulatory.db),
        falling back to 2.4 GHz 802.11n HT40+ on unpatched world-regdom kernels.
      '';
    };

    countryCode = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = "US";
      description = "ISO 3166-1 alpha-2 regulatory domain applied via iw reg set before starting hostapd (set null to leave untouched).";
    };

    channel5g = lib.mkOption {
      type = lib.types.int;
      default = 149;
      description = "5 GHz primary channel (default 149 = 5745 MHz, UNII-3 non-DFS; avoids UNII-1 ch 36-48 home router collisions).";
    };

    channel2g = lib.mkOption {
      type = lib.types.int;
      default = 6;
      description = "2.4 GHz fallback primary channel (default 6 = 2437 MHz).";
    };

    vhtCenterChannel = lib.mkOption {
      type = lib.types.int;
      default = 155;
      description = "80 MHz VHT center channel index (155 for UNII-3 80 MHz block 149-161).";
    };

    beaconInterval = lib.mkOption {
      type = lib.types.int;
      default = 200;
      description = "AP beacon interval in TU (1.024 ms units); 200 TU halves MCC radio-switch interrupts while wlan0 STA is active.";
    };

    dtimPeriod = lib.mkOption {
      type = lib.types.int;
      default = 2;
      description = "DTIM beacon period for buffered multicast/broadcast traffic.";
    };

    address = lib.mkOption {
      type = lib.types.str;
      default = "10.42.0.1";
      description = "Static IPv4 address assigned to the AP interface.";
    };

    prefixLength = lib.mkOption {
      type = lib.types.int;
      default = 24;
      description = "IPv4 subnet prefix length for the AP interface.";
    };

    dhcpRangeStart = lib.mkOption {
      type = lib.types.str;
      default = "10.42.0.10";
      description = "First DHCP lease IPv4 address handed to clients.";
    };

    dhcpRangeEnd = lib.mkOption {
      type = lib.types.str;
      default = "10.42.0.50";
      description = "Last DHCP lease IPv4 address handed to clients.";
    };

    pskFile = lib.mkOption {
      type = lib.types.str;
      default = "/data/nixpilot/wifi-ap-psk";
      description = "Persistent on-device file containing the WPA2-PSK passphrase (auto-generated if missing).";
    };
  };

  config = lib.mkIf cfg.enable {
    networking.networkmanager.unmanaged = lib.mkIf config.networking.networkmanager.enable [
      "interface-name:${cfg.interface}"
    ];

    # Prevent iwd from claiming or deleting the virtual hostapd AP interface (ap0).
    systemd.services.iwd = lib.mkIf config.networking.wireless.iwd.enable {
      serviceConfig.ExecStart = lib.mkForce [
        ""
        "${config.networking.wireless.iwd.package}/libexec/iwd -I ${cfg.interface}"
      ];
    };

    # When systemd-networkd manages networking (agnos-mainline), let networkd serve DHCP on ap0
    # directly (no default route / no DNS advertised) instead of running a separate dnsmasq daemon.
    systemd.network.networks."25-nixpilot-wifi-ap" = lib.mkIf config.networking.useNetworkd {
      matchConfig.Name = cfg.interface;
      address = [ "${cfg.address}/${toString cfg.prefixLength}" ];
      networkConfig = {
        DHCPServer = true;
        ConfigureWithoutCarrier = true;
      };
      dhcpServerConfig = {
        PoolOffset = 10;
        PoolSize = 40;
        EmitRouter = false;
        EmitDNS = false;
      };
      linkConfig.RequiredForOnline = "no";
    };

    networking.firewall.trustedInterfaces = [ cfg.interface ];

    systemd.tmpfiles.rules = [
      "d ${builtins.dirOf cfg.pskFile} 0755 root root -"
    ];

    systemd.services.nixpilot-wifi-ap = {
      description = "nixpilot local Wi-Fi AP (hostapd on ${cfg.interface})";
      wantedBy = [ "multi-user.target" ];
      after = [ "network.target" ];
      serviceConfig = {
        ExecStart = hostapdStart;
        ExecStopPost = hostapdStopPost;
        Restart = "on-failure";
        RestartSec = 5;
      }
      // mkMainlineSandbox {
        enable = config.nixpilot.isMainline or false;
        rwPaths = lib.unique [
          "-/run/nixpilot-wifi-ap"
          "-/data"
          "-${builtins.dirOf cfg.pskFile}"
        ];
        caps = [
          "CAP_NET_ADMIN"
          "CAP_NET_RAW"
        ];
      };
    };

    systemd.services.nixpilot-wifi-ap-dhcp = lib.mkIf (!config.networking.useNetworkd) {
      description = "nixpilot local Wi-Fi AP DHCP server (dnsmasq on ${cfg.interface})";
      wantedBy = [ "multi-user.target" ];
      after = [ "nixpilot-wifi-ap.service" ];
      requires = [ "nixpilot-wifi-ap.service" ];
      serviceConfig = {
        ExecStartPre = "${pkgs.coreutils}/bin/mkdir -p /run/nixpilot-wifi-ap";
        ExecStart = "${pkgs.dnsmasq}/bin/dnsmasq -k --conf-file=${dnsmasqConf}";
        Restart = "on-failure";
        RestartSec = 3;
      };
    };
  };
}
