# NixOS VM test of nixpilot-open-wifi (os/modules/open-wifi.nix) with simulated radios (mac80211_hwsim):
#   - an unknown open network with a click-through portal: the uplink stays in use until the portal is passed
#   - SSH is blocked on the open network, and allowed on the saved WPA2 network
#   - it goes back to the saved network, does nothing onroad, and does not fill in forms
{ pkgs }:
let
  # Access point, DHCP, DNS (each name is the portal) and web server of one network, in its own namespace
  portal = pkgs.writeText "portal.py" ''
    import sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from pathlib import Path

    name, field = sys.argv[1], sys.argv[2]
    accepted = Path(f"/tmp/{name}-accepted")

    class H(BaseHTTPRequestHandler):
      def answer(self, code, body=b"", location=None):
        self.send_response(code)
        if location:
          self.send_header("Location", location)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

      def do_GET(self):
        if self.path == "/generate_204":
          self.answer(204) if accepted.exists() else self.answer(302, location="http://login.portal.test/")
        else:
          self.answer(200, f"<form method=post action=/ok>{field}<input type=checkbox name=terms><button>Accept</button></form>".encode())

      def do_POST(self):
        accepted.write_text(self.rfile.read(int(self.headers["Content-Length"])).decode())
        self.answer(200, b"welcome")

    HTTPServer(("0.0.0.0", 80), H).serve_forever()
  '';
  ap =
    {
      ns,
      phy,
      ssid,
      subnet,
      secret ? null,
      field ? "",
    }:
    let
      hostapdConf = pkgs.writeText "hostapd-${ns}.conf" (
        ''
          interface=wlan${toString phy}
          driver=nl80211
          ssid=${ssid}
          hw_mode=g
          channel=1
        ''
        + pkgs.lib.optionalString (secret != null) ''
          wpa=2
          wpa_key_mgmt=WPA-PSK
          rsn_pairwise=CCMP
          wpa_passphrase=${secret}
        ''
      );
      nsExec = "${pkgs.iproute2}/bin/ip netns exec ${ns}";
    in
    {
      "ap-${ns}-net" = {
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
          ip netns add ${ns}
          iw phy phy${toString phy} set netns name ${ns}
          ip -n ${ns} link set lo up
          ip -n ${ns} link set wlan${toString phy} up
          ip -n ${ns} addr add ${subnet}.1/24 dev wlan${toString phy}
        '';
      };
      # The test starts these
      "ap-${ns}" = {
        requires = [ "ap-${ns}-net.service" ];
        after = [ "ap-${ns}-net.service" ];
        serviceConfig.ExecStart = "${nsExec} ${pkgs.hostapd}/bin/hostapd ${hostapdConf}";
      };
      "dhcp-${ns}" = {
        requires = [ "ap-${ns}-net.service" ];
        after = [ "ap-${ns}-net.service" ];
        wantedBy = [ "multi-user.target" ];
        serviceConfig.ExecStart = "${nsExec} ${pkgs.dnsmasq}/bin/dnsmasq -k -C /dev/null --pid-file= --user=root --bind-interfaces --interface=wlan${toString phy} --no-resolv --no-hosts --address=/#/${subnet}.1 --dhcp-leasefile=/tmp/${ns}.leases --dhcp-range=${subnet}.50,${subnet}.60,1h";
      };
      "web-${ns}" = {
        requires = [ "ap-${ns}-net.service" ];
        after = [ "ap-${ns}-net.service" ];
        wantedBy = [ "multi-user.target" ];
        serviceConfig.ExecStart = "${nsExec} ${pkgs.python3}/bin/python3 ${portal} ${ns} '${field}'";
      };
    };
in
pkgs.testers.runNixOSTest {
  name = "os-nixos-open-wifi";
  nodes.comma =
    { lib, ... }:
    {
      imports = [ ../../os/modules/open-wifi.nix ];
      # The only option of comma-system.nix that the module needs
      options.nixpilot.python = lib.mkOption { default = pkgs.python312; };

      config = {
        nixpilot.openWifi = {
          enable = true;
          graceSeconds = 5;
          probeUrls = [ "http://probe.test/generate_204" ];
        };
        boot.kernelModules = [ "mac80211_hwsim" ];
        boot.extraModprobeConfig = "options mac80211_hwsim radios=4";
        networking = {
          usePredictableInterfaceNames = false;
          useNetworkd = true;
          useDHCP = false;
          nftables.enable = true;
          firewall.allowedTCPPorts = [ 22 ];
        };
        services.openssh.enable = true;
        services.resolved.enable = true;
        systemd.network.wait-online.enable = false;
        systemd.network.networks = {
          "20-wlan0" = {
            matchConfig.Name = "wlan0";
            networkConfig.DHCP = "yes";
            dhcpV4Config.RouteMetric = 100;
          };
          # The cellular uplink
          "30-uplink" = {
            matchConfig.Name = "uplink0";
            address = [ "10.99.0.2/24" ];
            routes = [
              {
                Gateway = "10.99.0.1";
                Metric = 1000;
              }
            ];
          };
        };
        systemd.network.netdevs."30-uplink".netdevConfig = {
          Name = "uplink0";
          Kind = "dummy";
        };
        environment.etc."wpa.conf".text = ''
          ctrl_interface=DIR=/run/wpa_supplicant
          update_config=1
          autoscan=periodic:3
          network={
            ssid="home"
            psk="correct horse"
          }
        '';
        systemd.services = lib.mkMerge [
          {
            wpa_supplicant-wlan0 = {
              bindsTo = [ "sys-subsystem-net-devices-wlan0.device" ];
              after = [ "sys-subsystem-net-devices-wlan0.device" ];
              wantedBy = [ "multi-user.target" ];
              serviceConfig.RuntimeDirectory = "wpa_supplicant";
              serviceConfig.ExecStart = "${pkgs.wpa_supplicant}/bin/wpa_supplicant -i wlan0 -c /etc/wpa.conf";
            };
          }
          (ap {
            ns = "cafe";
            phy = 1;
            ssid = "Test Coffee";
            subnet = "10.1.0";
          })
          (ap {
            ns = "home";
            phy = 2;
            ssid = "home";
            subnet = "10.2.0";
            secret = "correct horse";
          })
          (ap {
            ns = "hotel";
            phy = 3;
            ssid = "Test Hotel";
            subnet = "10.3.0";
            field = "<input type=email name=mail>";
          })
        ];
        environment.systemPackages = [
          pkgs.iw
          pkgs.netcat
          pkgs.nftables
          pkgs.wpa_supplicant
        ];
        virtualisation.memorySize = 1536;
        system.stateVersion = "26.11";
      };
    };

  testScript = ''
    LOG = "journalctl -u nixpilot-open-wifi -o cat --no-pager"

    WPA = "wpa_cli -s /tmp -p /run/wpa_supplicant -i wlan0"

    def default_dev():
        return comma.succeed("ip -4 route get 1.1.1.1").split(" dev ")[1].split()[0]

    def ssh_from(ns):
        ip = comma.succeed("ip -4 -o addr show wlan0").split("inet ")[1].split("/")[0]
        return comma.execute(f"ip netns exec {ns} nc -z -w 3 {ip} 22")[0] == 0

    def offroad(v):
        comma.succeed(f"mkdir -p /data/params/d && echo -n {v} > /data/params/d/IsOffroad")

    offroad(0)
    comma.wait_for_unit("multi-user.target")
    comma.wait_for_unit("wpa_supplicant-wlan0.service")
    comma.succeed("nft list table inet nixpilot-open-wifi")

    with subtest("onroad: no open network"):
        comma.succeed("systemctl start ap-cafe")
        comma.sleep(20)
        comma.fail(f"{LOG} | grep 'join open network'")
        assert default_dev() == "uplink0"

    with subtest("offroad: join, pass the portal, then use the network"):
        # Hold the portal page back, to look at the time before the click
        comma.succeed("systemctl kill -s STOP web-cafe")
        offroad(1)
        comma.wait_until_succeeds("ip -4 route show default dev wlan0 | grep 'metric 2000'", timeout=60)
        assert default_dev() == "uplink0", "the portal took the default route"
        comma.succeed("systemctl kill -s CONT web-cafe")
        comma.wait_until_succeeds(f"{LOG} | grep 'Test Coffee: internet works'", timeout=60)
        comma.wait_until_succeeds("ip -4 route show default dev wlan0 | grep 'metric 100 '", timeout=30)
        assert default_dev() == "wlan0"
        assert comma.succeed("cat /tmp/cafe-accepted") == "terms=on"

    with subtest("SSH is blocked on the open network"):
        comma.succeed(f"{WPA} list_networks | grep 'Test Coffee'")
        assert not ssh_from("cafe")
        # Only the lock blocks it
        comma.succeed("nft list table inet nixpilot-open-wifi > /tmp/lock.nft; nft delete table inet nixpilot-open-wifi")
        assert ssh_from("cafe")
        comma.succeed("nft -f /tmp/lock.nft")
        assert not ssh_from("cafe")

    with subtest("onroad: leave the open network"):
        offroad(0)
        comma.wait_until_succeeds(f"{LOG} | grep 'leave Test Coffee: onroad'", timeout=30)
        comma.wait_until_fails(f"{WPA} list_networks | grep 'Test Coffee'", timeout=10)
        offroad(1)
        comma.wait_until_succeeds("ip -4 route show default dev wlan0 | grep 'metric 100 '", timeout=60)

    with subtest("the saved network comes back"):
        comma.succeed("systemctl start ap-home; systemctl stop ap-cafe")
        comma.wait_until_succeeds(f"{WPA} status | grep -x ssid=home", timeout=90)
        comma.wait_until_succeeds("ip -4 route show default dev wlan0 | grep 'via 10.2.0.1.*metric 100 '", timeout=30)
        comma.wait_until_fails("nft list table inet nixpilot-open-wifi", timeout=20)
        assert ssh_from("home")
        comma.fail(f"{WPA} list_networks | grep 'Test Coffee'")

    with subtest("a form with an email field is not sent"):
        comma.succeed("systemctl start ap-hotel; systemctl stop ap-home")
        comma.wait_until_succeeds(f"{LOG} | grep 'leave Test Hotel: no internet'", timeout=120)
        comma.fail("test -e /tmp/hotel-accepted")
        comma.succeed("nft list table inet nixpilot-open-wifi")
        assert default_dev() == "uplink0"

    with subtest("a stop of the lock opens the interface again"):
        comma.succeed("systemctl stop nixpilot-open-wifi-lock")
        comma.fail("nft list table inet nixpilot-open-wifi")
        comma.fail("systemctl is-active nixpilot-open-wifi")
    print(comma.succeed(LOG))
  '';
}
