# Qualcomm SDM845 Hexagon v65 Compute DSP (CDSP) support for Native NixOS.
#
# Supports both kernel stacks transparently:
#   - AGNOS 4.9 (`nixpilot.kernel = "agnos"`): uses downstream `/dev/adsprpc-smd` + `/dev/ion`
#     initialized by AGNOS `boot.sh` (`start_cdsp`) and StarPilot's SNPE 1.61 runtime.
#   - Mainline Linux 7.3 (`nixpilot.kernel = "agnos-mainline"` or `"vamos"`):
#     1. Un-blacklists `fastrpc` in `boot.blacklistedKernelModules` (`agnos-mainline.nix`) and
#        enables `/remoteproc-cdsp` in the DTB (`os/image/boot-img.nix`),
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
  inherit (np) isMainline;
  inherit (import ./lib/sandbox.nix { inherit lib; }) mkMainlineSandbox;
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
              substituteInPlace "$out/lib/pkgconfig/opencv4.pc" \
                --replace-fail "{exec_prefix}/$out" "{exec_prefix}" \
                --replace-warn "{prefix}/$out" "{prefix}"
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
in
{
  options.nixpilot.dsp = {
    enable = lib.mkOption {
      type = lib.types.bool;
      default =
        (config.nixpilot.vasm.enable or false)
        || (config.nixpilot.visionSigns.enable or false)
        || cfg.snpe2.enable;
      defaultText = lib.literalExpression "(config.nixpilot.vasm.enable or false) || (config.nixpilot.visionSigns.enable or false) || config.nixpilot.dsp.snpe2.enable";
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

    snpe2 = {
      enable = lib.mkEnableOption "Qualcomm SNPE 2.13.4 Hexagon v65 runtime & dm-dsp tooling (requireFile)";

      package = lib.mkOption {
        type = lib.types.package;
        default =
          if resolvedMode == "mainline" then
            config.nixpilot.pkgs.qcom-snpe-mainline
          else
            config.nixpilot.pkgs.qcom-snpe-agnos;
        defaultText = lib.literalExpression ''
          if resolvedMode == "mainline" then config.nixpilot.pkgs.qcom-snpe-mainline else config.nixpilot.pkgs.qcom-snpe-agnos
        '';
        description = "Qualcomm SNPE 2.13.4.230831 ARM64 + Hexagon v65 runtime package (requireFile).";
      };

      dmDspPackage = lib.mkOption {
        type = lib.types.package;
        default =
          if resolvedMode == "mainline" then
            config.nixpilot.pkgs.nixpilot-dm-dsp-mainline
          else
            config.nixpilot.pkgs.nixpilot-dm-dsp-agnos;
        defaultText = lib.literalExpression ''
          if resolvedMode == "mainline" then config.nixpilot.pkgs.nixpilot-dm-dsp-mainline else config.nixpilot.pkgs.nixpilot-dm-dsp-agnos
        '';
        description = "Driver-monitoring CPU warp library (libdm_prep.so) and SNPE 2.x benchmark tooling.";
      };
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
        boot.kernelModules = [ "fastrpc" ];
        environment.systemPackages =
          [ config.nixpilot.pkgs.qcom-fastrpc ]
          ++ lib.optionals cfg.snpe2.enable [
            cfg.snpe2.package
            cfg.snpe2.dmDspPackage
          ];

        # Mainline FastRPC character devices accessible to the `gpu` group (comma is in `gpu`);
        # TAG+="systemd" exposes dev-fastrpc\x2dcdsp.device so cdsprpcd launches purely event-driven.
        services.udev.extraRules = ''
          SUBSYSTEM=="misc", KERNEL=="fastrpc-cdsp*", GROUP="gpu", MODE="0660", TAG+="systemd"
          SUBSYSTEM=="misc", KERNEL=="fastrpc-adsp*", GROUP="gpu", MODE="0660"
        '';

        # Mirror ADSP/MPSS RFS layout for CDSP on mainline, expose fastrpc_shell_3 where
        # quic/fastrpc's open_shell() searches (/usr/lib/dsp), and provide a tmpfs staging
        # dir (/run/nixpilot/dsp) for dynamic DSP kernels (e.g. tinygrad DEV=DSP).
        systemd.tmpfiles.rules = [
          "d /run/nixpilot/dsp 0755 comma gpu -"
          "d /usr/lib/dsp 0755 root root -"
          "L+ /usr/lib/dsp/fastrpc_shell_3 - - - - /dsp/cdsp/fastrpc_shell_3"
          "d /system/rfs/msm/cdsp/readonly 0755 root root -"
          "L+ /system/rfs/msm/cdsp/readonly/firmware - - - - /firmware"
          "L+ /system/rfs/msm/cdsp/hlos - - - - /data/persist/hlos_rfs/shared"
          "L+ /system/rfs/msm/cdsp/readwrite - - - - /data/persist/rfs/msm/cdsp"
          "L+ /system/rfs/msm/cdsp/shared - - - - /data/persist/rfs/shared"
        ];

        systemd.services.cdsprpcd = {
          description = "Qualcomm Compute DSP FastRPC listener daemon (quic/fastrpc)";
          bindsTo = [ "dev-fastrpc\\x2dcdsp.device" ];
          after = [
            "dev-fastrpc\\x2dcdsp.device"
            "nixpilot-slot-mounts.service"
            "dsp.mount"
          ];
          wantedBy = [ "dev-fastrpc\\x2dcdsp.device" ];
          environment =
            let
              dspLibPath = lib.concatStringsSep ";" (
                [ "/run/nixpilot/dsp" ]
                ++ lib.optional cfg.snpe2.enable "${cfg.snpe2.package}/lib/hexagon-v65/unsigned"
                ++ [
                  "${cfg.package}/starpilot/assets/vision_models"
                  "${cfg.package}/starpilot/assets/vision_models/vasm"
                  "/dsp/cdsp"
                  "/usr/lib/dsp"
                ]
              );
            in
            {
              # cdsprpcd loads libcdsp_default_listener.so.1 dynamically via dlopen()
              LD_LIBRARY_PATH = "${config.nixpilot.pkgs.qcom-fastrpc}/lib";
              ADSP_LIBRARY_PATH = dspLibPath;
              DSP_LIBRARY_PATH = dspLibPath;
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
          }
          // mkMainlineSandbox {
            privateNetwork = true;
            addressFamilies = [ "AF_UNIX" ];
          };
        };
      })
    ]
  );
}
