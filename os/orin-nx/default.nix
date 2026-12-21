# NixOS configuration for NVIDIA Jetson Orin NX (JetPack 7 / L4T r39 + mainline Linux 6.18 BYOK)
# configured as an in-car Android Auto USB-C sender + companion HUD + CUDA/TensorRT CV sidecar.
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

  networking.hostName = "orin-nx-aa";
  networking.networkmanager = {
    enable = true;
    # Never tear down an interface (or drop IPv6 link-local) when IPv4 DHCP has no lease.
    settings."connection-keep-link-up" = {
      "match-device" = "*";
      "ipv4.dhcp-timeout" = 2147483647;
      "ipv4.required-timeout" = 0;
      "ipv6.required-timeout" = 0;
    };
  };
  hardware.enableRedistributableFirmware = true;

  # JetPack 7 (L4T r39) with Bring-Your-Own-Kernel mainline Linux 6.18 (anduril/jetpack-nixos#581).
  hardware.nvidia-jetpack = {
    enable = true;
    som = "orin-nx";
    super = true;
    carrierBoard = "devkit";
    majorVersion = "7";
    kernel.mainline = true;
    firmware = {
      autoUpdate = true;
      initialBootOrder = [
        "usb"
        "httpv4"
        "httpv6"
        "nvme"
      ];
    };
    # Seeed reComputer Robotics J4012 (SKU 114110310) carrier board DT overlay,
    # sourced from Seeed-Studio/Linux_for_Tegra branch r39.2.1 + Robotics J401 V1.0 schematic:
    #   - On Robotics J4012, J20 (USB2.0 Type-C, usb2-0) is muxed with CP2102N via SW2 which also
    #     grounds FORCE_RECOVERY*, so J20 cannot be used for reboot-safe gadget mode.
    #   - J19 (USB Type-C ALT Mode) has its USB 2.0 D+/D- wired directly to Jetson usb2-2 (no mux)
    #     with an ANX7447 TCPCI controller at i2c@3160000 (0x2c). We configure usb2-2 as peripheral
    #     mode (role-switch-default-mode = "peripheral") and bind tegra-xudc (usb@3550000) to usb2-2,
    #     while keeping all 4 USB5744T Type-A ports (usb2-1 + usb3-0) on tegra-xusb (usb@3610000).
    #   - Disables the devkit-only fusb301@25 Type-C controller (absent on Robotics J4012)
    #   - Adds the carrier EEPROM (atmel,24c02 at i2c@3160000 0x57)
    #   - Adds the PCA9535 I2C GPIO expander at i2c@c250000 0x21 (IRQ TEGRA234_MAIN_GPIO(R, 4) = 0x84)
    #   - Adds the MCP2518FD CAN-FD controller on spi@3230000 (IRQ TEGRA234_MAIN_GPIO(Y, 4) = 0x94)
    flashScriptOverrides.additionalDtbOverlays = [
      (pkgs.runCommand "SeeedReComputerRoboticsJ4012.dtbo"
        {
          nativeBuildInputs = [ pkgs.buildPackages.dtc ];
        }
        ''
          cat > seeed-robotics-j4012.dts <<'EOF'
          /dts-v1/;
          /plugin/;

          / {
            fragment@0 {
              target-path = "/";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                model = "NVIDIA Jetson Orin NX Seeed reComputer Robotics J4012";
              };
            };

            fragment@1 {
              target-path = "/bus@0/padctl@3520000/pads/usb2/lanes";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                j401_usb2_0: usb2-0 {
                  status = "okay";
                  #phy-cells = <0>;
                };
                j401_usb2_1: usb2-1 {
                  status = "okay";
                  #phy-cells = <0>;
                };
                j401_usb2_2: usb2-2 {
                  status = "okay";
                  #phy-cells = <0>;
                };
              };
            };

            fragment@2 {
              target-path = "/bus@0/padctl@3520000/pads/usb3/lanes";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                j401_usb3_0: usb3-0 {
                  status = "okay";
                  #phy-cells = <0>;
                };
                usb3-1 {
                  status = "disabled";
                };
              };
            };

            fragment@3 {
              target-path = "/bus@0/padctl@3520000/ports";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                usb2-0 {
                  mode = "host";
                };
                usb2-2 {
                  status = "okay";
                  mode = "peripheral";
                  usb-role-switch;
                  role-switch-default-mode = "peripheral";
                };
                usb3-1 {
                  status = "disabled";
                };
              };
            };

            fragment@4 {
              target-path = "/bus@0/usb@3550000";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                status = "okay";
                phys = <&j401_usb2_2>;
                phy-names = "usb2-2";
              };
            };

            fragment@5 {
              target-path = "/bus@0/usb@3610000";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                status = "okay";
                phys = <&j401_usb2_0 &j401_usb2_1 &j401_usb3_0>;
                phy-names = "usb2-0", "usb2-1", "usb3-0";
              };
            };

            fragment@6 {
              target-path = "/bus@0/i2c@c240000/fusb301@25";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                status = "disabled";
              };
            };

            fragment@7 {
              target-path = "/bus@0/i2c@3160000";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                #address-cells = <1>;
                #size-cells = <0>;

                eeprom@57 {
                  compatible = "atmel,24c02";
                  reg = <0x57>;
                  address-width = <0x08>;
                  size = <0x100>;
                };
              };
            };

            fragment@8 {
              target-path = "/bus@0/i2c@c250000";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                status = "okay";
                #address-cells = <1>;
                #size-cells = <0>;

                gpio_xten: gpio_xten@21 {
                  compatible = "nxp,pca9535";
                  reg = <0x21>;
                  gpio-controller;
                  #gpio-cells = <2>;
                  interrupt-controller;
                  #interrupt-cells = <2>;
                  interrupt-parent = <&gpio>;
                  interrupts = <0x84 2>; /* TEGRA234_MAIN_GPIO(R, 4) IRQ_TYPE_EDGE_FALLING */
                  gpio-line-names =
                    "LED_RED_3V3", "LED_BLUE_3V3",
                    "LED_GREEN_3V3", "CAN0_STBY_3V3",
                    "CAN1_STBY_3V3", "UART1_EN_3V3",
                    "CAM_VDD_EN_3V3", "AP_WAKE_BT_3V3",
                    "USB_HUB_RST_3V3", "PCIe_RST_3V3",
                    "PCIe_ETH_RST_3V3", "M2B_W_DISABLE2#_3V3",
                    "M2B_W_DISABLE1#_3V3", "M2B_DPR_3V3",
                    "M2B_PCIe_RST_3V3", "not_used";
                };
              };
            };

            fragment@9 {
              target-path = "/bus@0";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                can_clock: can_clock {
                  compatible = "fixed-clock";
                  #clock-cells = <0>;
                  clock-frequency = <40000000>;
                  clock-accuracy = <100>;
                };
              };
            };

            fragment@10 {
              target-path = "/bus@0/spi@3230000";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                #address-cells = <1>;
                #size-cells = <0>;
                status = "okay";

                spi@0 {
                  compatible = "microchip,mcp2518fd";
                  reg = <0x0>;
                  spi-max-frequency = <2000000>;
                  interrupt-parent = <&gpio>;
                  interrupts = <0x94 8>; /* TEGRA234_MAIN_GPIO(Y, 4) IRQ_TYPE_LEVEL_LOW */
                  clocks = <&can_clock>;
                };
              };
            };
          };
          EOF
          dtc -I dts -O dtb -@ seeed-robotics-j4012.dts -o $out
        ''
      )
    ];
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
    enable = true;
    powerOnBoot = true;
    settings = {
      General = {
        Name = "nixpilot-orin-aa";
        Class = "0x200408"; # Audio/Hands-Free Car Audio Head Unit
        JustWorksRepairing = "always";
        FastConnectable = true;
      };
      Policy = {
        AutoEnable = true;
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

  # Orin NX Android Auto 1.7 USB-C AOA/FunctionFS sender + Real-Phone AA Bridge + Waydroid + HUD/CV sidecar
  # Connect over comma four's local Wi-Fi AP (nixpilot-ap -> 10.42.0.1) for
  # high-throughput local HUD/camera links (Tailscale 100.102.238.81 also works as fallback).
  nixpilot.orinAndroidAuto =
    let
      # Phone/Sender identity (Android Auto 18.2.664664-release CarService cert -> Subaru Starlink)
      cert = pkgs.requireFile {
        name = "certificate.pem";
        hash = "sha256-TqIJdLOgSW+J+vz3OhypQCMYCWmSKpCxNRoUKioMNYA=";
        message = "Add android-auto/latest/certificate.pem via: nix store add-file ~/android-auto-certificates/android-auto/latest/certificate.pem";
      };
      key = pkgs.requireFile {
        name = "private-key.pem";
        hash = "sha256-4WFNv09Lumykd/ga+Z3Gr64qynz8XuB4lRcMlHkFWrg=";
        message = "Add android-auto/latest/private-key.pem via: nix store add-file ~/android-auto-certificates/android-auto/latest/private-key.pem";
      };
      # Head-Unit/Receiver identity (Google DHU 2.1 cert -> real Android phone mTLS)
      dhuCert = pkgs.requireFile {
        name = "dhu-certificate.pem";
        hash = "sha256-nFoo4sm/KVcvOY9xfB+XMbUViG3ia0SLXr8/sGPSHy0=";
        message = "Add dhu/latest/certificate.pem via: nix store add-file --name dhu-certificate.pem ~/android-auto-certificates/dhu/latest/certificate.pem";
      };
      dhuKey = pkgs.requireFile {
        name = "dhu-private-key.pem";
        hash = "sha256-bDyF7ng/nKGgx5IUeSfh8hHQTJkWMk0htb+ZGcqKtoE=";
        message = "Add dhu/latest/private-key.pem via: nix store add-file --name dhu-private-key.pem ~/android-auto-certificates/dhu/latest/private-key.pem";
      };
    in
    {
      enable = true;
      uiBackend = "phosh";
      commaHost = "10.42.0.1";
      enableDebugNcm = false;
      tlsCertFile = cert;
      tlsKeyFile = key;
      dhuTlsCertFile = dhuCert;
      dhuTlsKeyFile = dhuKey;
      phoneBridge = {
        enable = true;
        usbHost = true;
        wireless = {
          enable = true;
          tcpPort = 5288;
          # Enable a local Wireless AA AP on aa-ap0 (shares wlan0 PHY on dual-role M.2 cards)
          # with no default gateway so the phone retains cellular internet.
          ap.enable = true;
        };
      };
      carplayBridge = {
        enable = true;
        fps = 30;
        dpi = 160;
        wifi5g = true;
        boxName = "nixpilot-carplay";
      };
      waydroid = {
        enable = true;
        imageVariant = "GAPPS";
      };
    };

  # VIOFO A229 Plus Wi-Fi Dashcam live streams (Forward + Rear dedicated Waybar tabs) & recordings viewer
  nixpilot.dashcam = {
    enable = true;
    cameraHost = "192.168.1.254";
    forwardRtspUrl = "rtsp://192.168.1.254/xxx.mov";
    rearRtspUrl = "rtsp://192.168.1.254/xxx.mov";
    forwardChannelPar = 0;
    rearChannelPar = 1;
    pipChannelPar = 2;
    wifi = {
      enable = true;
      ssid = "5G_VIOFO_A229S_4A27";
      autoconnect = true;
    };
    keepalive.enable = true;
  };

  # GPU / CUDA container support for offloaded CV/VLM experiments
  hardware.nvidia-container-toolkit.enable = true;
  virtualisation.podman.enable = true;

  # Remote access & mesh VPN (same personal key and Tailscale mesh as comma four)
  services.openssh = {
    enable = true;
    settings = {
      PasswordAuthentication = false;
      KbdInteractiveAuthentication = false;
    };
  };
  services.tailscale.enable = true;

  users.users.jhoffer = {
    isNormalUser = true;
    extraGroups = [
      "wheel"
      "video"
      "render"
      "input"
      "dialout"
      "networkmanager"
    ];
    openssh.authorizedKeys.keys = [
      "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA0s7ucRRzdvbUnDCSq6SEfwwnugqFetMKaNOuZfjjmV personal"
    ];
  };
  security.sudo.wheelNeedsPassword = false;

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
  nixpkgs.config.allowUnfree = true;

  environment.systemPackages = with pkgs; [
    git
    htop
    jq
    tmux
    vim
  ];

  system.stateVersion = "26.05";
}
