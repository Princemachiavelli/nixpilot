# Native NixOS OS layer: exported NixOS modules, shared kernel/blob artifacts, and per-patchset OS images.
{ inputs, ... }:
let
  deviceModule = {
    imports = [
      inputs.tribuchet.nixosModules.default
      ../os/modules/device.nix
    ];
  };
  qcomBuilderModule = {
    imports = [
      inputs.tribuchet.nixosModules.default
      ../os/modules/qcom-builder.nix
    ];
  };
in
{
  flake.nixosModules = {
    default = deviceModule;
    device = deviceModule;
    blendful = ../os/modules/blendful.nix;
    boot-health = ../os/modules/boot-health.nix;
    comma-system = ../os/modules/comma-system.nix;
    dsp = ../os/modules/dsp.nix;
    fastfetch = ../os/modules/fastfetch.nix;
    hardware = ../os/modules/hardware;
    isolation = ../os/modules/isolation.nix;
    jetlink = ../os/modules/jetlink.nix;
    live-switch = ../os/modules/live-switch.nix;
    low-latency-controls = ../os/modules/low-latency-controls.nix;
    mapd = ../os/modules/mapd.nix;
    nav-bridge = ../os/modules/nav-bridge.nix;
    open-wifi = ../os/modules/open-wifi.nix;
    powersave = ../os/modules/powersave.nix;
    profiles = ../os/modules/profiles.nix;
    qcom-builder = qcomBuilderModule;
    r2-sync = ../os/modules/r2-sync.nix;
    rtc-offset = ../os/modules/rtc-offset.nix;
    rust-ui = ../os/modules/rust-ui.nix;
    subaru-auto-lock = ../os/modules/subaru-auto-lock.nix;
    systemd-legacy = ../os/modules/systemd-legacy.nix;
    tailscale = ../os/modules/tailscale.nix;
    uefi-boot = ../os/modules/uefi-boot.nix;
    usb-gadget = ../os/modules/usb-gadget.nix;
    vasm = ../os/modules/vasm.nix;
    vision-signs = ../os/modules/vision-signs.nix;
    wifi-ap = ../os/modules/wifi-ap.nix;
    wifi-fallback = ../os/modules/wifi-fallback.nix;
  };

  perSystem =
    {
      pkgs,
      npPkgsDevice,
      osFor,
      nixosFor,
      nixosWithModelsFor,
      manifestFor,
      manifestWithModelsFor,
      osBranchFor,
      osBranchWithModelsFor,
      flatten,
      ...
    }:
    {
      packages =
        flatten (
          b:
          {
            # Native NixOS system image, OTA manifest, and Method (2) os-branch matching this patchset's kernel/camera
            os-system-img = osFor.${b.name}.system-img (nixosFor b);
            os-manifest = manifestFor b;
            os-branch = osBranchFor b;
          }
          // pkgs.lib.optionalAttrs (b ? openpilot-device-with-models) {
            os-toplevel-with-models = (nixosWithModelsFor b).config.system.build.toplevel;
            os-system-img-with-models = osFor.${b.name}.system-img (nixosWithModelsFor b);
            os-manifest-with-models = manifestWithModelsFor b;
            os-branch-with-models = osBranchWithModelsFor b;
          }
        )
        // {
          # Downstream AGNOS 4.9 kernel, boot image, Qualcomm blobs, and comma userspace
          agnos-kernel = npPkgsDevice.agnosKernel;
          agnos-boot-img = osFor.upstream.boot-img;
          agnos-vendor = osFor.upstream.vendor;
          agnos-comma-userspace = osFor.upstream.commaUserspace;

          # vamOS mainline kernel (Linux 7.3) with selectable camera paths and boot image
          vamos-kernel = npPkgsDevice.vamosKernel;
          vamos-kernel-spectra = npPkgsDevice.vamosKernelFor "spectra";
          vamos-kernel-camss = npPkgsDevice.vamosKernelFor "camss";
          vamos-spectra-camera = (npPkgsDevice.vamosKernelPackagesFor "spectra").spectra-camera;
          vamos-boot-img = osFor.upstream.vamos-boot-img;

          # agnos-mainline kernel (commaai/agnos-builder#779, Linux 7.3 for comma four)
          agnos-mainline-kernel = npPkgsDevice.agnosMainlineKernel;
          agnos-mainline-kernel-camss-pix = npPkgsDevice.agnosMainlineKernelFor "camss-pix";
          agnos-mainline-boot-img = osFor.upstream.agnos-mainline-boot-img;
          agnos-mainline-boot-img-dsp = osFor.upstream.bootImgForSpec {
            kernel = npPkgsDevice.agnosMainlineKernel;
            kernelType = "agnos-mainline";
            device = "mici";
            enableDsp = true;
          };

          # Standalone Hexagon v65 CDSP runtime & vision models (V-ASM + Speed/STOP signs)
          inherit (npPkgsDevice)
            qcom-fastrpc
            abl-uefi-chainloader
            xbl-uboot
            xbl-uboot-image
            ;
          dsp-vision-agnos = npPkgsDevice.nixpilot-dsp-vision-agnos;
          dsp-vision-mainline = npPkgsDevice.nixpilot-dsp-vision-mainline;

          # Stock AGNOS comparison: comma's release (upstream pin) vs StarPilot's
          agnos-reference-diff = pkgs.callPackage ../os/agnos/reference-diff.nix {
            a = osFor.upstream.reference;
            b = osFor.starpilot.reference;
          };
        };
    };
}
