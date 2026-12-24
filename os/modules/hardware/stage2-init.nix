# Compiled C stage-2 init + cold-boot activation for agnos-mainline (boot.initrd.enable = false).
# Replaces NixOS's bash stage-2-init.sh + $systemConfig/activate on cold boot (keeping the original
# script at $out/init.sh as an automatic fallback and $out/activate for live switch-to-configuration).
# Guarded by Nix assertions on nixpkgs stage-2-init.sh / etc.nix SHA-256 hashes and activationScripts
# keys so any upstream or downstream change fails loudly at eval/build time.
{
  config,
  lib,
  pkgs,
  modulesPath,
  ...
}:
let
  cfg = config.nixpilot;
  enabled =
    cfg.kernel == "agnos-mainline" && !config.boot.initrd.enable && config.system.etc.overlay.enable;

  expectedStage2Hash = "47dc9b711308d834c76525c3071fdfc92543c6f5df5cff714ec63ec8921d1a65";
  expectedEtcNixHash = "b3560c10bfb37a8f1cdebd7a215a7c17f8d2eb3e38fc603cdb4f8d73f8a290af";
  actualStage2Hash = builtins.hashFile "sha256" "${modulesPath}/system/boot/stage-2-init.sh";
  actualEtcNixHash = builtins.hashFile "sha256" "${modulesPath}/system/etc/etc.nix";

  handledActivationScripts = [
    "specialfs"
    "etc"
    "udevd"
    "agnosHardware"
    "agnosHardwareMainline"
    "nixpilotSplash" # switch-to-configuration only (skipped on cold boot by C stage2-init)
    "binsh"
    "modprobe"
    "usrbinenv"
  ];

  # Collect every non-empty activation script name not already handled by C stage2-init.
  # Check `handledActivationScripts` BEFORE reading `.text` so evaluating `config.assertions`
  # does not eagerly force `agnosHardware.text` -> `nixpilot.version` -> `boot.kernelPackages`.
  unhandledScripts = builtins.filter (
    name:
    let
      v = config.system.activationScripts.${name};
      txt = if builtins.isAttrs v then (v.text or "") else v;
    in
    name != "script" && !(lib.elem name handledActivationScripts) && txt != ""
  ) (builtins.attrNames config.system.activationScripts);

  # Map VFS mount option names to Linux MS_* flags; unknown flags fail assertions.
  vfsFlagMap = {
    "ro" = "MS_RDONLY";
    "rw" = "0UL";
    "nosuid" = "MS_NOSUID";
    "nodev" = "MS_NODEV";
    "noexec" = "MS_NOEXEC";
    "relatime" = "MS_RELATIME";
    "noatime" = "MS_NOATIME";
    "strictatime" = "MS_STRICTATIME";
    "x-initrd.mount" = "0UL";
  };

  parseMountOpts =
    opts:
    let
      isVfs = o: builtins.hasAttr o vfsFlagMap;
      flags = map (o: vfsFlagMap.${o}) (builtins.filter isVfs opts);
      dataOpts = builtins.filter (o: !isVfs o) opts;
    in
    {
      flagsExpr = if flags == [ ] then "0UL" else lib.concatStringsSep " | " flags;
      dataStr = if dataOpts == [ ] then null else lib.concatStringsSep "," dataOpts;
      unknownBareOpts = builtins.filter (o: !(lib.hasInfix "=" o)) dataOpts;
    };

  nixStoreParsed = parseMountOpts config.boot.nixStoreMountOpts;

  fsBefore = a: b: lib.hasPrefix (lib.removeSuffix "/" a.mountPoint + "/") b.mountPoint;
  sortedSpecialFs = (lib.toposort fsBefore (lib.attrValues config.boot.specialFileSystems)).result;

  cStr = s: builtins.toJSON (toString s);

  specialMountEntries = map (
    fs:
    let
      parsed = parseMountOpts fs.options;
      dataExpr = if parsed.dataStr == null then "NULL" else cStr parsed.dataStr;
    in
    "  { ${cStr fs.device}, ${cStr fs.mountPoint}, ${cStr fs.fsType}, ${parsed.flagsExpr}, ${dataExpr} },"
  ) sortedSpecialFs;

  unknownSpecialOpts = lib.concatLists (
    map (fs: (parseMountOpts fs.options).unknownBareOpts) sortedSpecialFs
  );

  etcOverlayData = lib.concatStringsSep "," (
    [
      "lowerdir=/run/nixos-etc-metadata::${config.system.build.etcBasedir}"
      "redirect_dir=on"
      "metacopy=on"
    ]
    ++ lib.optionals config.system.etc.overlay.mutable [
      "upperdir=/.rw-etc/upper"
      "workdir=/.rw-etc/work"
    ]
  );

  stage2ConfigHeader = pkgs.writeText "stage2_config.h" ''
    #pragma once

    struct special_mount {
      const char *device;
      const char *target;
      const char *fstype;
      unsigned long flags;
      const char *data;
    };

    static const struct special_mount special_mounts[] = {
    ${lib.concatStringsSep "\n" specialMountEntries}
    };

    #define NIX_STORE_MOUNT_FLAGS (${nixStoreParsed.flagsExpr})
    #define ETC_OVERLAY_MUTABLE ${if config.system.etc.overlay.mutable then "1" else "0"}
    #define ETC_METADATA_IMAGE ${cStr config.system.build.etcMetadataImage}
    #define ETC_OVERLAY_DATA ${cStr etcOverlayData}
    #define CLEAR_ETC_OPAQUE ${cStr "${config.system.nixos-init.package}/bin/clear-etc-opaque"}

    #define NIXPILOT_OPENPILOT ${cStr cfg.openpilot}
    #define NIXPILOT_VERSION ${cStr cfg.version}
    #define NIXPILOT_REV ${cStr cfg.nixpilotRev}
    #define NIXPILOT_PROFILE ${cStr cfg.profile}
    #define NIXPILOT_KERNEL ${cStr cfg.kernel}
    #define NIXPILOT_CAMERA ${cStr cfg.camera}
    #define NIXPILOT_IS_SPECIALISATION ${if cfg.isSpecialisation then "1" else "0"}

    #define MAINLINE_FIRMWARE_PATH ${cStr "${cfg.firmwarePkgs.mainlineFirmware}/lib/firmware"}
    #define BINSH_PATH ${cStr config.environment.binsh}
    #define USRBINENV_PATH ${cStr config.environment.usrbinenv}
    #define MODPROBE_PATH ${cStr "${pkgs.kmod}/bin/modprobe"}
    #define SYSTEMD_BIN ${cStr "${config.systemd.package}/lib/systemd/systemd"}
  '';

  stage2CInit = pkgs.stdenv.mkDerivation {
    name = "nixpilot-stage2-init";
    dontUnpack = true;
    buildPhase = ''
      cp ${stage2ConfigHeader} stage2_config.h
      cp ${./scripts/stage2-init.c} stage2-init.c
      $CC -O2 -Wall -Wextra -Werror -I. stage2-init.c -o nixpilot-stage2-init
    '';
    installPhase = ''
      install -Dm755 nixpilot-stage2-init $out/bin/nixpilot-stage2-init
    '';
  };
in
{
  config = lib.mkIf enabled {
    assertions = [
      {
        assertion = actualStage2Hash == expectedStage2Hash;
        message = ''
          nixpkgs stage-2-init.sh changed (expected ${expectedStage2Hash}, got ${actualStage2Hash}).
          Review diff in ${modulesPath}/system/boot/stage-2-init.sh and update os/modules/hardware/stage2-init.nix + scripts/stage2-init.c.
        '';
      }
      {
        assertion = actualEtcNixHash == expectedEtcNixHash;
        message = ''
          nixpkgs etc.nix changed (expected ${expectedEtcNixHash}, got ${actualEtcNixHash}).
          Review diff in ${modulesPath}/system/etc/etc.nix and update os/modules/hardware/stage2-init.nix + scripts/stage2-init.c.
        '';
      }
      {
        assertion = config.boot.postBootCommands == "";
        message = "nixpilot C stage-2 init does not execute boot.postBootCommands; handle it in stage2-init.c or clear boot.postBootCommands.";
      }
      {
        assertion = unhandledScripts == [ ];
        message = "Unhandled non-empty system.activationScripts in nixpilot C stage-2 init: ${lib.concatStringsSep ", " unhandledScripts}";
      }
      {
        assertion = nixStoreParsed.unknownBareOpts == [ ] && nixStoreParsed.dataStr == null;
        message = "Unhandled boot.nixStoreMountOpts in nixpilot C stage-2 init: ${lib.concatStringsSep ", " config.boot.nixStoreMountOpts}";
      }
      {
        assertion = unknownSpecialOpts == [ ];
        message = "Unhandled bare mount options in boot.specialFileSystems: ${lib.concatStringsSep ", " unknownSpecialOpts}";
      }
      {
        assertion = config.environment.binsh != null && config.environment.usrbinenv != null;
        message = "nixpilot C stage-2 init expects non-null environment.binsh and environment.usrbinenv.";
      }
    ];

    # Keep upstream bash stage-2-init at $out/init.sh as an automatic fallback while installing
    # our compiled C binary directly at $out/init (must be a regular file, not a symlink, so
    # readlink("/proc/self/exe") resolves to $out/init and derives $systemConfig = $out).
    system.systemBuilderCommands = lib.mkAfter ''
      mv $out/init $out/init.sh
      cp ${stage2CInit}/bin/nixpilot-stage2-init $out/init
    '';
  };
}
