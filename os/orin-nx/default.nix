# Reusable NixOS base module for NVIDIA Jetson Orin NX (JetPack 7 / L4T r39 + mainline Linux 6.18 BYOK)
# configured as an in-car Android Auto USB-C sender + companion HUD + CUDA/TensorRT CV sidecar.
#
# Personal users, SSH keys, TLS certificates, carrier-board overlays (e.g. ./seeed-j4012.nix),
# display dimensions, and dashcam Wi-Fi SSIDs belong in your host configuration (see examples/orin-nx-starlink/).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  rtw89Oot = pkgs.callPackage ../../pkgs/rtw89-oot {
    kernel = config.boot.kernelPackages.kernel;
  };
  apCfg = config.nixpilot.orinAndroidAuto.phoneBridge.wireless.ap;
  dedicatedUsbAp = apCfg.enable && apCfg.dedicatedRadio && apCfg.baseInterface == "usb";
  dedicatedNamedAp = apCfg.enable && apCfg.dedicatedRadio && apCfg.baseInterface != "usb";

  migrateNmWifiToWpa = pkgs.writeScript "nixpilot-orin-migrate-wifi" ''
    #!${pkgs.python3}/bin/python3
    import configparser
    import os
    import pathlib
    import re

    WPA_DIR = pathlib.Path("/etc/wpa_supplicant")
    WPA_CONF = WPA_DIR / "wpa_supplicant-wlan.conf"
    NM_DIR = pathlib.Path("/etc/NetworkManager/system-connections")

    HEADER = (
        "ctrl_interface=DIR=/run/wpa_supplicant GROUP=netdev\n"
        "update_config=1\n"
        "country=US\n"
        "p2p_disabled=1\n"
        "sae_pwe=2\n"
        "autoscan=exponential:3:30\n"
    )

    def decode_nm_ssid(raw: str) -> bytes:
        raw = raw.strip()
        if raw and re.fullmatch(r"(?:\d+;)+", raw):
            return bytes(int(tok) for tok in raw.split(";") if tok)
        return raw.encode("utf-8")

    def parse_existing_ssids(text: str) -> set[bytes]:
        ssids: set[bytes] = set()
        for m in re.finditer(r"^\s*ssid=(.+)$", text, re.MULTILINE):
            val = m.group(1).strip()
            if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
                ssids.add(val[1:-1].encode("utf-8", "surrogateescape"))
            elif re.fullmatch(r"[0-9a-fA-F]+", val) and len(val) % 2 == 0:
                ssids.add(bytes.fromhex(val))
        return ssids

    def quote_wpa_psk(psk: str) -> str:
        if re.fullmatch(r"[0-9a-fA-F]{64}", psk):
            return psk
        escaped = psk.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'

    def write_secret(path: pathlib.Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                fd = -1
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            if fd >= 0:
                os.close(fd)
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

    WPA_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(WPA_DIR, 0o750)
    content = WPA_CONF.read_text(encoding="utf-8", errors="replace") if WPA_CONF.exists() else HEADER
    if "ctrl_interface=" not in content:
        content = HEADER + "\n" + content
    existing = parse_existing_ssids(content)

    added: list[str] = []
    if NM_DIR.is_dir():
        for path in sorted(NM_DIR.glob("*.nmconnection")):
            cp = configparser.ConfigParser(interpolation=None)
            try:
                cp.read_string(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, configparser.Error):
                continue
            if cp.get("connection", "type", fallback="").strip() not in ("wifi", "802-11-wireless"):
                continue
            wifi_sec = "wifi" if cp.has_section("wifi") else "802-11-wireless"
            if not cp.has_section(wifi_sec):
                continue
            if cp.get(wifi_sec, "mode", fallback="infrastructure").strip() == "ap":
                continue
            raw_ssid = cp.get(wifi_sec, "ssid", fallback="")
            if not raw_ssid:
                continue
            ssid_bytes = decode_nm_ssid(raw_ssid)
            if not ssid_bytes or ssid_bytes in existing:
                continue
            existing.add(ssid_bytes)
            hidden = cp.get(wifi_sec, "hidden", fallback="false").strip().lower() == "true"
            disabled = cp.get("connection", "autoconnect", fallback="true").strip().lower() == "false"
            never_default = cp.get("ipv4", "never-default", fallback="false").strip().lower() == "true"
            priority = 1 if never_default else 10
            sec_name = "wifi-security" if cp.has_section("wifi-security") else "802-11-wireless-security"
            psk = cp.get(sec_name, "psk", fallback="").strip() or None if cp.has_section(sec_name) else None

            lines = ["\nnetwork={", f"\tssid={ssid_bytes.hex()}"]
            if hidden:
                lines.append("\tscan_ssid=1")
            if disabled:
                lines.append("\tdisabled=1")
            lines.append(f"\tpriority={priority}")
            if psk:
                lines.append(f"\tpsk={quote_wpa_psk(psk)}")
                lines.append("\tkey_mgmt=WPA-PSK SAE")
                lines.append("\tieee80211w=1")
            else:
                lines.append("\tkey_mgmt=NONE")
            lines.append("}\n")
            added.append("\n".join(lines))

    if added or not WPA_CONF.exists():
        write_secret(WPA_CONF, content + "".join(added))
  '';
in
{
  imports = [
    ../modules/android-auto-gadget.nix
    ../modules/dashcam.nix
    ../modules/jetlink-server.nix
  ];

  networking.hostName = lib.mkDefault "orin-nx-aa";
  # Resilient systemd-networkd + wpa_supplicant stack (mirrors comma four mainline):
  # handles USB Ethernet gadgets (Jetlink CDC-NCM DHCP + comma_eth 10.42.1.2 + IPv6 link-local)
  # on any USB port, wired Ethernet, and hotplugged USB Wi-Fi 6/6E/7 adapters automatically.
  networking.networkmanager.enable = lib.mkDefault false;
  networking.useNetworkd = lib.mkDefault true;
  networking.useDHCP = lib.mkDefault false;
  services.resolved.enable = lib.mkDefault true;
  systemd.network.wait-online.enable = lib.mkDefault false;
  users.groups.netdev = { };

  systemd.network.networks = lib.mkIf config.networking.useNetworkd {
    "05-unmanaged-virtual" = {
      matchConfig.Name =
        "aa-ap* waydroid* veth* docker* podman*"
        + lib.optionalString dedicatedNamedAp " ${apCfg.baseInterface}*";
      linkConfig.Unmanaged = true;
    };
    "05-dedicated-usb-ap-unmanaged" = lib.mkIf dedicatedUsbAp {
      matchConfig = {
        Type = "wlan";
        Property = "ID_BUS=usb";
      };
      linkConfig.Unmanaged = true;
    };
    "06-usb-gadget-unmanaged" = {
      matchConfig.Type = "gadget";
      linkConfig.Unmanaged = true;
    };
    # Direct USB-C link to comma four on any USB-A host port:
    # - DHCPv4 picks up 192.168.60.x/24 when comma4 runs Jetlink iOS composite gadget (ncm.usb0)
    # - Static 10.42.1.2/24 works immediately when comma4 runs comma_eth (10.42.1.1/24)
    # - IPv6 link-local (fe80::) stays active in both modes even without DHCPv4
    "10-comma-usb" = {
      matchConfig.Driver = "cdc_ncm cdc_ether rndis_host";
      address = [ "10.42.1.2/24" ];
      networkConfig = {
        DHCP = "ipv4";
        LinkLocalAddressing = "ipv6";
        IPv6AcceptRA = "no";
        IgnoreCarrierLoss = "3s";
      };
      dhcpV4Config = {
        UseDNS = false;
        UseHostname = false;
        RouteMetric = 200;
      };
      linkConfig.RequiredForOnline = "no";
    };
    "20-wired" = {
      matchConfig = {
        Type = "ether";
        Driver = "!cdc_ncm !cdc_ether !rndis_host !g_ether";
      };
      networkConfig = {
        DHCP = "yes";
        IgnoreCarrierLoss = "3s";
      };
      dhcpV4Config = {
        RouteMetric = 50;
        UseHostname = false;
      };
      ipv6AcceptRAConfig.RouteMetric = 50;
      linkConfig.RequiredForOnline = "no";
    };
    "30-wlan" = {
      matchConfig = {
        Type = "wlan";
        WLANInterfaceType = "station";
        Name = "!aa-ap*";
      };
      networkConfig = {
        DHCP = "yes";
        IgnoreCarrierLoss = "3s";
      };
      dhcpV4Config = {
        RouteMetric = 100;
        UseHostname = false;
      };
      ipv6AcceptRAConfig.RouteMetric = 100;
      linkConfig.RequiredForOnline = "no";
    };
  };

  hardware.enableRedistributableFirmware = lib.mkDefault true;
  hardware.firmware = [ rtw89Oot.firmware ];

  # JetPack 7 (L4T r39) with Bring-Your-Own-Kernel mainline Linux 6.18 (anduril/jetpack-nixos#581).
  hardware.nvidia-jetpack = {
    enable = lib.mkDefault true;
    som = lib.mkDefault "orin-nx";
    super = lib.mkDefault true;
    carrierBoard = lib.mkDefault "devkit";
    majorVersion = lib.mkDefault "7";
    kernel.mainline = lib.mkDefault true;
    firmware = {
      autoUpdate = lib.mkDefault true;
      initialBootOrder = lib.mkDefault [
        "usb"
        "httpv4"
        "httpv6"
        "nvme"
      ];
    };
  };

  # Mirror PR #581 BYOK mainline 6.18 configuration plus USB Gadget (tegra-xudc + FunctionFS)
  # and Android binderfs (for optional Waydroid container) kernel options.
  boot.kernelPackages = lib.mkOverride 900 (
    pkgs.linuxPackages_6_18.extend (
      _: prev: {
        kernel = prev.kernel.override {
          autoModules = false;
          defconfig = "defconfig";
          features = { };
          ignoreConfigErrors = true;
          structuredExtraConfig = with lib.kernel; {
            USB_GADGET = yes;
            USB_TEGRA_XUDC = module;
            USB_CONFIGFS = module;
            USB_CONFIGFS_F_FS = yes;
            USB_CONFIGFS_NCM = yes;
            # USB host Ethernet/gadget links (comma four Jetlink CDC-NCM & comma_eth ECM)
            USB_NET_CDC_NCM = module;
            USB_NET_CDCETHER = module;
            USB_NET_RNDIS_HOST = module;
            # USB Wi-Fi (Qualcomm Atheros AR9271 / MediaTek MT7921U / MT7925U; Realtek RTW89 USB via rtw89Oot)
            # + Qualcomm ath10k/ath12k user regdomain hints so M.2 QCA6174/QCNCM865 allow 5 GHz AP mode
            ATH9K_HW = module;
            ATH9K_COMMON = module;
            ATH9K_HTC = module;
            MT7921U = module;
            MT7925E = module;
            MT7925U = module;
            CFG80211_CERTIFICATION_ONUS = yes;
            ATH_USER_REGD = yes;
            ATH_REG_DYNAMIC_USER_REG_HINTS = yes;
            NET_SCH_CAKE = module;
            NET_SCH_PRIO = module;
            # Virtual multi-touch input device (/dev/uinput) for native Wayland/libinput touch & gestures
            INPUT_UINPUT = module;
            # Bluetooth Classic RFCOMM (Wireless Android Auto WPP bootstrap)
            BT = module;
            BT_RFCOMM = module;
            BT_RFCOMM_TTY = yes;
            BT_BNEP = module;
            BT_HIDP = module;
            BT_HCIBTUSB = module;
            # Waydroid Android container (binderfs + PSI + veth/bridge/NAT)
            ANDROID_BINDER_IPC = yes;
            ANDROID_BINDERFS = yes;
            PSI = yes;
            BRIDGE = module;
            VETH = module;
            NETFILTER = yes;
            NF_TABLES = module;
            NF_NAT = module;
            NFT_NAT = module;
            NFT_MASQ = module;
            IP_NF_IPTABLES = module;
            IP_NF_NAT = module;
            IP_NF_TARGET_MASQUERADE = module;
            NETFILTER_XT_MATCH_COMMENT = module;
          };
        };
      }
    )
  );

  # Prevent multi-interface ARP flux (Ethernet + M.2 Wi-Fi + USB Wi-Fi on same subnet)
  # and keep default qdisc low-bufferbloat on non-Wi-Fi links.
  boot.kernel.sysctl = {
    "net.ipv4.conf.all.arp_ignore" = lib.mkDefault 1;
    "net.ipv4.conf.all.arp_announce" = lib.mkDefault 2;
    "net.core.default_qdisc" = lib.mkDefault "fq_codel";
  };

  boot.extraModulePackages = [ rtw89Oot ];
  boot.extraModprobeConfig = ''
    # Prevent usb-storage from grabbing Realtek USB Wi-Fi CDROM-mode dongles (e.g. 0bda:1a2b)
    options usb_storage quirks=0bda:1a2b:i,0bda:a192:i
    options rtw89_usb_git switch_usb_mode=y
    # Disable RTL8832CU firmware LPS/IPS power-saving so dedicated 5 GHz AP mode never stalls TX queues on idle
    options rtw89_core_git disable_ps_mode=y

    # Blacklist in-kernel rtw89 modules so morrownr/rtw89 (rtw89_*_git) owns both USB and PCIe chips
    blacklist rtw89_8851bu
    blacklist rtw89_8851be
    blacklist rtw89_8851b
    blacklist rtw89_8852au
    blacklist rtw89_8852ae
    blacklist rtw89_8852a
    blacklist rtw89_8852b_common
    blacklist rtw89_8852bu
    blacklist rtw89_8852be
    blacklist rtw89_8852b
    blacklist rtw89_8852bte
    blacklist rtw89_8852bt
    blacklist rtw89_8852cu
    blacklist rtw89_8852ce
    blacklist rtw89_8852c
    blacklist rtw89_8922au
    blacklist rtw89_8922ae
    blacklist rtw89_8922a
    blacklist rtw89_8922de
    blacklist rtw89_8922d
    blacklist rtw89_core
    blacklist rtw89_usb
    blacklist rtw89_pci
  '';

  services.udev.extraRules = ''
    # Modeswitch Realtek USB Wi-Fi adapters that boot in Driver CDROM Mode (e.g. BrosTrend AXE5400 0bda:1a2b -> 0bda:c832).
    ACTION=="add", SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="0bda", ATTR{idProduct}=="1a2b", TAG+="systemd", ENV{SYSTEMD_WANTS}+="usb-modeswitch-realtek@1a2b.service"
    ACTION=="add", SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="0bda", ATTR{idProduct}=="b711", TAG+="systemd", ENV{SYSTEMD_WANTS}+="usb-modeswitch-realtek@b711.service"
  ''
  + lib.optionalString (!config.networking.networkmanager.enable) (
    let
      skipDedicatedAp =
        if dedicatedUsbAp then
          ", ENV{ID_BUS}!=\"usb\""
        else if dedicatedNamedAp then
          ", KERNEL!=\"${apCfg.baseInterface}*\""
        else
          "";
    in
    ''
      # Event-driven wpa_supplicant for station wireless interfaces (USB Wi-Fi & onboard PCIe, excluding aa-ap* and any dedicated AP radio).
      # Match add|move so interfaces renamed by 80-net-setup-link (e.g. wlan0 -> wlu1u4 / wlP9p1s0u1) bind under their final name.
      SUBSYSTEM=="net", ACTION=="add|move", ENV{DEVTYPE}=="wlan", KERNEL!="aa-ap*"${skipDedicatedAp}, TAG+="systemd", ENV{SYSTEMD_WANTS}+="wpa_supplicant-wlan@$name.service"
    ''
  );

  systemd.services = {
    "usb-modeswitch-realtek@" = {
      description = "Modeswitch Realtek USB Wi-Fi adapter (0bda:%i) out of Driver CDROM mode";
      after = [ "systemd-udevd.service" ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${pkgs.usb-modeswitch}/bin/usb_modeswitch -K -v 0bda -p %i";
      };
    };

    nixpilot-orin-migrate-wifi = lib.mkIf (!config.networking.networkmanager.enable) {
      description = "Migrate saved NetworkManager Wi-Fi profiles to /etc/wpa_supplicant/wpa_supplicant-wlan.conf";
      wantedBy = [ "multi-user.target" ];
      before = [ "network-pre.target" ];
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        ExecStart = migrateNmWifiToWpa;
      };
    };

    "wpa_supplicant-wlan@" = lib.mkIf (!config.networking.networkmanager.enable) {
      description = "WPA supplicant for wireless interface %i";
      bindsTo = [ "sys-subsystem-net-devices-%i.device" ];
      after = [
        "sys-subsystem-net-devices-%i.device"
        "nixpilot-orin-migrate-wifi.service"
        "network-pre.target"
      ];
      wants = [ "nixpilot-orin-migrate-wifi.service" ];
      reloadIfChanged = true;
      stopIfChanged = false;
      serviceConfig = {
        ExecStart = "${pkgs.wpa_supplicant}/bin/wpa_supplicant -i %i -c /etc/wpa_supplicant/wpa_supplicant-wlan.conf -s";
        ExecStartPost =
          pkgs.writeShellScript "nixpilot-orin-wifi-tune" ''
            IFACE="$1"
            ${pkgs.iw}/bin/iw dev "$IFACE" set power_save off 2>/dev/null || true
            ${pkgs.iproute2}/bin/tc qdisc replace dev "$IFACE" root pfifo_fast 2>/dev/null || true
          ''
          + " %i";
        ExecReload = "${pkgs.coreutils}/bin/kill -HUP $MAINPID";
        RuntimeDirectory = "wpa_supplicant";
        RuntimeDirectoryMode = "0750";
        RuntimeDirectoryPreserve = "yes";
        Group = "netdev";
        Restart = "on-failure";
        RestartSec = 2;
      };
    };

    nixpilot-orin-wlan-coldplug = lib.mkIf (!config.networking.networkmanager.enable) {
      description = "Trigger Realtek modeswitch and start wpa_supplicant for already-present wireless interfaces";
      wantedBy = [ "multi-user.target" ];
      after = [
        "systemd-udevd.service"
        "nixpilot-orin-migrate-wifi.service"
      ];
      wants = [ "nixpilot-orin-migrate-wifi.service" ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = pkgs.writeShellScript "nixpilot-orin-wlan-coldplug" ''
          set -euo pipefail
          for d in /sys/bus/usb/devices/*; do
            [ -r "$d/idVendor" ] && [ -r "$d/idProduct" ] || continue
            vid=$(cat "$d/idVendor" 2>/dev/null || true)
            pid=$(cat "$d/idProduct" 2>/dev/null || true)
            if [ "$vid" = "0bda" ] && { [ "$pid" = "1a2b" ] || [ "$pid" = "b711" ]; }; then
              ${pkgs.usb-modeswitch}/bin/usb_modeswitch -K -v "$vid" -p "$pid" || true
            fi
          done
          for w in /sys/class/net/*/wireless; do
            [ -d "$w" ] || continue
            iface=$(basename "$(dirname "$w")")
            case "$iface" in
              aa-ap*${lib.optionalString dedicatedNamedAp "|${apCfg.baseInterface}*"}) continue ;;
            esac
            ${lib.optionalString dedicatedUsbAp ''
              if [ "$(basename "$(readlink -f "/sys/class/net/$iface/device/subsystem" 2>/dev/null || true)")" = "usb" ]; then
                continue
              fi
            ''}
            ${config.systemd.package}/bin/systemctl start --no-block "wpa_supplicant-wlan@$iface.service" || true
          done
        '';
      };
    };
  };

  # Placeholder NVMe root filesystem (override with actual UUID / hardware-configuration on install)
  fileSystems."/" = lib.mkDefault {
    device = "/dev/disk/by-label/NIXOS_ROOT";
    fsType = "ext4";
  };
  fileSystems."/boot" = lib.mkDefault {
    device = "/dev/disk/by-label/ESP";
    fsType = "vfat";
  };

  boot.loader.systemd-boot.enable = lib.mkDefault true;
  boot.loader.efi.canTouchEfiVariables = lib.mkDefault false;
  # Required for Waydroid Pressure Stall Information (PSI) support on mainline Linux 6.18.
  boot.kernelParams = [ "psi=1" ];

  # Bluetooth Classic + LE for Wireless Android Auto RFCOMM WPP bootstrap & pairing.
  hardware.bluetooth = {
    enable = lib.mkDefault true;
    powerOnBoot = lib.mkDefault true;
    settings = {
      General = {
        Name = lib.mkDefault "nixpilot-orin-aa";
        Class = lib.mkDefault "0x200408"; # Audio/Hands-Free Car Audio Head Unit
        JustWorksRepairing = lib.mkDefault "always";
        FastConnectable = lib.mkDefault true;
      };
      Policy = {
        AutoEnable = lib.mkDefault true;
      };
    };
  };

  # Work around jetpack-nixos r39/oot-modules.nix `cp --no-preserve=all` stripping +x from helper
  # scripts (notably nvdisplay/kernel-open/pahole.sh during BTF generation on Linux 6.18),
  # Linux 6.18.68's 3-arg ufs_hba_variant_ops.pwr_change_notify signature in ufs-tegra-common.c,
  # and broken upstream python3.12-scipy-1.18.1 pulled in only by threadpoolctl's pytest suite
  # via EDK2's edk2-pytool-library -> joblib.
  nixpkgs.overlays = [
    (_final: prev: {
      pythonPackagesExtensions = prev.pythonPackagesExtensions ++ [
        (_: pyPrev: {
          threadpoolctl = pyPrev.threadpoolctl.overridePythonAttrs {
            doCheck = false;
            nativeCheckInputs = [ ];
          };
        })
      ];
      nvidia-jetpack = prev.nvidia-jetpack // {
        kernelMainlinePackagesOverlay =
          lib.composeExtensions prev.nvidia-jetpack.kernelMainlinePackagesOverlay
            (
              _kfinal: kprev: {
                nvidia-oot-modules = kprev.nvidia-oot-modules.overrideAttrs (old: {
                  postPatch = (old.postPatch or "") + ''
                                        find . -name '*.sh' -exec chmod +x {} +
                                        if [ -f nvidia-oot/drivers/scsi/ufs/ufs-tegra-common.c ]; then
                                          ${prev.buildPackages.python3}/bin/python3 - <<'PY'
                    import pathlib, re
                    p = pathlib.Path("nvidia-oot/drivers/scsi/ufs/ufs-tegra-common.c")
                    src = p.read_text()
                    old_sig = re.compile(
                        r"#if defined\(NV_UFS_HBA_VARIANT_OPS_PWR_CHANGE_NOTIFY_HAS_CONST_ARG\).*?#endif\n\{\n",
                        re.DOTALL,
                    )
                    new_sig = (
                        "static int ufs_tegra_pwr_change_notify(struct ufs_hba *hba,\n"
                        "\t\tenum ufs_notify_change_status status,\n"
                        "\t\tstruct ufs_pa_layer_attr *dev_req_params)\n"
                        "{\n"
                        "\tstruct ufs_pa_layer_attr dev_max_copy;\n"
                        "\tconst struct ufs_pa_layer_attr *dev_max_params = &dev_max_copy;\n"
                    )
                    src2, n = old_sig.subn(new_sig, src, count=1)
                    assert n == 1, "failed to patch ufs_tegra_pwr_change_notify signature"
                    src2 = src2.replace(
                        "\t\tmemcpy(dev_req_params, dev_max_params,\n\t\t       sizeof(struct ufs_pa_layer_attr));",
                        "\t\tdev_max_copy = *dev_req_params;",
                        1,
                    )
                    p.write_text(src2)
                    PY
                                        fi
                  '';
                });
              }
            );
      };
    })
  ];

  # GPU / CUDA container support for offloaded CV/VLM experiments
  hardware.nvidia-container-toolkit.enable = true;
  virtualisation.podman.enable = lib.mkDefault true;

  services.openssh = {
    enable = lib.mkDefault true;
    settings = {
      PasswordAuthentication = lib.mkDefault false;
      KbdInteractiveAuthentication = lib.mkDefault false;
    };
  };

  nix.settings = {
    experimental-features = [
      "nix-command"
      "flakes"
    ];
    trusted-users = [
      "root"
      "@wheel"
    ];
  };
  nixpkgs.config.allowUnfree = lib.mkDefault true;

  environment.systemPackages = with pkgs; [
    git
    htop
    iw
    jq
    tmux
    usb-modeswitch
    vim
    wpa_supplicant
  ];

  system.stateVersion = lib.mkDefault "26.05";
}
