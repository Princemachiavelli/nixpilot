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

  # Lean headless OpenCV4 Python module (core, imgproc, imgcodecs, dnn, python3) for V-ASM &
  # Vision Sign pre/post-processing. Disables GUI/video/contrib/test suites to keep comma device
  # images small and fast to cross-compile, and passes host Python/target headers explicitly when
  # cross-compiling so OpenCVDetectPython.cmake does not try to execute the target python3 binary.
  isCross = pkgs.stdenv.buildPlatform != pkgs.stdenv.hostPlatform;
  opencv4Pkg =
    (pkgs.python312Packages.opencv4.override {
      enableGtk3 = false;
      enableVtk = false;
      enableFfmpeg = false;
      enableGStreamer = false;
      enableTesseract = false;
      enableContrib = false;
      enableJpegXL = false;
      enableEXR = false;
      enableJPEG2000 = false;
      enableTIFF = false;
      enableWebP = false;
      enableVA = false;
      runAccuracyTests = false;
      enabledModules = [
        "core"
        "imgproc"
        "imgcodecs"
        "dnn"
        "python3"
      ];
    }).overrideAttrs
      (old: {
        pythonImportsCheck = [ "cv2" ];
        postInstall =
          if isCross then
            # On cross builds, `make install` already installs `cv2/` and `cv2.cpython-*.so` into
            # `$out/${sitePackages}`. Upstream's `postInstall` tries to invoke target `python -m pip`
            # solely for dist-info metadata, which fails with Exec format error on x86_64 -> aarch64.
            ''
              sed -i "s|{exec_prefix}/$out|{exec_prefix}|;s|{prefix}/$out|{prefix}|" \
                "$out/lib/pkgconfig/opencv4.pc"
              mkdir -p "$cxxdev/nix-support"
              echo "''${!outputDev}" >> "$cxxdev/nix-support/propagated-build-inputs"
              for so in "$out/${pkgs.python312.sitePackages}/cv2/python-3.12/"*.so; do
                patchelf --add-rpath "$out/lib" "$so"
              done
            ''
          else
            old.postInstall or "";
        cmakeFlags =
          (old.cmakeFlags or [ ])
          ++ [
            "-DWITH_KLEIDICV=OFF"
            "-DBUILD_opencv_python2=OFF"
            "-DBUILD_opencv_python3=ON"
          ]
          ++ lib.optionals isCross [
            "-DPYTHON3_EXECUTABLE=${pkgs.buildPackages.python312}/bin/python3"
            "-DPYTHON3_INCLUDE_PATH=${pkgs.python312}/include/${pkgs.python312.libPrefix}"
            "-DPYTHON3_LIBRARIES=${pkgs.python312}/lib/lib${pkgs.python312.libPrefix}.so"
            "-DPYTHON3_NUMPY_INCLUDE_DIRS=${pkgs.python312Packages.numpy}/${pkgs.python312.sitePackages}/numpy/_core/include"
            "-DPYTHON3_PACKAGES_PATH=${pkgs.python312.sitePackages}"
            "-DPYTHON3_CVPY_SUFFIX=.cpython-312-${pkgs.stdenv.hostPlatform.parsed.cpu.name}-linux-gnu.so"
          ];
      });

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
          config.nixpilot.pkgs.nixpilot-dsp-vision-mainline
        else
          config.nixpilot.pkgs.nixpilot-dsp-vision-agnos;
      defaultText = lib.literalExpression ''
        if resolvedMode == "mainline" then config.nixpilot.pkgs.nixpilot-dsp-vision-mainline else config.nixpilot.pkgs.nixpilot-dsp-vision-agnos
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
        environment.systemPackages = [ config.nixpilot.pkgs.qcom-fastrpc ];

        # Mainline FastRPC character devices accessible to the `gpu` group (comma is in `gpu`)
        services.udev.extraRules = ''
          SUBSYSTEM=="misc", KERNEL=="fastrpc-cdsp*", GROUP="gpu", MODE="0660"
          SUBSYSTEM=="misc", KERNEL=="fastrpc-adsp*", GROUP="gpu", MODE="0660"
        '';

        # Mirror ADSP/MPSS RFS layout for CDSP on mainline
        systemd.tmpfiles.rules = [
          "d /system/rfs/msm/cdsp/readonly 0755 root root -"
          "L+ /system/rfs/msm/cdsp/readonly/firmware - - - - /firmware"
          "L+ /system/rfs/msm/cdsp/hlos - - - - /data/persist/hlos_rfs/shared"
          "L+ /system/rfs/msm/cdsp/readwrite - - - - /data/persist/rfs/msm/cdsp"
          "L+ /system/rfs/msm/cdsp/shared - - - - /data/persist/rfs/shared"
        ];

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
            # cdsprpcd loads libcdsp_default_listener.so.1 dynamically via dlopen()
            LD_LIBRARY_PATH = "${config.nixpilot.pkgs.qcom-fastrpc}/lib";
            ADSP_LIBRARY_PATH = "${cfg.package}/starpilot/assets/vision_models;${cfg.package}/starpilot/assets/vision_models/vasm;/dsp/cdsp;/usr/lib/dsp";
            DSP_LIBRARY_PATH = "${cfg.package}/starpilot/assets/vision_models;${cfg.package}/starpilot/assets/vision_models/vasm;/dsp/cdsp;/usr/lib/dsp";
          };
          serviceConfig = {
            DynamicUser = true;
            SupplementaryGroups = [
              "gpu"
              "render"
              "video"
            ];
            Nice = 5;
            ExecStart = "${config.nixpilot.pkgs.qcom-fastrpc}/bin/cdsprpcd";
            Restart = "on-failure";
            RestartSec = "3s";
            NoNewPrivileges = true;
            CapabilityBoundingSet = "";
            ProtectSystem = "strict";
            ProtectHome = true;
            PrivateTmp = true;
            PrivateNetwork = true;
            ProtectClock = true;
            ProtectHostname = true;
            ProtectKernelLogs = true;
            ProtectKernelTunables = true;
            ProtectKernelModules = true;
            ProtectControlGroups = true;
            RestrictNamespaces = true;
            RestrictRealtime = true;
            RestrictSUIDSGID = true;
            LockPersonality = true;
            SystemCallArchitectures = "native";
            RestrictAddressFamilies = [ "AF_UNIX" ];
          };
        };
      })
    ]
  );
}
