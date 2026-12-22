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
    case "$dev" in
      mici) label="comma four" ;;
      tizi) label="comma 3X" ;;
      *) label="comma device" ;;
    esac
    printf '%s (%s) / %s\n' "$label" "$dev" "$ver"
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

  openpilotPythonPath = "${lib.optionalString pkgs.stdenv.hostPlatform.isAarch64 "${qcomDcacheFlush.pkg}:"}${cfg.openpilot}:${cfg.openpilot}/jetlink_repo:${cfg.openpilot}/msgq_repo:${cfg.openpilot}/opendbc_repo:${cfg.openpilot}/rednose_repo:${cfg.openpilot}/teleoprtc_repo:${cfg.openpilot}/tinygrad_repo";

  nixpilotPython = pkgs.writeShellScriptBin "nixpilot-python" ''
    export PATH="${cfg.python}/bin:$PATH"
    export PYTHONDONTWRITEBYTECODE=1
    export PYTHONPATH="${openpilotPythonPath}''${PYTHONPATH:+:$PYTHONPATH}"
    exec "${cfg.python}/bin/python3" "$@"
  '';

  # Toggle CPU core offlining (big cluster cpu4-7) & cpufreq powersave on comma devices.
  # When disabled, creates /run/nixpilot-powersave-disabled (and optionally persists under /data)
  # and a udev-triggered systemd oneshot blocks hardwared from re-offlining cores while parked.
  nixpilotPowersave = pkgs.writeShellScriptBin "nixpilot-powersave" ''
    set -euo pipefail
    export PATH="${pkgs.coreutils}/bin:${pkgs.gnused}/bin:${pkgs.gawk}/bin:/run/wrappers/bin:/run/current-system/sw/bin''${PATH:+:$PATH}"

    RUN_FLAG="/run/nixpilot-powersave-disabled"
    PERSIST_FLAG="/data/nixpilot/powersave-disabled"

    usage() {
      cat <<'EOF'
    Usage: nixpilot-powersave <command> [options]

    Commands:
      status                Show active spec, CPU online/offline state, governors, and override lock (default)
      disable [--persist]   Keep all CPU cores (0-7) online & block offroad powersave (--persist survives reboot)
      off [--persist]       Alias for disable
      enable [--force]      Re-enable powersave/core offlining and enter powersave now (refuses while onroad unless --force)
      on [--force]          Alias for enable
      auto                  Remove disable lock and sync state to current onroad/screen state (hardwared manages normally)
      -h, --help            Show this help
    EOF
    }

    write_if_exists() {
      local val="$1" path="$2"
      if [ -w "$path" ]; then
        printf '%s' "$val" > "$path" 2>/dev/null || true
      fi
    }

    apply_perf() {
      local i pol avail gov
      for i in 4 5 6 7; do
        write_if_exists "1" "/sys/devices/system/cpu/cpu''${i}/online"
      done
      for pol in 0 4; do
        local pdir="/sys/devices/system/cpu/cpufreq/policy''${pol}"
        [ -d "$pdir" ] || continue
        avail=$(cat "$pdir/scaling_available_governors" 2>/dev/null || true)
        gov="schedutil"
        case " $avail " in
          *" schedutil "*) gov="schedutil" ;;
          *" performance "*) gov="performance" ;;
          *) gov=$(printf '%s' "$avail" | ${pkgs.gawk}/bin/awk '{print $1}') ;;
        esac
        [ -n "$gov" ] && write_if_exists "$gov" "$pdir/scaling_governor"
        if [ "$gov" = "schedutil" ]; then
          write_if_exists "500" "$pdir/schedutil/rate_limit_us"
        fi
        write_if_exists "1689600" "$pdir/scaling_max_freq"
      done
      if [ -w /sys/class/devfreq/5000000.gpu/governor ]; then
        write_if_exists "simple_ondemand" /sys/class/devfreq/5000000.gpu/governor
      fi
    }

    apply_powersave() {
      local i avail gov
      for i in 4 5 6 7; do
        write_if_exists "0" "/sys/devices/system/cpu/cpu''${i}/online"
      done
      local pdir="/sys/devices/system/cpu/cpufreq/policy0"
      if [ -d "$pdir" ]; then
        avail=$(cat "$pdir/scaling_available_governors" 2>/dev/null || true)
        case " $avail " in
          *" ondemand "*) gov="ondemand" ;;
          *" powersave "*) gov="powersave" ;;
          *" schedutil "*) gov="schedutil" ;;
          *) gov=$(printf '%s' "$avail" | ${pkgs.gawk}/bin/awk '{print $1}') ;;
        esac
        [ -n "$gov" ] && write_if_exists "$gov" "$pdir/scaling_governor"
      fi
    }

    show_status() {
      local spec online offline gov0 gov4 max0 max4 gpu_gov mode
      spec=$(sed -n 's/^profile=//p' /run/current-system/nixpilot-meta 2>/dev/null || echo "base")
      online=$(cat /sys/devices/system/cpu/online 2>/dev/null || echo "?")
      offline=$(cat /sys/devices/system/cpu/offline 2>/dev/null || true)
      gov0=$(cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor 2>/dev/null || echo "n/a")
      gov4=$(cat /sys/devices/system/cpu/cpufreq/policy4/scaling_governor 2>/dev/null || echo "offline")
      max0=$(cat /sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq 2>/dev/null || echo "n/a")
      max4=$(cat /sys/devices/system/cpu/cpufreq/policy4/scaling_max_freq 2>/dev/null || echo "offline")
      gpu_gov=$(cat /sys/class/devfreq/5000000.gpu/governor 2>/dev/null || echo "n/a")

      if [ -n "$offline" ]; then
        mode="powersave-active (cores ''${offline} offline)"
      elif [ -e "$PERSIST_FLAG" ]; then
        mode="disabled (persistent lock)"
      elif [ -e "$RUN_FLAG" ]; then
        mode="disabled (session lock)"
      else
        mode="auto (full cores online)"
      fi

      printf 'spec:      %s\n' "$spec"
      printf 'powersave: %s\n' "$mode"
      printf 'cpus:      online=%s offline=%s\n' "$online" "''${offline:-none}"
      printf 'policy0:   gov=%s max_freq=%s\n' "$gov0" "$max0"
      printf 'policy4:   gov=%s max_freq=%s\n' "$gov4" "$max4"
      printf 'gpu:       gov=%s\n' "$gpu_gov"
    }

    require_root() {
      if [ "$(id -u)" -ne 0 ]; then
        exec sudo "$0" "$@"
      fi
    }

    cmd="''${1:-status}"
    shift || true

    case "$cmd" in
      -h|--help|help)
        usage
        ;;
      status)
        show_status
        ;;
      disable|off)
        require_root "$cmd" "$@"
        persist=0
        for arg in "$@"; do
          case "$arg" in
            --persist|-p) persist=1 ;;
            *) echo "error: unknown option '$arg'" >&2; usage >&2; exit 2 ;;
          esac
        done
        touch "$RUN_FLAG"
        if [ "$persist" -eq 1 ]; then
          mkdir -p /data/nixpilot
          touch "$PERSIST_FLAG"
        fi
        apply_perf
        show_status
        ;;
      enable|on)
        require_root "$cmd" "$@"
        force=0
        for arg in "$@"; do
          case "$arg" in
            --force|-f) force=1 ;;
            *) echo "error: unknown option '$arg'" >&2; usage >&2; exit 2 ;;
          esac
        done
        rm -f "$RUN_FLAG" "$PERSIST_FLAG"
        if [ "$force" -eq 0 ] && [ -r /data/params/d/IsOnroad ] && [ "$(cat /data/params/d/IsOnroad 2>/dev/null || true)" = "1" ]; then
          echo "nixpilot-powersave: lock removed, but vehicle is onroad — not offlining CPU cores (pass --force to override)" >&2
        else
          apply_powersave
        fi
        show_status
        ;;
      auto)
        require_root "$cmd" "$@"
        rm -f "$RUN_FLAG" "$PERSIST_FLAG"
        onroad=$(cat /data/params/d/IsOnroad 2>/dev/null || echo "0")
        bright=$(cat /sys/class/backlight/*/brightness 2>/dev/null | head -n 1 || echo "1")
        if [ "$onroad" != "1" ] && [ "''${bright:-1}" = "0" ]; then
          apply_powersave
        else
          apply_perf
        fi
        show_status
        ;;
      _enforce)
        # Internal udev/systemd hook: coalesce core offline burst from hardwared, then restore perf state
        [ -e "$RUN_FLAG" ] || [ -e "$PERSIST_FLAG" ] || exit 0
        sleep 0.25
        [ -e "$RUN_FLAG" ] || [ -e "$PERSIST_FLAG" ] || exit 0
        apply_perf
        ;;
      *)
        echo "error: unknown command '$cmd'" >&2
        usage >&2
        exit 2
        ;;
    esac
  '';

  # Software RTC offset for Qualcomm PM8998's read-only rtc-pm8xxx (/dev/rtc0, write_EE=1/TZ).
  # PM8998's raw counter ticks continuously while on car 12V power; saving (rtc0_epoch, unix_time)
  # once chronyd locks lets early boot restore wall time to ~1s accuracy even without Wi-Fi/LTE.
  nixpilotRtcOffset = pkgs.writeShellScript "nixpilot-rtc-offset" ''
    set -euo pipefail
    RTC_EPOCH="/sys/class/rtc/rtc0/since_epoch"
    STATE="/data/nixpilot/rtc-offset"
    MIN_VALID=1767225600 # 2026-01-01 UTC

    case "''${1:-}" in
      restore)
        [ -r "$RTC_EPOCH" ] && [ -r "$STATE" ] || exit 0
        rtc_now=$(cat "$RTC_EPOCH" 2>/dev/null || echo "")
        read -r rtc_saved wall_saved < "$STATE" 2>/dev/null || exit 0
        [[ "$rtc_now" =~ ^[0-9]+$ && "$rtc_saved" =~ ^[0-9]+$ && "$wall_saved" =~ ^[0-9]+$ ]] || exit 0
        [ "$wall_saved" -ge "$MIN_VALID" ] || exit 0
        now=$(date +%s)
        if [ "$rtc_now" -ge "$rtc_saved" ] && [ $((rtc_now - rtc_saved)) -lt 31536000 ]; then
          delta=$((rtc_now - rtc_saved))
          target=$((wall_saved + delta))
          if [ $((target - now)) -gt 1 ] || [ $((now - target)) -gt 1 ]; then
            date -u -s "@$target" >/dev/null
            echo "nixpilot-rtc: restored wall clock from PM8998 rtc0 (+''${delta}s since save -> $(date -u -Is))"
          fi
        elif [ "$wall_saved" -gt "$now" ]; then
          date -u -s "@$wall_saved" >/dev/null
          echo "nixpilot-rtc: rtc0 reset (power loss); advanced clock floor to $(date -u -Is)"
        fi
        ;;
      save)
        [ -r "$RTC_EPOCH" ] && [ -d /data ] || exit 0
        # Only persist once chronyd is actually synchronized (Leap status: Normal, non-zero Ref time)
        if ! ${config.services.chrony.package}/bin/chronyc tracking 2>/dev/null | ${pkgs.gnugrep}/bin/grep -q '^Leap status.*: Normal$'; then
          exit 0
        fi
        now=$(date +%s)
        [ "$now" -ge "$MIN_VALID" ] || exit 0
        rtc_now=$(cat "$RTC_EPOCH" 2>/dev/null || echo "")
        [[ "$rtc_now" =~ ^[0-9]+$ ]] || exit 0
        mkdir -p /data/nixpilot
        printf '%s %s\n' "$rtc_now" "$now" > "$STATE.tmp"
        sync "$STATE.tmp" 2>/dev/null || true
        mv -f "$STATE.tmp" "$STATE"
        if [ -d /var/lib/systemd/timesync ]; then
          touch /var/lib/systemd/timesync/clock 2>/dev/null || true
        fi
        ;;
      *)
        echo "usage: nixpilot-rtc-offset restore|save" >&2
        exit 2
        ;;
    esac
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
    ${lib.optionalString (cfg.mapboxTokenFile != null) ''
      if [ -r ${lib.escapeShellArg cfg.mapboxTokenFile} ]; then
        mb_token=$(sed -n '1s/^MAPBOX_TOKEN=//; 1p' ${lib.escapeShellArg cfg.mapboxTokenFile} | tr -d '[:space:]')
        if [ -n "$mb_token" ]; then
          export MAPBOX_TOKEN="$mb_token"
        fi
      fi
    ''}

    DIR=${cfg.openpilot}
    if { [ -e /dev/kgsl-3d0 ] || [ -e /dev/dri/renderD128 ]; } && \
       [ ! -f "$DIR/openpilot/starpilot/models/catalog.py" ] && \
       [ ! -f "$DIR/openpilot/selfdrive/modeld/models/driving_tinygrad.pkl" ]; then
      echo "nixpilot: WARNING: $DIR does not include pre-compiled QCOM models (driving_tinygrad.pkl); modeld will fail on device hardware. Use *-with-models-* for on-device Native NixOS builds." >&2
    fi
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
    # agnos-builder userspace/services.sh: enabled comma units -> target. hardware.nix adds the units that need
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
      description = "Optional custom PNG splash image replacing stock AGNOS /usr/comma/bg.png.";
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

    # --- paths that comma's scripts and openpilot use. Activation runs before systemd, so they exist
    # before the first unit.
    system.activationScripts.agnos = lib.stringAfter [ "users" ] ''
      mkdir -p /usr/local /data /persist /cache /config /firmware /dsp /system /rwtmp /etc/NetworkManager
      ln -sfn ${cfg.commaUserspace}/comma /usr/comma
      ln -sfn ${cfg.python} /usr/local/venv
      # Remove legacy symlink now that NetworkManager uses keyfile.path=/data/etc/NetworkManager/system-connections directly
      [ -L /etc/NetworkManager/system-connections ] && rm -f /etc/NetworkManager/system-connections || true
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
      avahi-ssh-publish = "multi-user.target";
    };
    systemd.packages = [ cfg.commaUserspace ];
    systemd.services = lib.mkMerge [
      (lib.mapAttrs (_: target: { wantedBy = [ target ]; }) cfg.units)
      {
        # openpilot's hardwared + magic.py own display brightness; systemd-backlight@ stalls
        # sysinit.target for ~5s waiting for DSI panel probe only to be overwritten immediately.
        "systemd-backlight@".enable = false;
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
        chronyd = lib.mkIf config.services.chrony.enable {
          serviceConfig = {
            # If a default route already exists when chronyd starts (e.g. live switch), bring
            # `offline`-marked sources online immediately; otherwise keep them offline until
            # NM dispatcher or /etc/ppp/ip-up triggers `chronyc onoffline && chronyc burst 4/4`.
            ExecStartPost = [ "-${config.services.chrony.package}/bin/chronyc onoffline" ];
          }
          // lib.optionalAttrs ((config.nixpilot.kernel or "agnos") == "agnos") {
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
        nixpilot-powersave-boot = {
          description = "Restore persistent nixpilot-powersave disable lock on boot";
          after = [ "boot.service" ];
          wantedBy = [ "multi-user.target" ];
          unitConfig.ConditionPathExists = "/data/nixpilot/powersave-disabled";
          serviceConfig = {
            Type = "oneshot";
            ExecStart = "${nixpilotPowersave}/bin/nixpilot-powersave disable";
          };
        };
        nixpilot-powersave-enforce = {
          description = "Keep CPU cores 4-7 online while nixpilot-powersave is disabled";
          serviceConfig = {
            Type = "oneshot";
            ExecStart = "${nixpilotPowersave}/bin/nixpilot-powersave _enforce";
          };
        };
        nixpilot-rtc-offset = lib.mkIf config.services.chrony.enable {
          description = "Restore and persist PM8998 read-only RTC offset across reboots";
          after = [
            "local-fs.target"
            "data.mount"
          ];
          before = [
            "chronyd.service"
            "time-sync.target"
            "tailscaled.service"
            "comma.service"
          ];
          wantedBy = [ "multi-user.target" ];
          unitConfig.ConditionPathExists = "/sys/class/rtc/rtc0/since_epoch";
          path = [
            pkgs.coreutils
            pkgs.gnugrep
          ];
          serviceConfig = {
            Type = "oneshot";
            RemainAfterExit = true;
            ExecStart = "${nixpilotRtcOffset} restore";
            ExecStop = "${nixpilotRtcOffset} save";
          };
        };
        nixpilot-rtc-save = lib.mkIf config.services.chrony.enable {
          description = "Persist synced PM8998 RTC offset once chronyd locks";
          after = [ "chronyd.service" ];
          unitConfig.ConditionPathExists = "/sys/class/rtc/rtc0/since_epoch";
          path = [
            pkgs.coreutils
            pkgs.gnugrep
          ];
          serviceConfig = {
            Type = "oneshot";
            ExecStart = "${nixpilotRtcOffset} save";
          };
        };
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
          };
        };
      }
      (lib.mkIf cfg.launchFromStore {
        comma.serviceConfig = {
          # Clear stale msgq ring buffers on full stack start/restart (all PartOf=comma.service
          # daemons — mapd, nixpilot-vasm, nixpilot-vision-signs — are stopped with comma.service
          # and ordered After=comma.service, so no live mmap'd reader/writer is orphaned).
          ExecStartPre = "${pkgs.bash}/bin/bash -c 'rm -f /dev/shm/msgq_*'";
          ExecStart = lib.mkForce [
            ""
            "${pkgs.tmux}/bin/tmux new-session -s comma -d ${nixpilotLaunch}"
          ];
        };
      })
    ];
    systemd.paths.ssh-param-watcher.wantedBy = [ "multi-user.target" ];
    systemd.timers.nixpilot-rtc-save = lib.mkIf config.services.chrony.enable {
      description = "Periodically persist PM8998 RTC offset while chronyd is synchronized";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "60s";
        OnUnitActiveSec = "15min";
      };
    };

    # --- network and remote access (AGNOS: NetworkManager, avahi, ssh started by ssh-param-watcher)
    networking.networkmanager = {
      enable = lib.mkDefault true;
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
      # openpilot's modem.py owns cellular addressing, routes and DNS (including Quectel usb0),
      # and nixpilot-usb-gadget owns our ConfigFS ECM/NCM gadget interface, while host-mode USB
      # tethering drivers (rndis_host, cdc_ncm) remain managed by NetworkManager for auto-DHCP.
      unmanaged = [
        "interface-name:ppp*"
        "interface-name:wwan*"
        "interface-name:usb*"
        "except:driver:rndis_host"
        "except:driver:cdc_ncm"
      ];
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
    networking.firewall.enable = false;
    services.avahi = {
      enable = true;
      settings.publish = {
        disable-publishing = false;
        disable-user-service-publishing = false;
        publish-addresses = true;
      };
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
        minsources 2
        rtcsync
      '';
    };
    environment.etc."ppp/ip-up" = lib.mkIf config.services.chrony.enable {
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

    services.udev.extraRules = ''
      SUBSYSTEM=="cpu", ACTION=="offline", TEST=="/run/nixpilot-powersave-disabled", RUN+="${config.systemd.package}/bin/systemctl start --no-block nixpilot-powersave-enforce.service"
    '';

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
        nixpilotPowersave
        fastfetchWrapped
      ];
    # Read-only reference copy of the active Nix-built openpilot tree.
    environment.etc."openpilot".source = cfg.openpilot;

    # Don't pin the 211 MiB nixpkgs source tree into /etc/nix/registry.json or legacy channels on device
    nix.registry = lib.mkForce { };
    nix.channel.enable = false;

    documentation.enable = false;
  };
}
