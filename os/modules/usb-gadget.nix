# Persistent USB-C ECM/NCM Ethernet gadget on comma four (DWC3 UDC a600000.usb)
# with PMI8998 Type-C dual-role OTG awareness:
# - Automatically binds/unbinds on UDC hotplug across host <-> peripheral role switches
# - Sets USB role to `device` when explicitly invoked (`nixpilot-usb-gadget up`) or when
#   `nixpilot.usbGadget.roleMode = "device"` is enabled
# - Exposes `nixpilot-usb-gadget role [host|device|none|status]` for manual role control
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.usbGadget;
  funcName = "${cfg.function}.usb0";
  funcModule = "usb_f_${cfg.function}";
  funcLabel = lib.toUpper cfg.function;

  usbGadgetScript = pkgs.writeShellScriptBin "nixpilot-usb-gadget" ''
    set -euo pipefail

    ACTION="''${1:-up}"
    shift || true

    G="/sys/kernel/config/usb_gadget/${cfg.gadgetName}"
    UDC_PREFERRED=${lib.escapeShellArg cfg.udc}
    FUNC=${lib.escapeShellArg funcName}
    FUNC_MOD=${lib.escapeShellArg funcModule}
    FUNC_LABEL=${lib.escapeShellArg funcLabel}
    ADDR=${lib.escapeShellArg "${cfg.address}/${toString cfg.prefixLength}"}
    OTG_LIMIT_MA=${lib.escapeShellArg (toString cfg.otgCurrentLimitMa)}
    ALLOW_OTG_VBUS=${
      lib.escapeShellArg (
        if cfg.allowOtgVbus == null then
          ""
        else if cfg.allowOtgVbus then
          "1"
        else
          "0"
      )
    }

    find_role_switch() {
      local cand
      for cand in \
        "/sys/class/usb_role/''${UDC_PREFERRED}-role-switch/role" \
        /sys/class/usb_role/*''${UDC_PREFERRED}*/role \
        /sys/class/usb_role/*/role; do
        if [ -e "$cand" ]; then
          echo "$cand"
          return 0
        fi
      done
      return 1
    }

    get_role() {
      local rf
      if rf=$(find_role_switch 2>/dev/null) && [ -r "$rf" ]; then
        tr -d '\r\n' < "$rf"
      else
        echo "unsupported"
      fi
    }

    apply_otg_params() {
      if [ -n "$OTG_LIMIT_MA" ] && [ -w /sys/module/qcom_smbx/parameters/otg_current_limit_ma ]; then
        printf '%s' "$OTG_LIMIT_MA" > /sys/module/qcom_smbx/parameters/otg_current_limit_ma 2>/dev/null || true
      fi
      if [ -n "$ALLOW_OTG_VBUS" ] && [ -w /sys/module/qcom_smbx/parameters/allow_otg_vbus ]; then
        printf '%s' "$ALLOW_OTG_VBUS" > /sys/module/qcom_smbx/parameters/allow_otg_vbus 2>/dev/null || true
      fi
    }

    find_udc() {
      if [ -n "$UDC_PREFERRED" ] && [ -e "/sys/class/udc/$UDC_PREFERRED" ]; then
        echo "$UDC_PREFERRED"
        return 0
      fi
      local cand
      for cand in /sys/class/udc/*; do
        if [ -e "$cand" ]; then
          basename "$cand"
          return 0
        fi
      done
      return 1
    }

    ensure_device_role() {
      local rf cur
      rf=$(find_role_switch 2>/dev/null) || return 0
      cur=$(tr -d '\r\n' < "$rf" 2>/dev/null || echo "")
      if [ "$cur" != "device" ]; then
        echo "device" > "$rf"
      fi
      local _
      for _ in $(seq 1 25); do
        if find_udc >/dev/null 2>&1; then
          return 0
        fi
        sleep 0.1
      done
      return 0
    }

    get_ifname() {
      if [ -r "$G/functions/$FUNC/ifname" ]; then
        tr -d '\r\n' < "$G/functions/$FUNC/ifname"
      fi
    }

    do_up() {
      local if_device=0
      while [ "$#" -gt 0 ]; do
        case "$1" in
          --if-device) if_device=1 ;;
          --force-device) if_device=0 ;;
          *)
            echo "error: unknown option '$1'" >&2
            exit 2
            ;;
        esac
        shift
      done

      apply_otg_params

      if [ "$if_device" -eq 0 ]; then
        ensure_device_role
      fi

      local udc
      if ! udc=$(find_udc); then
        if [ "$if_device" -eq 1 ]; then
          echo "usb-gadget: no UDC available (role=$(get_role)); skipping gadget bind"
          return 0
        fi
        echo "error: no UDC found under /sys/class/udc (role=$(get_role))" >&2
        exit 1
      fi

      ${pkgs.kmod}/bin/modprobe libcomposite 2>/dev/null || true
      ${pkgs.kmod}/bin/modprobe "$FUNC_MOD" 2>/dev/null || true

      ${pkgs.util-linux}/bin/mountpoint -q /sys/kernel/config || \
        ${pkgs.util-linux}/bin/mount -t configfs none /sys/kernel/config

      # If switching gadget function (e.g. ecm <-> ncm), tear down any stale config first
      if [ -d "$G" ] && [ ! -d "$G/functions/$FUNC" ]; then
        do_down
      fi

      if [ ! -d "$G" ]; then
        mkdir -p "$G"
        echo 0x1d6b > "$G/idVendor"
        echo 0x0104 > "$G/idProduct"
        mkdir -p "$G/strings/0x409"
        echo "comma4-eth" > "$G/strings/0x409/serialnumber"
        echo "nixpilot" > "$G/strings/0x409/manufacturer"
        echo "Comma4 USB Ethernet ($FUNC_LABEL)" > "$G/strings/0x409/product"
        mkdir -p "$G/configs/c.1/strings/0x409"
        echo "$FUNC_LABEL" > "$G/configs/c.1/strings/0x409/configuration"
        mkdir -p "$G/functions/$FUNC"
        ln -sfn "$G/functions/$FUNC" "$G/configs/c.1/$FUNC"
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
        echo "error: $FUNC_LABEL network interface did not appear" >&2
        exit 1
      fi

      ${pkgs.iproute2}/bin/ip link set "$iface" up
      ${pkgs.iproute2}/bin/ip addr replace "$ADDR" dev "$iface"
    }

    do_down() {
      if [ -e "$G/UDC" ]; then
        echo "" > "$G/UDC" 2>/dev/null || true
      fi
      rm -f "$G/configs/c.1/ecm.usb0" "$G/configs/c.1/ncm.usb0" "$G/configs/c.1/$FUNC" 2>/dev/null || true
      rmdir "$G/configs/c.1/strings/0x409" "$G/configs/c.1" \
        "$G/functions/ecm.usb0" "$G/functions/ncm.usb0" "$G/functions/$FUNC" \
        "$G/strings/0x409" "$G" 2>/dev/null || true
    }

    do_role() {
      local target="''${1:-status}"
      local rf
      if [ "$target" = "status" ]; then
        local lim="" vbus=""
        [ -r /sys/module/qcom_smbx/parameters/otg_current_limit_ma ] && \
          lim=$(cat /sys/module/qcom_smbx/parameters/otg_current_limit_ma)
        [ -r /sys/module/qcom_smbx/parameters/allow_otg_vbus ] && \
          vbus=$(cat /sys/module/qcom_smbx/parameters/allow_otg_vbus)
        echo "role=$(get_role) otg_limit_ma=''${lim:-n/a} allow_otg_vbus=''${vbus:-n/a}"
        return 0
      fi

      rf=$(find_role_switch 2>/dev/null) || {
        echo "error: no USB role switch found under /sys/class/usb_role" >&2
        exit 1
      }

      case "$target" in
        host)
          do_down
          apply_otg_params
          echo "host" > "$rf"
          ;;
        device)
          echo "device" > "$rf"
          do_up --force-device
          ;;
        none|auto)
          do_down
          echo "none" > "$rf"
          ;;
        *)
          echo "usage: nixpilot-usb-gadget role [host|device|none|auto|status]" >&2
          exit 2
          ;;
      esac
      do_status
    }

    do_status() {
      local udc="" state="none" iface="" role lim=""
      role=$(get_role)
      [ -r /sys/module/qcom_smbx/parameters/otg_current_limit_ma ] && \
        lim=$(cat /sys/module/qcom_smbx/parameters/otg_current_limit_ma)
      [ -r "$G/UDC" ] && udc=$(tr -d '\r\n' < "$G/UDC")
      if [ -n "$udc" ] && [ -r "/sys/class/udc/$udc/state" ]; then
        state=$(cat "/sys/class/udc/$udc/state")
      fi
      iface=$(get_ifname)
      echo "gadget=$G func=$FUNC role=$role otg_limit_ma=''${lim:-n/a} udc=''${udc:-unbound} state=$state iface=''${iface:-none}"
      if [ -n "$iface" ] && [ -d "/sys/class/net/$iface" ]; then
        ${pkgs.iproute2}/bin/ip -br addr show dev "$iface"
        ${pkgs.iputils}/bin/ping -6 -c 1 -W 1 -I "$iface" ff02::1 >/dev/null 2>&1 || true
        ${pkgs.iproute2}/bin/ip -6 neigh show dev "$iface" | sed "s/^/peer: /"
      fi
    }

    case "$ACTION" in
      up|start)
        exec 9>/run/nixpilot-usb-gadget.lock
        ${pkgs.util-linux}/bin/flock 9
        do_up "$@"
        do_status
        ;;
      down|stop)
        exec 9>/run/nixpilot-usb-gadget.lock
        ${pkgs.util-linux}/bin/flock 9
        do_down
        ;;
      role)
        exec 9>/run/nixpilot-usb-gadget.lock
        ${pkgs.util-linux}/bin/flock 9
        do_role "$@"
        ;;
      status)
        do_status
        ;;
      *)
        echo "usage: nixpilot-usb-gadget [up [--if-device|--force-device]|down|role [host|device|none|status]|status]" >&2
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
      description = "Enable automatic USB-C Ethernet gadget on comma four for direct IPv6 link-local / 10.42.1.0/24 sidecar links.";
    };

    function = lib.mkOption {
      type = lib.types.enum [
        "ecm"
        "ncm"
      ];
      default = "ecm";
      description = "USB Ethernet gadget function: ecm (universal Linux/macOS/Orin NX) or ncm (higher USB 3.0 throughput, Linux/macOS/Windows 11).";
    };

    roleMode = lib.mkOption {
      type = lib.types.enum [
        "auto"
        "device"
      ];
      default = "auto";
      description = "USB-C dual-role policy on boot/hotplug: 'auto' tracks PMI8998 Type-C CC state (auto-binds gadget in peripheral mode, yields cleanly to host mode for phones/dongles); 'device' forces peripheral mode on boot.";
    };

    otgCurrentLimitMa = lib.mkOption {
      type = lib.types.int;
      default = 1500;
      description = "PMI8998 5V OTG VBUS current limit in mA (250-2000 in 250 mA steps; 1500 mA gives clean transient headroom for 900 mA USB 3.0 phones).";
    };

    allowOtgVbus = lib.mkOption {
      type = lib.types.nullOr lib.types.bool;
      default = null;
      description = "Optional runtime override for qcom_smbx.allow_otg_vbus (null leaves kernel default).";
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
      description = "Static IPv4 address on the USB Ethernet interface (IPv6 link-local is always enabled).";
    };

    prefixLength = lib.mkOption {
      type = lib.types.int;
      default = 24;
      description = "IPv4 prefix length for the USB Ethernet interface.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.otgCurrentLimitMa >= 250 && cfg.otgCurrentLimitMa <= 2000;
        message = "nixpilot.usbGadget.otgCurrentLimitMa must be between 250 and 2000 mA";
      }
    ];

    environment.systemPackages = [ usbGadgetScript ];

    systemd.services = {
      nixpilot-usb-gadget = {
        description = "Configure comma four USB-C ${funcLabel} Ethernet gadget";
        wantedBy = [ "multi-user.target" ];
        after = [ "systemd-udev-settle.service" ];
        unitConfig.ConditionPathExists = "/sys/class/udc";
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = "${usbGadgetScript}/bin/nixpilot-usb-gadget up ${
            if cfg.roleMode == "device" then "--force-device" else "--if-device"
          }";
          ExecStop = "${usbGadgetScript}/bin/nixpilot-usb-gadget down";
        };
      };

      # Non-blocking udev targets for dual-role OTG transitions (host <-> peripheral)
      nixpilot-usb-gadget-rebind = {
        description = "Rebind comma four USB-C ${funcLabel} Ethernet gadget on UDC attach";
        serviceConfig = {
          Type = "oneshot";
          ExecStart = "${usbGadgetScript}/bin/nixpilot-usb-gadget up --if-device";
        };
      };

      nixpilot-usb-gadget-unbind = {
        description = "Unbind comma four USB-C ${funcLabel} Ethernet gadget on UDC detach";
        serviceConfig = {
          Type = "oneshot";
          ExecStart = "${usbGadgetScript}/bin/nixpilot-usb-gadget down";
        };
      };
    };

    services.udev.extraRules = ''
      ACTION=="add", SUBSYSTEM=="udc", KERNEL=="${cfg.udc}", RUN+="${config.systemd.package}/bin/systemctl start --no-block nixpilot-usb-gadget-rebind.service"
      ACTION=="remove", SUBSYSTEM=="udc", KERNEL=="${cfg.udc}", RUN+="${config.systemd.package}/bin/systemctl start --no-block nixpilot-usb-gadget-unbind.service"
    '';
  };
}
