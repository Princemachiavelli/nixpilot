# Opt-in Jetlink external big-model inference integration (zoompilot/jetlink).
#
# When enabled for a profile:
# - Disables nixpilot.usbGadget (comma_eth) and tears down any stale comma_eth ConfigFS gadget
#   so jetlinkd has exclusive ownership of the comma four DWC3 UDC (a600000.usb).
# - Installs dnsmasq and iptables required by jetlink-root.sh (iOS CDC-NCM DHCP + NOTRACK).
# - Applies Jetlink's mainline-compatible VM dirty-page limits and 4 MiB TCP socket buffer caps
#   (matching jetlink-root.sh without relying on Android-only vm.extra_free_kbytes).
# - Synchronizes /data/params/d/JetlinkLink (0=off, 1=usb, 2=ios, 3=wifi) and JetlinkChargePhone
#   on openpilot launch.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.jetlink;
  modeMap = {
    off = 0;
    usb = 1;
    ios = 2;
    wifi = 3;
  };
  modeInt = modeMap.${cfg.mode};

  # Ensure no competing ConfigFS gadget (e.g. comma_eth from a prior profile before a live switch)
  # holds a600000.usb when jetlinkd starts.
  teardownCompetingGadget = pkgs.writeShellScript "nixpilot-jetlink-prep" ''
    set -euo pipefail
    G="/sys/kernel/config/usb_gadget/comma_eth"
    if [ -d "$G" ]; then
      [ -e "$G/UDC" ] && echo "" > "$G/UDC" 2>/dev/null || true
      rm -f "$G"/configs/c.1/ecm.usb0 "$G"/configs/c.1/ncm.usb0 2>/dev/null || true
      rmdir "$G/configs/c.1/strings/0x409" "$G/configs/c.1" \
        "$G/functions/ecm.usb0" "$G/functions/ncm.usb0" \
        "$G/strings/0x409" "$G" 2>/dev/null || true
    fi
  '';
in
{
  options.nixpilot.jetlink = {
    enable = lib.mkEnableOption "Jetlink external big-model inference over USB-C / iOS CDC-NCM";

    mode = lib.mkOption {
      type = lib.types.enum [
        "off"
        "usb"
        "ios"
        "wifi"
      ];
      default = "ios";
      description = "Default Jetlink transport mode written to JetlinkLink on launch: off (0), usb (1: Jetson/Mac/PC/Android), ios (2: iPhone/iPad CDC-NCM), wifi (3: hotspot test).";
    };

    chargePhone = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Set JetlinkChargePhone=1 to request USB PD source role on direct iPhone cables (leave false when using a powered USB 3 hub).";
    };
  };

  config = lib.mkIf cfg.enable {
    # Jetlink owns the USB-C DWC3 gadget controller (FunctionFS + optional CDC-NCM); disable comma_eth.
    nixpilot.usbGadget.enable = lib.mkForce false;

    # Use defaults (not force) so toggling Jetlink off/mode from the Drive or Developer UI persists.
    nixpilot.params.defaults = {
      JetlinkLink = modeInt;
      JetlinkChargePhone = cfg.chargePhone;
    };

    environment.systemPackages = [
      pkgs.dnsmasq
      pkgs.iptables
    ];

    # Open Jetlink TCP (5599) + cable DHCP (67) and allow 192.168.60.0/24 before stateful drops
    # so jetlink-root.sh's raw NOTRACK (UNTRACKED) packets on the USB-C cable pass cleanly.
    networking.firewall = {
      allowedTCPPorts = [ 5599 ];
      allowedUDPPorts = [ 67 ];
      extraInputRules = lib.mkIf config.networking.nftables.enable ''
        ip saddr 192.168.60.0/24 accept
        ip saddr 172.20.10.0/24 accept
      '';
      extraCommands = lib.mkIf (!config.networking.nftables.enable) ''
        iptables -I nixos-fw 1 -s 192.168.60.0/24 -j nixos-fw-accept
        iptables -I nixos-fw 1 -s 172.20.10.0/24 -j nixos-fw-accept
      '';
      extraStopCommands = lib.mkIf (!config.networking.nftables.enable) ''
        iptables -D nixos-fw -s 192.168.60.0/24 -j nixos-fw-accept 2>/dev/null || true
        iptables -D nixos-fw -s 172.20.10.0/24 -j nixos-fw-accept 2>/dev/null || true
      '';
    };

    # Match jetlink-root.sh VM dirty-page and 4 MiB TCP socket buffer tuning declaratively.
    boot.kernel.sysctl = {
      "vm.dirty_bytes" = lib.mkDefault 16777216;
      "vm.dirty_background_bytes" = lib.mkDefault 8388608;
      "net.core.wmem_max" = lib.mkDefault 4194304;
      "net.core.rmem_max" = lib.mkDefault 4194304;
    };

    systemd.services.nixpilot-jetlink-prep = {
      description = "Release competing USB-C Ethernet gadget before Jetlink starts";
      after = [ "local-fs.target" ];
      before = [ "comma.service" ];
      wantedBy = [ "multi-user.target" ];
      unitConfig = {
        DefaultDependencies = false;
        ConditionPathExists = "/sys/kernel/config/usb_gadget/comma_eth";
      };
      serviceConfig = {
        Type = "oneshot";
        ExecStart = teardownCompetingGadget;
      };
    };
  };
}
