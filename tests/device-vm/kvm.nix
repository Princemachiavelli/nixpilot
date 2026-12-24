# The QEMU machine of the VM tests on an aarch64-linux host with KVM (accel = "kvm"; boot.nix, stock-install.nix,
# ab-update.nix). The TCG tests boot through TF-A (tfa.nix: EL3 for the SCM calls of the AGNOS kernel, secure=on). KVM
# has no EL3: QEMU loads the kernel directly, and KVM answers the SMC calls of the AGNOS kernel with "not supported",
# as BL31 does. The CPU is the host's (-cpu host), the GIC too (gic-version=host: GICv2 on a Raspberry Pi, v3 on
# server cores). The device tree is dumped in the run (it has the host's CPU and GIC), with the model of a comma
# device for openpilot (tfa.nix, deviceDtb).
# The derivations need a builder with /dev/kvm (requiredSystemFeatures "kvm") and at least smp CPUs for real timing.
{ lib }:
{
  smp,
  memory,
  model ? "comma mici",
}:
let
  machine = "-accel kvm -cpu host -smp ${toString smp} -m ${toString memory}";
in
{
  # shell commands before the run: the device tree in ./virt.dtb
  setup = ''
    test -w /dev/kvm || { echo "no /dev/kvm: the builder needs the kvm feature" >&2; exit 1; }
    qemu-system-aarch64 -M virt,gic-version=host,dumpdtb=virt.dtb ${machine} -nographic
    fdtput -t s virt.dtb / model ${lib.escapeShellArg model}
    [ "$(fdtget virt.dtb / model)" = ${lib.escapeShellArg model} ]
  '';
  # the QEMU options in place of tfa.qemuArgs and -smp, -m, -dtb
  args = "-M virt,gic-version=host ${machine} -dtb virt.dtb";
  attrs = {
    requiredSystemFeatures = [ "kvm" ];
  };
}
