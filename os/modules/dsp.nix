# Qualcomm SDM845 Hexagon v65 Compute DSP (CDSP) support for Native NixOS.
#
# Supports both kernel stacks transparently:
#   - AGNOS 4.9 (`nixpilot.kernel = "agnos"`): uses downstream `/dev/adsprpc-smd` + `/dev/ion`
#     initialized by AGNOS `boot.sh` (`start_cdsp`) and StarPilot's SNPE 1.61 runtime.
#   - Mainline Linux 7.3 (`nixpilot.kernel = "agnos-mainline"` or `"vamos"`):
#     1. Un-blacklists `fastrpc` on the kernel cmdline and enables `/remoteproc-cdsp` in the DTB
#        (`os/default.nix` + `os/image/boot-img.nix`),
#     2. Installs Qualcomm's open-source `quic/fastrpc` (`pkgs.qcom-fastrpc`) providing upstream
#        `libcdsprpc.so`, `libcdsp_default_listener.so`, `cdsprpcd`, and `fastrpc-healthcheck`,
#     3. Adds udev rules for `/dev/fastrpc-cdsp*` (group `gpu`, mode `0660`), boots the CDSP
#        remoteproc if offline, loads `fastrpc.ko`, and runs `cdsprpcd.service`.
#
# Automatically enabled when `nixpilot.vasm.enable` or `nixpilot.visionSigns.enable` is true.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.dsp;
  np = config.nixpilot;
  isMainline = (np.kernel or "agnos") != "agnos";
  resolvedMode =
    if cfg.fastrpcMode != "auto" then
      cfg.fastrpcMode
    else if isMainline then
      "mainline"
    else
      "agnos";

  # OpenCV4 Python module (core, imgproc, dnn) for V-ASM & Vision Sign pre/post-processing.
  # Uses stock nixpkgs opencv4 directly so x86_64/aarch64 binary caches hit without rebuilding OpenCV.
  opencv4Pkg = pkgs.python312Packages.opencv4;

  cdspInitScript = pkgs.writeShellScript "nixpilot-cdsp-init" ''
    set -euo pipefail
    # Ensure /dsp partition is mounted read-only (holds /dsp/cdsp/fastrpc_shell_3)
    if ! mountpoint -q /dsp 2>/dev/null; then
      for dev in /dev/disk/by-partlabel/dsp_a /dev/disk/by-partlabel/dsp_b /dev/disk/by-partlabel/dsp; do
        if [ -b "$dev" ]; then
          mkdir -p /dsp
          mount -o ro "$dev" /dsp || true
          break
        fi
      done
    fi

    # Boot CDSP remoteproc if present and offline
    for rp in /sys/class/remoteproc/remoteproc*; do
      [ -f "$rp/name" ] || continue
      name="$(cat "$rp/name" 2>/dev/null || true)"
      case "$name" in
        *cdsp*|*turing*)
          state="$(cat "$rp/state" 2>/dev/null || true)"
          if [ "$state" = "offline" ]; then
            echo start > "$rp/state" || true
          fi
          ;;
      esac
    done

    # Load upstream Qualcomm FastRPC driver (/dev/fastrpc-cdsp)
    modprobe fastrpc || true

    # Wait briefly for /dev/fastrpc-cdsp to appear
    for _ in $(seq 1 50); do
      [ -e /dev/fastrpc-cdsp ] && exit 0
      sleep 0.1
    done
    echo "nixpilot-cdsp-init: /dev/fastrpc-cdsp not present after 5s (continuing)" >&2
  '';
in
{
  options.nixpilot.dsp = {
    enable = lib.mkOption {
      type = lib.types.bool;
      default = (config.nixpilot.vasm.enable or false) || (config.nixpilot.visionSigns.enable or false);
      defaultText = lib.literalExpression "(config.nixpilot.vasm.enable or false) || (config.nixpilot.visionSigns.enable or false)";
      description = "Enable Qualcomm SDM845 Hexagon v65 Compute DSP (CDSP) runtime and FastRPC wiring.";
    };

    fastrpcMode = lib.mkOption {
      type = lib.types.enum [
        "auto"
        "agnos"
        "mainline"
      ];
      default = "auto";
      description = ''
        FastRPC ABI backend:
        - "auto": "agnos" (/dev/adsprpc-smd) on kernel = "agnos", "mainline" (/dev/fastrpc-cdsp) on mainline kernels
        - "agnos": downstream msm-4.9 /dev/adsprpc-smd + /dev/ion
        - "mainline": upstream Linux /dev/fastrpc-cdsp + /dev/dma_heap/system via quic/fastrpc
      '';
    };

    package = lib.mkOption {
      type = lib.types.package;
      default =
        if resolvedMode == "mainline" then
          pkgs.nixpilot-dsp-vision-mainline
        else
          pkgs.nixpilot-dsp-vision-agnos;
      defaultText = lib.literalExpression ''
        if resolvedMode == "mainline" then pkgs.nixpilot-dsp-vision-mainline else pkgs.nixpilot-dsp-vision-agnos
      '';
      description = "Standalone DSP vision package (V-ASM + Speed/STOP sign DLCs, SNPE 1.61 runtime, and libvasm_prep).";
    };

    opencvPackage = lib.mkOption {
      type = lib.types.package;
      default = opencv4Pkg;
      defaultText = lib.literalExpression "pkgs.python312Packages.opencv4";
      description = "OpenCV4 Python package used by V-ASM and Vision Sign services.";
    };
  };

  config = lib.mkIf cfg.enable (
    lib.mkMerge [
      {
        # Ensure `gpu` group and /run/nixpilot exist even when dsp.nix is used without hardware.nix
        users.groups.gpu = { };
        systemd.tmpfiles.rules = [
          "d /run/nixpilot 0755 comma comma -"
        ];
      }
      (lib.mkIf (resolvedMode == "mainline") {
        environment.systemPackages = [ pkgs.qcom-fastrpc ];

        # Mainline FastRPC character devices accessible to the `gpu` group (comma is in `gpu`)
        services.udev.extraRules = ''
          SUBSYSTEM=="misc", KERNEL=="fastrpc-cdsp*", GROUP="gpu", MODE="0660"
          SUBSYSTEM=="misc", KERNEL=="fastrpc-adsp*", GROUP="gpu", MODE="0660"
        '';

        # Mirror ADSP/MPSS RFS layout for CDSP on mainline
        system.activationScripts.nixpilotCdspRfs = lib.stringAfter [ "agnosHardware" ] ''
          mkdir -p /system/rfs/msm/cdsp/readonly
          ln -sfn /firmware /system/rfs/msm/cdsp/readonly/firmware
          ln -sfn /data/persist/hlos_rfs/shared /system/rfs/msm/cdsp/hlos
          ln -sfn /data/persist/rfs/msm/cdsp /system/rfs/msm/cdsp/readwrite
          ln -sfn /data/persist/rfs/shared /system/rfs/msm/cdsp/shared
        '';

        systemd.services.nixpilot-cdsp-init = {
          description = "Initialize Qualcomm SDM845 CDSP remoteproc and mainline FastRPC";
          after = [
            "boot.service"
            "systemd-udev-settle.service"
          ];
          before = [ "cdsprpcd.service" ];
          wantedBy = [ "multi-user.target" ];
          path = [
            pkgs.kmod
            pkgs.util-linux
            pkgs.coreutils
          ];
          serviceConfig = {
            Type = "oneshot";
            RemainAfterExit = true;
            ExecStart = cdspInitScript;
          };
        };

        systemd.services.cdsprpcd = {
          description = "Qualcomm Compute DSP FastRPC listener daemon (quic/fastrpc)";
          after = [ "nixpilot-cdsp-init.service" ];
          requires = [ "nixpilot-cdsp-init.service" ];
          wantedBy = [ "multi-user.target" ];
          environment = {
            ADSP_LIBRARY_PATH = "${cfg.package}/starpilot/assets/vision_models;${cfg.package}/starpilot/assets/vision_models/vasm;/dsp/cdsp;/usr/lib/dsp";
            DSP_LIBRARY_PATH = "${cfg.package}/starpilot/assets/vision_models;${cfg.package}/starpilot/assets/vision_models/vasm;/dsp/cdsp;/usr/lib/dsp";
          };
          serviceConfig = {
            User = "comma";
            Group = "gpu";
            Nice = 5;
            ExecStart = "${pkgs.qcom-fastrpc}/bin/cdsprpcd";
            Restart = "on-failure";
            RestartSec = "3s";
          };
        };
      })
    ]
  );
}
