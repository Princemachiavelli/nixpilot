# Dedicated offroad-only Nix [qcom-gpu] remote builder endpoint for oci-hub / CI.
#
# Mic92/tribuchet does not yet support custom system-features (`qcom-gpu`) or GPU
# sandbox device bind-mounts (`/dev/dri/renderD128`, `/dev/kgsl-3d0`), whereas
# Nix's built-in `ssh-ng://` remote builder natively honors hardware.nix's
# `system-features = [ "qcom-gpu" ]` and `extra-sandbox-paths`.
#
# Configure oci-hub's `nix.buildMachines` with `mandatoryFeatures = [ "qcom-gpu" ]`
# pointing at `ssh-ng://nixbuild@comma` so ONLY Adreno GPU model compilations
# (`openpilot-qcom-models*`) ever dispatch here, and ONLY while parked (IsOnroad != 1).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.qcomBuilder;

  offroadNixServe = pkgs.writeShellScript "nixpilot-qcom-builder-ssh" ''
    set -euo pipefail
    if [ -f /data/params/d/IsOnroad ] && [ "$(cat /data/params/d/IsOnroad 2>/dev/null || true)" = "1" ]; then
      echo "nixpilot-qcom-builder: refusing remote build while vehicle is onroad" >&2
      exit 75
    fi
    case "''${SSH_ORIGINAL_COMMAND:-}" in
      "nix-daemon --stdio")
        exec ${config.nix.package}/bin/nix-daemon --stdio
        ;;
      "nix-store --serve --write" | "nix-store --serve")
        exec ${config.nix.package}/bin/nix-store --serve --write
        ;;
      *)
        echo "nixpilot-qcom-builder: command not permitted" >&2
        exit 126
        ;;
    esac
  '';
in
{
  options.nixpilot.qcomBuilder = {
    enable = lib.mkEnableOption "offroad-only Nix [qcom-gpu] remote builder endpoint for oci-hub";

    authorizedKeys = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIN1xmqtLkbhw/Ht1qKEnksxvOMb0+nQK7i07cntT7o31 jhoffer@infinitejest"
      ];
      description = "SSH public keys allowed to dispatch [qcom-gpu] builds as user `nixbuild`.";
    };

    extraSubstituters = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [
        "http://oci-hub:5751"
        "https://cache.mentalmolo.ch"
      ];
      description = "Private/public niks3 R2 binary cache substituters.";
    };

    extraTrustedPublicKeys = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [
        "cache.mentalmolo.ch-1:xAtzb8lXueKiuSvI06tV83SYrSW9PMcAyLWn+KtAJU8="
      ];
      description = "Public signing keys for extraSubstituters.";
    };
  };

  config = lib.mkIf cfg.enable {
    users.groups.nixbuild = { };
    users.users.nixbuild = {
      isSystemUser = true;
      group = "nixbuild";
      shell = "${pkgs.bashInteractive}/bin/bash";
      openssh.authorizedKeys.keys = map (
        k: ''command="${offroadNixServe}",no-port-forwarding,no-X11-forwarding,no-agent-forwarding,no-pty ${k}''
      ) cfg.authorizedKeys;
    };

    services.openssh.extraConfig = lib.mkAfter ''
      Match User nixbuild
        AuthorizedKeysFile /etc/ssh/authorized_keys.d/nixbuild
        AllowAgentForwarding no
        AllowTcpForwarding no
        X11Forwarding no
    '';

    nix.settings = {
      experimental-features = lib.mkAfter [
        "nix-command"
        "flakes"
      ];
      trusted-users = lib.mkAfter [ "nixbuild" ];
      extra-substituters = lib.mkAfter cfg.extraSubstituters;
      extra-trusted-public-keys = lib.mkAfter cfg.extraTrustedPublicKeys;
    };
  };
}
