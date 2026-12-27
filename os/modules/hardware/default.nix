# Shared comma hardware module: options, assertions, common boot/activation/RFS/units,
# importing kernel-specific profiles (agnos-4.9.nix, vamos.nix, agnos-mainline.nix).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;
  npPkgs = cfg.pkgs;
  fwPkgs = cfg.firmwarePkgs;
  compat = import ../compat.nix;
  inherit (cfg) isMainline;
  alsaUtils = npPkgs.alsa-utils-minimal;

  # Machine-config-bound firmware & device-artifact scope (analogous to jetpack-nixos's
  # `config.hardware.nvidia-jetpack.firmwarePkgs`), customizable per machine via
  # `nixpilot.firmwarePkgsExtensions` without global nixpkgs overlays.
  baseFirmwarePkgs = lib.makeScope npPkgs.newScope (fwSelf: {
    inherit (cfg) vendor commaUserspace bootImg;

    # Mainline SDM845 firmware subset from linux-firmware: WCN3990 Wi-Fi, Adreno 630 GPU, QCA BT,
    # external USB Wi-Fi 6/6E/7 (Realtek rtw89 8852cu/8852bu/8852au/8851bu/8922au + MediaTek mt7921u/mt7925u),
    # plus the device-signed Adreno 630 zap shader (a630_zap.*, 29 KiB) from agnos-builder-mainline (no stock
    # AGNOS rootfs tarball required) so drm/msm initializes the 3D GPU.
    mainlineFirmware = pkgs.runCommand "agnos-mainline-sdm845-firmware" { } ''
      mkdir -p $out/lib/firmware/ath10k/WCN3990/hw1.0 $out/lib/firmware/qcom $out/lib/firmware/qca \
        $out/lib/firmware/rtw89 $out/lib/firmware/mediatek/mt7925
      cp -aL ${pkgs.linux-firmware}/lib/firmware/ath10k/WCN3990/hw1.0/{board-2.bin,firmware-5.bin,wlanmdsp.mbn} \
        $out/lib/firmware/ath10k/WCN3990/hw1.0/
      # Set ATH10K_FW_FEATURE_MFP_SUPPORT (bit 12, offset 0x21: 0x00 -> 0x10) per commaai/vamOS#133 so
      # WCN3990 firmware treats PMF peers as protected (fixes status=30 reconnect hangs & 10x PMF throughput drop).
      fw="$out/lib/firmware/ath10k/WCN3990/hw1.0/firmware-5.bin"
      chmod 644 "$fw"
      orig_sha=$(sha256sum "$fw" | awk '{print $1}')
      if [ "$orig_sha" = "fef6539e0127579536bc977be57a90d018b83f2931fedc3a8870fbe38d6c4127" ]; then
        printf '\x10' | dd of="$fw" bs=1 seek=33 count=1 conv=notrunc status=none
        new_sha=$(sha256sum "$fw" | awk '{print $1}')
        [ "$new_sha" = "5a2be7e78fea5997be65af401e13d5a0832b960680c73b08a4a4359765441db6" ] || {
          echo "ERROR: unexpected patched firmware-5.bin sha256: $new_sha" >&2
          exit 1
        }
      elif [ "$orig_sha" != "5a2be7e78fea5997be65af401e13d5a0832b960680c73b08a4a4359765441db6" ]; then
        echo "ERROR: unexpected upstream WCN3990 firmware-5.bin sha256: $orig_sha (re-verify vamOS#133 mfp bit)" >&2
        exit 1
      fi
      chmod 444 "$fw"
      cp -aL ${pkgs.linux-firmware}/lib/firmware/qcom/a630_* $out/lib/firmware/qcom/
      cp -aL ${pkgs.linux-firmware}/lib/firmware/qca/crbtfw21.tlv* ${pkgs.linux-firmware}/lib/firmware/qca/crnv21.bin* \
        $out/lib/firmware/qca/
      # External USB Wi-Fi 6/6E/7 firmware (BrosTrend AXE5400 RTL8832CU -> rtw8852c_fw*, plus rtw89/mt7921u/mt7925u)
      cp -aL ${pkgs.linux-firmware}/lib/firmware/rtw89/rtw8852c_fw*.bin \
        ${pkgs.linux-firmware}/lib/firmware/rtw89/rtw8852b_fw*.bin \
        ${pkgs.linux-firmware}/lib/firmware/rtw89/rtw8852a_fw*.bin \
        ${pkgs.linux-firmware}/lib/firmware/rtw89/rtw8851b_fw*.bin \
        ${pkgs.linux-firmware}/lib/firmware/rtw89/rtw8922a_fw*.bin \
        $out/lib/firmware/rtw89/
      cp -aL ${pkgs.linux-firmware}/lib/firmware/mediatek/WIFI_RAM_CODE_MT7961_1*.bin \
        ${pkgs.linux-firmware}/lib/firmware/mediatek/WIFI_MT7961_patch_mcu_1*.bin \
        $out/lib/firmware/mediatek/
      cp -aL ${pkgs.linux-firmware}/lib/firmware/mediatek/mt7925/WIFI_*.bin \
        $out/lib/firmware/mediatek/mt7925/
      cp -aL ${
        if cfg.agnosBuilderMainline != null then
          "${cfg.agnosBuilderMainline}/userspace/root/usr/lib/firmware/a630_zap.*"
        else
          "${fwSelf.vendor}/lib/firmware/a630_zap.*"
      } $out/lib/firmware/
      cp -aL ${pkgs.wireless-regdb}/lib/firmware/regulatory.db* $out/lib/firmware/
    '';

    # Spectra ICP firmware only (avoids dangling /firmware/image symlink in full vendor tree).
    cameraFirmware = pkgs.runCommand "agnos-camera-firmware" { } ''
      install -Dm444 ${fwSelf.vendor}/lib/firmware/CAMERA_ICP.elf $out/lib/firmware/CAMERA_ICP.elf
    '';
  });
in
{
  imports = [
    ../boot-rollback.nix
    ../isolation.nix
    ../tailscale.nix
    ./agnos-4.9.nix
    ./vamos.nix
    ./agnos-mainline.nix
  ];

  # "vamos": the mainline kernel of vamOS (its 7.2 patches on nixpkgs 7.3, pkgs/kernels/vamos.nix) with nixpkgs'
  # systemd. "agnos-mainline": the suburbazine Linux 7.3 mainline port (commaai/agnos-builder#779, pkgs/kernels/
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
  options.nixpilot.cellularMode = lib.mkOption {
    type = lib.types.enum [
      "ecm"
      "ppp"
    ];
    default = "ppp";
    description = "Quectel EG25-G cellular data plane: 'ecm' (cdc_ether usb0/usb1 via DHCP, no pppd) or legacy 'ppp' (pppd over serial AT).";
  };
  options.nixpilot.agnosBuilderMainline = lib.mkOption {
    type = lib.types.nullOr lib.types.path;
    default = null;
    internal = true;
    description = "agnos-builder-mainline git source tree (supplies a630_zap.* and mainline scripts without stock AGNOS rootfs)";
  };
  options.nixpilot.vendor = lib.mkOption {
    type = lib.types.nullOr lib.types.package;
    default = null;
    description = "Qualcomm blobs (os/agnos/vendor.nix); unused on agnos-mainline";
  };
  options.nixpilot.firmwarePkgsExtensions = lib.mkOption {
    type = lib.types.listOf (lib.types.functionTo (lib.types.functionTo lib.types.attrs));
    default = [ ];
    description = "List of `.overrideScope` extensions (`final: prev: { ... }`) applied to `nixpilot.firmwarePkgs` for per-machine firmware/bootImg/userspace overrides.";
  };
  options.nixpilot.firmwarePkgs = lib.mkOption {
    type = lib.types.raw;
    readOnly = true;
    default = lib.foldl' (s: ext: s.overrideScope ext) baseFirmwarePkgs cfg.firmwarePkgsExtensions;
    description = "Machine-config-bound package scope (`lib.makeScope`) containing vendor blobs, commaUserspace, mainlineFirmware, cameraFirmware, and bootImg.";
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
  options.nixpilot.quietBoot = lib.mkOption {
    type = lib.types.bool;
    default = false;
    description = "Suppress early framebuffer kernel and systemd boot logs (quiet loglevel=3, systemd.show_status=false) for a clean boot straight into the splash screen";
  };
  options.nixpilot.patchXblSplash = lib.mkOption {
    type = lib.types.bool;
    default = false;
    description = "Opt-in: patch unsigned SDM845 xbl_<inactive> EnvDxe/brightness in nixpilot-sync-splash (disabled by default to avoid touching primary bootloaders during live switches)";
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
            map toString (
              [
                cfg.openpilot
                fwPkgs.commaUserspace
                cfg.python
                config.boot.kernelPackages.kernel
                config.system.nixos.version
                # the OS layer: an image with another systemd or another /etc is another version (the updater compares it)
                config.systemd.package
                config.system.build.etc
              ]
              ++ lib.optional (cfg.kernel != "agnos-mainline") fwPkgs.vendor
              ++ lib.optional (cfg.kernel == "agnos-mainline") fwPkgs.mainlineFirmware
            )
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
        {
          assertion = cfg.kernel == "agnos-mainline" || cfg.vendor != null;
          message = "nixpilot.vendor must be set when nixpilot.kernel = \"${cfg.kernel}\"";
        }
      ];
    }
    (lib.mkIf isMainline {
      # mainline kernels do not need NixOS's zstd firmware recompression (and vamOS disables CONFIG_FW_LOADER_COMPRESS)
      hardware.firmwareCompression = "none";
      nixpilot.systemd = "nixpkgs";
      nixpilot.cgroupCpus = true;
    })
    {
      nixpkgs.config.allowUnfreePredicate = p: lib.getName p == "agnos-vendor";

      # --- boot: ABL -> boot.img (kernel + dtb, no initrd) -> kernel mounts system_<slot> -> /sbin/init
      boot.initrd.enable = false;
      boot.loader.grub.enable = false;
      # /sbin/init is also in the image (agnos-system-img), the kernel needs it on the first boot
      boot.loader.initScript.enable = true;
      boot.initrd.includeDefaultModules = false;
      # AGNOS 4.9 is monolithic (no loadable modules); mainline kernels load modules from boot.kernelModules.
      boot.kernelModules = lib.mkIf (!isMainline) (lib.mkForce [ ]);
      # the kernel command line is in boot.img; the root partition comes from ABL
      fileSystems."/" = {
        device = "/dev/root";
        fsType = "ext4";
      };

      system.activationScripts.agnosHardware = lib.stringAfter [ "etc" "users" "udevd" ] ''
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
        kernel=${cfg.kernel}
        camera=${cfg.camera}
        EOF
        ${lib.optionalString (!cfg.isSpecialisation) ''
          if [ -n "''${systemConfig:-}" ] && [ -d "$systemConfig" ]; then
            echo -n "$systemConfig" > /etc/nixpilot-base-system
          fi
        ''}
      '';

      # --- Qualcomm userspace: GL/EGL for the UI
      hardware.graphics.enable = true;
      hardware.graphics.package = if !cfg.isMainline then fwPkgs.vendor else npPkgs.mesa-freedreno;

      # --- comma units shared by all kernels (systemd-pstore.service natively replaces agnos-debug.service)
      nixpilot.units = {
        lte = "multi-user.target";
        modem = "multi-user.target";
        magic = "multi-user.target";
        power_monitor = "multi-user.target";
        power_drop_monitor = "multi-user.target";
        brightnessd = "multi-user.target";
        adb-param-watcher = "multi-user.target";
      };
      systemd.paths.adb-param-watcher.wantedBy = [ "multi-user.target" ];
      # Retry adbd if USB gadget/FunctionFS setup races during boot (agnos-builder#807).
      systemd.services.adbd.serviceConfig = {
        Restart = "on-failure";
        RestartSec = 2;
      };

      environment.systemPackages = [
        alsaUtils
        pkgs.e2fsprogs
        pkgs.psmisc
        npPkgs.ufs-utils
      ]
      ++ lib.optional (cfg.cellularMode == "ppp") pkgs.ppp;

      systemd.tmpfiles.rules = [
        "d /etc/ppp 0755 root root -"
        # Qualcomm tftp_server / tqftpserv serves modem (mpss) and ADSP RFS through /system/rfs/msm/*
        "d /system/rfs/msm/adsp/readonly 0755 root root -"
        "L+ /system/rfs/msm/adsp/readonly/firmware - - - - /firmware"
        "L+ /system/rfs/msm/adsp/hlos - - - - /data/persist/hlos_rfs/shared"
        "L+ /system/rfs/msm/adsp/readwrite - - - - /data/persist/rfs/msm/adsp"
        "L+ /system/rfs/msm/adsp/shared - - - - /data/persist/rfs/shared"
        "L+ /system/rfs/msm/adsp/ramdumps - - - - /data/tombstones/lpass"
        "d /system/rfs/msm/mpss/readonly 0755 root root -"
        "L+ /system/rfs/msm/mpss/readonly/firmware - - - - /firmware"
        "L+ /system/rfs/msm/mpss/hlos - - - - /data/persist/hlos_rfs/shared"
        "L+ /system/rfs/msm/mpss/readwrite - - - - /data/persist/rfs/msm/mpss"
        "L+ /system/rfs/msm/mpss/shared - - - - /data/persist/rfs/shared"
        "L+ /system/rfs/msm/mpss/ramdumps - - - - /data/tombstones/modem"
      ];

      # Grow the ext4 rootfs to fill the full 11.6 GiB system_<slot> partition on first boot
      systemd.services.nixpilot-grow-root = {
        description = "Expand root ext4 filesystem to fill system_<slot> partition";
        after = [ "boot.service" ];
        wantedBy = [ "multi-user.target" ];
        unitConfig.ConditionPathExists = "/dev/disk/by-partlabel/system_a";
        serviceConfig = {
          Type = "oneshot";
          ExecStart = pkgs.writeShellScript "nixpilot-grow-root" ''
            slot=$(${pkgs.gnused}/bin/sed -n 's/.*androidboot\.slot_suffix=\(_[ab]\).*/\1/p' /proc/cmdline)
            [ -n "$slot" ] && [ -b "/dev/disk/by-partlabel/system$slot" ] || exit 0
            ${pkgs.e2fsprogs}/bin/resize2fs "/dev/disk/by-partlabel/system$slot" || true
          '';
        };
      };

      systemd.services.boot = {
        restartIfChanged = false;
        stopIfChanged = false;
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
      systemd.services.lte = {
        restartIfChanged = false;
        stopIfChanged = false;
        path = [
          pkgs.usbutils
          pkgs.coreutils
        ];
      };
      systemd.services.modem = {
        environment.MODEM_DATA_MODE = cfg.cellularMode;
        path = [
          "/run/wrappers"
          pkgs.psmisc
          pkgs.iproute2
          pkgs.coreutils
          config.systemd.package
        ]
        ++ lib.optional (cfg.cellularMode == "ppp") pkgs.ppp;
      };

      # Expose the Adreno GPU to Nix builds (openpilot/qcom-models.nix) via requiredSystemFeatures = [ "qcom-gpu" ]
      nix.settings = {
        trusted-users = lib.mkAfter [ "comma" ];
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
