# Declarative NixOS module for running the Jetlink external big-model inference
# server (zoompilot/jetlink) on a Jetson Orin NX / TensorRT host.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot.jetlinkServer;

  defaultPackage = pkgs.callPackage ../../pkgs/jetlink-server { };

  cudaPkgs = pkgs.nvidia-jetpack.cudaPackages;
  defaultTensorrtLibs = pkgs.symlinkJoin {
    name = "jetlink-tensorrt-libs";
    paths = lib.filter (p: p != null) [
      (cudaPkgs.tensorrt.lib or cudaPkgs.tensorrt or null)
      (cudaPkgs.cuda_cudart.lib or cudaPkgs.cuda_cudart or null)
      (cudaPkgs.libcudla.lib or cudaPkgs.libcudla or null)
    ];
  };

  resolvedModel =
    if cfg.preloadModel == null then
      null
    else if builtins.isString cfg.preloadModel then
      cfg.package.models.${cfg.preloadModel}
    else
      cfg.preloadModel;

  modelSha16 = if resolvedModel != null then builtins.substring 0 16 resolvedModel.oid else null;

  ldLibraryPath = "/run/opengl-driver/lib:${cfg.tensorrtLibs}/lib";

  # Thin wrapper in PATH so manual `jetlink-server status` / `build` / `bench` calls
  # automatically pick up JetPack's CUDA driver and TensorRT libraries.
  wrappedCli = pkgs.writeShellScriptBin "jetlink-server" ''
    export LD_LIBRARY_PATH="${ldLibraryPath}''${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    export JETLINK_CACHE="''${JETLINK_CACHE:-${cfg.cacheDir}}"
    exec "${cfg.package}/bin/jetlink-server" "$@"
  '';

  serveArgs = [
    "${cfg.package}/bin/jetlink-server"
    "serve"
    "--backend"
    "trt"
    "--tensorrt-libs"
    "${cfg.tensorrtLibs}/lib"
    "--cache"
    cfg.cacheDir
    "--host"
    cfg.host
    "--port"
    (toString cfg.port)
    "--status-port"
    (toString cfg.statusPort)
  ]
  ++ lib.optionals cfg.usb [ "--usb" ]
  ++ lib.optionals cfg.listen [ "--listen" ]
  ++ lib.optionals (cfg.dial != null) [
    "--dial"
    cfg.dial
  ]
  ++ lib.optionals (cfg.clocks != null && cfg.powerMode != null) (
    [
      "--clocks"
      cfg.clocks
      "--power-mode"
      cfg.powerMode
    ]
    ++ lib.optionals (cfg.gpuMax != null) [
      "--gpu-max"
      (toString cfg.gpuMax)
    ]
  )
  ++ cfg.extraArgs;

  prepareScript = pkgs.writeShellScript "jetlink-server-prepare" ''
    set -euo pipefail
    export LD_LIBRARY_PATH="${ldLibraryPath}''${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

    ${lib.optionalString (cfg.gpuIdleGovernor != null) ''
      if [ -w /sys/class/devfreq/17000000.gpu/governor ]; then
        echo "${cfg.gpuIdleGovernor}" > /sys/class/devfreq/17000000.gpu/governor || true
      fi
    ''}

    ${lib.optionalString (cfg.pinUsbIrqToCpu != null) ''
      # Route Tegra on-chip XUSB (comma4 USB-C link) interrupts to Jetlink's CPU cluster.
      xusb_irq=$(${pkgs.gawk}/bin/awk -F: '/xhci-hcd:usb1/ {gsub(/ /, "", $1); print $1; exit}' /proc/interrupts 2>/dev/null || true)
      if [ -n "$xusb_irq" ] && [ -w "/proc/irq/$xusb_irq/smp_affinity_list" ]; then
        echo "${toString cfg.pinUsbIrqToCpu}" > "/proc/irq/$xusb_irq/smp_affinity_list" || true
      fi
    ''}

    CACHE="${cfg.cacheDir}"
    mkdir -p "$CACHE/models" "$CACHE/engines" "$CACHE/registry"

    ${lib.optionalString (resolvedModel != null) ''
            MODEL_LINK="$CACHE/models/${modelSha16}.onnx"
            ln -sfn "${resolvedModel.onnx}" "$MODEL_LINK"

            # Seed pick.json when absent or pointing at a different model so Jetlink
            # advertises and preloads the declaratively configured big model.
            ${pkgs.python3}/bin/python3 - "$CACHE/pick.json" <<'PY'
      import json, os, sys, time
      path = sys.argv[1]
      want_sha = ${builtins.toJSON resolvedModel.oid}
      cur = None
      try:
        with open(path, "r", encoding="utf-8") as f:
          cur = json.load(f)
      except (OSError, ValueError):
        cur = None

      if not (isinstance(cur, dict) and cur.get("sha256") == want_sha):
        data = {
          "at": time.time(),
          "by": "here",
          "name": ${builtins.toJSON resolvedModel.name},
          "nbytes": ${toString resolvedModel.size},
          "ref": ${builtins.toJSON resolvedModel.ref},
          "sha256": want_sha,
        }
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
          json.dump(data, f, sort_keys=True)
        os.replace(tmp, path)
      PY

            ${lib.optionalString cfg.autoBuildPreloadModel ''
              shopt -s nullglob
              plans=("$CACHE/engines/${modelSha16}."*.plan)
              if [ "''${#plans[@]}" -eq 0 ]; then
                echo "jetlink-server-prepare: building TensorRT engine for ${resolvedModel.name} (${modelSha16})..."
                "${cfg.package}/bin/jetlink-server" build \
                  --backend trt \
                  --tensorrt-libs "${cfg.tensorrtLibs}/lib" \
                  --cache "$CACHE" \
                  "$MODEL_LINK"
              fi
            ''}
    ''}
  '';
in
{
  options.nixpilot.jetlinkServer = {
    enable = lib.mkEnableOption "Jetlink external big-model inference server (TensorRT)";

    package = lib.mkOption {
      type = lib.types.package;
      default = defaultPackage;
      description = "jetlink-server package to run.";
    };

    tensorrtLibs = lib.mkOption {
      type = lib.types.package;
      default = defaultTensorrtLibs;
      description = "Directory/derivation whose lib/ contains TensorRT 10 and CUDA runtime shared libraries.";
    };

    cacheDir = lib.mkOption {
      type = lib.types.str;
      default = "/var/lib/jetlink";
      description = "Persistent directory for ONNX model links, pick.json, and compiled TensorRT .plan engines.";
    };

    usb = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Claim comma's USB FunctionFS gadget directly (use with comma JetlinkLink=1; keep false with JetlinkLink=2 composite CDC-NCM).";
    };

    dial = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = "192.168.60.1:5599";
      description = "Host[:port] to dial over comma's USB CDC-NCM cable link (JetlinkLink=2).";
    };

    listen = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Also listen on TCP host:port for incoming Jetlink connections (e.g. Wi-Fi or LAN tests).";
    };

    host = lib.mkOption {
      type = lib.types.str;
      default = "0.0.0.0";
      description = "TCP listen address when listen = true.";
    };

    port = lib.mkOption {
      type = lib.types.port;
      default = 5599;
      description = "TCP listen port when listen = true.";
    };

    statusPort = lib.mkOption {
      type = lib.types.int;
      default = 5600;
      description = "Read-only Jetlink web status UI port (0 to disable).";
    };

    openFirewall = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Open Jetlink TCP and status UI ports in the host firewall.";
    };

    clocks = lib.mkOption {
      type = lib.types.nullOr (
        lib.types.enum [
          "on"
          "off"
        ]
      );
      default = null;
      description = "Optional Jetson clock pinning mode passed to --clocks (requires powerMode).";
    };

    powerMode = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Optional nvpmodel power mode name passed to --power-mode (e.g. 40W or MAXN_SUPER).";
    };

    gpuMax = lib.mkOption {
      type = lib.types.nullOr lib.types.int;
      default = null;
      description = "Optional GPU frequency cap in MHz passed to --gpu-max (requires clocks + powerMode; e.g. 918 for low-power sweet spot).";
    };

    gpuIdleGovernor = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = "simple_ondemand";
      description = "Devfreq governor written to /sys/class/devfreq/17000000.gpu/governor so idle GPU power drops to ~306 MHz.";
    };

    allowedCPUs = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = "6-7";
      description = "Systemd cgroup v2 AllowedCPUs cpuset for jetlink-server.service (null to disable pinning).";
    };

    pinUsbIrqToCpu = lib.mkOption {
      type = lib.types.nullOr lib.types.int;
      default = 6;
      description = "Optional CPU index to pin the Tegra XUSB (xhci-hcd:usb1) IRQ to for cache locality with jetlink-server.";
    };

    nice = lib.mkOption {
      type = lib.types.int;
      default = -10;
      description = "Process nice priority for jetlink-server.service.";
    };

    cpuWeight = lib.mkOption {
      type = lib.types.int;
      default = 1000;
      description = "Systemd cgroup CPUWeight for jetlink-server.service.";
    };

    memoryLow = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = "3G";
      description = "Systemd cgroup MemoryLow protection for the resident TensorRT CUDA engine.";
    };

    oomScoreAdjust = lib.mkOption {
      type = lib.types.int;
      default = -900;
      description = "OOMScoreAdjust for jetlink-server.service to protect it from background app memory spikes.";
    };

    preloadModel = lib.mkOption {
      type = lib.types.nullOr (
        lib.types.either (lib.types.enum (builtins.attrNames cfg.package.models)) (
          lib.types.submodule {
            options = {
              name = lib.mkOption { type = lib.types.str; };
              ref = lib.mkOption { type = lib.types.str; };
              oid = lib.mkOption { type = lib.types.str; };
              size = lib.mkOption { type = lib.types.int; };
              onnx = lib.mkOption { type = lib.types.package; };
            };
          }
        )
      );
      default = null;
      description = "Big model to fetch declaratively via Nix, seed into cacheDir, and preload on startup.";
    };

    autoBuildPreloadModel = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Automatically compile the TensorRT .plan engine on first start if not yet cached in cacheDir/engines.";
    };

    extraArgs = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "Additional command-line arguments passed to jetlink-server serve.";
    };
  };

  config = lib.mkIf cfg.enable {
    services.udev.packages = [ cfg.package ];

    environment.systemPackages = [ wrappedCli ];

    networking.firewall = lib.mkIf cfg.openFirewall {
      allowedTCPPorts =
        lib.optionals cfg.listen [ cfg.port ] ++ lib.optionals (cfg.statusPort > 0) [ cfg.statusPort ];
      # Allow Jetlink traffic (including ephemeral UDP JFRM frame datagrams) from comma4
      # over both the USB CDC-NCM subnet (192.168.60.0/24) and the 5 GHz AP subnet (172.20.10.0/24).
      extraCommands = ''
        iptables -I nixos-fw 1 -s 192.168.60.0/24 -j nixos-fw-accept
        iptables -I nixos-fw 1 -s 172.20.10.0/24 -j nixos-fw-accept
      '';
      extraStopCommands = ''
        iptables -D nixos-fw -s 192.168.60.0/24 -j nixos-fw-accept 2>/dev/null || true
        iptables -D nixos-fw -s 172.20.10.0/24 -j nixos-fw-accept 2>/dev/null || true
      '';
    };

    # Give FrameDatagrams (65 KB UDP datagrams) generous socket receive buffers.
    boot.kernel.sysctl = {
      "net.core.rmem_max" = lib.mkDefault 8388608;
      "net.core.wmem_max" = lib.mkDefault 8388608;
    };

    systemd.services.jetlink-server = {
      description = "Jetlink external big-model inference server (TensorRT)";
      after = [
        "network.target"
        "local-fs.target"
      ];
      wantedBy = [ "multi-user.target" ];
      unitConfig.StartLimitIntervalSec = 0;

      environment = {
        LD_LIBRARY_PATH = ldLibraryPath;
        JETLINK_CACHE = cfg.cacheDir;
      };

      serviceConfig = {
        Type = "simple";
        ExecStartPre = "${prepareScript}";
        ExecStart = lib.escapeShellArgs serveArgs;
        TimeoutStartSec = "25min";
        Restart = "always";
        RestartSec = 2;
        Nice = cfg.nice;
        CPUWeight = cfg.cpuWeight;
        OOMScoreAdjust = cfg.oomScoreAdjust;
      }
      // lib.optionalAttrs (cfg.allowedCPUs != null) {
        AllowedCPUs = cfg.allowedCPUs;
      }
      // lib.optionalAttrs (cfg.memoryLow != null) {
        MemoryLow = cfg.memoryLow;
      };
    };
  };
}
