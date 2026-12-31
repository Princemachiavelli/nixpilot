# The comma system without the hardware: the comma user, limits, network and remote access,
# openpilot launcher, and shared comma systemd units. hardware/ adds the device (kernel, boot,
# Qualcomm blobs/QRTR stack, hardware units). tests/sim-container uses this module alone on PC.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixpilot;

  # Tinygrad ctypes library paths for the Nix glibc / libgcc of this system
  tinygradEnv = {
    LIBC_PATH = "${pkgs.stdenv.cc.libc}/lib/libc.so.6";
    M_PATH = "${pkgs.stdenv.cc.libc}/lib/libm.so.6";
    RT_PATH = "${pkgs.stdenv.cc.cc.lib}/lib/libgcc_s.so.1";
  };

  npPkgs = cfg.pkgs;
  inherit (import ./lib/sandbox.nix { inherit lib; }) mkMainlineSandbox;
  pythonTree = import ../../openpilot/python-tree.nix { inherit lib; };

  netplanWifiLib = pkgs.writeTextDir "netplan_wifi.py" (builtins.readFile ./scripts/netplan_wifi.py);
  migrateNetplanWifi = pkgs.writeScript "migrate-netplan-wifi" ''
    #!${cfg.python}/bin/python3
    import sys
    sys.path.insert(0, "${netplanWifiLib}")
    ${builtins.readFile ./scripts/migrate-netplan-wifi.py}
  '';

  nixpilotPython = pkgs.writeShellScriptBin "nixpilot-python" ''
    export PATH="${cfg.openpilotPython}/bin:$PATH"
    export PYTHONDONTWRITEBYTECODE=1
    exec "${cfg.openpilotPython}/bin/python3" "$@"
  '';

  # Pre-start setup for Native NixOS comma.service (ExecStartPre): cleans stale msgq buffers and
  # scons locks, verifies /data, seeds declarative /data/params/d/*, and updates /data/pythonpath.
  nixpilotPrepare = pkgs.writeShellScript "nixpilot-prepare" ''
    ${
      if (cfg.rustUi.enable or false) then
        ''
          if ! ${pkgs.procps}/bin/pgrep -x nixpilot-ui >/dev/null 2>&1; then
            rm -f /dev/shm/msgq_* || true
          fi
        ''
      else
        ''
          rm -f /dev/shm/msgq_* || true
        ''
    }

    ${lib.optionalString (!cfg.isMainline) ''
      echo "nixpilot: waiting for magic (/tmp/drmfd.sock)"
      for _ in $(seq 1 2000); do
        [ -S /tmp/drmfd.sock ] && break
        sleep 0.01
      done
    ''}

    if ! ${pkgs.util-linux}/bin/mountpoint -q /data; then
      echo "nixpilot: /data not mounted, refusing to start openpilot" >&2
      exit 1
    fi

    rm -f /data/scons_cache/config.lock || true

    ${lib.optionalString cfg.disableUpdates ''
      # Prevent openpilot's updated.py from running git fetches or AGNOS A/B OTA updates against the fallback slot
      if [ -d /data/params/d ]; then
        printf '1' > /data/params/d/DisableUpdates || true
      fi
    ''}
    ${lib.optionalString (cfg.experimentalLongitudinal != null) ''
      if [ -d /data/params/d ]; then
        want='${if cfg.experimentalLongitudinal then "1" else "0"}'
        cur=$(cat /data/params/d/AlphaLongitudinalEnabled 2>/dev/null || echo "")
        # Clear stale cached CarParamsPersistent only on profile transitions affecting longitudinal,
        # so UI developer.py does not wipe AlphaLongitudinalEnabled before card.py re-fingerprints.
        if { [ "$want" = "1" ] && [ "$cur" != "1" ]; } || { [ "$want" = "0" ] && [ "$cur" = "1" ]; }; then
          rm -f /data/params/d/CarParamsPersistent || true
        fi
        printf '%s' "$want" > /data/params/d/AlphaLongitudinalEnabled || true
      fi
    ''}
    ${lib.optionalString (cfg.navigationEnabled != null) ''
      if [ -d /data/params/d ]; then
        printf '%s' '${
          if cfg.navigationEnabled then "1" else "0"
        }' > /data/params/d/NavigationEnabled || true
      fi
    ''}
    ${lib.optionalString (cfg.earlyE2e != null) ''
      if [ -d /data/params/d ]; then
        printf '%s' '${if cfg.earlyE2e then "1" else "0"}' > /data/params/d/EarlyE2ENavEnabled || true
      fi
    ''}
    ${lib.optionalString (cfg.driverCameraIrMaxPercent != null) ''
      if [ -d /data/params/d ]; then
        printf '%s' '${toString cfg.driverCameraIrMaxPercent}' > /data/params/d/DriverCameraIrMaxPercent || true
      fi
    ''}

    ${lib.optionalString (cfg.params.defaults != { }) (
      lib.concatStrings (
        lib.mapAttrsToList (
          k: v:
          let
            val = if lib.isBool v then (if v then "1" else "0") else toString v;
          in
          ''
            if [ -d /data/params/d ] && [ ! -e /data/params/d/${lib.escapeShellArg k} ]; then
              printf '%s' ${lib.escapeShellArg val} > /data/params/d/${lib.escapeShellArg k} || true
            fi
          ''
        ) cfg.params.defaults
      )
    )}
    ${lib.optionalString (cfg.params.force != { }) (
      lib.concatStrings (
        lib.mapAttrsToList (
          k: v:
          let
            val = if lib.isBool v then (if v then "1" else "0") else toString v;
          in
          ''
            if [ -d /data/params/d ]; then
              printf '%s' ${lib.escapeShellArg val} > /data/params/d/${lib.escapeShellArg k} || true
            fi
          ''
        ) cfg.params.force
      )
    )}

    DIR=${cfg.openpilot}
    if { [ -e /dev/kgsl-3d0 ] || [ -e /dev/dri/renderD128 ]; } && \
       [ ! -f "$DIR/openpilot/starpilot/models/catalog.py" ] && \
       [ ! -f "$DIR/openpilot/selfdrive/modeld/models/driving_tinygrad.safetensors" ] && \
       [ ! -f "$DIR/openpilot/selfdrive/modeld/models/driving_tinygrad.pkl" ]; then
      echo "nixpilot: WARNING: $DIR does not include pre-compiled QCOM models (driving_tinygrad.safetensors); modeld will fail on device hardware. Use *-with-models-* for on-device Native NixOS builds." >&2
    fi

    ln -sfn "$DIR" /data/pythonpath
  '';

  # Direct-from-/nix/store openpilot exec wrapper: sets runtime env directly (avoiding slow
  # `/etc/profile` + `/etc/bashrc` parsing on cold boot), sources launch_env.sh + optional
  # MAPBOX_TOKEN, and execs manager.py directly (becoming MainPID under systemd when commaNotify = true).
  nixpilotExec = pkgs.writeShellScript "nixpilot-exec" ''
    export HOME=/home/comma
    export USER=comma
    export LOGNAME=comma
    export LANG=en_US.UTF-8
    export LOCALE_ARCHIVE=/run/current-system/sw/lib/locale/locale-archive
    export TZDIR=/etc/zoneinfo
    export PYTHONNOUSERSITE=true
    export XDG_CONFIG_DIRS=/etc/xdg:/run/current-system/sw/etc/xdg
    export XDG_DATA_DIRS=/run/current-system/sw/share

    DIR=${cfg.openpilot}
    if [ -f "$DIR/launch_env.sh" ]; then
      source "$DIR/launch_env.sh"
    fi
    ${lib.optionalString (cfg.mapboxTokenFile != null) ''
      if [ -r ${lib.escapeShellArg cfg.mapboxTokenFile} ]; then
        mb_token=$(sed -n '1s/^MAPBOX_TOKEN=//; 1p' ${lib.escapeShellArg cfg.mapboxTokenFile} | tr -d '[:space:]')
        if [ -n "$mb_token" ]; then
          export MAPBOX_TOKEN="$mb_token"
        fi
      fi
    ''}

    export PATH="${cfg.openpilotPython}/bin:/run/wrappers/bin:/run/current-system/sw/bin''${PATH:+:$PATH}"
    export PYTHONDONTWRITEBYTECODE=1
    # the environment has the tree
    unset PYTHONPATH
    ${lib.optionalString (cfg.rustUi.enable or false) ''
      export NIXPILOT_EXTERNAL_UI=1
    ''}
    ${lib.concatStrings (
      lib.mapAttrsToList (k: v: "export ${k}=${lib.escapeShellArg v}\n") (tinygradEnv // cfg.extraEnv)
    )}

    ${lib.optionalString (!cfg.commaNotify) ''
      tmux capture-pane -pq -S-1000 > /tmp/launch_log 2>/dev/null || true
    ''}

    cd "$DIR/openpilot/system/manager"
    # Nothing changes a source file in the Nix store, so do not read and hash each one to check its .pyc.
    # manager.py forks the Python daemons: they have the same flag.
    exec "${cfg.openpilotPython}/bin/python3" --check-hash-based-pycs never ./manager.py
  '';
in
{
  imports = [
    ./fastfetch.nix
    ./powersave.nix
    ./rtc-offset.nix
  ];

  options.nixpilot = {
    basePkgs = lib.mkOption {
      type = lib.types.raw;
      default =
        pkgs.nixpilot
          or (throw "nixpilot.basePkgs must be set (via nixpilot.lib.mkNixpilotPkgs pkgs or the ad-hoc pkgs.nixpilot overlay)");
      internal = true;
      description = "Base nixpilot package scope (`pkgs/scope.nix`) before applying `nixpilot.pkgsExtensions`.";
    };
    pkgsExtensions = lib.mkOption {
      type = lib.types.listOf (lib.types.functionTo (lib.types.functionTo lib.types.attrs));
      default = [ ];
      description = "List of `.overrideScope` extensions (`final: prev: { ... }`) applied to `nixpilot.pkgs` without a global nixpkgs overlay.";
    };
    pkgs = lib.mkOption {
      type = lib.types.raw;
      readOnly = true;
      default = lib.foldl' (s: ext: s.overrideScope ext) cfg.basePkgs cfg.pkgsExtensions;
      description = "Resolved nixpilot package scope (`lib.makeScope`) with `nixpilot.pkgsExtensions` applied.";
    };
    commaUserspace = lib.mkOption {
      type = lib.types.package;
      description = "comma's scripts and units";
    };
    python = lib.mkOption {
      type = lib.types.package;
      description = "Python environment with the packages that openpilot uses, without openpilot (`python312.withPackages`)";
    };
    openpilot = lib.mkOption {
      type = lib.types.package;
      description = "openpilot built for this system";
    };
    openpilotPython = lib.mkOption {
      type = lib.types.package;
      readOnly = true;
      default = pythonTree.withTree {
        inherit (cfg) python;
        tree = cfg.openpilot;
        packages = lib.optional pkgs.stdenv.hostPlatform.isAarch64 npPkgs.qcom-dcache-flush;
      };
      defaultText = lib.literalMD "`nixpilot.python` with `nixpilot.openpilot` and its sub-repos";
      description = "Python environment that can import openpilot and its sub-repos, without PYTHONPATH (exposed in /run/current-system/sw/bin).";
    };
    isMainline = lib.mkOption {
      type = lib.types.bool;
      readOnly = true;
      default = (cfg.kernel or "agnos") != "agnos";
      description = "True when targeting a mainline Linux kernel (agnos-mainline or vamos) rather than legacy AGNOS 4.9.";
    };
    launchFromStore = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Launch openpilot directly from cfg.openpilot in /nix/store instead of /data/continue.sh, leaving /data/openpilot untouched for the stock AGNOS fallback slot";
    };
    commaNotify = lib.mkOption {
      type = lib.types.bool;
      default =
        (cfg.kernel or "agnos") == "agnos-mainline"
        && ((cfg.openpilotProvides or null) == null || lib.elem "sd-notify" cfg.openpilotProvides);
      description = "Supervise openpilot manager.py directly under systemd (Type=notify, WatchdogSec=30s, Restart=on-failure, journald logs) instead of detached tmux (requires 0005-manager-sd-notify.patch).";
    };
    disableUpdates = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Disable openpilot's background git/AGNOS OTA updater so neither A/B slot overwrites the other";
    };
    experimentalLongitudinal = lib.mkOption {
      type = lib.types.nullOr lib.types.bool;
      default = null;
      description = "When non-null, synchronize /data/params/d/AlphaLongitudinalEnabled on launch (used by NixOS specialisations)";
    };
    navigationEnabled = lib.mkOption {
      type = lib.types.nullOr lib.types.bool;
      default = null;
      description = "When non-null, synchronize /data/params/d/NavigationEnabled on launch (used by NixOS specialisations)";
    };
    earlyE2e = lib.mkOption {
      type = lib.types.nullOr lib.types.bool;
      default = null;
      description = "When non-null, synchronize /data/params/d/EarlyE2ENavEnabled on launch (used by NixOS specialisations)";
    };
    driverCameraIrMaxPercent = lib.mkOption {
      type = lib.types.nullOr (lib.types.ints.between 0 100);
      default = null;
      description = "When non-null, synchronize /data/params/d/DriverCameraIrMaxPercent (0-100) on launch to cap inside-camera IR LED intensity.";
    };
    extraEnv = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = "Extra environment variables exported by the openpilot launcher (e.g. CAMSS_MODE)";
    };
    # agnos-builder userspace/services.sh: enabled comma units -> target. hardware/ adds the units that need
    # the device.
    units = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = "comma units to enable: unit name -> target";
    };
    sshKeys = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "Declarative SSH public keys authorized for the `comma` user (in addition to /data/params/d/GithubSshKeys).";
    };
    splashImage = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      description = "Optional custom PNG splash image replacing stock AGNOS boot background.";
    };
    mapboxTokenFile = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = "/data/nixpilot/mapbox-token";
      description = "Optional persistent file on /data containing a Mapbox API token exported as MAPBOX_TOKEN.";
    };
    remoteLog = {
      enable = lib.mkEnableOption "streaming systemd journal live over UDP to a remote collector";
      target = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        example = "10.42.0.2:5514";
        description = "UDP host:port target (falls back to reading /data/nixpilot-remote-log when null).";
      };
    };
    params = {
      defaults = lib.mkOption {
        type = lib.types.attrsOf (
          lib.types.oneOf [
            lib.types.str
            lib.types.int
            lib.types.bool
          ]
        );
        default = { };
        example = {
          IsMetric = true;
          LongitudinalPersonality = 1;
        };
        description = "Declarative openpilot /data/params/d/<name> defaults written on launch only when unset.";
      };
      force = lib.mkOption {
        type = lib.types.attrsOf (
          lib.types.oneOf [
            lib.types.str
            lib.types.int
            lib.types.bool
          ]
        );
        default = { };
        description = "Declarative openpilot /data/params/d/<name> values enforced on every launch.";
      };
    };
  };

  config = {
    networking.hostName = lib.mkDefault "comma";

    systemd.tmpfiles.rules = [
      "d /var/tmp/xdg 0700 comma comma -"
      "d /var/log/journal 0755 root systemd-journal -"
    ]
    ++ lib.optional config.services.chrony.enable "d /run/chrony 2750 chrony chrony -";

    # Prevent systemd-logind from unlinking /dev/shm/msgq_* owned by UID 1000 (comma) when an SSH session closes
    services.logind.settings.Login.RemoveIPC = false;

    # Persist systemd journals on system_<slot> so boot logs can always be inspected offline from the fallback slot
    services.journald.settings.Journal = {
      Storage = "persistent";
      SyncIntervalSec = "2s";
      SystemMaxUse = "64M";
    };

    # --- users, limits, sysctl (agnos-builder userspace/base_setup.sh)
    users.groups = {
      gpio = { };
      gpu = { };
      netdev = { };
      comma = {
        gid = 1000;
      };
    };
    users.users.comma = {
      isNormalUser = true;
      uid = 1000;
      group = "comma";
      extraGroups = [
        "wheel"
        "root"
        "video"
        "gpio"
        "adm"
        "gpu"
        "audio"
        "disk"
        "dialout"
        "systemd-journal"
        "netdev"
        "chrony"
      ]
      ++ lib.optional config.networking.networkmanager.enable "networkmanager";
      initialPassword = "comma";
      openssh.authorizedKeys.keys = cfg.sshKeys;
    };
    security.sudo.wheelNeedsPassword = false;
    security.pam.loginLimits = [
      {
        domain = "comma";
        type = "-";
        item = "rtprio";
        value = "100";
      }
      {
        domain = "comma";
        type = "-";
        item = "nice";
        value = "-10";
      }
    ];
    boot.kernel.sysctl = {
      "net.ipv4.conf.all.rp_filter" = 2;
      "vm.dirty_expire_centisecs" = 200;
    };
    i18n.defaultLocale = "en_US.UTF-8";

    # --- comma's units, enabled as services.sh does
    nixpilot.units = {
      comma = "multi-user.target";
      ssh-param-watcher = "multi-user.target";
    };
    systemd.packages = [ cfg.commaUserspace ];
    systemd.sockets.sshd = {
      aliases = [ "ssh.socket" ];
      after = [ "boot.service" ];
      conflicts = [ "sshd.service" ];
      wantedBy = lib.mkForce [ ];
    };
    systemd.services = lib.mkMerge [
      (lib.mapAttrs (_: target: { wantedBy = [ target ]; }) cfg.units)
      {
        # openpilot's hardwared + magic.py own display brightness; systemd-backlight@ stalls
        # sysinit.target for ~5s waiting for DSI panel probe only to be overwritten immediately.
        "systemd-backlight@".enable = false;
        # set_ssh.sh starts sshd.socket when SshEnabled=1; order sshd-keygen and sshd@ after
        # boot.service so /data/etc/ssh and /data/params/d/GithubSshKeys are mounted first.
        sshd-keygen.after = [ "boot.service" ];
        "sshd@".after = [ "boot.service" ];
        ssh-param-watcher = {
          after = [
            "boot.service"
            "network.target"
          ];
        };
        NetworkManager = lib.mkIf config.networking.networkmanager.enable {
          after = [ "boot.service" ];
          # Reload in-place via D-Bus instead of stopping NetworkManager on live NixOS switches so Wi-Fi/SSH never drops
          reloadIfChanged = true;
          stopIfChanged = false;
          serviceConfig = {
            ExecStartPre = [
              "-${pkgs.coreutils}/bin/rm -f /data/etc/NetworkManager/system-connections/*.nmmeta"
              "-${migrateNetplanWifi}"
            ];
          }
          // lib.optionalAttrs (!cfg.isMainline) {
            # Linux 4.9 compatibility (matching stock AGNOS NetworkManager.service)
            PrivateTmp = lib.mkForce false;
            ProtectClock = lib.mkForce false;
            ProtectControlGroups = lib.mkForce false;
            ProtectKernelLogs = lib.mkForce false;
            RestrictRealtime = lib.mkForce false;
            RestrictSUIDSGID = lib.mkForce false;
          };
        };
        chronyd = lib.mkIf config.services.chrony.enable {
          serviceConfig = {
            # If a default route already exists when chronyd starts (e.g. live switch), bring
            # `offline`-marked sources online immediately; otherwise keep them offline until
            # NM dispatcher, nixpilot-chrony-burst, or /etc/ppp/ip-up triggers `chronyc onoffline && chronyc burst 4/4`.
            ExecStartPost = [ "-${config.services.chrony.package}/bin/chronyc onoffline" ];
            # Expose /run/chrony/{gnss,nitz}.sock with 0660 chrony:chrony so modem.py & ubloxd
            # (running as comma, member of chrony group) can feed refclock SOCK without CAP_SYS_TIME.
            UMask = lib.mkForce "0007";
          }
          // lib.optionalAttrs (!cfg.isMainline) {
            # Linux 4.9 compatibility (systemd 5.x sandboxing directives fail on AGNOS 4.9)
            ProcSubset = lib.mkForce null;
            ProtectProc = lib.mkForce "default";
            PrivateTmp = lib.mkForce false;
            ProtectControlGroups = lib.mkForce false;
            ProtectKernelLogs = lib.mkForce false;
            RestrictNamespaces = lib.mkForce false;
            RestrictRealtime = lib.mkForce false;
            RestrictSUIDSGID = lib.mkForce false;
            MemoryDenyWriteExecute = lib.mkForce false;
            SystemCallFilter = lib.mkForce [ ];
            SystemCallArchitectures = lib.mkForce "";
          };
        };
        # NixOS's default wpa_supplicant.service enables Linux 5.x sandboxing (ProtectProc=invisible,
        # IPAddressDeny=any, RootDirectory) which fails on the AGNOS 4.9 kernel; match stock AGNOS
        # (only needed when NetworkManager manages Wi-Fi with the wpa_supplicant D-Bus backend).
        wpa_supplicant =
          lib.mkIf
            (config.networking.networkmanager.enable && config.networking.networkmanager.wifi.backend != "iwd")
            (
              lib.mkForce {
                description = "WPA supplicant";
                before = [ "network.target" ];
                after = [ "dbus.service" ];
                wants = [ "network.target" ];
                wantedBy = [ "multi-user.target" ];
                aliases = [ "dbus-fi.w1.wpa_supplicant1.service" ];
                serviceConfig = {
                  Type = "dbus";
                  BusName = "fi.w1.wpa_supplicant1";
                  ExecStart = ''${pkgs.wpa_supplicant}/bin/wpa_supplicant -u -s -O "DIR=/run/wpa_supplicant GROUP=netdev"'';
                  ExecReload = "${pkgs.coreutils}/bin/kill -HUP $MAINPID";
                  Group = "netdev";
                  RuntimeDirectory = "wpa_supplicant";
                  RuntimeDirectoryMode = "0750";
                };
              }
            );
        nixpilot-remote-log = lib.mkIf cfg.remoteLog.enable {
          description = "Stream systemd journal live over UDP to a remote collector";
          after = [
            "boot.service"
            "network.target"
          ];
          wantedBy = [ "multi-user.target" ];
          unitConfig = lib.optionalAttrs (cfg.remoteLog.target == null) {
            ConditionPathExists = "/data/nixpilot-remote-log";
          };
          serviceConfig = {
            Restart = "always";
            RestartSec = 3;
            ExecStart = pkgs.writeScript "nixpilot-remote-log" ''
              #!${cfg.python}/bin/python3
              import pathlib, socket, subprocess, sys
              target = ${builtins.toJSON (if cfg.remoteLog.target != null then cfg.remoteLog.target else "")}
              if not target:
                p = pathlib.Path("/data/nixpilot-remote-log")
                if not p.exists():
                  sys.exit(0)
                target = p.read_text().strip()
              if ":" not in target:
                sys.exit(0)
              host, port_s = target.rsplit(":", 1)
              addr = (host, int(port_s))
              sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
              proc = subprocess.Popen(
                ["${config.systemd.package}/bin/journalctl", "-b", "-f", "-o", "short-monotonic", "--no-pager"],
                stdout=subprocess.PIPE,
              )
              for line in proc.stdout:
                try:
                  sock.sendto(line[:1400], addr)
                except OSError:
                  pass
            '';
          }
          // lib.optionalAttrs cfg.isMainline {
            DynamicUser = true;
            SupplementaryGroups = [ "systemd-journal" ];
          }
          // mkMainlineSandbox {
            enable = cfg.isMainline;
            privateDevices = true;
            addressFamilies = [
              "AF_INET"
              "AF_INET6"
              "AF_UNIX"
            ];
          };
        };
      }
      (lib.mkIf cfg.launchFromStore {
        comma = {
          after = lib.optionals cfg.isMainline [ "magic.service" ];
          unitConfig = lib.optionalAttrs cfg.isMainline {
            RequiresMountsFor = "/data";
          };
          serviceConfig = {
            # Clear stale msgq ring buffers, seed declarative params, and link /data/pythonpath
            # before manager.py starts (all PartOf=comma.service daemons — mapd, nixpilot-vasm,
            # nixpilot-vision-signs — stop with comma.service and start After=comma.service).
            ExecStartPre = "${nixpilotPrepare}";
            ExecStart = lib.mkForce [
              ""
              (
                if cfg.commaNotify then
                  "${nixpilotExec}"
                else
                  "${pkgs.tmux}/bin/tmux new-session -s comma -d ${nixpilotExec}"
              )
            ];
          }
          // lib.optionalAttrs cfg.commaNotify {
            Type = lib.mkForce "notify";
            # manager.py's unblock_stdout() calls os.forkpty() so the child sends READY=1/WATCHDOG=1
            # while the parent forwards SIGTERM and exit status cleanly.
            NotifyAccess = "all";
            RemainAfterExit = lib.mkForce false;
            WatchdogSec = "30s";
            TimeoutStartSec = "180s";
            TimeoutStopSec = lib.mkForce 15;
            KillMode = "mixed";
            Restart = "on-failure";
            RestartSec = 2;
            ExecStop = lib.mkForce [ "" ];
          };
        };
      })
    ];
    systemd.paths.ssh-param-watcher.wantedBy = [ "multi-user.target" ];

    # --- network and remote access (AGNOS: NetworkManager, avahi, ssh started by ssh-param-watcher)
    networking.networkmanager = {
      enable = lib.mkDefault true;
      package = lib.mkDefault npPkgs.networkmanager;
      wifi.scanRandMacAddress = false;
      # Store connection profiles directly on /data so they survive A/B slot swaps without
      # symlinking /etc/NetworkManager/system-connections (NixOS's tmpfiles rule follows keyfile.path).
      settings.keyfile.path = "/data/etc/NetworkManager/system-connections";
      # Never tear down an interface (or drop IPv6 link-local) when IPv4 DHCP has no lease.
      settings."connection-keep-link-up" = {
        "match-device" = "*";
        "ipv4.dhcp-timeout" = 2147483647;
        "ipv4.required-timeout" = 0;
        "ipv6.required-timeout" = 0;
      };
      # openpilot's modem.py owns cellular addressing in legacy ppp mode, while in ecm mode
      # NetworkManager handles DHCP/DNS/routing on Quectel's cdc_ether interface with low
      # route-metric (1000) so Wi-Fi (100) always wins and chrony bursts immediately on lease.
      # ConfigFS ECM/NCM gadget interfaces stay unmanaged; host USB tethering remains managed.
      settings."connection-cellular-ecm" = lib.mkIf ((cfg.cellularMode or "ppp") == "ecm") {
        "match-device" = "driver:cdc_ether";
        "ipv4.route-metric" = 1000;
        "ipv6.route-metric" = 1000;
      };
      unmanaged = [
        "interface-name:ppp*"
        "interface-name:wwan*"
        "interface-name:usb*"
        "except:driver:rndis_host"
        "except:driver:cdc_ncm"
      ]
      ++ lib.optional ((cfg.cellularMode or "ppp") == "ecm") "except:driver:cdc_ether";
      dispatcherScripts = lib.mkIf config.services.chrony.enable [
        {
          type = "basic";
          source = pkgs.writeShellScript "11-chrony-burst" ''
            case "$2" in
              up|dhcp4-change|dhcp6-change|connectivity-change)
                ${config.services.chrony.package}/bin/chronyc onoffline >/dev/null 2>&1 || true
                ${config.services.chrony.package}/bin/chronyc burst 4/4 >/dev/null 2>&1 || true
                ;;
            esac
          '';
        }
      ];
    };
    networking.firewall.enable = lib.mkDefault false;
    services.avahi = {
      enable = true;
      nssmdns4 = true;
      settings.publish = {
        disable-publishing = false;
        disable-user-service-publishing = false;
        publish-addresses = true;
      };
      # Replaces AGNOS's persistent avahi-ssh-publish.service daemon with static XML natively
      # served by avahi-daemon (%h expands to the active hostname).
      extraServiceFiles.comma-ssh = ''
        <?xml version="1.0" standalone='no'?>
        <!DOCTYPE service-group SYSTEM "avahi-service.dtd">
        <service-group>
          <name replace-wildcards="yes">comma SSH - ${cfg.device or "comma"} - [%h]</name>
          <service>
            <type>_ssh._tcp</type>
            <port>22</port>
            <txt-record>vendor=comma</txt-record>
            <txt-record>device=comma</txt-record>
            <txt-record>model=${cfg.device or "comma"}</txt-record>
            <txt-record>alias=comma ${cfg.device or "comma"}</txt-record>
          </service>
        </service-group>
      '';
    };
    # Fast parallel multi-operator NTP via chronyd: literal anycast IPs avoid DNS stalls on
    # cold boot, minsources 2 requires two independent operators to agree (matching
    # agnos-builder#788), makestep jumps stale RTCs immediately, and NM + ppp0 ip-up trigger
    # instant chronyc bursts without restarting the daemon.
    services.chrony = {
      enable = lib.mkDefault true;
      servers = lib.mkDefault [ ];
      initstepslew.enabled = lib.mkDefault false;
      makestep = {
        enable = lib.mkDefault true;
        threshold = lib.mkDefault 1.0;
        limit = lib.mkDefault 3;
      };
      enableRTCTrimming = lib.mkDefault false;
      extraConfig = ''
        # Literal anycast IPs (no DNS stall on cold boot); `offline` preserves `iburst` until
        # NM dispatcher or /etc/ppp/ip-up runs `chronyc onoffline && chronyc burst 4/4`.
        server 216.239.35.0 iburst offline
        server 162.159.200.1 iburst offline
        server 129.134.26.123 iburst offline
        server 194.58.200.20 iburst offline
        pool 2.nixos.pool.ntp.org iburst offline maxsources 2
        # Native refclock SOCK feeds: u-blox GNSS (~1ms, onroad + cold-12V early boot) and
        # Quectel EG916Q cellular NITZ (low-priority indoor/no-data-plan fallback).
        refclock SOCK /run/chrony/gnss.sock refid GNSS precision 1e-3 poll 2
        refclock SOCK /run/chrony/nitz.sock refid NITZ precision 0.5 delay 2.0 poll 4
        minsources 1
        rtcsync
      '';
    };
    environment.etc."ppp/ip-up" =
      lib.mkIf (config.services.chrony.enable && (cfg.cellularMode or "ppp") == "ppp")
        {
          mode = "0755";
          text = ''
            #!${pkgs.runtimeShell}
            # pppd runs with nodefaultroute while modem.py installs `default dev ppp0` shortly after
            # ip-up; wait briefly in the background for the default route so chronyc onoffline does not
            # mark sources offline before the route appears.
            (
              for _ in $(${pkgs.coreutils}/bin/seq 1 25); do
                if ${pkgs.iproute2}/bin/ip route show default 2>/dev/null | ${pkgs.gnugrep}/bin/grep -q '^default '; then
                  ${config.services.chrony.package}/bin/chronyc onoffline >/dev/null 2>&1 || true
                  ${config.services.chrony.package}/bin/chronyc burst 4/4 >/dev/null 2>&1 || true
                  exit 0
                fi
                ${pkgs.coreutils}/bin/sleep 0.2
              done
            ) >/dev/null 2>&1 &
          '';
        };
    services.resolved = {
      enable = true;
      # avahi-daemon owns UDP 5353 mDNS; leaving resolved's mDNS responder enabled causes
      # port 5353 collisions and self-conflicts (comma -> comma-2/3/4).
      settings.Resolve.MulticastDNS = "no";
    };
    services.openssh = {
      enable = true;
      startWhenNeeded = true;
      hostKeys = [
        {
          type = "rsa";
          bits = 4096;
          path = "/data/etc/ssh/ssh_host_rsa_key";
        }
        {
          type = "ecdsa";
          path = "/data/etc/ssh/ssh_host_ecdsa_key";
        }
        {
          type = "ed25519";
          path = "/data/etc/ssh/ssh_host_ed25519_key";
        }
      ];
      authorizedKeysFiles = [
        "/data/params/d/GithubSshKeys"
        "/tmp/authorized_keys"
      ];
      settings = {
        PermitRootLogin = "no";
        PasswordAuthentication = false;
        StrictModes = false;
        ClientAliveInterval = 10;
        ClientAliveCountMax = 3;
      };
    };

    # Dynamic zero-fork PS1 showing active NixOS spec and CPU powersave / core-offline state.
    programs.bash.promptInit = lib.mkForce ''
      __nixpilot_ps1() {
        local rc=$?
        local spec="base" line online="?" offline="" gov="" pmode pcolor prompt_color
        if [ -r /run/current-system/nixpilot-meta ]; then
          while IFS= read -r line; do
            case "$line" in
              profile=*) spec="''${line#profile=}"; break ;;
            esac
          done < /run/current-system/nixpilot-meta
        fi
        [ -r /sys/devices/system/cpu/online ] && IFS= read -r online < /sys/devices/system/cpu/online
        [ -r /sys/devices/system/cpu/offline ] && IFS= read -r offline < /sys/devices/system/cpu/offline
        [ -r /sys/devices/system/cpu/cpufreq/policy0/scaling_governor ] && IFS= read -r gov < /sys/devices/system/cpu/cpufreq/policy0/scaling_governor

        if [ -n "$offline" ]; then
          pmode="psave:on($online)"
          pcolor="1;33m"
        elif [ -e /run/nixpilot-powersave-disabled ] || [ -e /data/nixpilot/powersave-disabled ]; then
          pmode="psave:disabled($online)"
          pcolor="1;36m"
        elif [ "$gov" = "powersave" ] || [ "$gov" = "ondemand" ]; then
          pmode="psave:$gov($online)"
          pcolor="0;33m"
        else
          pmode="psave:off($online)"
          pcolor="0;32m"
        fi

        prompt_color="1;31m"
        ((UID)) && prompt_color="1;32m"
        if [ -n "''${INSIDE_EMACS:-}" ]; then
          PS1="\n\[\033[''${prompt_color}\][\u@\h\[\033[0m\] \[\033[1;35m\]''${spec}\[\033[0m\] \[\033[''${pcolor}\]''${pmode}\[\033[0m\] \[\033[''${prompt_color}\]\w]\\$\[\033[0m\] "
        else
          PS1="\n\[\033[''${prompt_color}\][\[\e]0;\u@\h [''${spec}]: \w\a\]\u@\h\[\033[0m\] \[\033[1;35m\]''${spec}\[\033[0m\] \[\033[''${pcolor}\]''${pmode}\[\033[0m\] \[\033[''${prompt_color}\]\w]\\$\[\033[0m\] "
        fi
        if [ "''${TERM:-}" = "xterm" ]; then
          PS1="\[\033]2;\h [''${spec}]:\u:\w\007\]$PS1"
        fi
        return $rc
      }

      if [ "''${TERM:-}" != "dumb" ] || [ -n "''${INSIDE_EMACS:-}" ]; then
        case ";''${PROMPT_COMMAND:-};" in
          *";__nixpilot_ps1;"*) ;;
          *) PROMPT_COMMAND="__nixpilot_ps1''${PROMPT_COMMAND:+;$PROMPT_COMMAND}" ;;
        esac
        __nixpilot_ps1
      fi
    '';

    environment.systemPackages =
      (with pkgs; [
        tmux
        tio
        util-linux
        gitMinimal
        rsync
        vim
        htop
        strace
        lsof
        usbutils
        iputils
        jq
      ])
      ++ [
        (pkgs.runCommand "xterm-rex-terminfo" { nativeBuildInputs = [ pkgs.buildPackages.ncurses ]; } ''
          mkdir -p "$out/share/terminfo"
          tic -x -o "$out/share/terminfo" ${./terminfo/xterm-rex.terminfo}
        '')
        cfg.openpilotPython
        nixpilotPython
      ];
    # Zero-space symlink to the active read-only openpilot store path (used by VM checks and flash.sh fallback).
    environment.etc."openpilot".source = cfg.openpilot;

    # Don't pin the 211 MiB nixpkgs source tree into /etc/nix/registry.json or legacy channels on device
    nix.registry = lib.mkForce { };
    nix.channel.enable = false;

    documentation.enable = false;
  };
}
