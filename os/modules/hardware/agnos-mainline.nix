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
  alsaUtils = pkgs.alsa-utils.override {
    alsa-plugins = pkgs.runCommand "empty-alsa-plugins" { } "mkdir -p $out/lib/alsa-lib";
    withPipewireLib = false;
  };
  # Mainline SDM845 firmware subset (~4.8 MiB) from linux-firmware: WCN3990 Wi-Fi, Adreno 630 GPU, QCA BT,
  # plus the device-signed Adreno 630 zap shader (a630_zap.*, 29 KiB) from AGNOS so drm/msm initializes the 3D GPU.
  # Modem, ADSP, and Venus firmware come from the device's /firmware/image partition.
  mainlineFirmware = pkgs.runCommand "agnos-mainline-sdm845-firmware" { } ''
    mkdir -p $out/lib/firmware/ath10k/WCN3990/hw1.0 $out/lib/firmware/qcom $out/lib/firmware/qca
    cp -aL ${pkgs.linux-firmware}/lib/firmware/ath10k/WCN3990/hw1.0/{board-2.bin,firmware-5.bin,wlanmdsp.mbn} \
      $out/lib/firmware/ath10k/WCN3990/hw1.0/
    cp -aL ${pkgs.linux-firmware}/lib/firmware/qcom/a630_* $out/lib/firmware/qcom/
    cp -aL ${pkgs.linux-firmware}/lib/firmware/qca/crbtfw21.tlv* ${pkgs.linux-firmware}/lib/firmware/qca/crnv21.bin* \
      $out/lib/firmware/qca/
    cp -aL ${cfg.vendor}/lib/firmware/a630_zap.* $out/lib/firmware/
    cp -aL ${pkgs.wireless-regdb}/lib/firmware/regulatory.db* $out/lib/firmware/
  '';

  mainlineBootInit = pkgs.writeShellScript "nixpilot-mainline-boot" (
    builtins.readFile ./scripts/mainline-boot.sh
  );
  mainlineRmtfsStage = pkgs.writeShellScript "nixpilot-rmtfs-stage" (
    builtins.readFile ./scripts/rmtfs-stage.sh
  );
  mainlineWlanModemInit = pkgs.writeShellScript "nixpilot-wlan-modem-init" (
    builtins.readFile ./scripts/wlan-modem-init.sh
  );
in
{
  config = lib.mkIf (cfg.kernel == "agnos-mainline") {
    boot.kernelPackages = pkgs.agnosMainlineKernelPackagesFor cfg.camera;

    system.activationScripts.agnosHardwareMainline = lib.stringAfter [ "agnosHardware" ] ''
      # Point firmware_class.path directly at /firmware/image so pd-mapper (modemuw.jsn / adspua.jsn),
      # tqftpserv, and kernel remoteproc firmware loading find modem/ADSP/Venus/zap blobs directly,
      # while /lib/firmware exposes the linux-firmware subset (ath10k WCN3990, a630, qca BT).
      if [ -e /sys/module/firmware_class/parameters/path ]; then
        echo -n "/firmware/image" > /sys/module/firmware_class/parameters/path
      fi
      mkdir -p /lib && ln -sfn ${mainlineFirmware}/lib/firmware /lib/firmware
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
      SUBSYSTEM=="sound", KERNEL=="controlC0", ACTION=="add", RUN+="${pkgs.runtimeShell} -c 'PATH=${alsaUtils}/bin:${pkgs.coreutils}/bin ${cfg.commaUserspace}/comma/sound/init_audio.sh'"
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
    environment.etc."asound.conf".source = "${cfg.commaUserspace}/etc/asound.conf";
    networking.networkmanager.wifi.powersave = false;
    nixpilot.extraEnv = lib.mkIf (cfg.camera == "camss-pix") {
      CAMSS_MODE = cfg.cameraMode;
    };

    # Open-source mainline Qualcomm QRTR daemons (rmtfs, tqftpserv, pd-mapper, qrtr),
    # UFS BSG-capable abctl (commaUserspace.bin), and mainline hardware diagnostics.
    environment.systemPackages = [
      cfg.commaUserspace.bin
      pkgs.qrtr
      pkgs.tqftpserv
      pkgs.pd-mapper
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
          ExecStart = "${pkgs.tqftpserv}/bin/tqftpserv";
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
          ExecStart = "${pkgs.pd-mapper}/bin/pd-mapper";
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
