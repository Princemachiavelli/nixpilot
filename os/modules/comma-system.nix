# The comma system without the hardware: the comma user, limits, network and remote access, comma's userspace at
# its AGNOS paths. hardware.nix adds the device (kernel, boot, Qualcomm blobs, the hardware units).
# tests/sim-container uses this module alone in a container on the PC.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
in
{
  options.nixpilot = {
    commaUserspace = lib.mkOption {
      type = lib.types.package;
      description = "comma's scripts and units";
    };
    python = lib.mkOption {
      type = lib.types.package;
      description = "Python for openpilot, at /usr/local/venv";
    };
    openpilot = lib.mkOption {
      type = lib.types.package;
      description = "openpilot built for this system";
    };
    # agnos-builder userspace/services.sh: enabled comma units -> target. hardware.nix adds the units that need
    # the device.
    units = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = "comma units to enable: unit name -> target";
    };
  };

  config = {
    networking.hostName = lib.mkDefault "comma";

    # --- paths that comma's scripts and openpilot use. Activation runs before systemd, so they exist
    # before the first unit.
    system.activationScripts.agnos = lib.stringAfter [ "users" ] ''
      mkdir -p /usr/local /data /persist /cache /config /firmware /dsp /system /rwtmp
      ln -sfn ${cfg.commaUserspace}/comma /usr/comma
      ln -sfn ${cfg.python} /usr/local/venv
    '';

    # --- users, limits, sysctl (agnos-builder userspace/base_setup.sh)
    users.groups = {
      gpio = { };
      gpu = { };
      netdev = { };
      comma = {
        gid = 1000;
      };
    };
    users.users.comma = {
      isNormalUser = true;
      uid = 1000;
      group = "comma";
      extraGroups = [
        "wheel"
        "root"
        "video"
        "gpio"
        "adm"
        "gpu"
        "audio"
        "disk"
        "dialout"
        "systemd-journal"
        "netdev"
      ];
      initialPassword = "comma";
    };
    security.sudo.wheelNeedsPassword = false;
    security.pam.loginLimits = [
      {
        domain = "comma";
        type = "-";
        item = "rtprio";
        value = "100";
      }
      {
        domain = "comma";
        type = "-";
        item = "nice";
        value = "-10";
      }
    ];
    boot.kernel.sysctl = {
      "net.ipv4.conf.all.rp_filter" = 2;
      "vm.dirty_expire_centisecs" = 200;
    };
    i18n.defaultLocale = "en_US.UTF-8";

    # --- comma's units, enabled as services.sh does
    nixpilot.units = {
      comma = "multi-user.target";
      ssh-param-watcher = "multi-user.target";
      avahi-ssh-publish = "multi-user.target";
    };
    systemd.packages = [ cfg.commaUserspace ];
    systemd.services = lib.mapAttrs (_: target: { wantedBy = [ target ]; }) cfg.units // {
      # set_ssh.sh starts sshd when the SshEnabled param is set
      sshd.wantedBy = lib.mkForce [ ];
    };
    systemd.paths.ssh-param-watcher.wantedBy = [ "multi-user.target" ];

    # --- network and remote access (AGNOS: NetworkManager, avahi, ssh started by ssh-param-watcher)
    networking.networkmanager.enable = lib.mkDefault true;
    networking.firewall.enable = false;
    services.avahi = {
      enable = true;
      settings.publish = {
        disable-publishing = false;
        publish-addresses = true;
      };
    };
    services.timesyncd.enable = lib.mkDefault true;
    services.resolved.enable = true;
    services.openssh = {
      enable = true;
      startWhenNeeded = false;
      hostKeys = [
        {
          type = "rsa";
          bits = 4096;
          path = "/data/etc/ssh/ssh_host_rsa_key";
        }
        {
          type = "ecdsa";
          path = "/data/etc/ssh/ssh_host_ecdsa_key";
        }
        {
          type = "ed25519";
          path = "/data/etc/ssh/ssh_host_ed25519_key";
        }
      ];
      authorizedKeysFiles = [
        "/data/params/d/GithubSshKeys"
        "/tmp/authorized_keys"
      ];
      settings = {
        PermitRootLogin = "no";
        PasswordAuthentication = false;
        StrictModes = false;
        ClientAliveInterval = 10;
        ClientAliveCountMax = 3;
      };
    };

    environment.systemPackages = with pkgs; [
      tmux
      git
      rsync
      vim
      htop
      strace
      lsof
      usbutils
      iputils
      jq
    ];
    # openpilot built by Nix. AGNOS installs openpilot to /data/openpilot at setup; the Nix tree is here for
    # the size comparison and for a later deploy that uses it directly.
    environment.etc."openpilot".source = cfg.openpilot;

    documentation.enable = false;
  };
}
