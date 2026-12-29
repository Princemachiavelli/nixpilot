# Local HTTP bridge for pushing NavDestination over Tailscale / LAN (iPhone Shortcuts, Apple Maps Share Sheet).
#
# Runs as user `comma` so it writes `/data/params/d/NavDestination` via openpilot Params and reads
# non-blocking `gpsLocation*` / `navInstruction` status over msgq.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.navBridge;
  np = config.nixpilot;
  inherit (import ./lib/sandbox.nix { inherit lib; }) mkMainlineSandbox;
  navBridgeScript = pkgs.writeScript "nixpilot-nav-bridge" ''
    #!${np.python}/bin/python3
    ${builtins.readFile ../../pkgs/nixpilot-nav-bridge/nav_bridge.py}
  '';
  bleDbusPolicy = pkgs.writeTextDir "share/dbus-1/system.d/nixpilot-nav-bridge.conf" ''
    <!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-BUS Bus Configuration 1.0//EN"
     "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
    <busconfig>
      <policy user="comma">
        <allow own="com.nixpilot.NavBridge"/>
        <allow send_destination="org.bluez"/>
        <allow send_interface="org.bluez.GattManager1"/>
        <allow send_interface="org.bluez.LEAdvertisingManager1"/>
        <allow send_interface="org.bluez.Adapter1"/>
        <allow send_interface="org.bluez.GattService1"/>
        <allow send_interface="org.bluez.GattCharacteristic1"/>
        <allow send_interface="org.bluez.LEAdvertisement1"/>
      </policy>
      <policy user="root">
        <allow send_destination="com.nixpilot.NavBridge"/>
      </policy>
    </busconfig>
  '';
in
{
  options.nixpilot.navBridge = {
    enable = lib.mkEnableOption "local HTTP NavDestination bridge (Tailscale / LAN)";
    bindAddress = lib.mkOption {
      type = lib.types.str;
      default = "0.0.0.0";
      description = "Address for nixpilot-nav-bridge HTTP listener (reachable on Tailscale and LAN).";
    };
    port = lib.mkOption {
      type = lib.types.port;
      default = 8082;
      description = "TCP port for nixpilot-nav-bridge HTTP listener.";
    };
    bluetooth = {
      enable = lib.mkEnableOption "BlueZ BLE GATT peripheral for offline Bluefy Web Bluetooth HUD";
      adapter = lib.mkOption {
        type = lib.types.str;
        default = "hci0";
        description = "BlueZ HCI adapter name for BLE GATT advertising.";
      };
      intervalSeconds = lib.mkOption {
        type = lib.types.float;
        default = 0.25;
        description = "BLE telemetry notification interval in seconds (default 0.25 = 4 Hz).";
      };
    };
  };

  config = lib.mkIf cfg.enable (
    lib.mkMerge [
      {
        networking.firewall.allowedTCPPorts = [ cfg.port ];

        # Socket-activated on demand: 0ms / 0 RAM at boot; systemd listens on bindAddress:port and
        # spawns nixpilot-nav-bridge.service on first HTTP connection (exits cleanly after 15m idle).
        systemd.sockets.nixpilot-nav-bridge = {
          description = "HTTP listener socket for nixpilot-nav-bridge (Tailscale / LAN)";
          wantedBy = [ "sockets.target" ];
          socketConfig = {
            ListenStream = "${cfg.bindAddress}:${toString cfg.port}";
            ReusePort = true;
          };
        };

        # Mainline systemd sandboxing is applied conditionally via mkMainlineSandbox (omitted on AGNOS 4.9).
        systemd.services.nixpilot-nav-bridge = {
          description = "Local HTTP bridge for openpilot NavDestination (Tailscale / LAN)";
          after = [ "boot.service" ];
          environment = {
            PYTHONDONTWRITEBYTECODE = "1";
            PYTHONPATH = np.openpilotPythonPath;
          };
          serviceConfig = {
            User = "comma";
            Group = "comma";
            Nice = 10;
            ExecStart = "${navBridgeScript} --bind ${lib.escapeShellArg cfg.bindAddress} --port ${toString cfg.port} --idle-timeout 900";
            Restart = "on-failure";
            RestartSec = "3s";
          }
          // lib.optionalAttrs (config.nixpilot.isMainline or false) {
            Type = "notify";
            WatchdogSec = "60s";
          }
          // mkMainlineSandbox {
            enable = config.nixpilot.isMainline or false;
            rwPaths = [
              "/data"
              "/dev/shm"
            ];
            privateDevices = true;
            addressFamilies = [
              "AF_UNIX"
              "AF_INET"
              "AF_INET6"
            ];
          };
        };
      }

      (lib.mkIf cfg.bluetooth.enable {
        # BLE-only peripheral mode avoids Classic BT HFP/A2DP interference with CarPlay / head unit.
        hardware.bluetooth = {
          enable = lib.mkDefault true;
          powerOnBoot = lib.mkDefault true;
          settings = {
            General = {
              Name = lib.mkDefault "nixpilot";
              ControllerMode = lib.mkDefault "le";
              FastConnectable = lib.mkDefault true;
              Experimental = lib.mkDefault true;
            };
            Policy = {
              AutoEnable = lib.mkDefault true;
            };
          };
        };

        services.dbus.packages = [ bleDbusPolicy ];

        # Mainline WCN3990 (hci_qca) boots with HCI_QUIRK_INVALID_BDADDR ("unconfigured controller"
        # waiting for a public BD address). Assign a deterministic locally-administered MAC derived
        # from wlan0 (or machine-id) so bluetoothd brings hci0 up automatically on every boot.
        systemd.services.nixpilot-bt-init = {
          description = "Assign deterministic public BD address to unconfigured WCN3990 HCI adapter";
          wantedBy = [
            "bluetooth.target"
            "multi-user.target"
          ];
          after = [
            "bluetooth.service"
            "sys-subsystem-net-devices-wlan0.device"
          ];
          before = [ "nixpilot-nav-bridge-ble.service" ];
          wants = [ "bluetooth.service" ];
          path = [
            pkgs.bluez
            pkgs.coreutils
            pkgs.gnugrep
            pkgs.gnused
          ];
          serviceConfig = {
            Type = "oneshot";
            RemainAfterExit = true;
          };
          script = ''
            idx="${lib.removePrefix "hci" cfg.bluetooth.adapter}"
            for _ in $(seq 1 20); do
              [ -d "/sys/class/bluetooth/${cfg.bluetooth.adapter}" ] && break
              sleep 0.25
            done
            if btmgmt config 2>/dev/null | grep -q "${cfg.bluetooth.adapter}:"; then
              if [ -r /sys/class/net/wlan0/address ]; then
                wlan=$(cat /sys/class/net/wlan0/address)
                b0=$(printf '%02x' $(( (0x''${wlan%%:*} | 0x02) & 0xfe )))
                mac="''${b0}:''${wlan#*:}"
              else
                mid=$(sha256sum /etc/machine-id 2>/dev/null | cut -c1-12 || echo "020af5000001")
                b0=$(printf '%02x' $(( (0x''${mid:0:2} | 0x02) & 0xfe )))
                mac="''${b0}:''${mid:2:2}:''${mid:4:2}:''${mid:6:2}:''${mid:8:2}:''${mid:10:2}"
              fi
              btmgmt --index "$idx" public-addr "$mac" || true
              sleep 0.5
            fi
            btmgmt --index "$idx" power on || true
            btmgmt --index "$idx" connectable on || true
          '';
        };

        systemd.services.nixpilot-nav-bridge-ble = {
          description = "BLE GATT peripheral for nixpilot Nav Companion HUD (Bluefy offline mode)";
          wantedBy = [
            "bluetooth.target"
            "multi-user.target"
          ];
          after = [
            "bluetooth.service"
            "nixpilot-bt-init.service"
            "dbus.service"
            "boot.service"
          ];
          wants = [
            "bluetooth.service"
            "nixpilot-bt-init.service"
          ];
          unitConfig = {
            StartLimitIntervalSec = 60;
            StartLimitBurst = 5;
          };
          environment = {
            PYTHONDONTWRITEBYTECODE = "1";
            PYTHONPATH = np.openpilotPythonPath;
          };
          serviceConfig = {
            User = "comma";
            Group = "comma";
            Nice = 15;
            MemoryMax = "96M";
            ExecStart = "${navBridgeScript} --ble-only --ble-adapter ${lib.escapeShellArg cfg.bluetooth.adapter} --ble-interval ${toString cfg.bluetooth.intervalSeconds}";
            Restart = "on-failure";
            RestartSec = "3s";
          }
          // lib.optionalAttrs (config.nixpilot.isMainline or false) {
            Type = "notify";
            WatchdogSec = "60s";
          }
          // mkMainlineSandbox {
            enable = config.nixpilot.isMainline or false;
            rwPaths = [
              "/data"
              "/dev/shm"
            ];
            privateDevices = true;
            addressFamilies = [
              "AF_UNIX"
              "AF_INET"
              "AF_INET6"
            ];
          };
        };
      })
    ]
  );
}
