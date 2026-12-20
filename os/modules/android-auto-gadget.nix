# Android Auto USB-Gadget (AOA / FunctionFS) + Companion HUD / CV Sidecar module
# for NVIDIA Jetson Orin NX on mainline Linux (JetPack 7 BYOK).
#
# Configures the Orin NX USB-C OTG controller (tegra-xudc) via Linux ConfigFS as an
# Android Open Accessory (VID 0x18D1, PID 0x2D00) FunctionFS gadget at /dev/ffs-aa,
# optionally paired with a CDC-NCM USB-Ethernet interface for debugging/comma tether,
# plus GStreamer/NVENC + Wayland/Chromium tooling to render the comma four's /hud PWA
# or sidecar CV overlays onto a factory Android Auto head unit (e.g., 2023 Subaru
# Ascent 11.6" Starlink).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.orinAndroidAuto;
  setupScript = pkgs.writeShellScript "nixpilot-aa-gadget-setup" ''
    set -euo pipefail
    G=/sys/kernel/config/usb_gadget/${cfg.gadgetName}
    FFS_DIR=${cfg.ffsMountPoint}

    modprobe libcomposite || true
    modprobe usb_f_fs || true
    ${lib.optionalString cfg.enableDebugNcm "modprobe usb_f_ncm || true"}
    modprobe tegra-xudc || true

    mountpoint -q /sys/kernel/config || mount -t configfs none /sys/kernel/config

    mkdir -p "$G"
    cd "$G"

    echo 0x18d1 > idVendor
    echo 0x2d00 > idProduct
    echo 0x0100 > bcdDevice
    echo 0x0200 > bcdUSB
    echo 0xEF > bDeviceClass
    echo 0x02 > bDeviceSubClass
    echo 0x01 > bDeviceProtocol

    mkdir -p strings/0x409
    echo "nixpilot-orin-nx" > strings/0x409/serialnumber
    echo "nixpilot" > strings/0x409/manufacturer
    echo "Orin NX Android Auto Bridge" > strings/0x409/product

    mkdir -p configs/c.1/strings/0x409
    echo "Android Auto FunctionFS" > configs/c.1/strings/0x409/configuration
    echo 500 > configs/c.1/MaxPower

    mkdir -p functions/ffs.aa
    ln -sfn "$G/functions/ffs.aa" "$G/configs/c.1/ffs.aa"

    ${lib.optionalString cfg.enableDebugNcm ''
      mkdir -p functions/ncm.usb0
      ln -sfn "$G/functions/ncm.usb0" "$G/configs/c.1/ncm.usb0"
    ''}

    mkdir -p "$FFS_DIR"
    mountpoint -q "$FFS_DIR" || mount -t functionfs aa "$FFS_DIR"

    # On Seeed reComputer Robotics J4012, J19 (USB-C ALT Mode, usb2-2) has an ANX7447
    # TCPCI controller at i2c-0 0x2c strapped for DFP by default. Switch it to UFP (Rd/Rd)
    # and disable VBUS sourcing so both USB-A-to-C and USB-C-to-C head units detect us as
    # a standard USB peripheral without back-powering VBUS.
    python3 - <<'PY' || true
import ctypes, fcntl, os
I2C_SLAVE_FORCE, I2C_SMBUS = 0x0706, 0x0720
class smbus_data(ctypes.Union):
    _fields_ = [("byte", ctypes.c_uint8), ("word", ctypes.c_uint16), ("block", ctypes.c_uint8 * 34)]
class smbus_ioctl(ctypes.Structure):
    _fields_ = [("read_write", ctypes.c_uint8), ("command", ctypes.c_uint8), ("size", ctypes.c_uint32), ("data", ctypes.POINTER(smbus_data))]
if os.path.exists("/dev/i2c-0"):
    fd = os.open("/dev/i2c-0", os.O_RDWR)
    try:
        fcntl.ioctl(fd, I2C_SLAVE_FORCE, 0x2c)
        def rb(r):
            d = smbus_data()
            fcntl.ioctl(fd, I2C_SMBUS, smbus_ioctl(1, r, 2, ctypes.pointer(d)))
            return d.byte
        def wb(r, v):
            d = smbus_data(); d.byte = v
            fcntl.ioctl(fd, I2C_SMBUS, smbus_ioctl(0, r, 2, ctypes.pointer(d)))
        pid = rb(0x02) | (rb(0x03) << 8)
        if pid == 0x7447:
            wb(0x23, 0x66) # DISABLE_SRC_VBUS
            wb(0x1a, 0x0a) # ROLE_CTRL: CC1=Rd, CC2=Rd (UFP)
            wb(0x23, 0x99) # LOOK4CONNECTION
    except OSError:
        pass
    finally:
        os.close(fd)
PY

    # Explicitly switch the peripheral USB2 role-switch (usb2-2 on Robotics J4012,
    # usb2-0 on devkit) into device mode.
    for role_file in /sys/class/usb_role/usb2-*-role-switch/role; do
      if [ -w "$role_file" ]; then
        echo device > "$role_file" || true
      fi
    done

    # Note: FunctionFS requires the userspace AA sender daemon to write USB
    # descriptors/strings to $FFS_DIR/ep0 BEFORE writing the UDC name to $G/UDC.
    # Export detected UDC path so the sender service can bind cleanly after ep0 init.
    UDC=""
    for candidate in /sys/class/udc/*xudc* /sys/class/udc/*; do
      if [ -e "$candidate" ]; then
        UDC=$(basename "$candidate")
        break
      fi
    done
    mkdir -p /run/nixpilot-aa
    echo "$UDC" > /run/nixpilot-aa/udc
    echo "$G/UDC" > /run/nixpilot-aa/udc_bind_path
  '';

  teardownScript = pkgs.writeShellScript "nixpilot-aa-gadget-teardown" ''
    set -euo pipefail
    G=/sys/kernel/config/usb_gadget/${cfg.gadgetName}
    FFS_DIR=${cfg.ffsMountPoint}
    if [ -e "$G/UDC" ]; then
      echo "" > "$G/UDC" || true
    fi
    if mountpoint -q "$FFS_DIR"; then
      umount "$FFS_DIR" || true
    fi
    rm -f "$G/configs/c.1/ffs.aa" "$G/configs/c.1/ncm.usb0" || true
    rmdir "$G/configs/c.1/strings/0x409" "$G/configs/c.1" "$G/functions/ffs.aa" "$G/functions/ncm.usb0" "$G/strings/0x409" "$G" 2>/dev/null || true
  '';
in
{
  options.nixpilot.orinAndroidAuto = {
    enable = lib.mkEnableOption "Orin NX Android Auto USB-C AOA/FunctionFS gadget + HUD/CV sidecar";

    gadgetName = lib.mkOption {
      type = lib.types.str;
      default = "nixpilot_aa";
      description = "ConfigFS gadget directory name under /sys/kernel/config/usb_gadget.";
    };

    ffsMountPoint = lib.mkOption {
      type = lib.types.str;
      default = "/dev/ffs-aa";
      description = "FunctionFS mount point where the userspace Android Auto sender opens ep0.";
    };

    enableDebugNcm = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Also expose a CDC-NCM USB-Ethernet function alongside FunctionFS (disable if car head unit rejects composite gadgets).";
    };

    commaHost = lib.mkOption {
      type = lib.types.str;
      default = "100.102.238.81";
      description = "Tailscale or LAN IP/hostname of the comma four running nixpilot-nav-bridge.";
    };

    waydroid.enable = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Enable Waydroid (LXC Android container) alongside native Linux.";
    };

    cageCommand = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [
        "${pkgs.foot}/bin/foot"
        "--maximized"
        "--font=monospace:size=14"
        "${pkgs.python3}/bin/python3"
        "${./aa_demo_tui.py}"
      ];
      description = "Command launched inside the headless cage Wayland compositor streamed over Android Auto.";
    };
  };

  config = lib.mkIf cfg.enable {
    boot.kernelModules = [
      "libcomposite"
      "usb_f_fs"
      "tegra-xudc"
      "uinput"
    ]
    ++ lib.optionals cfg.enableDebugNcm [ "usb_f_ncm" ];

    virtualisation.waydroid.enable = cfg.waydroid.enable;

    environment.sessionVariables = {
      COMMA_HUD_URL = "http://${cfg.commaHost}:8082/hud";
      COMMA_EVENTS_URL = "http://${cfg.commaHost}:8082/events";
      AA_FFS_DIR = cfg.ffsMountPoint;
    };

    environment.systemPackages = with pkgs; [
      cage
      ffmpeg
      foot
      gst_all_1.gstreamer
      gst_all_1.gst-plugins-base
      gst_all_1.gst-plugins-good
      gst_all_1.gst-plugins-bad
      gst_all_1.gst-plugins-ugly
      i2c-tools
      openssl
      usbutils
      v4l-utils
      wf-recorder
      wlr-randr
    ];

    systemd.services.nixpilot-aa-gadget = {
      description = "Configure Tegra XUDC ConfigFS USB Gadget for Android Auto FunctionFS";
      wantedBy = [ "multi-user.target" ];
      after = [ "systemd-udev-settle.service" ];
      path = with pkgs; [
        coreutils
        kmod
        python3
        util-linux
      ];
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        ExecStart = setupScript;
        ExecStop = teardownScript;
      };
    };

    systemd.services.nixpilot-aa-cage = {
      description = "Headless cage Wayland desktop for Android Auto projection";
      wantedBy = [ "multi-user.target" ];
      environment = {
        XDG_RUNTIME_DIR = "/run/nixpilot-aa/wayland";
        WLR_BACKENDS = "headless";
        WLR_LIBINPUT_NO_DEVICES = "1";
        WLR_RENDERER = "pixman";
      };
      serviceConfig = {
        Type = "simple";
        RuntimeDirectory = "nixpilot-aa/wayland";
        RuntimeDirectoryMode = "0700";
        ExecStart = "${pkgs.cage}/bin/cage -- ${lib.escapeShellArgs cfg.cageCommand}";
        Restart = "always";
        RestartSec = 2;
      };
    };

    systemd.services.nixpilot-aa-sender = {
      description = "Android Auto FunctionFS/AAP sender (cage H.264 video + Wayland virtual pointer touch)";
      wantedBy = [ "multi-user.target" ];
      wants = [ "nixpilot-aa-cage.service" ];
      after = [
        "nixpilot-aa-gadget.service"
        "nixpilot-aa-cage.service"
      ];
      requires = [ "nixpilot-aa-gadget.service" ];
      path = with pkgs; [
        gst_all_1.gstreamer
        gst_all_1.gst-plugins-base
        gst_all_1.gst-plugins-good
        gst_all_1.gst-plugins-bad
        gst_all_1.gst-plugins-ugly
        openssl
        python3
        wf-recorder
        wlr-randr
      ];
      environment = {
        AA_FFS_DIR = cfg.ffsMountPoint;
        AA_WAYLAND_DIR = "/run/nixpilot-aa/wayland";
        GST_PLUGIN_SYSTEM_PATH_1_0 = lib.makeSearchPath "lib/gstreamer-1.0" (
          with pkgs.gst_all_1;
          [
            gstreamer
            gst-plugins-base
            gst-plugins-good
            gst-plugins-bad
            gst-plugins-ugly
          ]
        );
      };
      serviceConfig = {
        Type = "simple";
        ExecStart = "${pkgs.python3}/bin/python3 ${./aa_sender.py}";
        Restart = "on-failure";
        RestartSec = 2;
        StateDirectory = "nixpilot-aa";
      };
    };
  };
}
