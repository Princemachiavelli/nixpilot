# Minimal AArch64 UEFI chainloader packaged as an unsigned Qualcomm SDM845 ABL ELF/FV image.
# XBL loads "LinuxLoader" from abl_a; this ~4 KiB UEFI app locates \EFI\systemd\systemd-bootaa64.efi
# on the FAT32 ESP and starts it with the ESP's real DeviceHandle so upstream NixOS systemd-boot
# (including boot counting and devicetree loading) runs unmodified.
{
  stdenvNoCC,
  llvmPackages,
  python3,
}:
stdenvNoCC.mkDerivation {
  pname = "nixpilot-abl-uefi-chainloader";
  version = "0.1.0";

  src = ./.;

  nativeBuildInputs = [
    llvmPackages.clang-unwrapped
    llvmPackages.lld
    python3
  ];

  buildPhase = ''
    runHook preBuild
    clang \
      --target=aarch64-unknown-windows \
      -ffreestanding -fno-stack-protector -fshort-wchar -mno-red-zone \
      -Os -Wall -Wextra -Werror \
      -c chainloader.c -o chainloader.o
    lld-link \
      /subsystem:efi_application \
      /nodefaultlib \
      /dll \
      /entry:efi_main \
      /out:LinuxLoader.efi \
      chainloader.o
    python3 pack-abl-elf.py LinuxLoader.efi abl-uefi-chainloader.img
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p $out
    install -m 0644 LinuxLoader.efi $out/LinuxLoader.efi
    install -m 0644 abl-uefi-chainloader.img $out/abl-uefi-chainloader.img
    runHook postInstall
  '';
}
