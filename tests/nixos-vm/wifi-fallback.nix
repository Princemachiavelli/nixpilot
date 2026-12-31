# NixOS VM test with simulated radios (mac80211_hwsim) and one network on 2.4 GHz and 5 GHz:
#   - wpa_supplicant, with the globals of migrate-wifi-to-wpa.py, stays on a usable 5 GHz signal, goes to
#     2.4 GHz when 5 GHz is very weak, and comes back
#   - nixpilot-wifi-fallback (os/modules/wifi-fallback.nix) uses LTE while Wi-Fi has no internet
{ pkgs }:
let
  inherit (pkgs) lib;
  # "The internet": 1.1.1.1 with a certificate for that address, behind Wi-Fi and behind LTE
  cert = pkgs.runCommand "test-cert" { nativeBuildInputs = [ pkgs.openssl ]; } ''
    mkdir $out
    openssl req -x509 -newkey rsa:2048 -nodes -days 36500 -subj /CN=test -addext "subjectAltName=IP:1.1.1.1" \
      -keyout $out/key.pem -out $out/cert.pem
  '';
  server = pkgs.writeText "server.py" ''
    import socket
    import ssl

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain("${cert}/cert.pem", "${cert}/key.pem")
    listener = socket.create_server(("1.1.1.1", 443))
    while True:
      conn, _ = listener.accept()
      conn.settimeout(3)
      try:
        ctx.wrap_socket(conn, server_side=True).close()
      except OSError:
        conn.close()
  '';
  hostapdConf =
    phy: radio:
    pkgs.writeText "hostapd-${toString phy}.conf" ''
      interface=wlan${toString phy}
      bridge=br0
      driver=nl80211
      ssid=home
      country_code=US
      wmm_enabled=1
      ieee80211n=1
      wpa=2
      wpa_key_mgmt=WPA-PSK
      rsn_pairwise=CCMP
      wpa_passphrase=correct horse
      ${radio}
    '';
  netns = ns: "${pkgs.iproute2}/bin/ip netns exec ${ns}";
  hostapd = phy: radio: {
    requires = [ "net.service" ];
    after = [ "net.service" ];
    wantedBy = [ "multi-user.target" ];
    serviceConfig.ExecStart = "${netns "home"} ${pkgs.hostapd}/bin/hostapd ${hostapdConf phy radio}";
  };
  internet = ns: {
    requires = [ "net.service" ];
    after = [ "net.service" ];
    wantedBy = [ "multi-user.target" ];
    serviceConfig.ExecStart = "${netns ns} ${pkgs.python3}/bin/python3 ${server}";
  };
in
pkgs.testers.runNixOSTest {
  name = "os-nixos-wifi-fallback";
  nodes.comma =
    { ... }:
    {
      imports = [ ../../os/modules/wifi-fallback.nix ];
      # The only option of comma-system.nix that the module needs
      options.nixpilot.python = lib.mkOption { default = pkgs.python312; };

      config = {
        nixpilot.wifiFallback.enable = true;
        boot.kernelModules = [ "mac80211_hwsim" ];
        # channels=2: scans in "hardware", as ath10k. A software scan while connected takes too long.
        boot.extraModprobeConfig = "options mac80211_hwsim radios=3 channels=2";
        hardware.wirelessRegulatoryDatabase = true;
        networking = {
          usePredictableInterfaceNames = false;
          useNetworkd = true;
          useDHCP = false;
          firewall.enable = false;
        };
        systemd.network.wait-online.enable = false;
        systemd.network.networks = {
          "20-wlan0" = {
            matchConfig.Name = "wlan0";
            networkConfig.DHCP = "yes";
            # As on the device: a change of the access point must not remove the address
            networkConfig.IgnoreCarrierLoss = "3s";
            dhcpV4Config.RouteMetric = 100;
          };
          "30-lte" = {
            matchConfig.Name = "lte0";
            address = [ "10.99.0.2/24" ];
            routes = [
              {
                Gateway = "10.99.0.1";
                Metric = 1000;
              }
            ];
          };
        };
        systemd.services = {
          net = {
            before = [ "systemd-networkd.service" ];
            wantedBy = [ "multi-user.target" ];
            path = [
              pkgs.iproute2
              pkgs.iw
            ];
            serviceConfig = {
              Type = "oneshot";
              RemainAfterExit = true;
            };
            script = ''
              ip netns add home
              iw phy phy1 set netns name home
              iw phy phy2 set netns name home
              ip -n home link add br0 type bridge
              ip -n home link set br0 up
              ip -n home addr add 10.1.0.1/24 dev br0
              ip netns add lte
              ip link add lte0 type veth peer name up0 netns lte
              ip -n lte link set up0 up
              ip -n lte addr add 10.99.0.1/24 dev up0
              for ns in home lte; do
                ip -n $ns link set lo up
                ip -n $ns addr add 1.1.1.1/32 dev lo
              done
            '';
          };
          ap2 = hostapd 1 ''
            hw_mode=g
            channel=1
          '';
          ap5 = hostapd 2 ''
            hw_mode=a
            channel=36
            ht_capab=[HT40+]
            ieee80211ac=1
            vht_oper_chwidth=1
            vht_oper_centr_freq_seg0_idx=42
          '';
          dhcp = {
            requires = [ "net.service" ];
            after = [ "net.service" ];
            wantedBy = [ "multi-user.target" ];
            serviceConfig.ExecStart = "${netns "home"} ${pkgs.dnsmasq}/bin/dnsmasq -k -C /dev/null --pid-file= --user=root --bind-interfaces --interface=br0 --no-resolv --no-hosts --port=0 --dhcp-leasefile=/tmp/leases --dhcp-range=10.1.0.50,10.1.0.60,1h";
          };
          internet-home = internet "home";
          internet-lte = internet "lte";
          nixpilot-wifi-fallback.environment = {
            WIFI_FALLBACK_SERVERS = "1.1.1.1";
            SSL_CERT_FILE = "${cert}/cert.pem";
          };
          # The test starts it, after the signals are set
          wpa_supplicant-wlan0 = {
            serviceConfig.RuntimeDirectory = "wpa_supplicant";
            preStart = ''
              cd ${../../os/modules/scripts}
              ${pkgs.python3}/bin/python3 -B - > /tmp/wpa.conf <<EOF
              import runpy, sys
              sys.path.insert(0, ".")
              print(runpy.run_path("migrate-wifi-to-wpa.py")["HEADER"].replace(" GROUP=netdev", ""))
              print('network={\n  ssid="home"\n  psk="correct horse"\n}')
              EOF
            '';
            serviceConfig.ExecStart = "${pkgs.wpa_supplicant}/bin/wpa_supplicant -i wlan0 -c /tmp/wpa.conf";
          };
        };
        environment.systemPackages = [
          pkgs.iw
          pkgs.wpa_supplicant
        ];
        virtualisation.memorySize = 1536;
        system.stateVersion = "26.11";
      };
    };

  testScript = ''
    WPA = "wpa_cli -s /tmp -p /run/wpa_supplicant -i wlan0"
    LOG = "journalctl -u nixpilot-wifi-fallback -o cat --no-pager"

    def signal(phy, dbm):
        comma.succeed(f"echo {dbm & 0xFFFFFFFFFFFFFFFF} > /sys/kernel/debug/ieee80211/phy{phy}/hwsim/rx_rssi")

    def scan_level(freq):
        rows = [r.split("\t") for r in comma.succeed(f"{WPA} scan_results").splitlines()]
        return next(int(r[2]) for r in rows if len(r) == 5 and r[1] == str(freq))

    def freq():
        return comma.succeed(f"{WPA} status | sed -n s/^freq=//p").strip()

    def dev():
        return comma.succeed("ip -4 route get 1.1.1.1").split(" dev ")[1].split()[0]

    comma.wait_for_unit("multi-user.target")
    comma.wait_until_succeeds("ip netns exec home iw dev wlan2 info | grep 5180", timeout=60)
    comma.wait_until_succeeds("ip netns exec home iw dev wlan1 info | grep 2412", timeout=60)
    comma.wait_until_succeeds("ip -4 route get 1.1.1.1 | grep 'dev lte0'", timeout=30)

    with subtest("5 GHz at -62 dBm is better than 2.4 GHz at -41 dBm"):
        # The level is rx_rssi of the sender plus its power
        for phy in (1, 2):
            comma.succeed(f"ip netns exec home iw dev wlan{phy} set txpower fixed 0")
        signal(1, -41)
        signal(2, -62)
        comma.succeed("systemctl start wpa_supplicant-wlan0")
        comma.wait_until_succeeds(f"{WPA} status | grep wpa_state=COMPLETED", timeout=60)
        assert freq() == "5180", freq()
        comma.succeed(f"{WPA} scan; sleep 10")
        levels = scan_level(2412), scan_level(5180)
        assert levels == (-41, -62), levels
        assert freq() == "5180", freq()
        comma.wait_until_succeeds("ip -4 route show default dev wlan0 | grep 'metric 100 '", timeout=30)
        assert dev() == "wlan0"

    with subtest("a very weak 5 GHz signal: change to 2.4 GHz without a scan by us"):
        signal(2, -88)
        comma.wait_until_succeeds(f"{WPA} status | grep freq=2412", timeout=90)
        assert dev() == "wlan0"

    with subtest("5 GHz is good again"):
        signal(2, -55)
        comma.succeed(f"{WPA} scan")
        comma.wait_until_succeeds(f"{WPA} status | grep freq=5180", timeout=30)

    with subtest("Wi-Fi without internet: use LTE"):
        comma.fail(f"{LOG} | grep 'no internet, use'")
        comma.succeed("systemctl stop internet-home")
        comma.wait_until_succeeds(f"{LOG} | grep 'no internet, use lte0'", timeout=90)
        assert dev() == "lte0"
        comma.succeed(f"{WPA} status | grep wpa_state=COMPLETED")
        comma.succeed("ping -c1 -W3 10.1.0.1")
        # openpilot reads the network type here
        assert "lte0" in comma.succeed("sort -n -k7 /proc/net/route | awk '$2 == \"00000000\"' | head -1")
        comma.fail("ip -6 route get 2606:4700:4700::1111")

    with subtest("a new configuration of LTE does not stop the fallback"):
        comma.succeed("networkctl reconfigure lte0")
        comma.sleep(15)
        assert dev() == "lte0"

    with subtest("the internet works again: use Wi-Fi"):
        comma.succeed("systemctl start internet-home")
        comma.wait_until_succeeds(f"{LOG} | grep 'internet works again'", timeout=120)
        assert dev() == "wlan0"
        comma.fail("ip -4 route show proto 213 | grep .")
        comma.fail("ip -6 route show proto 213 | grep .")

    with subtest("no internet anywhere: stay on Wi-Fi"):
        comma.succeed("systemctl stop internet-home internet-lte")
        comma.sleep(60)
        assert dev() == "wlan0"

    with subtest("a stop of the service removes the route"):
        comma.succeed("systemctl start internet-lte")
        comma.wait_until_succeeds("ip -4 route show proto 213 | grep lte0", timeout=60)
        comma.succeed("systemctl stop nixpilot-wifi-fallback")
        assert dev() == "wlan0"
    print(comma.succeed(LOG))
  '';
}
