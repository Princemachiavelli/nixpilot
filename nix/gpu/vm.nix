# The PC's NVIDIA GPU in a KVM guest (VFIO passthrough): the base of the VM tests with the models on the GPU.
# An x86_64 NixOS guest with the NVIDIA driver of nixpkgs (open kernel modules, Ampere and newer) and the GPU of
# the host (both functions of its IOMMU group, bound to vfio-pci) runs nvidia-smi and a CUDA kernel (SAXPY), prints
# the results to the serial console and powers off. The root is a tmpfs (no disk image), the store comes from the
# host (9p, as in the NixOS VM tests).
#
# Not a derivation: the build sandbox has no /dev/vfio. nix run .#gpu-vm-test runs it (gpu-vm-test.sh: the checks
# of the host: vfio-pci, the group's device node, the memlock limit for the pinned guest RAM).
{ nixpkgs, lib, gpu ? "0000:01:00.0", memory ? 4096 }:
let
  functions = [ gpu (lib.removeSuffix ".0" gpu + ".1") ];
  guest = nixpkgs.lib.nixosSystem {
    modules = [
      "${nixpkgs}/nixos/modules/virtualisation/qemu-vm.nix"
      ({ config, pkgs, ... }: {
        nixpkgs.hostPlatform = "x86_64-linux";
        nixpkgs.config = { allowUnfree = true; cudaSupport = true; };
        system.stateVersion = "25.11";
        virtualisation = {
          graphics = false;
          diskImage = null;
          memorySize = memory;
          cores = 4;
          qemu.options = map (f: "-device vfio-pci,host=${f}") functions;
        };
        # the driver without X: videoDrivers adds the kernel modules and the user space (libcuda). qemu-vm.nix sets
        # modesetting with mkVMOverride (priority 10)
        services.xserver.videoDrivers = lib.mkOverride 9 [ "nvidia" ];
        hardware.graphics.enable = true;
        hardware.nvidia = { open = true; package = config.boot.kernelPackages.nvidiaPackages.production; };
        boot.kernelParams = [ "console=ttyS0" ];
        systemd.services.nixpilot-gpu = {
          wantedBy = [ "multi-user.target" ];
          after = [ "systemd-modules-load.service" ];
          path = [ config.hardware.nvidia.package.bin pkgs.cudaPackages.saxpy pkgs.pciutils pkgs.kmod pkgs.util-linux ];
          serviceConfig = { Type = "oneshot"; StandardOutput = "tty"; StandardError = "tty"; TTYPath = "/dev/ttyS0"; };
          script = ''
            say() { echo "nixpilot-gpu: $*"; }
            say lspci "$(lspci -nn -d 10de: | tr '\n' ';')"
            # without X nothing loads the modules (the device nodes come with them)
            say modprobe "$(modprobe -a nvidia nvidia_uvm 2>&1 | tr '\n' ' ')" lsmod "$(lsmod | grep -o '^nvidia[a-z_]*' | tr '\n' ' ')"
            say kernel "$(dmesg | grep -iE 'nvrm|nvidia' | tail -8 | tr '\n' ';')"
            say smi "$(nvidia-smi --query-gpu=name,driver_version,memory.total,pcie.link.gen.current --format=csv,noheader 2>&1)"
            # saxpy: y = 2x + y on the GPU, it prints the max error (0.000000 when the kernel ran)
            say saxpy "$(saxpy 2>&1 | tr '\n' ' ')"
            say done
            systemctl poweroff
          '';
        };
      })
    ];
  };
in
guest.config.system.build.vm // { inherit functions; guestConfig = guest.config; }
