# Fastfetch wrapper and config for comma devices (ASCII logo, glibc, systemd, panda FW,
# active vs inactive NixOS specialisations, and network status).
{
  writeText,
  writeShellScript,
  writeShellScriptBin,
  fastfetch-headless,
  jq,
  iproute2,
  gawk,
  stdenv,
  openpilot,
  python,
  systemdVersion,
  profile ? "base",
  camera ? "none",
  device ? "sim",
}:
let
  specsCmd = writeShellScript "nixpilot-fastfetch-specs" ''
    cur=$(sed -n 's/^profile=//p' /run/current-system/nixpilot-meta 2>/dev/null || echo "${profile}")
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

  pandaCmd = writeShellScript "nixpilot-fastfetch-panda" ''
    ver=$(cat "${openpilot}/panda/board/obj/version" 2>/dev/null | tr -d '\n' || echo "unknown")
    printf '%s\n' "$ver"
  '';

  openpilotCmd = writeShellScript "nixpilot-fastfetch-openpilot" ''
    chan=$(${jq}/bin/jq -r '.channel // "?"' "${openpilot}/build.json" 2>/dev/null || echo "${profile}")
    rev=$(${jq}/bin/jq -r '.openpilot.git_commit // "?" | .[0:8]' "${openpilot}/build.json" 2>/dev/null || echo "?")
    cam=$(sed -n 's/^camera=//p' /run/current-system/nixpilot-meta 2>/dev/null || echo "${camera}")
    printf '%s (%s, cam=%s)\n' "$chan" "$rev" "$cam"
  '';

  netCmd = writeShellScript "nixpilot-fastfetch-net" ''
    parts=()
    wlan=$(${iproute2}/bin/ip -4 -o addr show wlan0 2>/dev/null | ${gawk}/bin/awk '{split($4,a,"/"); print a[1]}' | head -n1 || true)
    [ -n "$wlan" ] && parts+=("wifi:$wlan")
    ts=$(${iproute2}/bin/ip -4 -o addr show tailscale0 2>/dev/null | ${gawk}/bin/awk '{split($4,a,"/"); print a[1]}' | head -n1 || true)
    [ -n "$ts" ] && parts+=("ts:$ts")
    if [ -r /dev/shm/modem ]; then
      mstate=$(${jq}/bin/jq -r '.state // empty' /dev/shm/modem 2>/dev/null || true)
      mop=$(${jq}/bin/jq -r '.operator // empty' /dev/shm/modem 2>/dev/null || true)
      msig=$(${jq}/bin/jq -r '.signal_strength // 0' /dev/shm/modem 2>/dev/null || true)
      [ "$mstate" = "CONNECTED" ] && parts+=("lte:''${mop:-ok}(sig=''${msig})")
    fi
    if [ "''${#parts[@]}" -eq 0 ]; then
      echo "offline"
    else
      (IFS=", "; echo "''${parts[*]}")
    fi
  '';

  deviceCmd = writeShellScript "nixpilot-fastfetch-device" ''
    ver=$(cat /VERSION 2>/dev/null | tr -d '\n' || echo "sim")
    dev=$(sed -n 's/^device=//p' /run/current-system/nixpilot-meta 2>/dev/null || echo "${device}")
    case "$dev" in
      mici) label="comma four" ;;
      tizi) label="comma 3X" ;;
      *) label="comma device" ;;
    esac
    printf '%s (%s) / %s\n' "$label" "$dev" "$ver"
  '';

  configFile = writeText "fastfetch-config.jsonc" (
    builtins.toJSON {
      logo = {
        type = "file";
        source = "${./comma-logo.txt}";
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
          text = "${deviceCmd}";
        }
        {
          type = "kernel";
          key = "Kernel";
        }
        {
          type = "command";
          key = "Nix Specs";
          text = "${specsCmd}";
        }
        {
          type = "command";
          key = "Openpilot";
          text = "${openpilotCmd}";
        }
        {
          type = "command";
          key = "Panda FW";
          text = "${pandaCmd}";
        }
        {
          type = "custom";
          key = "systemd";
          format = "${systemdVersion}";
        }
        {
          type = "custom";
          key = "glibc";
          format = "${stdenv.cc.libc.version}";
        }
        {
          type = "custom";
          key = "Python";
          format = "${python.version or python.python.version}";
        }
        {
          type = "command";
          key = "Network";
          text = "${netCmd}";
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
in
(writeShellScriptBin "fastfetch" ''
  for arg in "$@"; do
    case "$arg" in
      -c|--config|--config=*|--gen-config*|--list-*|-h|--help|-v|--version)
        exec ${fastfetch-headless}/bin/fastfetch "$@"
        ;;
    esac
  done
  exec ${fastfetch-headless}/bin/fastfetch -c /etc/fastfetch/config.jsonc "$@"
'').overrideAttrs
  (_: {
    passthru.configFile = configFile;
  })
