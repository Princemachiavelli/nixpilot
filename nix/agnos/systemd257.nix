# systemd 257 in current NixOS, for the AGNOS 4.9 kernel (GOAL.md, "systemd vs Linux 4.9"): systemd 258 removed
# cgroup v1 and needs Linux 5.4, 260 needs 5.10. The package is pkgs.systemd257 (overlays/default.nix).
#
# The current NixOS modules list upstream units that 257 does not have (258 and newer): skip them. The list comes
# from the unit lists of the NixOS modules (systemd.nix and the additionalUpstreamSystemUnits of the others), compared with the units of
# the 257 package. network-interfaces.target is not upstream (NixOS defines it).
{ pkgs, ... }:
{
  systemd.package = pkgs.systemd257;

  systemd.suppressedSystemUnits = [
    "systemd-ask-password@.service"
    "systemd-ask-password.socket"
    "systemd-factory-reset-reboot.service"
    "systemd-factory-reset-request.service"
    "systemd-factory-reset@.service"
    "systemd-factory-reset.socket"
    "systemd-loop@.service"
    "systemd-machined.socket"
    "systemd-mute-console@.service"
    "systemd-mute-console.socket"
    "systemd-quotacheck.service"
    "systemd-repart@.service"
    "systemd-repart.socket"
    "systemd-tpm2-clear.service"
    "systemd-udevd-varlink.socket"
    # from the other modules (additionalUpstreamSystemUnits): journald, resolved, timesyncd, tpm2, tmpfiles and
    # sysusers, networkd, sysupdate
    "systemd-journalctl@.service"
    "systemd-journalctl.socket"
    "systemd-resolved-monitor.socket"
    "systemd-resolved-varlink.socket"
    "dbus-org.freedesktop.resolve1.service"
    "dbus-org.freedesktop.timesync1.service"
    "systemd-pcrlogin@.service"
    "systemd-pcrosseparator.service"
    "sysinit-reactivation.target"
    "dbus-org.freedesktop.network1.service"
    "systemd-networkd-resolve-hook.socket"
    "systemd-networkd-varlink-metrics.socket"
    "systemd-networkd-varlink.socket"
    "dbus-org.freedesktop.sysupdate1.service"
    "systemd-sysupdated.service"
    "systemd-sysupdate-update.service"
    "systemd-sysupdate-update.timer"
  ];
  # the device boots without initrd (hardware.nix); boot.initrd.systemd.package stays the current systemd
}
