# Minimal AArch64 UEFI chainloader packaged as an unsigned Qualcomm SDM845 ABL ELF/FV image.
# XBL loads "LinuxLoader" from abl_a; this ~4 KiB UEFI app locates \EFI\systemd\systemd-bootaa64.efi
# on the FAT32 ESP and starts it with the ESP's real DeviceHandle so upstream NixOS systemd-boot
# (including boot counting and devicetree loading) runs unmodified.
{
  stdenvNoCC,
  fetchFromGitHub,
  llvmPackages,
  python3,
}:
let
  qtestsign = fetchFromGitHub {
    owner = "msm8916-mainline";
    repo = "qtestsign";
    rev = "0eef3b552b1ada848f22bad38ab2e40407307c5b";
    sha256 = "07v4flih0iaddwiqp4lr6c9k3swnwqg4k584zsnr8j05cyw5a3r1";
  };
  py = python3.withPackages (ps: [ ps.cryptography ]);
in
stdenvNoCC.mkDerivation {
  pname = "nixpilot-abl-uefi-chainloader";
  version = "0.1.0";

  src = ./.;
  dontFixup = true;

  nativeBuildInputs = [
    llvmPackages.clang-unwrapped
    llvmPackages.lld
    py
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
      /align:4096 \
      /filealign:4096 \
      /entry:efi_main \
      /out:LinuxLoader.efi \
      chainloader.o
    python3 pack-abl-elf.py LinuxLoader.efi raw-abl.elf
    python3 ${qtestsign}/qtestsign.py -v5 abl -o abl-uefi-chainloader.img raw-abl.elf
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
