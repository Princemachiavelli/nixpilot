# Tailscale mesh VPN for the comma device (native NixOS).
#
# Stores WireGuard state persistently on /data/tailscale/tailscaled.state so the node identity
# survives OS updates and A/B slot swaps. For unattended first-boot auto-registration (e.g. as a
# tagged `tag:tribuchet-worker` node for `oci-hub`), place a pre-auth key at /data/tailscale/authkey
# (chmod 600, never in git or /nix/store) via `nix run .#bootstrap-tailscale`.
{
  lib,
  pkgs,
  ...
}:
{
  services.tailscale = {
    enable = true;
    extraDaemonFlags = [ "--state=/data/tailscale/tailscaled.state" ];
    authKeyFile = "/data/tailscale/authkey";
    extraUpFlags = [
      "--accept-dns=true"
      "--accept-routes=false"
    ];
  };

  # Do not block boot on NetworkManager-wait-online (tailscaled reconnects automatically once Wi-Fi
  # or LTE comes up), order after boot.service without requiring it so VM tests without /data pass,
  # and order after time-sync.target so cold boots avoid pre-NTP x509 cert warnings.
  systemd.services.tailscaled = {
    after = lib.mkForce [
      "network.target"
      "boot.service"
      "time-sync.target"
    ];
    wants = lib.mkForce [
      "network.target"
      "time-sync.target"
    ];
    serviceConfig.ExecStartPre = [ "${pkgs.coreutils}/bin/mkdir -p /data/tailscale" ];
  };

  # Skip autoconnect cleanly when no /data/tailscale/authkey has been provisioned (e.g. VM tests).
  systemd.services.tailscaled-autoconnect.unitConfig.ConditionPathExists = "/data/tailscale/authkey";
}
