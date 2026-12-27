# Example personal Jetson Orin NX configuration:
#   - Seeed reComputer Robotics J4012 carrier board
#   - Subaru Starlink 11.6" portrait display (994x1080 @ 30Hz, Phosh UI)
#   - VIOFO A229 Plus Wi-Fi dashcam (Front + Rear RTSP viewer)
#   - Wireless/USB Android Auto + CarlinKit CarPlay + Waydroid + Tailscale
#
# Copy and adapt this module in your own flake with your user, SSH keys, TLS certs,
# display geometry, and dashcam SSID.
{
  pkgs,
  ...
}:
let
  # Phone/Sender identity (Android Auto CarService cert -> head unit)
  cert = pkgs.requireFile {
    name = "certificate.pem";
    hash = "sha256-TqIJdLOgSW+J+vz3OhypQCMYCWmSKpCxNRoUKioMNYA=";
    message = "Add android-auto/latest/certificate.pem via: nix store add-file ~/android-auto-certificates/android-auto/latest/certificate.pem";
  };
  key = pkgs.requireFile {
    name = "private-key.pem";
    hash = "sha256-4WFNv09Lumykd/ga+Z3Gr64qynz8XuB4lRcMlHkFWrg=";
    message = "Add android-auto/latest/private-key.pem via: nix store add-file ~/android-auto-certificates/android-auto/latest/private-key.pem";
  };
  # Head-Unit/Receiver identity (Google DHU 2.1 cert -> real Android phone mTLS)
  dhuCert = pkgs.requireFile {
    name = "dhu-certificate.pem";
    hash = "sha256-nFoo4sm/KVcvOY9xfB+XMbUViG3ia0SLXr8/sGPSHy0=";
    message = "Add dhu/latest/certificate.pem via: nix store add-file --name dhu-certificate.pem ~/android-auto-certificates/dhu/latest/certificate.pem";
  };
  dhuKey = pkgs.requireFile {
    name = "dhu-private-key.pem";
    hash = "sha256-bDyF7ng/nKGgx5IUeSfh8hHQTJkWMk0htb+ZGcqKtoE=";
    message = "Add dhu/latest/private-key.pem via: nix store add-file --name dhu-private-key.pem ~/android-auto-certificates/dhu/latest/private-key.pem";
  };
in
{
  imports = [
    ../../os/orin-nx/default.nix
    ../../os/orin-nx/seeed-j4012.nix
  ];

  # Connect over comma four's local Wi-Fi AP (10.42.0.1) with Tailscale fallback.
  nixpilot.orinAndroidAuto = {
    enable = true;
    desktopUser = "jhoffer";
    uiBackend = "phosh";
    uiScale = 1.5;
    display = {
      width = 994;
      height = 1080;
      fps = 30;
      orientation = "portrait";
    };
    countryCode = "US";
    commaHost = "10.42.0.1";
    commaFallbackHost = "100.102.238.81";
    enableDebugNcm = false;
    tlsCertFile = cert;
    tlsKeyFile = key;
    dhuTlsCertFile = dhuCert;
    dhuTlsKeyFile = dhuKey;
    phoneBridge = {
      enable = true;
      usbHost = true;
      wireless = {
        enable = true;
        tcpPort = 5288;
        ap = {
          enable = true;
          # UNII-3 ch 149 (5745 MHz, 30 dBm) stays non-overlapping with CarlinKit CarPlay (UNII-1 ch 40).
          channel5g = 149;
          vhtCenterChannel = 155;
        };
      };
    };
    carplayBridge = {
      enable = true;
      fps = 30;
      dpi = 160;
      wifi5g = true;
      boxName = "nixpilot-carplay";
    };
    waydroid = {
      enable = true;
      imageVariant = "GAPPS";
    };
  };

  nixpilot.jetlinkServer = {
    enable = true;
    # Dial comma4 over the Jetlink composite USB-C CDC-NCM gadget (192.168.60.1:5599)
    # so Jetlink inference and USB SSH/HUD networking coexist on one cable.
    usb = false;
    dial = "192.168.60.1:5599";
    listen = true;
    statusPort = 5600;
    preloadModel = "impala-v1_3";
  };

  nixpilot.dashcam = {
    enable = true;
    desktopUser = "jhoffer";
    cameraHost = "192.168.1.254";
    forwardRtspUrl = "rtsp://192.168.1.254/xxx.mov";
    rearRtspUrl = "rtsp://192.168.1.254/xxx.mov";
    forwardChannelPar = 0;
    rearChannelPar = 1;
    pipChannelPar = 2;
    wifi = {
      enable = true;
      ssid = "5G_VIOFO_A229S_4A27";
      autoconnect = true;
    };
    keepalive.enable = true;
  };

  services.tailscale.enable = true;

  users.users.jhoffer = {
    isNormalUser = true;
    extraGroups = [
      "wheel"
      "video"
      "render"
      "input"
      "dialout"
      "netdev"
    ];
    openssh.authorizedKeys.keys = [
      "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA0s7ucRRzdvbUnDCSq6SEfwwnugqFetMKaNOuZfjjmV personal"
    ];
  };
  security.sudo.wheelNeedsPassword = false;
}
