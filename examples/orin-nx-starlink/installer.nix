# Example offline USB installer ISO embedding the example-orin-nx-aa system closure.
{
  orinSystem,
  authorizedKeys ? [ ],
}:
{
  lib,
  pkgs,
  ...
}:
{
  nixpkgs = {
    buildPlatform.system = "aarch64-linux";
    hostPlatform.system = "aarch64-linux";
  };

  networking.hostName = "orin-nx-installer";

  # Include the pre-built system closure in the installer's Nix store for offline install:
  #   nixos-install --root /mnt --system $(readlink -f /etc/orin-nx-aa-toplevel) --no-root-passwd
  isoImage.storeContents = [ orinSystem.config.system.build.toplevel ];
  isoImage.squashfsCompression = "zstd -Xcompression-level 3";
  environment.etc."orin-nx-aa-toplevel".source = orinSystem.config.system.build.toplevel;

  services.openssh = {
    enable = true;
    settings = {
      PermitRootLogin = lib.mkForce "prohibit-password";
      PasswordAuthentication = lib.mkForce false;
    };
  };
  users.users.root.openssh.authorizedKeys.keys = authorizedKeys;
  users.users.nixos.openssh.authorizedKeys.keys = authorizedKeys;

  # Reuse the JetPack 7 BYOK mainline 6.18 kernel so Tegra234 UART, PCIe/NVMe, USB, and Ethernet work.
  boot.kernelPackages = lib.mkForce orinSystem.config.boot.kernelPackages;
  boot.initrd.includeDefaultModules = lib.mkForce false;
  boot.initrd.availableKernelModules = lib.mkForce [
    "xhci_pci"
    "xhci_tegra"
    "usb_storage"
    "uas"
    "nvme"
    "squashfs"
    "iso9660"
    "overlay"
    "vfat"
    "ext4"
  ];
  boot.supportedFilesystems = lib.mkForce [
    "ext4"
    "vfat"
    "btrfs"
    "iso9660"
    "squashfs"
  ];
  boot.kernelParams = [
    "earlycon=tegra_comb_uart,mmio32,0x0c168000"
    "console=ttyTCU0,115200"
    "console=tty0"
  ];

  environment.systemPackages = with pkgs; [
    parted
    gptfdisk
    nvme-cli
    tio
    util-linux
  ];
}
