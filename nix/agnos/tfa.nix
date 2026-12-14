# TF-A for QEMU's virt machine with secure=on (vm.nix, stock-vm.nix): the EL3 that the Qualcomm SCM driver of the
# AGNOS kernel calls early (smc; on the device: Qualcomm's TrustZone). BL31 answers its calls with "not
# supported", the driver falls back. BL31 jumps to the kernel (ARM_LINUX_KERNEL_AS_BL33) at kernelBase, with
# QEMU's DTB at the base of RAM (the -append command line is in it). GICv3 as on the SDM845.
{ pkgsCross }:
let
  # after the 1 MB DTB: 2 MB aligned base + text_offset 0x80000 of the Image header
  kernelBase = "0x40280000";
in
(pkgsCross.aarch64-multiplatform.buildArmTrustedFirmware {
  platform = "qemu";
  extraMeta.platforms = [ "aarch64-linux" ];
  extraMakeFlags = [ "ARM_LINUX_KERNEL_AS_BL33=1" "PRELOADED_BL33_BASE=${kernelBase}" "QEMU_USE_GIC_DRIVER=QEMU_GICV3" ];
  filesToInstall = map (f: "build/qemu/release/${f}.bin") [ "bl1" "bl2" "bl31" ];
}).overrideAttrs (o: {
  passthru = (o.passthru or { }) // {
    inherit kernelBase;
    # the QEMU options of the firmware boot; BL1 loads BL2 and BL31 from the current directory (semihosting)
    qemuArgs = kernel: [
      "-M" "virt,secure=on,gic-version=3" "-cpu" "cortex-a57" "-bios" "bl1.bin"
      "-semihosting-config" "enable=on,target=native"
      "-device" "loader,file=${kernel}/Image,addr=${kernelBase},force-raw=on"
    ];
  };
})
