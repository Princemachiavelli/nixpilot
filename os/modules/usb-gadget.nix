# Persistent USB-C ECM Ethernet gadget on comma four (DWC3 UDC a600000.usb)
# for direct point-to-point SSH/data links (IPv6 link-local + 10.42.1.1/24)
# to an in-car companion computer (e.g., Jetson Orin NX Android Auto bridge).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.usbGadget;

  usbGadgetScript = pkgs.writeShellScriptBin "nixpilot-usb-gadget" ''
    set -euo pipefail

    ACTION="''${1:-up}"
    G="/sys/kernel/config/usb_gadget/${cfg.gadgetName}"
    UDC_PREFERRED=${lib.escapeShellArg cfg.udc}
    ADDR=${lib.escapeShellArg "${cfg.address}/${toString cfg.prefixLength}"}

    find_udc() {
      if [ -n "$UDC_PREFERRED" ] && [ -e "/sys/class/udc/$UDC_PREFERRED" ]; then
        echo "$UDC_PREFERRED"
        return 0
      fi
      for cand in /sys/class/udc/*; do
        if [ -e "$cand" ]; then
          basename "$cand"
          return 0
        fi
      done
      return 1
    }

    get_ifname() {
      if [ -r "$G/functions/ecm.usb0/ifname" ]; then
        tr -d '\r\n' < "$G/functions/ecm.usb0/ifname"
      fi
    }

    do_up() {
      ${pkgs.kmod}/bin/modprobe libcomposite 2>/dev/null || true
      ${pkgs.kmod}/bin/modprobe usb_f_ecm 2>/dev/null || true

      ${pkgs.util-linux}/bin/mountpoint -q /sys/kernel/config || \
        ${pkgs.util-linux}/bin/mount -t configfs none /sys/kernel/config

      local udc
      udc=$(find_udc) || {
        echo "error: no UDC found under /sys/class/udc" >&2
        exit 1
      }

      if [ ! -d "$G" ]; then
        mkdir -p "$G"
        echo 0x1d6b > "$G/idVendor"
        echo 0x0104 > "$G/idProduct"
        mkdir -p "$G/strings/0x409"
        echo "comma4-eth" > "$G/strings/0x409/serialnumber"
        echo "nixpilot" > "$G/strings/0x409/manufacturer"
        echo "Comma4 USB Ethernet" > "$G/strings/0x409/product"
        mkdir -p "$G/configs/c.1/strings/0x409"
        echo "ECM" > "$G/configs/c.1/strings/0x409/configuration"
        mkdir -p "$G/functions/ecm.usb0"
        ln -sfn "$G/functions/ecm.usb0" "$G/configs/c.1/ecm.usb0"
      fi

      local cur_udc=""
      [ -r "$G/UDC" ] && cur_udc=$(tr -d '\r\n' < "$G/UDC")
      if [ "$cur_udc" != "$udc" ]; then
        echo "$udc" > "$G/UDC"
      fi

      local iface=""
      for _ in $(seq 1 20); do
        iface=$(get_ifname)
        if [ -n "$iface" ] && [ -d "/sys/class/net/$iface" ]; then
          break
        fi
        sleep 0.1
      done

      if [ -z "$iface" ] || [ ! -d "/sys/class/net/$iface" ]; then
        echo "error: ECM network interface did not appear" >&2
        exit 1
      fi

      ${pkgs.iproute2}/bin/ip link set "$iface" up
      ${pkgs.iproute2}/bin/ip addr replace "$ADDR" dev "$iface"
    }

    do_down() {
      if [ -e "$G/UDC" ]; then
        echo "" > "$G/UDC" || true
      fi
      rm -f "$G/configs/c.1/ecm.usb0" || true
      rmdir "$G/configs/c.1/strings/0x409" "$G/configs/c.1" \
        "$G/functions/ecm.usb0" "$G/strings/0x409" "$G" 2>/dev/null || true
    }

    do_status() {
      local udc="" state="none" iface=""
      [ -r "$G/UDC" ] && udc=$(tr -d '\r\n' < "$G/UDC")
      if [ -n "$udc" ] && [ -r "/sys/class/udc/$udc/state" ]; then
        state=$(cat "/sys/class/udc/$udc/state")
      fi
      iface=$(get_ifname)
      echo "gadget=$G udc=''${udc:-unbound} state=$state iface=''${iface:-none}"
      if [ -n "$iface" ] && [ -d "/sys/class/net/$iface" ]; then
        ${pkgs.iproute2}/bin/ip -br addr show dev "$iface"
        ${pkgs.iputils}/bin/ping -6 -c 1 -W 1 -I "$iface" ff02::1 >/dev/null 2>&1 || true
        ${pkgs.iproute2}/bin/ip -6 neigh show dev "$iface" | sed "s/^/peer: /"
      fi
    }

    case "$ACTION" in
      up|start)
        do_up
        do_status
        ;;
      down|stop)
        do_down
        ;;
      status)
        do_status
        ;;
      *)
        echo "usage: nixpilot-usb-gadget [up|down|status]" >&2
        exit 2
        ;;
    esac
  '';
in
{
  options.nixpilot.usbGadget = {
    enable = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Enable automatic USB-C ECM Ethernet gadget on comma four for direct IPv6 link-local / 10.42.1.0/24 sidecar links.";
    };

    gadgetName = lib.mkOption {
      type = lib.types.str;
      default = "comma_eth";
      description = "ConfigFS gadget directory name under /sys/kernel/config/usb_gadget.";
    };

    udc = lib.mkOption {
      type = lib.types.str;
      default = "a600000.usb";
      description = "Preferred UDC controller name under /sys/class/udc (falls back to first available).";
    };

    address = lib.mkOption {
      type = lib.types.str;
      default = "10.42.1.1";
      description = "Static IPv4 address on the USB ECM interface (IPv6 link-local is always enabled).";
    };

    prefixLength = lib.mkOption {
      type = lib.types.int;
      default = 24;
      description = "IPv4 prefix length for the USB ECM interface.";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ usbGadgetScript ];

    systemd.services.nixpilot-usb-gadget = {
      description = "Configure comma four USB-C ECM Ethernet gadget";
      wantedBy = [ "multi-user.target" ];
      after = [ "systemd-udev-settle.service" ];
      unitConfig.ConditionPathExists = "/sys/class/udc";
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        ExecStart = "${usbGadgetScript}/bin/nixpilot-usb-gadget up";
        ExecStop = "${usbGadgetScript}/bin/nixpilot-usb-gadget down";
      };
    };
  };
}
