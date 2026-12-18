# The comma device for comma-system.nix: the AGNOS 4.9 or vamOS mainline kernel and boot flow (ABL boots boot.img
# without initrd, the kernel mounts the system partition and starts /sbin/init), the Qualcomm blobs and hardware units.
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
  imports = [
    ./isolation.nix
    ./tailscale.nix
  ];

  # "vamos": the mainline kernel of vamOS (its 7.2 patches on nixpkgs 7.3, overlays/kernels/vamos.nix) with nixpkgs'
  # systemd. Not the Qualcomm blobs: they need the downstream KGSL driver (mainline has msm DRM, Mesa freedreno).
  options.nixpilot.kernel = lib.mkOption {
    type = lib.types.enum [
      "agnos"
      "vamos"
    ];
    default = "agnos";
    description = "kernel of the image: AGNOS 4.9 or vamOS mainline";
  };
  # the camera path of the vamOS kernel (overlays/kernels/vamos.nix, vamosKernelFor): "spectra" (the downstream driver
  # as an external module, camerad unchanged) or "camss" (mainline CAMSS and V4L2 sensor drivers, camerad needs a port)
  options.nixpilot.camera = lib.mkOption {
    type = lib.types.enum [
      "none"
      "spectra"
      "camss"
    ];
    default = "none";
    description = "camera driver of the vamOS kernel";
  };
  options.nixpilot.vendor = lib.mkOption {
    type = lib.types.package;
    description = "Qualcomm blobs (os/agnos/vendor.nix)";
  };
  options.nixpilot.version = lib.mkOption {
    type = lib.types.str;
    # changes with each part of the image, so that openpilot's updater flashes a new image (it compares /VERSION
    # with AGNOS_VERSION of the branch)
    default =
      "nixos-"
      + builtins.substring 0 12 (
        builtins.hashString "sha256" (
          lib.concatStringsSep " " (
            map toString [
              cfg.openpilot
              cfg.commaUserspace
              cfg.python
              cfg.vendor
              config.boot.kernelPackages.kernel
              config.system.nixos.version
              # the OS layer: an image with another systemd or another /etc is another version (the updater compares it)
              config.systemd.package
              config.system.build.etc
            ]
          )
        )
      );
    description = "/VERSION: the AGNOS_VERSION (launch_env.sh) of a branch that installs this image (os-manifest)";
  };

  config = lib.mkMerge [
    (lib.mkIf (cfg.kernel == "vamos") {
      boot.kernelPackages = pkgs.vamosKernelPackagesFor cfg.camera;
      boot.extraModulePackages = lib.optional (
        cfg.camera == "spectra"
      ) config.boot.kernelPackages.spectra-camera;
      # the camera firmware of the blobs (CAMERA_ICP.elf for Spectra's ICP), not their GL libraries. Only that file:
      # the vendor firmware has a link to /firmware/image (the modem partition), which the compression of
      # hardware.firmware rejects as broken. Venus and the modem firmware come from /firmware/image (/lib/firmware)
      # vamOS 90-camera.rules (liberation-day-7.2): camerad opens the request manager by the by-path name of the
      # downstream kernel (spectra.cc); the DMA-BUF heap of the camera and model buffers for the gpu group
      services.udev.extraRules = lib.mkIf (cfg.camera == "spectra") ''
        SUBSYSTEM=="video4linux", KERNEL=="video*", ATTR{name}=="cam-req-mgr", SYMLINK+="v4l/by-path/platform-soc:qcom_cam-req-mgr-video-index0"
        SUBSYSTEM=="dma_heap", KERNEL=="system", GROUP="gpu", MODE="0660"
      '';
      # the vamOS kernel loads no compressed firmware (no CONFIG_FW_LOADER_COMPRESS); NixOS compresses with zstd from 5.19
      hardware.firmwareCompression = "none";
      hardware.firmware = lib.optional (cfg.camera == "spectra") (
        pkgs.runCommand "agnos-camera-firmware" { } ''
          install -Dm444 ${cfg.vendor}/lib/firmware/CAMERA_ICP.elf $out/lib/firmware/CAMERA_ICP.elf
        ''
      );
      nixpilot.systemd = "nixpkgs";
      nixpilot.cgroupCpus = true;
    })
    {
      nixpkgs.config.allowUnfreePredicate = p: lib.getName p == "agnos-vendor";

      # --- boot: ABL -> boot.img (kernel + dtb, no initrd) -> kernel mounts system_<slot> -> /sbin/init
      boot.kernelPackages = lib.mkIf (cfg.kernel == "agnos") (pkgs.linuxPackagesFor pkgs.agnosKernel);
      boot.initrd.enable = false;
      boot.loader.grub.enable = false;
      # /sbin/init is also in the image (agnos-system-img), the kernel needs it on the first boot
      boot.loader.initScript.enable = true;
      # The AGNOS kernel has the drivers built in, NixOS must not ask for modules it does not have
      boot.initrd.includeDefaultModules = false;
      boot.kernelModules = lib.mkForce [ ];
      # the kernel command line is in boot.img; the root partition comes from ABL
      fileSystems."/" = {
        device = "/dev/root";
        fsType = "ext4";
      };
      # /data, /persist, /cache, /firmware, /dsp: mounted by comma's boot.service (boot.sh), as in AGNOS

      # /usr/comma/init and run_in_app_group.sh (CPU, I/O and IRQ placement): systemd settings, isolation.nix
      # systemd 258 mounts cgroup2 with nsdelegate, which 4.9 does not have (EINVAL: "Failed to mount API filesystems",
      # PID 1 freezes); it uses a mount that is already there. AGNOS' init mounts it the same way.
      # The cpuset controller of 4.9 is not a cgroup2 controller, but it stays bound to the cgroup2 root while no v1
      # hierarchy has it: each move of a task to another cgroup (PID 1 to init.scope, a service to its cgroup) then
      # resets its CPU affinity to all CPUs (cpuset_attach, top_cpuset), and CPUAffinity= of system.conf is lost
      # (isolation.nix). A v1 hierarchy with only cpuset, without groups, unbinds it; AGNOS' /dev/cpusets does this too.
      boot.postBootCommands = lib.mkIf (cfg.kernel == "agnos") (
        lib.mkBefore ''
          mountpoint -q /sys/fs/cgroup || mount -n -t cgroup2 -o nosuid,nodev,noexec cgroup2 /sys/fs/cgroup
          mkdir -p /dev/cpusets && mount -n -t cgroup -o cpuset cpusets /dev/cpusets
        ''
      );
      # Qualcomm scheduler setting (not in mainline kernels)
      boot.kernel.sysctl."kernel.sched_boost" = lib.mkIf (cfg.kernel == "agnos") 1;

      system.activationScripts.agnosHardware = lib.stringAfter [ "agnos" ] ''
        # openpilot checks these files for the hardware
        touch /AGNOS /TICI
        # openpilot's launch script and updater compare it with AGNOS_VERSION (HARDWARE.get_os_version)
        echo -n ${lib.escapeShellArg cfg.version} > /VERSION
        # firmware: the NixOS path (hardware.firmware) for the blobs, the kernel fallback /lib/firmware for
        # the modem partition (AGNOS: firmware_class.path=/firmware/image)
        mkdir -p /lib && ln -sfn /firmware/image /lib/firmware
      '';

      # --- Qualcomm userspace: GL/EGL for the UI, firmware
      hardware.graphics.enable = true;
      hardware.graphics.package = lib.mkIf (cfg.kernel == "agnos") cfg.vendor;
      hardware.firmware = lib.mkIf (cfg.kernel == "agnos") [ cfg.vendor ];

      # --- comma units that need the device
      nixpilot.units = {
        boot = "local-fs.target";
        agnos-debug = "multi-user.target";
        ultimate_provisioning = "multi-user.target";
        lte = "multi-user.target";
        modem = "multi-user.target";
        magic = "multi-user.target";
        wifi = "multi-user.target";
        power_monitor = "multi-user.target";
        power_drop_monitor = "multi-user.target";
        brightnessd = "multi-user.target";
        uevent-helper = "multi-user.target";
        adb-param-watcher = "multi-user.target";
      };
      systemd.paths.adb-param-watcher.wantedBy = [ "multi-user.target" ];

      # A/B slots: abctl (closed AGNOS program) for openpilot's OS update (agnos.py: --boot_slot, --set_active,
      # --set_unbootable) and the launch script (sudo abctl --set_success after a good boot)
      environment.systemPackages = [
        (pkgs.runCommand "abctl" { } "mkdir -p $out/bin && ln -s ${cfg.vendor}/bin/abctl $out/bin/")
      ];

      # Expose the Adreno GPU to Nix builds (openpilot/qcom-models.nix) via requiredSystemFeatures = [ "qcom-gpu" ]
      nix.settings = {
        system-features = lib.mkAfter [ "qcom-gpu" ];
        extra-sandbox-paths = [
          "/dev/kgsl-3d0?"
          "/dev/dri/renderD128?"
          "/run/opengl-driver/lib?"
        ];
      };

      system.disableInstallerTools = true;
    }
  ];
}
