# The comma device for comma-system.nix: the AGNOS 4.9, vamOS mainline, or agnos-mainline kernel and boot flow
# (ABL boots boot.img without initrd, the kernel mounts the system partition and starts /sbin/init), the Qualcomm
# blobs (or mainline Mesa/QRTR stack) and hardware units.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
  compat = import ./compat.nix;
  isMainline = cfg.kernel != "agnos";
  # Minimal alsa-utils (only amixer is needed by boot.sh) without pulling PulseAudio/PipeWire/GStreamer
  alsaUtils = pkgs.alsa-utils.override {
    alsa-plugins = pkgs.runCommand "empty-alsa-plugins" { } "mkdir -p $out/lib/alsa-lib";
    withPipewireLib = false;
  };
  # Mainline SDM845 firmware subset (~4.8 MiB) from linux-firmware: WCN3990 Wi-Fi, Adreno 630 GPU, QCA BT.
  # Modem, ADSP, Venus, and Zap shader firmware come from the device's /firmware/image partition.
  mainlineFirmware = pkgs.runCommand "agnos-mainline-sdm845-firmware" { } ''
    mkdir -p $out/lib/firmware/ath10k/WCN3990/hw1.0 $out/lib/firmware/qcom $out/lib/firmware/qca
    cp -aL ${pkgs.linux-firmware}/lib/firmware/ath10k/WCN3990/hw1.0/{board-2.bin,firmware-5.bin,wlanmdsp.mbn} \
      $out/lib/firmware/ath10k/WCN3990/hw1.0/
    cp -aL ${pkgs.linux-firmware}/lib/firmware/qcom/a630_* $out/lib/firmware/qcom/
    cp -aL ${pkgs.linux-firmware}/lib/firmware/qca/crbtfw21.tlv* ${pkgs.linux-firmware}/lib/firmware/qca/crnv21.bin* \
      $out/lib/firmware/qca/
  '';
in
{
  imports = [
    ./isolation.nix
    ./tailscale.nix
  ];

  # "vamos": the mainline kernel of vamOS (its 7.2 patches on nixpkgs 7.3, overlays/kernels/vamos.nix) with nixpkgs'
  # systemd. "agnos-mainline": the suburbazine Linux 7.3 mainline port (commaai/agnos-builder#779, overlays/kernels/
  # agnos-mainline.nix), mici only. Mainline kernels use msm DRM + Mesa freedreno instead of the KGSL blobs.
  options.nixpilot.kernel = lib.mkOption {
    type = lib.types.enum (lib.attrNames compat);
    default = "agnos";
    description = "kernel of the image: AGNOS 4.9, vamOS mainline, or agnos-mainline (Linux 7.3)";
  };
  # Camera driver of the device kernel (os/modules/compat.nix gates valid kernel/camera pairs):
  # - "none": no camera driver (mainline bring-up and OS matrix)
  # - "spectra": downstream Spectra ISP driver (built into AGNOS 4.9, external module on vamOS)
  # - "camss": vamOS mainline CAMSS with qcom-camss-vfe.h register ioctls
  # - "camss-pix": agnos-mainline CAMSS VFE170 PIX + cam-comma-sensor (commaai/agnos-builder#779)
  options.nixpilot.camera = lib.mkOption {
    type = lib.types.enum [
      "none"
      "spectra"
      "camss"
      "camss-pix"
    ];
    description = "camera driver of the device kernel";
  };
  options.nixpilot.device = lib.mkOption {
    type = lib.types.enum [
      "mici" # comma four
      "tizi" # comma 3X
    ];
    default = "mici";
    description = "comma device that the image is built for: mici (comma four) or tizi (comma 3X)";
  };
  options.nixpilot.cameraMode = lib.mkOption {
    type = lib.types.enum [
      "auto"
      "pix"
      "gpu"
      "cpu"
    ];
    default = "auto";
    description = "CAMSS_MODE runtime ISP backend for camss-pix camerad (auto, pix, gpu, or cpu fallback)";
  };
  options.nixpilot.vendor = lib.mkOption {
    type = lib.types.package;
    description = "Qualcomm blobs (os/agnos/vendor.nix)";
  };
  options.nixpilot.nixpilotRev = lib.mkOption {
    type = lib.types.str;
    default = "unknown";
    description = "Git revision of the nixpilot flake recorded in /BUILD for drive log provenance";
  };
  options.nixpilot.profile = lib.mkOption {
    type = lib.types.str;
    default = "base";
    description = "Active NixOS profile/specialisation name recorded in /BUILD (e.g. base, sng, long)";
  };
  options.nixpilot.isSpecialisation = lib.mkOption {
    type = lib.types.bool;
    default = false;
    description = "Internal flag set by specialisations so /etc/nixpilot-base-system stays pinned to the root toplevel";
  };
  options.nixpilot.rebootOnBootFailure = lib.mkOption {
    type = lib.types.bool;
    default = true;
    description = "Automatically reboot if boot.service fails on real comma hardware so ABL rolls back to the fallback A/B slot hands-free";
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
    {
      nixpilot.camera = lib.mkOptionDefault compat.${cfg.kernel}.default;
      assertions = [
        {
          assertion = lib.elem cfg.camera compat.${cfg.kernel}.cameras;
          message = "nixpilot.camera = \"${cfg.camera}\" is not supported by nixpilot.kernel = \"${cfg.kernel}\" (allowed: ${
            lib.concatStringsSep ", " compat.${cfg.kernel}.cameras
          })";
        }
        {
          assertion = lib.elem cfg.device compat.${cfg.kernel}.devices;
          message = "nixpilot.device = \"${cfg.device}\" is not supported by nixpilot.kernel = \"${cfg.kernel}\" (supported devices: ${
            lib.concatStringsSep ", " compat.${cfg.kernel}.devices
          })";
        }
      ];
    }
    (lib.mkIf isMainline {
      # mainline kernels do not need NixOS's zstd firmware recompression (and vamOS disables CONFIG_FW_LOADER_COMPRESS)
      hardware.firmwareCompression = "none";
      nixpilot.systemd = "nixpkgs";
      nixpilot.cgroupCpus = true;
    })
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
      hardware.firmware = lib.optional (cfg.camera == "spectra") (
        pkgs.runCommand "agnos-camera-firmware" { } ''
          install -Dm444 ${cfg.vendor}/lib/firmware/CAMERA_ICP.elf $out/lib/firmware/CAMERA_ICP.elf
        ''
      );
    })
    (lib.mkIf (cfg.kernel == "agnos-mainline") {
      boot.kernelPackages = pkgs.agnosMainlineKernelPackagesFor cfg.camera;
      # Mainline Linux device permissions (commaai/agnos-builder#779 99-comma.rules)
      services.udev.extraRules = ''
        SUBSYSTEM=="drm", KERNEL=="card*|renderD*", GROUP="gpu", MODE="0660"
        SUBSYSTEM=="dma_heap", GROUP="gpu", MODE="0660"
        SUBSYSTEM=="input", KERNEL=="event*", MODE="0666"
        SUBSYSTEM=="spidev", MODE="0666"
        SUBSYSTEM=="i2c-dev", GROUP="gpio", MODE="0660"
        SUBSYSTEM=="gpio", KERNEL=="gpiochip*", GROUP="gpio", MODE="0660"
        SUBSYSTEM=="tty", KERNEL=="ttyHS*", GROUP="gpio", MODE="0660"
        SUBSYSTEM=="tty", KERNEL=="ttyMSM*|ttyUSB*", GROUP="dialout", MODE="0660"
        SUBSYSTEM=="video4linux", GROUP="video", MODE="0660"
        SUBSYSTEM=="media", GROUP="video", MODE="0660"
        SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", MODE="0664"
        SUBSYSTEM=="backlight", KERNEL=="panel0-backlight", ACTION=="add|change", RUN+="${pkgs.coreutils}/bin/chmod 0666 /sys$devpath/brightness /sys$devpath/bl_power"
      '';
      users.groups = {
        render = { };
        i2c = { };
      };
      users.users.comma.extraGroups = [
        "render"
        "input"
        "i2c"
      ];
      environment.etc."asound.conf".source = "${cfg.commaUserspace}/etc/asound.conf";
      networking.networkmanager.wifi.powersave = false;
      nixpilot.extraEnv = lib.mkIf (cfg.camera == "camss-pix") {
        CAMSS_MODE = cfg.cameraMode;
      };
      # Open-source mainline Qualcomm QRTR daemons (rmtfs, tqftpserv, pd-mapper, qrtr),
      # UFS BSG-capable abctl, and mainline hardware diagnostics (no closed agnos-vendor blobs).
      environment.systemPackages = [
        (pkgs.runCommand "agnos-mainline-abctl" { } ''
          install -Dm755 ${cfg.commaUserspace}/bin/abctl $out/bin/abctl
        '')
        pkgs.qrtr
        pkgs.tqftpserv
        pkgs.pd-mapper
        pkgs.rmtfs
        pkgs.qbootctl
        pkgs.libgpiod
        (pkgs.v4l-utils.override {
          withGUI = false;
          withBPF = false;
        })
        pkgs.i2c-tools
        pkgs.iw
        pkgs.ethtool
        pkgs.kmod
        pkgs.iproute2
      ];
      systemd.services.boot.path = [ pkgs.kmod ];
      systemd.services.wifi.path = [
        pkgs.kmod
        pkgs.iproute2
        pkgs.gnugrep
        pkgs.gawk
        pkgs.qrtr
        pkgs.tqftpserv
        pkgs.pd-mapper
        pkgs.rmtfs
      ];
      systemd.services.lte.path = [
        pkgs.libgpiod
        pkgs.gawk
        pkgs.gnused
      ];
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

      system.activationScripts.agnosHardware = lib.stringAfter [ "agnos" "udevd" ] ''
        # openpilot checks these files for the hardware
        touch /AGNOS /TICI
        # openpilot's launch script and updater compare it with AGNOS_VERSION (HARDWARE.get_os_version)
        echo -n ${lib.escapeShellArg cfg.version} > /VERSION
        # Hardware::get_init_logs() records /BUILD into initData.commands on every rlog, qlog, and bootlog
        cat > /BUILD <<EOF
        system=''${systemConfig:-$(readlink -f /run/current-system 2>/dev/null || echo unknown)}
        openpilot=${cfg.openpilot}
        version=${cfg.version}
        nixpilot_rev=${cfg.nixpilotRev}
        profile=${cfg.profile}
        EOF
        ${lib.optionalString (!cfg.isSpecialisation) ''
          if [ -n "''${systemConfig:-}" ] && [ -d "$systemConfig" ]; then
            echo -n "$systemConfig" > /etc/nixpilot-base-system
          fi
        ''}
        ${lib.optionalString (cfg.kernel == "agnos") ''
          # Match stock AGNOS firmware layout on Linux 4.9:
          # pil-q6v5-mss opens 25+ modem.b* blobs inside a single open("/dev/subsys_modem") syscall; if
          # /lib/firmware is a symlink to /firmware/image, each blob traverses 4 symlinks and hits Linux 4.9's
          # MAXSYMLINKS (40 -> -ELOOP) on modem.b09/modem.b12, preventing the modem/Wi-Fi subsystem from booting.
          # Pointing firmware_class.path directly at /firmware/image (0 symlinks) and /lib/firmware at the
          # vendor firmware tree (a630, CAMERA_ICP, ipa_fws, wlan/qca_cld) matches stock AGNOS 1:1.
          if [ -e /sys/module/firmware_class/parameters/path ]; then
            echo -n "/firmware/image" > /sys/module/firmware_class/parameters/path
          fi
          mkdir -p /lib && ln -sfn ${cfg.vendor}/lib/firmware /lib/firmware
        ''}
        ${lib.optionalString (cfg.kernel == "vamos") ''
          mkdir -p /lib && ln -sfn /firmware/image /lib/firmware
        ''}
        ${lib.optionalString (cfg.kernel == "agnos-mainline") ''
          # Point firmware_class.path directly at /firmware/image so pd-mapper (modemuw.jsn / adspua.jsn),
          # tqftpserv, and kernel remoteproc firmware loading find modem/ADSP/Venus/zap blobs directly,
          # while /lib/firmware exposes the linux-firmware subset (ath10k WCN3990, a630, qca BT).
          if [ -e /sys/module/firmware_class/parameters/path ]; then
            echo -n "/firmware/image" > /sys/module/firmware_class/parameters/path
          fi
          mkdir -p /lib && ln -sfn ${mainlineFirmware}/lib/firmware /lib/firmware
        ''}
        # Qualcomm tftp_server serves modem (mpss) and ADSP RFS through /system/rfs/msm/*
        for sub in adsp mpss; do
          mkdir -p "/system/rfs/msm/$sub/readonly"
          ln -sfn /firmware "/system/rfs/msm/$sub/readonly/firmware"
          ln -sfn /data/persist/hlos_rfs/shared "/system/rfs/msm/$sub/hlos"
          ln -sfn "/data/persist/rfs/msm/$sub" "/system/rfs/msm/$sub/readwrite"
          ln -sfn /data/persist/rfs/shared "/system/rfs/msm/$sub/shared"
        done
        ln -sfn /data/tombstones/lpass /system/rfs/msm/adsp/ramdumps
        ln -sfn /data/tombstones/modem /system/rfs/msm/mpss/ramdumps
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

      # Qualcomm userspace daemons (abctl, cnss_daemon, irsc_util, pdmappersvc, rmt_storage, tftp_server on 4.9/vamos;
      # open-source QRTR stack + UFS BSG abctl on agnos-mainline above) plus tools used by /usr/comma/boot.sh.
      environment.systemPackages = [
        alsaUtils
        pkgs.e2fsprogs
        (pkgs.writeShellScriptBin "nixpilot-profile" ''
          set -euo pipefail
          base=""
          if [ -f /etc/nixpilot-base-system ]; then
            base=$(cat /etc/nixpilot-base-system)
          elif [ -L /sbin/init ]; then
            base=$(dirname "$(readlink -f /sbin/init)")
          else
            base=$(readlink -f /run/current-system)
          fi

          cmd=''${1:-status}
          flag=''${2:-}

          if [ "$cmd" = "status" ] || [ "$cmd" = "list" ]; then
            echo "=== active (/BUILD) ==="
            cat /BUILD 2>/dev/null || true
            echo "=== available profiles (root: $base) ==="
            echo "  base"
            if [ -d "$base/specialisation" ]; then
              for p in "$base"/specialisation/*; do
                [ -e "$p" ] && echo "  $(basename "$p")"
              done
            fi
            exit 0
          fi

          if [ "$cmd" = "base" ]; then
            target="$base"
          elif [ -d "$base/specialisation/$cmd" ]; then
            target="$base/specialisation/$cmd"
          else
            echo "error: unknown profile '$cmd' (run 'nixpilot-profile list')" >&2
            exit 1
          fi

          if [ "$flag" = "--boot" ]; then
            ln -sfn "$target/init" /sbin/init
            echo "set default boot profile -> $cmd ($target)"
          fi

          echo "switching live to profile '$cmd' ($target)..."
          systemctl reset-failed nixpilot-profile-switch.service 2>/dev/null || true
          exec systemd-run --collect --unit=nixpilot-profile-switch --wait --pipe "$target/bin/switch-to-configuration" switch
        '')
      ]
      ++ lib.optional (cfg.kernel != "agnos-mainline") (
        pkgs.runCommand "agnos-vendor-bins" { } "mkdir -p $out/bin && ln -s ${cfg.vendor}/bin/* $out/bin/"
      );

      # Grow the ext4 rootfs to fill the full 11.6 GiB system_<slot> partition on first boot
      systemd.services.nixpilot-grow-root = {
        description = "Expand root ext4 filesystem to fill system_<slot> partition";
        after = [ "boot.service" ];
        wantedBy = [ "multi-user.target" ];
        unitConfig.ConditionPathExists = "/dev/disk/by-partlabel/system_a";
        serviceConfig = {
          Type = "oneshot";
          ExecStart = pkgs.writeShellScript "nixpilot-grow-root" ''
            slot=$(sed -n 's/.*androidboot\.slot_suffix=\(_[ab]\).*/\1/p' /proc/cmdline)
            [ -n "$slot" ] && [ -b "/dev/disk/by-partlabel/system$slot" ] || exit 0
            ${pkgs.e2fsprogs}/bin/resize2fs "/dev/disk/by-partlabel/system$slot" || true
          '';
        };
      };

      # Ensure boot.sh and wifi.sh always have their runtime tools on PATH
      systemd.services.boot = {
        path = [
          alsaUtils
          pkgs.e2fsprogs
          pkgs.util-linux
          pkgs.coreutils
          pkgs.gnugrep
          pkgs.gnused
          pkgs.findutils
          config.systemd.package
        ];
        serviceConfig.ExecStopPost = lib.mkIf cfg.rebootOnBootFailure [
          "${pkgs.runtimeShell} -c 'if [ \"$SERVICE_RESULT\" != success ] && ${pkgs.gnugrep}/bin/grep -qaE \"mici|tizi|tici\" /sys/firmware/devicetree/base/model 2>/dev/null && ${pkgs.gnugrep}/bin/grep -qa \"qcom,sdm845\" /sys/firmware/devicetree/base/compatible 2>/dev/null; then ${config.systemd.package}/bin/systemctl --no-block reboot; fi'"
        ];
      };
      systemd.services.wifi.path = [
        pkgs.coreutils
        config.systemd.package
      ];
      systemd.services.lte.path = [
        pkgs.usbutils
        pkgs.coreutils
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
