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
  ];

  networking.hostName = "orin-nx-aa";
  networking.networkmanager.enable = true;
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
    # Force USB-C OTG port (usb2-0 / 3550000.usb) into peripheral mode on carrier boards
    # without the devkit's fusb301@25 Type-C controller (e.g. Seeed reComputer Industrial J4012).
    flashScriptOverrides.additionalDtbOverlays = [
      (pkgs.runCommand "ForceXusbPeripheral.dtbo"
        {
          nativeBuildInputs = [ pkgs.buildPackages.dtc ];
        }
        ''
          cat > force-xusb-peripheral.dts <<'EOF'
          /dts-v1/;
          /plugin/;

          / {
            fragment@0 {
              target-path = "/bus@0/padctl@3520000/ports/usb2-0";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                mode = "peripheral";
                usb-role-switch;
                connector {
                  compatible = "usb-b-connector", "gpio-usb-b-connector";
                  label = "usb-recovery";
                  cable-connected-on-boot = <2>;
                };
              };
            };

            fragment@1 {
              target-path = "/bus@0/usb@3550000";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                status = "okay";
              };
            };

            fragment@2 {
              target-path = "/bus@0/i2c@c240000/fusb301@25";

              board_config {
                sw-modules = "kernel", "uefi";
              };

              __overlay__ {
                status = "disabled";
              };
            };
          };
          EOF
          dtc -I dts -O dtb -@ force-xusb-peripheral.dts -o $out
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
            ANDROID_BINDER_IPC = yes;
            ANDROID_BINDERFS = yes;
            PSI = yes;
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

  # Orin NX Android Auto USB-C AOA/FunctionFS gadget + HUD/CV sidecar
  # Connect over comma four's local Wi-Fi AP (nixpilot-ap -> 10.42.0.1) for
  # high-throughput local HUD/camera links (Tailscale 100.102.238.81 also works as fallback).
  nixpilot.orinAndroidAuto = {
    enable = true;
    commaHost = "10.42.0.1";
    enableDebugNcm = false;
    waydroid.enable = false;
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
