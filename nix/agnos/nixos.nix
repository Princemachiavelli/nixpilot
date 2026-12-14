# NixOS in place of AGNOS on the comma device: the AGNOS kernel, comma's userspace and the Qualcomm blobs,
# with the AGNOS boot flow (ABL boots boot.img without initrd, the kernel mounts the system partition and
# starts /sbin/init). Proof of concept: built and compared with AGNOS (agnos-compare), not booted yet.
{ config, lib, pkgs, modulesPath, ... }:
let
  cfg = config.agnos;

  # agnos-builder userspace/services.sh: enabled comma units -> target
  commaUnits = {
    boot = "local-fs.target";
    comma = "multi-user.target";
    agnos-debug = "multi-user.target";
    ultimate_provisioning = "multi-user.target";
    lte = "multi-user.target";
    modem = "multi-user.target";
    magic = "multi-user.target";
    wifi = "multi-user.target";
    power_monitor = "multi-user.target";
    power_drop_monitor = "multi-user.target";
    brightnessd = "multi-user.target";
    uevent-helper = "multi-user.target";
    ssh-param-watcher = "multi-user.target";
    adb-param-watcher = "multi-user.target";
    avahi-ssh-publish = "multi-user.target";
  };
in
{
  options.agnos = {
    vendor = lib.mkOption { type = lib.types.package; description = "Qualcomm blobs (vendor.nix)"; };
    commaUserspace = lib.mkOption { type = lib.types.package; description = "comma's scripts and units"; };
    python = lib.mkOption { type = lib.types.package; description = "Python for openpilot, at /usr/local/venv"; };
    openpilot = lib.mkOption { type = lib.types.package; description = "openpilot built for the device"; };
  };

  imports = [ "${modulesPath}/profiles/minimal.nix" ];

  config = {
    system.stateVersion = "26.11";
    nixpkgs.config.allowUnfreePredicate = p: lib.getName p == "agnos-vendor";
    networking.hostName = "comma";

    # --- boot: ABL -> boot.img (kernel + dtb, no initrd) -> kernel mounts system_<slot> -> /sbin/init
    boot.kernelPackages = pkgs.linuxPackagesFor pkgs.agnosKernel;
    boot.initrd.enable = false;
    boot.loader.grub.enable = false;
    # /sbin/init is also in the image (agnos-system-img), the kernel needs it on the first boot
    boot.loader.initScript.enable = true;
    # The AGNOS kernel has the drivers built in, NixOS must not ask for modules it does not have
    boot.initrd.includeDefaultModules = false;
    boot.kernelModules = lib.mkForce [ ];
    # the kernel command line is in boot.img; the root partition comes from ABL
    fileSystems."/" = { device = "/dev/root"; fsType = "ext4"; };
    # /data, /persist, /cache, /firmware, /dsp: mounted by comma's boot.service (boot.sh), as in AGNOS

    # /usr/comma/init: CPU and IRQ isolation before systemd. Stage 2 runs this before it starts systemd.
    boot.postBootCommands = ''
      BACKGROUND=/dev/cpusets/background
      mkdir -p /dev/cpusets &&
      mount -n -t cgroup -o cpuset,cpu cpusets /dev/cpusets &&
      mkdir "$BACKGROUND" &&
      echo 0,1 > "$BACKGROUND/cpuset.cpus" &&
      echo 0 > "$BACKGROUND/cpuset.mems" &&
      echo 64 > "$BACKGROUND/cpu.shares" &&
      echo 0 > "$BACKGROUND/cpu.rt_runtime_us" &&
      chgrp comma /dev/cpusets/cgroup.procs &&
      chmod 664 /dev/cpusets/cgroup.procs &&
      echo $$ > "$BACKGROUND/cgroup.procs"
      echo 3 > /proc/irq/default_smp_affinity
      for irq in /proc/irq/*/smp_affinity; do echo 3 2> /dev/null > "$irq"; done
    '';

    # --- paths that comma's scripts and openpilot use. Activation runs before systemd, so they exist
    # before boot.service.
    system.activationScripts.agnos = lib.stringAfter [ "users" ] ''
      mkdir -p /usr/local /data /persist /cache /config /firmware /dsp /system /rwtmp
      ln -sfn ${cfg.commaUserspace}/comma /usr/comma
      ln -sfn ${cfg.python} /usr/local/venv
      # openpilot checks these files for the hardware
      touch /AGNOS /TICI
      # firmware: the NixOS path (hardware.firmware) for the blobs, the kernel fallback /lib/firmware for
      # the modem partition (AGNOS: firmware_class.path=/firmware/image)
      mkdir -p /lib && ln -sfn /firmware/image /lib/firmware
    '';

    # --- users, limits, sysctl (agnos-builder userspace/base_setup.sh)
    users.groups = { gpio = { }; gpu = { }; netdev = { }; comma = { gid = 1000; }; };
    users.users.comma = {
      isNormalUser = true;
      uid = 1000;
      group = "comma";
      extraGroups = [ "wheel" "root" "video" "gpio" "adm" "gpu" "audio" "disk" "dialout" "systemd-journal" "netdev" ];
      initialPassword = "comma";
    };
    security.sudo.wheelNeedsPassword = false;
    security.pam.loginLimits = [
      { domain = "comma"; type = "-"; item = "rtprio"; value = "100"; }
      { domain = "comma"; type = "-"; item = "nice"; value = "-10"; }
    ];
    boot.kernel.sysctl = {
      "net.ipv4.conf.all.rp_filter" = 2;
      "vm.dirty_expire_centisecs" = 200;
      "kernel.sched_boost" = 1;
    };
    i18n.defaultLocale = "en_US.UTF-8";

    # --- Qualcomm userspace: GL/EGL for the UI, firmware
    hardware.graphics.enable = true;
    hardware.graphics.package = cfg.vendor;
    hardware.firmware = [ cfg.vendor ];

    # --- comma's units, enabled as services.sh does
    systemd.packages = [ cfg.commaUserspace ];
    systemd.services = lib.mapAttrs (_: target: { wantedBy = [ target ]; }) commaUnits // {
      # set_ssh.sh starts sshd when the SshEnabled param is set
      sshd.wantedBy = lib.mkForce [ ];
    };
    systemd.paths = {
      ssh-param-watcher.wantedBy = [ "multi-user.target" ];
      adb-param-watcher.wantedBy = [ "multi-user.target" ];
    };

    # --- network and remote access (AGNOS: NetworkManager, avahi, ssh started by ssh-param-watcher)
    networking.networkmanager.enable = true;
    networking.firewall.enable = false;
    services.avahi = { enable = true; settings.publish = { disable-publishing = false; publish-addresses = true; }; };
    services.timesyncd.enable = true;
    services.resolved.enable = true;
    services.openssh = {
      enable = true;
      startWhenNeeded = false;
      hostKeys = [
        { type = "rsa"; bits = 4096; path = "/data/etc/ssh/ssh_host_rsa_key"; }
        { type = "ecdsa"; path = "/data/etc/ssh/ssh_host_ecdsa_key"; }
        { type = "ed25519"; path = "/data/etc/ssh/ssh_host_ed25519_key"; }
      ];
      authorizedKeysFiles = [ "/data/params/d/GithubSshKeys" "/tmp/authorized_keys" ];
      settings = {
        PermitRootLogin = "no";
        PasswordAuthentication = false;
        StrictModes = false;
        ClientAliveInterval = 10;
        ClientAliveCountMax = 3;
      };
    };

    environment.systemPackages = with pkgs; [ tmux git rsync vim htop strace lsof usbutils iputils jq ];
    # openpilot built by Nix. AGNOS installs openpilot to /data/openpilot at setup; the Nix tree is here for
    # the size comparison and for a later deploy that uses it directly.
    environment.etc."openpilot".source = cfg.openpilot;

    documentation.enable = false;
    system.disableInstallerTools = true;
  };
}
