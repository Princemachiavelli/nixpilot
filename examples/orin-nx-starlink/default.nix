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
          # Dedicate the BrosTrend AXE5400 USB adapter (any USB-A port: wlu* or wlP*u*)
          # to a single-channel 5 GHz VHT80 AP so wlP1p1s0 (M.2) stays free for station
          # Wi-Fi / dashcam with zero MCC channel hopping.
          baseInterface = "usb";
          dedicatedRadio = true;
          band = "5g";
          # UNII-3 ch 149 (5745 MHz, 30 dBm) stays non-overlapping with CarlinKit CarPlay (UNII-1 ch 40).
          channel5g = 149;
          vhtCenterChannel = 155;
          # 172.20.10.1/24 matches upstream Jetlink Wi-Fi mode (JetlinkLink=3 -> 172.20.10.1:5599)
          # natively while dnsmasq omits router/DNS options so comma4 keeps LTE + Tailscale.
          address = "172.20.10.1";
          dhcpRangeStart = "172.20.10.10";
          dhcpRangeEnd = "172.20.10.50";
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
    # 5 GHz Wi-Fi primary (Orin NX in rear of car, no USB-C cable to comma4):
    # listen on 0.0.0.0:5599 for comma4 dialing 172.20.10.1:5599 over aa-ap0 (ch 149).
    usb = false;
    dial = null;
    listen = true;
    statusPort = 5600;
    preloadModel = "impala-v1_3";
    # Car-battery sweet spot for 5 GHz Wi-Fi: 40W CPU ceiling (1.50 GHz) + 1020 MHz GPU cap
    # keeps active draw low (~10.1 W avg) while running Impala v1.3 in 19.7 ms for extra
    # headroom under Jetlink's 46 ms cutoff, and simple_ondemand drops idle to ~4.6 W.
    powerMode = "40W";
    clocks = "on";
    gpuMax = 1020;
    gpuIdleGovernor = "simple_ondemand";
    allowedCPUs = "6-7";
    pinUsbIrqToCpu = 6;
  };

  # Confine Phosh/AA/CarPlay/Waydroid to cores 0-5 and cap Waydroid memory so
  # background UI or Android apps cannot contend with or evict Jetlink (cores 6-7).
  systemd.services.nixpilot-aa-cage.serviceConfig.AllowedCPUs = "0-5";
  systemd.services.nixpilot-aa-sender.serviceConfig.AllowedCPUs = "0-5";
  systemd.services.waydroid-container.serviceConfig = {
    AllowedCPUs = "0-5";
    CPUWeight = 50;
    MemoryHigh = "4G";
    MemoryMax = "6G";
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
