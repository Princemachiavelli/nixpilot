# TF-A for QEMU's virt machine with secure=on (boot.nix, stock-install.nix): the EL3 that the Qualcomm SCM driver of the
# AGNOS kernel calls early (smc; on the device: Qualcomm's TrustZone). BL31 answers its calls with "not
# supported", the driver falls back. BL31 jumps to the kernel (ARM_LINUX_KERNEL_AS_BL33) at kernelBase, with
# QEMU's DTB at the base of RAM (the -append command line is in it). GICv3 as on the SDM845.
{
  lib,
  pkgsCross,
  runCommand,
  qemu,
  dtc,
}:
let
  # after the 1 MB DTB: 2 MB aligned base + text_offset 0x80000 of the Image header
  kernelBase = "0x40280000";
in
(pkgsCross.aarch64-multiplatform.buildArmTrustedFirmware {
  platform = "qemu";
  extraMeta.platforms = [ "aarch64-linux" ];
  extraMakeFlags = [
    "ARM_LINUX_KERNEL_AS_BL33=1"
    "PRELOADED_BL33_BASE=${kernelBase}"
    "QEMU_USE_GIC_DRIVER=QEMU_GICV3"
  ];
  filesToInstall = map (f: "build/qemu/release/${f}.bin") [
    "bl1"
    "bl2"
    "bl31"
  ];
}).overrideAttrs
  (
    finalAttrs: o: {
      passthru = (o.passthru or { }) // {
        inherit kernelBase;
        # QEMU's device tree of this machine with the model of a comma device: openpilot reads the device type from
        # /sys/firmware/devicetree/base/model ("comma mici": the comma 4). smp, memory: as in the run (QEMU puts them
        # in the tree). QEMU still writes the -append command line into /chosen. Dumped with the firmware loaded: QEMU
        # makes another tree without it (the secure GPIO, the phandles). Also for the NixOS VM (boot.nix): QEMU's own
        # tree has the secure RAM node.
        deviceDtb =
          {
            smp ? 4,
            memory ? 4096,
            model ? "comma mici",
          }:
          runCommand "qemu-virt-${lib.replaceStrings [ " " ] [ "-" ] model}.dtb"
            {
              nativeBuildInputs = [
                qemu
                dtc
              ];
            }
            ''
              cp ${finalAttrs.finalPackage}/bl*.bin .
              qemu-system-aarch64 -M virt,secure=on,gic-version=3,dumpdtb=virt.dtb -cpu cortex-a57 -smp ${toString smp} \
                -m ${toString memory} -nographic -bios bl1.bin -semihosting-config enable=on,target=native
              fdtput -t s virt.dtb / model ${lib.escapeShellArg model}
              [ "$(fdtget virt.dtb / model)" = ${lib.escapeShellArg model} ]
              # the secure RAM of secure=on (device_type memory, status disabled): Linux 4.9 does not read the status of
              # memory nodes and takes it as RAM; a non-secure access is an external abort (once the page cache uses it)
              fdtput -r virt.dtb /secram@e000000
              ! fdtget virt.dtb /secram@e000000 device_type 2> /dev/null
              cp virt.dtb $out
            '';
        # the QEMU options of the firmware boot; BL1 loads BL2 and BL31 from the current directory (semihosting)
        # kernel: a kernel derivation (its Image) or the path of an Image
        qemuArgs =
          kernel:
          let
            image = if lib.isDerivation kernel then "${kernel}/Image" else kernel;
          in
          [
            "-M"
            "virt,secure=on,gic-version=3"
            "-cpu"
            "cortex-a57"
            "-bios"
            "bl1.bin"
            "-semihosting-config"
            "enable=on,target=native"
            "-device"
            "loader,file=${image},addr=${kernelBase},force-raw=on"
          ];
      };
    }
  )
