# vamOS mainline Linux 7.3 hardware profile (spectra / camss camera paths).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
in
{
  config = lib.mkIf (cfg.kernel == "vamos") {
    boot.kernelPackages = pkgs.vamosKernelPackagesFor cfg.camera;
    boot.extraModulePackages = lib.optional (
      cfg.camera == "spectra"
    ) config.boot.kernelPackages.spectra-camera;

    # vamOS 90-camera.rules (liberation-day-7.2): camerad opens the request manager by the by-path name of the
    # downstream kernel (spectra.cc); the DMA-BUF heap of the camera and model buffers for the gpu group.
    services.udev.extraRules = lib.mkIf (cfg.camera == "spectra") ''
      SUBSYSTEM=="video4linux", KERNEL=="video*", ATTR{name}=="cam-req-mgr", SYMLINK+="v4l/by-path/platform-soc:qcom_cam-req-mgr-video-index0"
      SUBSYSTEM=="dma_heap", KERNEL=="system", GROUP="gpu", MODE="0660"
    '';

    # Only CAMERA_ICP.elf (Spectra ICP firmware): the vendor firmware tree symlinks /firmware/image,
    # which hardware.firmware compression rejects as dangling.
    hardware.firmware = lib.optional (cfg.camera == "spectra") (
      pkgs.runCommand "agnos-camera-firmware" { } ''
        install -Dm444 ${cfg.vendor}/lib/firmware/CAMERA_ICP.elf $out/lib/firmware/CAMERA_ICP.elf
      ''
    );

    system.activationScripts.agnosHardwareVamos = lib.stringAfter [ "agnosHardware" ] ''
      mkdir -p /data /persist /cache /firmware /dsp
      mkdir -p /lib && ln -sfn /firmware/image /lib/firmware
    '';

    environment.systemPackages = [ cfg.vendor.bin ];

    nixpilot.units = {
      boot = "local-fs.target";
      wifi = "multi-user.target";
    };

    systemd.services.wifi.path = [
      pkgs.coreutils
      config.systemd.package
    ];
  };
}
