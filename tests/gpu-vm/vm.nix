# The PC's NVIDIA GPU in a KVM guest (VFIO passthrough): the base of the VM tests with the models on the GPU.
# An x86_64 NixOS guest with the NVIDIA driver of nixpkgs (open kernel modules, Ampere and newer) and the GPU of
# the host (both functions of its IOMMU group, bound to vfio-pci) runs nvidia-smi and a CUDA kernel (SAXPY), prints
# the results to the serial console and powers off. The root is a tmpfs (no disk image), the store comes from the
# host (9p, as in the NixOS VM tests).
#
# Not a derivation: the build sandbox has no /dev/vfio. nix run .#gpu-vm-test runs it (gpu-vm-test.sh: the checks
# of the host: vfio-pci, the group's device node, the memlock limit for the pinned guest RAM).
# test: a command for the GPU after the checks (e.g. model-runner bench), from the host store (9p); its output and
# exit status go to the console (nixpilot-gpu-model:, model-exit).
{
  nixpkgs,
  lib,
  gpu ? "0000:01:00.0",
  memory ? 4096,
  test ? null,
}:
let
  functions = [
    gpu
    (lib.removeSuffix ".0" gpu + ".1")
  ];
  guest = nixpkgs.lib.nixosSystem {
    modules = [
      "${nixpkgs}/nixos/modules/virtualisation/qemu-vm.nix"
      ({ config, pkgs, ... }: {
        nixpkgs.hostPlatform = "x86_64-linux";
        nixpkgs.config = {
          allowUnfree = true;
          cudaSupport = true;
        };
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
        hardware.nvidia = {
          open = true;
          package = config.boot.kernelPackages.nvidiaPackages.production;
        };
        boot.kernelParams = [ "console=ttyS0" ];
        # the test writes to ttyS0; a getty there hangs up the tty (vhangup) and every later write fails (the script
        # stops with set -e: no output, no poweroff)
        systemd.services."serial-getty@ttyS0".enable = false;
        systemd.services.nixpilot-gpu = {
          wantedBy = [ "multi-user.target" ];
          after = [ "systemd-modules-load.service" ];
          path = [
            config.hardware.nvidia.package.bin
            pkgs.cudaPackages.saxpy
            pkgs.pciutils
            pkgs.kmod
            pkgs.util-linux
            pkgs.procps
          ];
          serviceConfig = {
            Type = "oneshot";
            TimeoutStartSec = "infinity";
            StandardOutput = "tty";
            StandardError = "tty";
            TTYPath = "/dev/ttyS0";
          };
          script = ''
            say() { echo "nixpilot-gpu: $*"; }
            say lspci "$(lspci -nn -d 10de: | tr '\n' ';')"
            # without X nothing loads the modules (the device nodes come with them)
            say modprobe "$(modprobe -a nvidia nvidia_uvm 2>&1 | tr '\n' ' ')" lsmod "$(lsmod | grep -o '^nvidia[a-z_]*' | tr '\n' ' ')"
            say kernel "$(dmesg | grep -iE 'nvrm|nvidia' | tail -8 | tr '\n' ';')"
            say smi "$(nvidia-smi --query-gpu=name,driver_version,memory.total,pcie.link.gen.current --format=csv,noheader 2>&1)"
            # saxpy: y = 2x + y on the GPU, it prints the max error (0.000000 when the kernel ran)
            say saxpy "$(saxpy 2>&1 | tr '\n' ' ')"
            ${lib.optionalString (test != null) ''
              say model-start
              mkdir -p /tmp/home
              # every minute: the tasks that are running or in an uninterruptible wait, with their wait channel and the
              # kernel stack of a D task, and the new kernel messages. Only /proc/*/stat, wchan and stack: ps reads the
              # command line, which blocks while a task holds its memory lock (a stall in the GPU driver)
              (while sleep 60; do
                for d in /proc/[0-9]*; do
                  read -r st < "$d/stat" 2> /dev/null || continue
                  st=''${st#*) }; st=''${st%% *}
                  case $st in R|D) ;; *) continue ;; esac
                  say progress "''${d#/proc/} $st $(cat "$d/comm" 2> /dev/null) wchan=$(cat "$d/wchan" 2> /dev/null)"
                  [ "$st" = D ] && say stack "$(timeout 5 cat "$d/stack" 2> /dev/null | tr '\n' ';')"
                done
                say dmesg "$(timeout 5 dmesg --since=-61s 2> /dev/null | tail -5 | tr '\n' ';')"
              done) &
              watch=$!
              HOME=/tmp/home ${test} 2>&1 | sed -u 's/^/nixpilot-gpu-model: /'
              say model-exit ''${PIPESTATUS[0]}
              kill $watch
            ''}
            say done
            systemctl poweroff
          '';
        };
      })
    ];
  };
in
guest.config.system.build.vm
// {
  inherit functions;
  guestConfig = guest.config;
}
