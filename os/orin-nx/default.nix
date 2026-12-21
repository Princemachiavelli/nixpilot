# Reusable NixOS base module for NVIDIA Jetson Orin NX (JetPack 7 / L4T r39 + mainline Linux 6.18 BYOK)
# configured as an in-car Android Auto USB-C sender + companion HUD + CUDA/TensorRT CV sidecar.
#
# Personal users, SSH keys, TLS certificates, carrier-board overlays (e.g. ./seeed-j4012.nix),
# display dimensions, and dashcam Wi-Fi SSIDs belong in your host configuration (see examples/orin-nx-starlink/).
{
  lib,
  pkgs,
  ...
}:
{
  imports = [
    ../modules/android-auto-gadget.nix
    ../modules/dashcam.nix
  ];

  networking.hostName = lib.mkDefault "orin-nx-aa";
  networking.networkmanager = {
    enable = lib.mkDefault true;
    # Never tear down an interface (or drop IPv6 link-local) when IPv4 DHCP has no lease.
    settings."connection-keep-link-up" = {
      "match-device" = "*";
      "ipv4.dhcp-timeout" = 2147483647;
      "ipv4.required-timeout" = 0;
      "ipv6.required-timeout" = 0;
    };
  };
  hardware.enableRedistributableFirmware = lib.mkDefault true;

  # JetPack 7 (L4T r39) with Bring-Your-Own-Kernel mainline Linux 6.18 (anduril/jetpack-nixos#581).
  hardware.nvidia-jetpack = {
    enable = lib.mkDefault true;
    som = lib.mkDefault "orin-nx";
    super = lib.mkDefault true;
    carrierBoard = lib.mkDefault "devkit";
    majorVersion = lib.mkDefault "7";
    kernel.mainline = lib.mkDefault true;
    firmware = {
      autoUpdate = lib.mkDefault true;
      initialBootOrder = lib.mkDefault [
        "usb"
        "httpv4"
        "httpv6"
        "nvme"
      ];
    };
  };

  # Mirror PR #581 BYOK mainline 6.18 configuration plus USB Gadget (tegra-xudc + FunctionFS)
  # and Android binderfs (for optional Waydroid container) kernel options.
  boot.kernelPackages = lib.mkOverride 900 (
    pkgs.linuxPackages_6_18.extend (
      _: prev: {
        kernel = prev.kernel.override {
          autoModules = false;
          defconfig = "defconfig";
          features = { };
          ignoreConfigErrors = true;
          structuredExtraConfig = with lib.kernel; {
            USB_GADGET = yes;
            USB_TEGRA_XUDC = module;
            USB_CONFIGFS = module;
            USB_CONFIGFS_F_FS = yes;
            USB_CONFIGFS_NCM = yes;
            # USB Wi-Fi (Qualcomm Atheros AR9271 / ath9k_htc)
            ATH9K_HW = module;
            ATH9K_COMMON = module;
            ATH9K_HTC = module;
            # Virtual multi-touch input device (/dev/uinput) for native Wayland/libinput touch & gestures
            INPUT_UINPUT = module;
            # Bluetooth Classic RFCOMM (Wireless Android Auto WPP bootstrap)
            BT = module;
            BT_RFCOMM = module;
            BT_RFCOMM_TTY = yes;
            BT_BNEP = module;
            BT_HIDP = module;
            BT_HCIBTUSB = module;
            # Waydroid Android container (binderfs + PSI + veth/bridge/NAT)
            ANDROID_BINDER_IPC = yes;
            ANDROID_BINDERFS = yes;
            PSI = yes;
            BRIDGE = module;
            VETH = module;
            NETFILTER = yes;
            NF_TABLES = module;
            NF_NAT = module;
            NFT_NAT = module;
            NFT_MASQ = module;
            IP_NF_IPTABLES = module;
            IP_NF_NAT = module;
            IP_NF_TARGET_MASQUERADE = module;
            NETFILTER_XT_MATCH_COMMENT = module;
          };
        };
      }
    )
  );

  # Placeholder NVMe root filesystem (override with actual UUID / hardware-configuration on install)
  fileSystems."/" = lib.mkDefault {
    device = "/dev/disk/by-label/NIXOS_ROOT";
    fsType = "ext4";
  };
  fileSystems."/boot" = lib.mkDefault {
    device = "/dev/disk/by-label/ESP";
    fsType = "vfat";
  };

  boot.loader.systemd-boot.enable = lib.mkDefault true;
  boot.loader.efi.canTouchEfiVariables = lib.mkDefault false;
  # Required for Waydroid Pressure Stall Information (PSI) support on mainline Linux 6.18.
  boot.kernelParams = [ "psi=1" ];

  # Bluetooth Classic + LE for Wireless Android Auto RFCOMM WPP bootstrap & pairing.
  hardware.bluetooth = {
    enable = lib.mkDefault true;
    powerOnBoot = lib.mkDefault true;
    settings = {
      General = {
        Name = lib.mkDefault "nixpilot-orin-aa";
        Class = lib.mkDefault "0x200408"; # Audio/Hands-Free Car Audio Head Unit
        JustWorksRepairing = lib.mkDefault "always";
        FastConnectable = lib.mkDefault true;
      };
      Policy = {
        AutoEnable = lib.mkDefault true;
      };
    };
  };

  # Work around jetpack-nixos r39/oot-modules.nix `cp --no-preserve=all` stripping +x from helper
  # scripts (notably nvdisplay/kernel-open/pahole.sh during BTF generation on Linux 6.18).
  nixpkgs.overlays = [
    (_final: prev: {
      nvidia-jetpack = prev.nvidia-jetpack // {
        kernelMainlinePackagesOverlay =
          lib.composeExtensions prev.nvidia-jetpack.kernelMainlinePackagesOverlay
            (
              _kfinal: kprev: {
                nvidia-oot-modules = kprev.nvidia-oot-modules.overrideAttrs (old: {
                  postPatch = (old.postPatch or "") + ''
                    find . -name '*.sh' -exec chmod +x {} +
                  '';
                });
              }
            );
      };
    })
  ];

  # GPU / CUDA container support for offloaded CV/VLM experiments
  hardware.nvidia-container-toolkit.enable = true;
  virtualisation.podman.enable = lib.mkDefault true;

  services.openssh = {
    enable = lib.mkDefault true;
    settings = {
      PasswordAuthentication = lib.mkDefault false;
      KbdInteractiveAuthentication = lib.mkDefault false;
    };
  };

  nix.settings = {
    experimental-features = [
      "nix-command"
      "flakes"
    ];
    trusted-users = [
      "root"
      "@wheel"
    ];
  };
  nixpkgs.config.allowUnfree = lib.mkDefault true;

  environment.systemPackages = with pkgs; [
    git
    htop
    jq
    tmux
    vim
  ];

  system.stateVersion = lib.mkDefault "26.05";
}
