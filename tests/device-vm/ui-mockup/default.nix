# Interactive noVNC comma four (mici) device mockup VM:
# Boots the real aarch64 NixOS system.img on agnosMainlineVmKernel (virtio-gpu 536x240 +
# virtio-tablet touch + fbcon), pauses at instruction 0 until the user clicks "Boot Device"
# in the browser mockup UI, and streams the full boot sequence + interactive Rust nixpilot-ui.
{
  lib,
  writeShellApplication,
  qemu,
  novnc,
  e2fsprogs,
  dosfstools,
  util-linux,
  python3,
  tfa ? null,
  kernel,
  systemImg,
  accel ? "tcg",
}:
let
  isKvm = accel == "kvm";
  dtb = if isKvm then "" else "${tfa.deviceDtb { memory = 3072; }}";
  tfaDir = if isKvm then "" else "${tfa}";
  kernelBase = if isKvm then "" else tfa.kernelBase;
in
writeShellApplication {
  name = "nixpilot-vm-ui";
  runtimeInputs = [
    qemu
    e2fsprogs
    dosfstools
    util-linux
    python3
  ];
  text = ''
    exec python3 ${./server.py} \
      --kernel ${lib.escapeShellArg "${kernel}/Image"} \
      --system-img ${lib.escapeShellArg "${systemImg}"} \
      --tfa-dir ${lib.escapeShellArg tfaDir} \
      --dtb ${lib.escapeShellArg dtb} \
      --kernel-base ${lib.escapeShellArg kernelBase} \
      --accel ${lib.escapeShellArg accel} \
      --novnc-dir ${lib.escapeShellArg "${novnc}/share/webapps/novnc"} \
      --ui-dir ${lib.escapeShellArg "${./.}"} \
      "$@"
  '';
}
