# systemd 258 (or 257) in current NixOS, for the AGNOS 4.9 kernel (GOAL.md, "systemd vs Linux 4.9"): systemd 258 removed
# cgroup v1 and needs Linux 5.4, 260 needs 5.10. The packages are pkgs.systemd258 (with the 4.9 fallback patches)
# and pkgs.systemd257 (overlays/default.nix). 258 is the default: its VM tests pass with the same failed units as 257
# (only the units that need the device).
#
# The current NixOS modules list upstream units that 257 or 258 does not have: skip them. The list comes
# from the unit lists of the NixOS modules (systemd.nix and the additionalUpstreamSystemUnits of the others), compared with the units of
# the 257 package. network-interfaces.target is not upstream (NixOS defines it).
{
  config,
  lib,
  pkgs,
  ...
}:
{
  # other versions to test on the 4.9 kernel: vms.os-matrix.systemd-257, vms.os-matrix.systemd-current
  # "nixpkgs": the systemd of nixpkgs without the 4.9 patches, for a mainline kernel (nixpilot.kernel = "vamos")
  options.nixpilot.systemd = lib.mkOption {
    type = lib.types.enum [
      "257"
      "258"
      "current"
      "nixpkgs"
    ];
    default = "258";
    description = "systemd version for the 4.9 kernel";
  };

  config = lib.mkMerge [
    (lib.mkIf (config.nixpilot.systemd == "257") { systemd.package = pkgs.systemd257; })
    (lib.mkIf (config.nixpilot.systemd == "258") { systemd.package = pkgs.systemd258; })
    (lib.mkIf (config.nixpilot.systemd == "current") { systemd.package = pkgs.systemdCurrent; })
    # units of 259 and newer
    (lib.mkIf
      (
        !lib.elem config.nixpilot.systemd [
          "current"
          "nixpkgs"
        ]
      )
      {
        systemd.suppressedSystemUnits = [
          "systemd-mute-console@.service"
          "systemd-mute-console.socket"
          "systemd-quotacheck.service"
          "systemd-repart@.service"
          "systemd-repart.socket"
          "systemd-journalctl@.service"
          "systemd-journalctl.socket"
          "dbus-org.freedesktop.resolve1.service"
          "dbus-org.freedesktop.timesync1.service"
          "systemd-pcrlogin@.service"
          "systemd-pcrosseparator.service"
          "sysinit-reactivation.target"
          "dbus-org.freedesktop.network1.service"
          "systemd-networkd-resolve-hook.socket"
          "systemd-networkd-varlink-metrics.socket"
          "systemd-sysupdate-update.service"
          "systemd-sysupdate-update.timer"
        ];
      }
    )
    # units of 258
    (lib.mkIf (config.nixpilot.systemd == "257") {
      systemd.suppressedSystemUnits = [
        "systemd-ask-password@.service"
        "systemd-ask-password.socket"
        "systemd-factory-reset-reboot.service"
        "systemd-factory-reset-request.service"
        "systemd-factory-reset@.service"
        "systemd-factory-reset.socket"
        "systemd-loop@.service"
        "systemd-machined.socket"
        "systemd-tpm2-clear.service"
        "systemd-udevd-varlink.socket"
        "systemd-resolved-monitor.socket"
        "systemd-resolved-varlink.socket"
        "systemd-networkd-varlink.socket"
        "dbus-org.freedesktop.sysupdate1.service"
        "systemd-sysupdated.service"
      ];
    })
  ];
  # the device boots without initrd (hardware.nix); boot.initrd.systemd.package stays the current systemd
}
