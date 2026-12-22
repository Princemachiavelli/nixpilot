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

    systemd.tmpfiles.rules = [
      "d /data 0755 comma comma -"
      "D /data/tmp 0755 comma comma -"
      "d /data/ssh 0755 comma comma -"
      "d /data/etc 0755 root root -"
      "d /data/etc/netplan 0755 root root -"
      "d /data/etc/NetworkManager 0755 root root -"
      "d /data/etc/NetworkManager/system-connections 0700 root root -"
      "f /data/etc/timezone 0644 root root -"
      "f /data/etc/localtime 0644 root root -"
      "d /data/persist 0755 root root -"
      "d /data/persist/hlos_rfs 0755 root root -"
      "d /data/persist/hlos_rfs/shared 0755 root root -"
      "d /data/persist/rfs 0755 root root -"
      "d /data/persist/rfs/shared 0755 root root -"
      "d /data/persist/rfs/msm 0755 root root -"
      "d /data/persist/rfs/msm/adsp 0755 root root -"
      "d /data/persist/rfs/msm/mpss 0755 root root -"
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
    networking.networkmanager.wifi = {
      backend = lib.mkDefault "iwd";
      powersave = false;
    };
    networking.wireless.iwd.settings =
      lib.mkIf (config.networking.networkmanager.wifi.backend == "iwd")
        {
          # Keep kernel wlan0 interface name (no recreate race with wifi-ap.nix) and use nl80211 EAPOL.
          DriverQuirks.DefaultInterface = "*";
          General.ControlPortOverNL80211 = true;
        };
    nixpilot.extraEnv = lib.mkIf (cfg.camera == "camss-pix") {
      CAMSS_MODE = cfg.cameraMode;
    };

    # Open-source mainline Qualcomm QRTR daemons (rmtfs, tqftpserv, pd-mapper, qrtr),
    # qbootctl (+ abctl compat shim), and mainline hardware diagnostics.
    environment.systemPackages = [
      abctlCompat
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
        path = [ pkgs.kmod ];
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
          ExecStart = "${npPkgs.pd-mapper}/bin/pd-mapper";
          Restart = "always";
          RestartSec = 1;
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
    };
  };
}
