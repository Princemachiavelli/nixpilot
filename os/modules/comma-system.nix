# The comma system without the hardware: the comma user, limits, network and remote access, comma's userspace at
# its AGNOS paths. hardware.nix adds the device (kernel, boot, Qualcomm blobs, the hardware units).
# tests/sim-container uses this module alone in a container on the PC.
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

  # Ahead-of-time compiled ARM64 dcache_flush helper + sitecustomize import hook for tinygrad's
  # ops_qcom.KGSLIface.map(), avoiding shipping a ~1.45 GB runtime clang/LLVM toolchain just to
  # JIT-compile a 4-line `dc cvac` + `dsb sy` loop on every dmonitoringmodeld startup.
  qcomDcacheFlush = lib.optionalAttrs pkgs.stdenv.hostPlatform.isAarch64 {
    pkg = pkgs.stdenv.mkDerivation {
      name = "nixpilot-qcom-dcache-flush";
      strictDeps = true;
      dontUnpack = true;
      allowedReferences = [ ];
      buildPhase = ''
        cat > dcache_flush.c <<'EOF'
        #include <stdint.h>

        void dcache_flush(uint64_t buf, int n) {
          for (int i = 0; i < n; i++) {
            __asm__ volatile("dc cvac, %0" :: "r"(buf + (uint64_t)i * 64u) : "memory");
          }
          __asm__ volatile("dsb sy" ::: "memory");
        }
        EOF
        $CC -O2 -fPIC -shared -nostdlib -Wl,-soname,libdcache_flush.so dcache_flush.c -o libdcache_flush.so
      '';
      installPhase = ''
        mkdir -p $out
        cp libdcache_flush.so $out/libdcache_flush.so
        cat > $out/sitecustomize.py <<'EOF'
        import ctypes
        import importlib.abc
        import importlib.util
        import os
        import sys

        # Chain to nixpkgs's own sitecustomize.py first so NIX_PYTHONPATH/.pth handling stays intact.
        _here = os.path.dirname(os.path.abspath(__file__))
        for _p in list(sys.path):
          if os.path.abspath(_p) == _here:
            continue
          _cand = os.path.join(_p, "sitecustomize.py")
          if os.path.isfile(_cand):
            with open(_cand, "rb") as _f:
              exec(compile(_f.read(), _cand, "exec"), {"__file__": _cand, "__name__": "sitecustomize"})
            break

        _lib_path = os.path.join(_here, "libdcache_flush.so")
        if os.path.isfile(_lib_path):
          _dcache_fn = None

          def _aot_dcache_flush():
            global _dcache_fn
            if _dcache_fn is None:
              _lib = ctypes.CDLL(_lib_path)
              _fn = _lib.dcache_flush
              _fn.argtypes = [ctypes.c_uint64, ctypes.c_int]
              _fn.restype = None
              _dcache_fn = _fn
            return _dcache_fn

          class _OpsQcomLoader(importlib.abc.Loader):
            def __init__(self, inner):
              self._inner = inner

            def create_module(self, spec):
              return self._inner.create_module(spec)

            def exec_module(self, module):
              self._inner.exec_module(module)
              module.dcache_flush = _aot_dcache_flush

          class _OpsQcomFinder(importlib.abc.MetaPathFinder):
            _in_hook = False

            def find_spec(self, fullname, path, target=None):
              if fullname != "tinygrad.runtime.ops_qcom" or self._in_hook:
                return None
              self._in_hook = True
              try:
                spec = importlib.util.find_spec(fullname)
              finally:
                self._in_hook = False
              if spec is not None and spec.loader is not None:
                spec.loader = _OpsQcomLoader(spec.loader)
              return spec

          sys.meta_path.insert(0, _OpsQcomFinder())
        EOF
      '';
    };
  };

  # Fastfetch ASCII comma logo + system info config (glibc, systemd, panda FW, active vs inactive Nix specs)
  fastfetchLogo = pkgs.writeText "comma-logo.txt" ''
       ▄███████▄
     ▄███████████▄
    ███████████████
    ███████████████
    ███████████████
     ▀█████████████
       ▀▀▀▀███████
           ██████▀
          ██████▀
         █████▀
        ████▀
       ▀▀▀
  '';

  fastfetchSpecsCmd = pkgs.writeShellScript "nixpilot-fastfetch-specs" ''
    cur=$(sed -n 's/^profile=//p' /run/current-system/nixpilot-meta 2>/dev/null || echo "${cfg.profile or "base"}")
    slot=$(sed -n 's/.*androidboot\.slot_suffix=\(_[ab]\).*/\1/p' /proc/cmdline 2>/dev/null || echo "?")
    boot_target=$(readlink -f /sbin/init 2>/dev/null | sed 's|/init$||' || true)
    base=$(cat /etc/nixpilot-base-system 2>/dev/null || true)
    specs=("base")
    if [ -n "$base" ] && [ -d "$base/specialisation" ]; then
      for d in "$base/specialisation"/*; do
        [ -d "$d" ] && specs+=("$(basename "$d")")
      done
    fi
    out=""
    for s in "''${specs[@]}"; do
      target="$base"
      [ "$s" != "base" ] && target="$base/specialisation/$s"
      tag=""
      [ "$target" = "$boot_target" ] && tag=" [boot]"
      if [ "$s" = "$cur" ]; then
        item="\033[1;32m*''${s}''${tag}\033[0m"
      else
        item="\033[2m''${s}''${tag}\033[0m"
      fi
      out="''${out:+''${out}  }''${item}"
    done
    printf '%b (slot %s)\n' "$out" "$slot"
  '';

  fastfetchPandaCmd = pkgs.writeShellScript "nixpilot-fastfetch-panda" ''
    ver=$(cat "${cfg.openpilot}/panda/board/obj/version" 2>/dev/null | tr -d '\n' || echo "unknown")
    printf '%s\n' "$ver"
  '';

  fastfetchOpenpilotCmd = pkgs.writeShellScript "nixpilot-fastfetch-openpilot" ''
    chan=$(${pkgs.jq}/bin/jq -r '.channel // "?"' "${cfg.openpilot}/build.json" 2>/dev/null || echo "${cfg.profile or "base"}")
    rev=$(${pkgs.jq}/bin/jq -r '.openpilot.git_commit // "?" | .[0:8]' "${cfg.openpilot}/build.json" 2>/dev/null || echo "?")
    cam=$(sed -n 's/^camera=//p' /run/current-system/nixpilot-meta 2>/dev/null || echo "${cfg.camera or "none"}")
    printf '%s (%s, cam=%s)\n' "$chan" "$rev" "$cam"
  '';

  fastfetchNetCmd = pkgs.writeShellScript "nixpilot-fastfetch-net" ''
    parts=()
    wlan=$(${pkgs.iproute2}/bin/ip -4 -o addr show wlan0 2>/dev/null | ${pkgs.gawk}/bin/awk '{split($4,a,"/"); print a[1]}' | head -n1 || true)
    [ -n "$wlan" ] && parts+=("wifi:$wlan")
    ts=$(${pkgs.iproute2}/bin/ip -4 -o addr show tailscale0 2>/dev/null | ${pkgs.gawk}/bin/awk '{split($4,a,"/"); print a[1]}' | head -n1 || true)
    [ -n "$ts" ] && parts+=("ts:$ts")
    if [ -r /dev/shm/modem ]; then
      mstate=$(${pkgs.jq}/bin/jq -r '.state // empty' /dev/shm/modem 2>/dev/null || true)
      mop=$(${pkgs.jq}/bin/jq -r '.operator // empty' /dev/shm/modem 2>/dev/null || true)
      msig=$(${pkgs.jq}/bin/jq -r '.signal_strength // 0' /dev/shm/modem 2>/dev/null || true)
      [ "$mstate" = "CONNECTED" ] && parts+=("lte:''${mop:-ok}(sig=''${msig})")
    fi
    if [ "''${#parts[@]}" -eq 0 ]; then
      echo "offline"
    else
      (IFS=", "; echo "''${parts[*]}")
    fi
  '';

  fastfetchDeviceCmd = pkgs.writeShellScript "nixpilot-fastfetch-device" ''
    ver=$(cat /VERSION 2>/dev/null | tr -d '\n' || echo "sim")
    dev=$(sed -n 's/^device=//p' /run/current-system/nixpilot-meta 2>/dev/null || echo "${cfg.device or "sim"}")
    printf 'comma four (%s) / %s\n' "$dev" "$ver"
  '';

  fastfetchConfig = pkgs.writeText "fastfetch-config.jsonc" (
    builtins.toJSON {
      logo = {
        type = "file";
        source = "${fastfetchLogo}";
        color = {
          "1" = "green";
        };
        padding = {
          top = 1;
          left = 2;
          right = 3;
        };
      };
      display = {
        separator = "  ";
        color = {
          keys = "green";
          title = "bold_green";
        };
      };
      modules = [
        "title"
        "separator"
        {
          type = "os";
          key = "OS";
        }
        {
          type = "command";
          key = "Device";
          text = "${fastfetchDeviceCmd}";
        }
        {
          type = "kernel";
          key = "Kernel";
        }
        {
          type = "command";
          key = "Nix Specs";
          text = "${fastfetchSpecsCmd}";
        }
        {
          type = "command";
          key = "Openpilot";
          text = "${fastfetchOpenpilotCmd}";
        }
        {
          type = "command";
          key = "Panda FW";
          text = "${fastfetchPandaCmd}";
        }
        {
          type = "custom";
          key = "systemd";
          format = "${config.systemd.package.version}";
        }
        {
          type = "custom";
          key = "glibc";
          format = "${pkgs.stdenv.cc.libc.version}";
        }
        {
          type = "custom";
          key = "Python";
          format = "${cfg.python.version or cfg.python.python.version}";
        }
        {
          type = "command";
          key = "Network";
          text = "${fastfetchNetCmd}";
        }
        {
          type = "uptime";
          key = "Uptime";
        }
        {
          type = "cpu";
          key = "CPU";
          temp = true;
        }
        {
          type = "memory";
          key = "Memory";
        }
        {
          type = "disk";
          key = "Disk (/)";
          folders = "/";
        }
        "break"
        "colors"
      ];
    }
  );

  fastfetchWrapped = pkgs.writeShellScriptBin "fastfetch" ''
    for arg in "$@"; do
      case "$arg" in
        -c|--config|--config=*|--gen-config*|--list-*|-h|--help|-v|--version)
          exec ${pkgs.fastfetch-headless}/bin/fastfetch "$@"
          ;;
      esac
    done
    exec ${pkgs.fastfetch-headless}/bin/fastfetch -c /etc/fastfetch/config.jsonc "$@"
  '';

  # Import Wi-Fi client profiles saved by Ubuntu netplan on stock AGNOS (/data/etc/netplan/*.yaml)
  # into /data/etc/NetworkManager/system-connections so Wi-Fi connects automatically on first NixOS boot.
  migrateNetplanWifi = pkgs.writeScript "migrate-netplan-wifi" ''
    #!${cfg.python}/bin/python3
    import os
    import pathlib
    import re
    import uuid

    netplan_dir = pathlib.Path("/data/etc/netplan")
    nm_dir = pathlib.Path("/data/etc/NetworkManager/system-connections")
    if not netplan_dir.is_dir():
      raise SystemExit(0)
    nm_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(nm_dir, 0o700)

    existing_uuids = set()
    for p in nm_dir.glob("*.nmconnection"):
      try:
        m = re.search(r"^uuid=(.+)$", p.read_text(), re.MULTILINE)
        if m:
          existing_uuids.add(m.group(1).strip())
      except OSError:
        pass

    def unquote(v: str) -> str:
      v = v.strip()
      if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
        return v[1:-1]
      return v

    for yf in sorted(netplan_dir.glob("*.yaml")):
      try:
        lines = yf.read_text().splitlines()
      except OSError:
        continue
      # Parse simple 90-NM-*.yaml Wi-Fi profiles (access-points -> "<ssid>" -> auth/mode/networkmanager)
      in_ap = False
      ap_indent = None
      ssid = None
      mode = "infrastructure"
      key_mgmt = None
      psk = None
      conn_uuid = None
      conn_name = None
      for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
          continue
        indent = len(line) - len(line.lstrip())
        s = line.strip()
        if s == "access-points:":
          in_ap = True
          ap_indent = indent
          continue
        if in_ap and indent <= ap_indent:
          in_ap = False
        if in_ap and ssid is None and indent > ap_indent and s.endswith(":"):
          ssid = unquote(s[:-1])
          continue
        if ":" in s:
          k, v = s.split(":", 1)
          k, v = k.strip(), unquote(v)
          if k == "mode" and in_ap:
            mode = v
          elif k == "key-management" and in_ap:
            key_mgmt = v
          elif k == "password" and in_ap:
            psk = v
          elif k == "uuid" and conn_uuid is None:
            conn_uuid = v
          elif k == "name" and conn_name is None and v != "wlan0":
            conn_name = v
      if not ssid or mode == "ap":
        continue
      conn_uuid = conn_uuid or str(uuid.uuid5(uuid.NAMESPACE_DNS, f"nixpilot-wifi-{ssid}"))
      if conn_uuid in existing_uuids:
        continue
      conn_name = conn_name or f"openpilot connection {ssid}"
      out = nm_dir / f"netplan-{conn_uuid}.nmconnection"
      sec = ""
      if key_mgmt == "psk" and psk:
        sec = f"\n[wifi-security]\nauth-alg=open\nkey-mgmt=wpa-psk\npsk={psk}\n"
      content = (
        f"[connection]\n"
        f"id={conn_name}\n"
        f"uuid={conn_uuid}\n"
        f"type=wifi\n"
        f"interface-name=wlan0\n"
        f"autoconnect=true\n"
        f"autoconnect-retries=0\n"
        f"\n[wifi]\n"
        f"mode=infrastructure\n"
        f"ssid={ssid}\n"
        f"{sec}"
        f"\n[ipv4]\n"
        f"method=auto\n"
        f"\n[ipv6]\n"
        f"addr-gen-mode=default\n"
        f"method=auto\n"
      )
      out.write_text(content)
      os.chmod(out, 0o600)
  '';

  openpilotPythonPath = "${lib.optionalString pkgs.stdenv.hostPlatform.isAarch64 "${qcomDcacheFlush.pkg}:"}${cfg.openpilot}:${cfg.openpilot}/msgq_repo:${cfg.openpilot}/opendbc_repo:${cfg.openpilot}/rednose_repo:${cfg.openpilot}/teleoprtc_repo:${cfg.openpilot}/tinygrad_repo";

  nixpilotPython = pkgs.writeShellScriptBin "nixpilot-python" ''
    export PATH="${cfg.python}/bin:$PATH"
    export PYTHONDONTWRITEBYTECODE=1
    export PYTHONPATH="${openpilotPythonPath}''${PYTHONPATH:+:$PYTHONPATH}"
    exec "${cfg.python}/bin/python3" "$@"
  '';

  # Direct-from-/nix/store openpilot launcher for Native NixOS: keeps /data/openpilot completely untouched
  # for the stock AGNOS fallback slot, skips AGNOS/git OTA updates, and marks the A/B boot slot successful
  # only after /data, magic.service, and the Nix openpilot tree are ready.
  nixpilotLaunch = pkgs.writeShellScript "nixpilot-launch" ''
    source /etc/profile || true

    echo "nixpilot: waiting for magic (/tmp/drmfd.sock)"
    for _ in $(seq 1 2000); do
      [ -S /tmp/drmfd.sock ] && break
      sleep 0.01
    done
    if [ -S /tmp/drmfd.sock ]; then
      echo "nixpilot: magic ready after ''${SECONDS}s"
    else
      echo "nixpilot: timed out waiting for magic after ''${SECONDS}s"
    fi

    if ! mountpoint -q /data; then
      echo "nixpilot: /data not mounted, refusing to start openpilot" >&2
      while true; do sleep 5; done
    fi

    sudo rm -f /data/etc/NetworkManager/system-connections/*.nmmeta || true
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

    if [ -r /data/nixpilot/mapbox-token ]; then
      mb_token=$(sed -n '1s/^MAPBOX_TOKEN=//; 1p' /data/nixpilot/mapbox-token | tr -d '[:space:]')
      if [ -n "$mb_token" ]; then
        export MAPBOX_TOKEN="$mb_token"
      fi
    fi

    DIR=${cfg.openpilot}
    if [ -f "$DIR/launch_env.sh" ]; then
      source "$DIR/launch_env.sh"
    fi

    export PATH="${cfg.python}/bin:$PATH"
    export PYTHONDONTWRITEBYTECODE=1
    export PYTHONPATH="${openpilotPythonPath}"
    ${lib.concatStrings (
      lib.mapAttrsToList (k: v: "export ${k}=${lib.escapeShellArg v}\n") (tinygradEnv // cfg.extraEnv)
    )}

    ln -sfn "$DIR" /data/pythonpath

    # Mark the active A/B slot successful (and confirm any NixOS cross-kernel boot trial) only once
    # both openpilot is launching AND a default network route is up (so a broken Wi-Fi/network config
    # never locks out rollback).
    (
      for _ in $(seq 1 90); do
        if ip route 2>/dev/null | grep -q '^default '; then
          if [ -x /run/current-system/sw/bin/nixpilot-bootctl ]; then
            sudo /run/current-system/sw/bin/nixpilot-bootctl confirm || true
          else
            sudo /run/current-system/sw/bin/abctl --set_success || true
          fi
          break
        fi
        sleep 2
      done
    ) >/dev/null 2>&1 &

    tmux capture-pane -pq -S-1000 > /tmp/launch_log 2>/dev/null || true

    cd "$DIR/openpilot/system/manager"
    exec "${cfg.python}/bin/python3" ./manager.py
  '';
in
{
  options.nixpilot = {
    commaUserspace = lib.mkOption {
      type = lib.types.package;
      description = "comma's scripts and units";
    };
    python = lib.mkOption {
      type = lib.types.package;
      description = "Python for openpilot, at /usr/local/venv";
    };
    openpilot = lib.mkOption {
      type = lib.types.package;
      description = "openpilot built for this system";
    };
    launchFromStore = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Launch openpilot directly from cfg.openpilot in /nix/store instead of /data/continue.sh, leaving /data/openpilot untouched for the stock AGNOS fallback slot";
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
    extraEnv = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = "Extra environment variables exported by the openpilot launcher (e.g. CAMSS_MODE)";
    };
    # agnos-builder userspace/services.sh: enabled comma units -> target. hardware.nix adds the units that need
    # the device.
    units = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = "comma units to enable: unit name -> target";
    };
    subarulink.enable = lib.mkEnableOption "MySubaru STARLINK CLI client (subarulink)";
  };

  config = {
    networking.hostName = lib.mkDefault "comma";

    # --- paths that comma's scripts and openpilot use. Activation runs before systemd, so they exist
    # before the first unit.
    system.activationScripts.agnos = lib.stringAfter [ "users" ] ''
      mkdir -p /usr/local /data /persist /cache /config /firmware /dsp /system /rwtmp /etc/NetworkManager
      ln -sfn ${cfg.commaUserspace}/comma /usr/comma
      ln -sfn ${cfg.python} /usr/local/venv
      [ -L /etc/NetworkManager/system-connections ] || rm -rf /etc/NetworkManager/system-connections
      ln -sfn /data/etc/NetworkManager/system-connections /etc/NetworkManager/system-connections
    '';

    systemd.tmpfiles.rules = [
      "d /var/tmp/xdg 0700 comma comma -"
      "d /var/log/journal 0755 root systemd-journal -"
    ];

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
        "networkmanager"
      ];
      initialPassword = "comma";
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
      avahi-ssh-publish = "multi-user.target";
    };
    systemd.packages = [ cfg.commaUserspace ];
    systemd.services = lib.mkMerge [
      (lib.mapAttrs (_: target: { wantedBy = [ target ]; }) cfg.units)
      {
        # set_ssh.sh starts sshd when the SshEnabled param is set; order after boot.service so /data is mounted
        sshd = {
          aliases = [ "ssh.service" ];
          after = [ "boot.service" ];
          wantedBy = lib.mkForce [ ];
        };
        ssh-param-watcher = {
          after = [
            "boot.service"
            "network.target"
          ];
        };
        avahi-ssh-publish = {
          after = [ "avahi-daemon.service" ];
          path = [
            pkgs.coreutils
            pkgs.gnused
            pkgs.gawk
            pkgs.gnugrep
            pkgs.jq
            pkgs.avahi
          ];
        };
        NetworkManager = {
          after = [ "boot.service" ];
          # Reload in-place via D-Bus instead of stopping NetworkManager on live NixOS switches so Wi-Fi/SSH never drops
          reloadIfChanged = true;
          stopIfChanged = false;
          serviceConfig = {
            ExecStartPre = [ "-${migrateNetplanWifi}" ];
            # Linux 4.9 compatibility (matching stock AGNOS NetworkManager.service)
            PrivateTmp = lib.mkForce false;
            ProtectClock = lib.mkForce false;
            ProtectControlGroups = lib.mkForce false;
            ProtectKernelLogs = lib.mkForce false;
            RestrictRealtime = lib.mkForce false;
            RestrictSUIDSGID = lib.mkForce false;
          };
        };
        # NixOS's default wpa_supplicant.service enables Linux 5.x sandboxing (ProtectProc=invisible,
        # IPAddressDeny=any, RootDirectory) which fails on the AGNOS 4.9 kernel; match stock AGNOS.
        wpa_supplicant = lib.mkForce {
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
        };
        nixpilot-remote-log = {
          description = "Stream systemd journal live over UDP when /data/nixpilot-remote-log (<host>:<port>) exists";
          after = [
            "boot.service"
            "network.target"
          ];
          wantedBy = [ "multi-user.target" ];
          unitConfig.ConditionPathExists = "/data/nixpilot-remote-log";
          serviceConfig = {
            Restart = "always";
            RestartSec = 3;
            ExecStart = pkgs.writeScript "nixpilot-remote-log" ''
              #!${cfg.python}/bin/python3
              import pathlib, socket, subprocess, sys
              target = pathlib.Path("/data/nixpilot-remote-log").read_text().strip()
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
          };
        };
      }
      (lib.mkIf cfg.launchFromStore {
        comma.serviceConfig.ExecStart = lib.mkForce [
          ""
          "${pkgs.tmux}/bin/tmux new-session -s comma -d ${nixpilotLaunch}"
        ];
      })
    ];
    systemd.paths.ssh-param-watcher.wantedBy = [ "multi-user.target" ];

    # --- network and remote access (AGNOS: NetworkManager, avahi, ssh started by ssh-param-watcher)
    networking.networkmanager = {
      enable = lib.mkDefault true;
      wifi.scanRandMacAddress = false;
      # Never tear down an interface (or drop IPv6 link-local) when IPv4 DHCP has no lease.
      settings."connection-keep-link-up" = {
        "match-device" = "*";
        "ipv4.dhcp-timeout" = 2147483647;
        "ipv4.required-timeout" = 0;
        "ipv6.required-timeout" = 0;
      };
      # openpilot's modem.py owns cellular addressing, routes and DNS (including Quectel usb0)
      unmanaged = [
        "interface-name:ppp*"
        "interface-name:wwan*"
        "interface-name:usb*"
      ];
    };
    networking.firewall.enable = false;
    services.avahi = {
      enable = true;
      settings.publish = {
        disable-publishing = false;
        disable-user-service-publishing = false;
        publish-addresses = true;
      };
    };
    services.timesyncd.enable = lib.mkDefault true;
    services.resolved.enable = true;
    services.openssh = {
      enable = true;
      startWhenNeeded = false;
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

    environment.etc."fastfetch/config.jsonc".source = fastfetchConfig;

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
        cfg.python
        nixpilotPython
        fastfetchWrapped
      ]
      ++ lib.optional cfg.subarulink.enable pkgs.subarulink;
    # openpilot built by Nix. AGNOS installs openpilot to /data/openpilot at setup; the Nix tree is here for
    # the size comparison and for a later deploy that uses it directly.
    environment.etc."openpilot".source = cfg.openpilot;

    # Don't pin the 211 MiB nixpkgs source tree into /etc/nix/registry.json or legacy channels on device
    nix.registry = lib.mkForce { };
    nix.channel.enable = false;

    documentation.enable = false;
  };
}
