# Mainline Linux 7.3 hardware profile for comma four (mici, commaai/agnos-builder#779):
# native NixOS fileSystems, systemd-tmpfiles, udev rules, slim boot.service, and native
# Qualcomm QRTR systemd units (tqftpserv, pd-mapper, rmtfs) without closed vendor daemons.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
  npPkgs = cfg.pkgs;
  fwPkgs = cfg.firmwarePkgs;
  alsaUtils = npPkgs.alsa-utils-minimal;

  mainlineBootInit = pkgs.writeShellScript "nixpilot-mainline-boot" (
    builtins.readFile ./scripts/mainline-boot.sh
  );
  mainlineRmtfsStage = pkgs.writeShellScript "nixpilot-rmtfs-stage" (
    builtins.readFile ./scripts/rmtfs-stage.sh
  );
  mainlineWlanModemInit = pkgs.writeShellScript "nixpilot-wlan-modem-init" (
    builtins.readFile ./scripts/wlan-modem-init.sh
  );
  migrateWifiToWpa = pkgs.writeScript "migrate-wifi-to-wpa" ''
    #!${cfg.python}/bin/python3
    ${builtins.readFile ../scripts/migrate-wifi-to-wpa.py}
  '';
  chronyRouteWatcher = pkgs.writeShellScript "nixpilot-chrony-burst" ''
    set -u
    trigger_burst() {
      ${config.services.chrony.package}/bin/chronyc onoffline >/dev/null 2>&1 || true
      ${config.services.chrony.package}/bin/chronyc burst 4/4 >/dev/null 2>&1 || true
    }
    if ${pkgs.iproute2}/bin/ip route show default 2>/dev/null | ${pkgs.gnugrep}/bin/grep -q '^default '; then
      trigger_burst
    fi
    exec ${pkgs.iproute2}/bin/ip -o monitor route | while IFS= read -r line; do
      case "$line" in
        default\ *|unicast\ default\ *)
          trigger_burst
          ;;
      esac
    done
  '';

  # Compatibility shim translating legacy `abctl` flags to nixpkgs `qbootctl`
  # (keeps openpilot hardware.h, agnos.py, and flash.sh working without Python abctl).
  abctlCompat = pkgs.writeShellScriptBin "abctl" ''
    set -euo pipefail
    cmd=""
    arg=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --boot_slot|--set_success|--version)
          cmd="$1"
          shift
          ;;
        --set_active|--set_unbootable)
          cmd="$1"
          arg="''${2:?missing slot argument for $1}"
          shift 2
          ;;
        --dbg)
          shift 2
          ;;
        *)
          echo "abctl: unsupported argument: $1" >&2
          exit 2
          ;;
      esac
    done
    case "$cmd" in
      --boot_slot)
        for tok in $(cat /proc/cmdline 2>/dev/null || true); do
          case "$tok" in
            androidboot.slot_suffix=*)
              printf '%s\n' "''${tok#androidboot.slot_suffix=}"
              exit 0
              ;;
          esac
        done
        exec ${pkgs.qbootctl}/bin/qbootctl -x
        ;;
      --set_active)
        ${pkgs.qbootctl}/bin/qbootctl -s "$arg"
        slot="a"
        [ "$arg" = "1" ] && slot="b"
        echo "setting /dev/disk/by-partlabel/xbl_''${slot} lun as boot lun"
        ;;
      --set_success)
        exec ${pkgs.qbootctl}/bin/qbootctl -m
        ;;
      --set_unbootable)
        exec ${pkgs.qbootctl}/bin/qbootctl -u "$arg"
        ;;
      --version)
        echo "Version: v1.0 (qbootctl)"
        ;;
      *)
        echo "usage: abctl [--boot_slot | --set_active N | --set_success | --set_unbootable N]" >&2
        exit 2
        ;;
    esac
  '';
in
{
  config = lib.mkIf (cfg.kernel == "agnos-mainline") {
    boot.kernelPackages = npPkgs.agnosMainlineKernelPackagesFor cfg.camera;

    system.activationScripts.agnosHardwareMainline = lib.stringAfter [ "agnosHardware" ] ''
      # Point firmware_class.path directly at /firmware/image so pd-mapper (modemuw.jsn / adspua.jsn),
      # tqftpserv, and kernel remoteproc firmware loading find modem/ADSP/Venus/zap blobs directly,
      # while /lib/firmware exposes the linux-firmware subset (ath10k WCN3990, a630, qca BT).
      if [ -e /sys/module/firmware_class/parameters/path ]; then
        echo -n "/firmware/image" > /sys/module/firmware_class/parameters/path
      fi
      mkdir -p /lib && ln -sfn ${fwPkgs.mainlineFirmware}/lib/firmware /lib/firmware
    '';

    # Mainline Linux device permissions and symlinks (replaces boot.sh setup_devices & uevent-helper;
    # renderD* is 0666 so Nix sandbox builds with requiredSystemFeatures = [ "qcom-gpu" ] can open it)
    services.udev.extraRules = ''
      SUBSYSTEM=="drm", KERNEL=="card*", GROUP="gpu", MODE="0660"
      SUBSYSTEM=="drm", KERNEL=="renderD*", GROUP="gpu", MODE="0666"
      SUBSYSTEM=="dma_heap", GROUP="gpu", MODE="0660"
      SUBSYSTEM=="input", KERNEL=="event*|mouse*|mice", GROUP="input", MODE="0666"
      SUBSYSTEM=="spidev", MODE="0666"
      SUBSYSTEM=="i2c-dev", GROUP="gpio", MODE="0660"
      SUBSYSTEM=="gpio", KERNEL=="gpiochip*", GROUP="gpio", MODE="0660"
      SUBSYSTEM=="tty", KERNEL=="ttyHS*", GROUP="gpio", MODE="0660"
      SUBSYSTEM=="tty", KERNEL=="ttyHS1", SYMLINK+="ttyHS0"
      SUBSYSTEM=="tty", KERNEL=="ttyMSM*|ttyUSB*", GROUP="dialout", MODE="0660"
      SUBSYSTEM=="video4linux", GROUP="video", MODE="0660"
      SUBSYSTEM=="media", GROUP="video", MODE="0660"
      SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", MODE="0664"
      KERNEL=="rfkill", MODE="0664"
      SUBSYSTEM=="block", ENV{ID_PART_ENTRY_NAME}=="?*", SYMLINK+="block/bootdevice/by-name/$env{ID_PART_ENTRY_NAME}"
      SUBSYSTEM=="backlight", KERNEL=="panel0-backlight", ACTION=="add|change", RUN+="${pkgs.coreutils}/bin/chmod 0666 /sys$devpath/brightness /sys$devpath/bl_power"
      SUBSYSTEM=="leds", ACTION=="add", RUN+="${pkgs.coreutils}/bin/chgrp -f video /sys$devpath/brightness", RUN+="${pkgs.coreutils}/bin/chmod -f 0664 /sys$devpath/brightness"
      SUBSYSTEM=="sound", KERNEL=="controlC0", ACTION=="add", RUN+="${pkgs.runtimeShell} -c 'PATH=${alsaUtils}/bin:${pkgs.coreutils}/bin ${fwPkgs.commaUserspace}/comma/sound/init_audio.sh'"
    '';

    # Run after 99-systemd.rules to clear SYSTEMD_WANTS for masked systemd-backlight@ on panel0-backlight.
    services.udev.packages = [
      (pkgs.writeTextDir "lib/udev/rules.d/99-zz-nixpilot-backlight.rules" ''
        SUBSYSTEM=="backlight", KERNEL=="panel0-backlight", ENV{SYSTEMD_WANTS}=""
      '')
    ];

    # Native NixOS mounts replacing boot.sh's mount_* functions on mainline Linux 7.3.
    # Factory Qualcomm/comma GPT partitions use nofail + x-systemd.before=local-fs.target + 5s timeout
    # so real hardware mounts all partitions before local-fs.target while QEMU VM tests never hang.
    # (/cache is intentionally omitted now that systemd-pstore.service replaces agnos-debug.service.)
    fileSystems = {
      "/tmp" = {
        device = "tmpfs";
        fsType = "tmpfs";
        options = [
          "rw"
          "nosuid"
          "nodev"
          "size=150M"
          "nr_inodes=1M"
          "mode=1777"
        ];
      };
      "/dev/shm" = {
        device = "tmpfs";
        fsType = "tmpfs";
        options = [
          "nosuid"
          "nodev"
          "nr_inodes=1M"
        ];
      };
      "/dsp" = {
        device = "/dev/disk/by-partlabel/dsp_a";
        fsType = "ext4";
        noCheck = true;
        options = [
          "ro"
          "nofail"
          "x-systemd.device-timeout=5s"
          "x-systemd.before=local-fs.target"
        ];
      };
      "/firmware" = {
        device = "/dev/disk/by-partlabel/modem_a";
        fsType = "vfat";
        noCheck = true;
        options = [
          "ro"
          "nofail"
          "x-systemd.device-timeout=5s"
          "x-systemd.before=local-fs.target"
        ];
      };
      "/persist" = {
        device = "/dev/disk/by-partlabel/persist";
        fsType = "auto";
        noCheck = true;
        options = [
          "ro"
          "nosuid"
          "nodev"
          "noexec"
          "nofail"
          "x-systemd.device-timeout=5s"
          "x-systemd.before=local-fs.target"
        ];
      };
      "/data" = {
        device = "/dev/disk/by-partlabel/userdata";
        fsType = "ext4";
        noCheck = true;
        options = [
          "discard"
          "noatime"
          "nodiratime"
          "nosuid"
          "nodev"
          "nofail"
          "x-systemd.device-timeout=5s"
          "x-systemd.before=local-fs.target"
        ];
      };
    };

    # Only comma-owned paths under /data belong in tmpfiles (root-owned /data/{etc,persist}/*
    # subdirs are created in mainline-boot.sh to avoid systemd-tmpfiles unsafe-path-transition warnings).
    systemd.tmpfiles.rules = [
      "d /data 0755 comma comma -"
      "D /data/tmp 0755 comma comma -"
      "d /data/ssh 0755 comma comma -"
      "d /run/openpilot-tethering 0755 root root -"
      "w- /sys/class/firmware/timeout - - - - 1"
    ];

    users.groups = {
      render = { };
      i2c = { };
    };
    users.users.comma.extraGroups = [
      "render"
      "input"
      "i2c"
    ];
    environment.etc."asound.conf".source = "${fwPkgs.commaUserspace}/etc/asound.conf";
    nixpilot.cellularMode = lib.mkDefault "ecm";

    # Replace NetworkManager + D-Bus Wi-Fi stack with systemd-networkd (Varlink) + wpa_supplicant
    # Unix control socket + hostapd (commaai/openpilot#37752).
    networking.networkmanager.enable = lib.mkForce false;
    networking.useNetworkd = lib.mkDefault true;
    # Enable stateful firewall on mainline (Linux 7.3): allow SSH, mDNS (via avahi.openFirewall),
    # and openpilot hotspot DHCP; Tailscale, wifi-ap, nav-bridge, and jetlink open their own ports.
    # Loose reverse-path filtering is already handled by sysctl net.ipv4.conf.all.rp_filter = 2
    # (avoids requiring xt_rpfilter in the mainline kernel config).
    networking.firewall = {
      enable = lib.mkOverride 900 true;
      checkReversePath = false;
      allowedTCPPorts = [ 22 ];
      allowedUDPPorts = [ 67 ];
    };
    services.avahi.openFirewall = lib.mkDefault true;
    systemd.network.wait-online.enable = lib.mkDefault false;
    systemd.network.networks = {
      "20-wlan0" = {
        matchConfig = {
          Type = "wlan";
          Driver = "ath10k_snoc";
          WLANInterfaceType = "station";
        };
        networkConfig = {
          DHCP = "yes";
          IgnoreCarrierLoss = "3s";
        };
        dhcpV4Config = {
          RouteMetric = 100;
          UseHostname = false;
        };
        ipv6AcceptRAConfig.RouteMetric = 100;
        linkConfig.RequiredForOnline = "no";
      };
      "30-cellular-ecm" = lib.mkIf (cfg.cellularMode == "ecm") {
        matchConfig.Driver = "cdc_ether";
        networkConfig.DHCP = "yes";
        dhcpV4Config = {
          RouteMetric = 1000;
          UseHostname = false;
        };
        ipv6AcceptRAConfig.RouteMetric = 1000;
        linkConfig.RequiredForOnline = "no";
      };
      "40-usb-tether" = {
        matchConfig.Driver = "rndis_host cdc_ncm";
        networkConfig.DHCP = "yes";
        dhcpV4Config = {
          RouteMetric = 200;
          UseHostname = false;
        };
        ipv6AcceptRAConfig.RouteMetric = 200;
        linkConfig.RequiredForOnline = "no";
      };
      "50-wired" = {
        matchConfig = {
          Type = "ether";
          Driver = "!cdc_ether !rndis_host !cdc_ncm !g_ether";
        };
        networkConfig.DHCP = "yes";
        dhcpV4Config = {
          RouteMetric = 150;
          UseHostname = false;
        };
        ipv6AcceptRAConfig.RouteMetric = 150;
        linkConfig.RequiredForOnline = "no";
      };
      # Leave ConfigFS USB Ethernet gadget (usb-gadget.nix) and legacy ppp/wwan unmanaged.
      "60-usb-gadget-unmanaged" = {
        matchConfig.Type = "gadget ppp wwan";
        linkConfig.Unmanaged = true;
      };
    };

    nixpilot.extraEnv = lib.mkIf (cfg.camera == "camss-pix") {
      CAMSS_MODE = cfg.cameraMode;
    };

    # Open-source mainline Qualcomm QRTR daemons (rmtfs, tqftpserv, pd-mapper, qrtr),
    # qbootctl (+ abctl compat shim), hostapd (for openpilot UI tethering), and hardware diagnostics.
    environment.systemPackages = [
      abctlCompat
      pkgs.hostapd
      pkgs.wpa_supplicant
      pkgs.qrtr
      npPkgs.tqftpserv
      npPkgs.pd-mapper
      pkgs.rmtfs
      pkgs.qbootctl
      pkgs.libgpiod
      (pkgs.v4l-utils.override {
        withGUI = false;
        withBPF = false;
      })
      pkgs.i2c-tools
      pkgs.iw
      pkgs.ethtool
      pkgs.kmod
      pkgs.iproute2
    ];

    systemd.services = {
      # Slim mainline hardware-init boot.service (replaces boot.sh once fileSystems/tmpfiles/udev
      # own mounts, permissions, and hostname; preserves the boot.service unit name for all callers).
      boot = {
        description = "SDM845 mainline hardware init (ADSP remoteproc, TLMM GPIOs, DSI wake)";
        after = [
          "local-fs.target"
          "sys-kernel-debug.mount"
        ];
        before = [
          "sysinit.target"
          "shutdown.target"
        ];
        conflicts = [ "shutdown.target" ];
        wantedBy = [ "sysinit.target" ];
        unitConfig.DefaultDependencies = false;
        path = [
          pkgs.kmod
          pkgs.coreutils
        ];
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = "${mainlineBootInit}";
          TimeoutStopSec = 1;
        };
      };

      # Native systemd replacement for mainline wifi.sh (in-kernel Linux 7.3 QRTR nameserver
      # replaces qrtr-ns; each Qualcomm daemon is supervised directly by systemd).
      nixpilot-rmtfs-stage = {
        description = "Stage compact 2 MiB EFS copies in /run/rmtfs for Qualcomm rmtfs";
        after = [
          "boot.service"
          "local-fs.target"
          "firmware.mount"
        ];
        wants = [ "boot.service" ];
        before = [ "shutdown.target" ];
        conflicts = [ "shutdown.target" ];
        restartIfChanged = false;
        stopIfChanged = false;
        unitConfig = {
          DefaultDependencies = false;
          ConditionPathExists = "/firmware/image";
        };
        path = [
          pkgs.kmod
          pkgs.coreutils
        ];
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = "${mainlineRmtfsStage}";
        };
      };

      tqftpserv = {
        description = "Qualcomm QRTR TFTP server";
        after = [ "nixpilot-rmtfs-stage.service" ];
        requires = [ "nixpilot-rmtfs-stage.service" ];
        before = [ "shutdown.target" ];
        conflicts = [ "shutdown.target" ];
        restartIfChanged = false;
        stopIfChanged = false;
        unitConfig = {
          DefaultDependencies = false;
          ConditionPathExists = "/firmware/image";
        };
        serviceConfig = {
          ExecStart = "${npPkgs.tqftpserv}/bin/tqftpserv";
          StateDirectory = "tqftpserv";
          Restart = "always";
          RestartSec = 1;
          ProtectSystem = "strict";
          ReadWritePaths = [
            "-/data/persist"
            "/var/lib/tqftpserv"
          ];
          ProtectHome = true;
          PrivateTmp = true;
          PrivateDevices = true;
          ProtectKernelTunables = true;
          ProtectKernelModules = true;
          ProtectControlGroups = true;
          RestrictNamespaces = true;
          LockPersonality = true;
          RestrictAddressFamilies = [
            "AF_QIPCRTR"
            "AF_UNIX"
          ];
        };
      };

      pd-mapper = {
        description = "Qualcomm QRTR Protection Domain mapper";
        after = [ "nixpilot-rmtfs-stage.service" ];
        requires = [ "nixpilot-rmtfs-stage.service" ];
        before = [ "shutdown.target" ];
        conflicts = [ "shutdown.target" ];
        restartIfChanged = false;
        stopIfChanged = false;
        unitConfig = {
          DefaultDependencies = false;
          ConditionPathExists = "/firmware/image";
        };
        serviceConfig = {
          DynamicUser = true;
          AmbientCapabilities = [ "CAP_NET_ADMIN" ];
          CapabilityBoundingSet = [ "CAP_NET_ADMIN" ];
          ExecStart = "${npPkgs.pd-mapper}/bin/pd-mapper";
          Restart = "always";
          RestartSec = 1;
          ProtectSystem = "strict";
          ProtectHome = true;
          PrivateTmp = true;
          PrivateDevices = true;
          ProtectKernelTunables = true;
          ProtectKernelModules = true;
          ProtectControlGroups = true;
          RestrictNamespaces = true;
          LockPersonality = true;
          RestrictAddressFamilies = [
            "AF_QIPCRTR"
            "AF_UNIX"
          ];
        };
      };

      rmtfs = {
        description = "Qualcomm QRTR Remote Filesystem service";
        after = [
          "nixpilot-rmtfs-stage.service"
          "tqftpserv.service"
          "pd-mapper.service"
        ];
        requires = [ "nixpilot-rmtfs-stage.service" ];
        wants = [
          "tqftpserv.service"
          "pd-mapper.service"
        ];
        before = [ "shutdown.target" ];
        conflicts = [ "shutdown.target" ];
        restartIfChanged = false;
        stopIfChanged = false;
        unitConfig = {
          DefaultDependencies = false;
          ConditionPathExists = "/firmware/image";
        };
        serviceConfig = {
          ExecStart = "${pkgs.rmtfs}/bin/rmtfs -o /run/rmtfs -s";
          Restart = "always";
          RestartSec = 1;
          ProtectSystem = "strict";
          ReadWritePaths = [ "/run/rmtfs" ];
          ProtectHome = true;
          PrivateTmp = true;
          ProtectKernelTunables = true;
          ProtectKernelModules = true;
          ProtectControlGroups = true;
          RestrictNamespaces = true;
          LockPersonality = true;
          RestrictAddressFamilies = [
            "AF_QIPCRTR"
            "AF_UNIX"
          ];
        };
      };

      nixpilot-wlan-modem = {
        description = "Boot SDM845 modem remoteproc and ath10k_snoc Wi-Fi";
        after = [
          "tqftpserv.service"
          "pd-mapper.service"
          "rmtfs.service"
        ];
        requires = [
          "tqftpserv.service"
          "pd-mapper.service"
          "rmtfs.service"
        ];
        before = [ "shutdown.target" ];
        conflicts = [ "shutdown.target" ];
        wantedBy = [ "multi-user.target" ];
        restartIfChanged = false;
        stopIfChanged = false;
        unitConfig = {
          DefaultDependencies = false;
          ConditionPathExists = "/firmware/image";
        };
        path = [
          pkgs.kmod
          pkgs.iproute2
          pkgs.coreutils
        ];
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = "${mainlineWlanModemInit}";
        };
      };

      lte.path = [
        pkgs.libgpiod
        pkgs.gawk
        pkgs.gnused
      ];

      # Standalone wpa_supplicant on wlan0 with plain Unix control socket (/run/wpa_supplicant/wlan0,
      # GROUP=netdev) — zero D-Bus dependency; openpilot WifiManager speaks directly to it.
      wpa_supplicant-wlan0 = lib.mkIf (!config.networking.networkmanager.enable) {
        description = "WPA supplicant for wlan0 (Unix control socket, no D-Bus)";
        after = [
          "boot.service"
          "nixpilot-wlan-modem.service"
        ];
        wants = [ "nixpilot-wlan-modem.service" ];
        before = [ "network.target" ];
        wantedBy = [ "multi-user.target" ];
        reloadIfChanged = true;
        stopIfChanged = false;
        serviceConfig = {
          ExecStartPre = [
            "-${migrateWifiToWpa}"
            "${pkgs.bash}/bin/bash -c 'for _ in $(${pkgs.coreutils}/bin/seq 1 60); do [ -d /sys/class/net/wlan0 ] && exit 0; ${pkgs.coreutils}/bin/sleep 0.25; done; exit 0'"
          ];
          ExecStart = "${pkgs.wpa_supplicant}/bin/wpa_supplicant -i wlan0 -c /data/etc/wpa_supplicant/wpa_supplicant-wlan0.conf -s";
          ExecReload = "${pkgs.coreutils}/bin/kill -HUP $MAINPID";
          RuntimeDirectory = "wpa_supplicant";
          RuntimeDirectoryMode = "0750";
          Group = "netdev";
          Restart = "on-failure";
          RestartSec = 2;
          ProtectSystem = "strict";
          ReadWritePaths = [
            "-/data/etc"
            "/run/wpa_supplicant"
          ];
          ProtectHome = true;
          PrivateTmp = true;
          ProtectKernelTunables = true;
          ProtectKernelModules = true;
          ProtectControlGroups = true;
          RestrictNamespaces = true;
          LockPersonality = true;
        };
      };

      # Instant NTP burst whenever any interface (wlan0, ECM usb0, eth*, USB tether) installs a default route.
      nixpilot-chrony-burst =
        lib.mkIf (config.services.chrony.enable && !config.networking.networkmanager.enable)
          {
            description = "Trigger chronyd burst immediately when a default route appears";
            after = [ "chronyd.service" ];
            wants = [ "chronyd.service" ];
            wantedBy = [ "multi-user.target" ];
            serviceConfig = {
              User = "chrony";
              Group = "chrony";
              ExecStart = "${chronyRouteWatcher}";
              Restart = "always";
              RestartSec = 2;
              NoNewPrivileges = true;
              ProtectSystem = "strict";
              ReadWritePaths = [ "/run/chrony" ];
              ProtectHome = true;
              PrivateTmp = true;
              PrivateDevices = true;
              ProtectKernelTunables = true;
              ProtectKernelModules = true;
              ProtectControlGroups = true;
              RestrictNamespaces = true;
              LockPersonality = true;
              RestrictAddressFamilies = [
                "AF_NETLINK"
                "AF_UNIX"
              ];
            };
          };
    };
  };
}
