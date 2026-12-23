# Tailscale mesh VPN for the comma device (native NixOS).
#
# Opt-in via `nixpilot.tailscale.enable = true`. Stores WireGuard state persistently on
# /data/tailscale/tailscaled.state so the node identity survives OS updates and A/B slot swaps.
# For unattended first-boot auto-registration, provision a pre-auth key at /data/tailscale/authkey
# (chmod 600, never in git or /nix/store) via `nix run .#bootstrap-tailscale`.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.tailscale;
in
{
  options.nixpilot.tailscale = {
    enable = lib.mkEnableOption "Tailscale mesh VPN with persistent state on /data/tailscale";

    authKeyFile = lib.mkOption {
      type = lib.types.str;
      default = "/data/tailscale/authkey";
      description = "Path to optional runtime Tailscale pre-auth key file on persistent storage.";
    };

    extraUpFlags = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [
        "--accept-dns=true"
        "--accept-routes=false"
      ];
      description = "Extra flags passed to `tailscale up` during automatic registration.";
    };
  };

  config = lib.mkIf cfg.enable {
    services.tailscale = {
      enable = true;
      openFirewall = true;
      extraDaemonFlags = [
        "--state=/data/tailscale/tailscaled.state"
        "--no-logs-no-support"
      ];
      inherit (cfg) authKeyFile extraUpFlags;
    };
    networking.firewall.trustedInterfaces = [ "tailscale0" ];

    # Do not block boot on NetworkManager-wait-online or chronyd: nixpilot-rtc-offset already
    # restores wall clock from PM8998 rtc0 before network.target so tailscaled starts in parallel
    # with chronyd without pre-NTP x509 cert warnings.
    systemd.services.tailscaled = {
      after = lib.mkForce [
        "network.target"
        "boot.service"
        "nixpilot-rtc-offset.service"
      ];
      wants = lib.mkForce [ "network.target" ];
      serviceConfig = {
        ExecStartPre = [ "${pkgs.coreutils}/bin/mkdir -p /data/tailscale" ];
        # Avoid 4.8s control-plane disconnect + `tailscaled --cleanup` stall on reboot
        # after Wi-Fi tears down; tailscaled reconciles stale netfilter rules on startup.
        ExecStopPost = lib.mkForce "";
        TimeoutStopSec = "500ms";
      };
    };

    # Skip autoconnect cleanly when no authkey has been provisioned (e.g. VM tests).
    systemd.services.tailscaled-autoconnect.unitConfig.ConditionPathExists = cfg.authKeyFile;
  };
}
