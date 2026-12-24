# shellcheck shell=bash
# SDM845 pre-kexec DSP/MPSS/Wi-Fi teardown.
# Runs from nixpilot-kexec-prep.service ExecStop while rmtfs/tqftpserv/pd-mapper
# are still alive (After=rmtfs.service tqftpserv.service pd-mapper.service).
# Exits immediately on normal reboot/poweroff/halt.
set -euo pipefail

# Only tear down Qualcomm remoteprocs when transitioning into kexec.target.
if ! systemctl list-jobs --no-legend 2>/dev/null | grep -qE '(kexec\.target|systemd-kexec\.service)'; then
  exit 0
fi

echo "nixpilot-kexec-prep: preparing SDM845 subsystems for kexec"

# Wait briefly for DSP/Wi-Fi/video clients (already stopping under shutdown.target) to exit.
clients=(
  comma.service
  nixpilot-vasm.service
  nixpilot-vision-signs.service
  cdsprpcd.service
  modem.service
  wpa_supplicant-wlan0.service
  openpilot-tethering.service
  nixpilot-wifi-ap.service
)
for _ in $(seq 1 60); do
  busy=0
  for u in "${clients[@]}"; do
    st=$(systemctl is-active "$u" 2>/dev/null || true)
    case "$st" in
    active | deactivating | reloading | activating)
      busy=1
      break
      ;;
    esac
  done
  [ "$busy" -eq 0 ] && break
  sleep 0.05
done

# Bring Wi-Fi interfaces down while MPSS/WCN3990 is still running so WMI vdev teardown
# completes cleanly (~20 ms) without unmapping wlan_msa_mem underneath a live MPSS.
for iface in ap0 wlan0; do
  if [ -d "/sys/class/net/$iface" ]; then
    echo "nixpilot-kexec-prep: bringing $iface down"
    ip link set "$iface" down || true
  fi
done

# Stop ADSP, CDSP, and MPSS while rmtfs/tqftpserv/pd-mapper are still alive so MPSS
# cleanly ACKs shutdown (~320 ms) and ath10k_snoc's SSR/QMI exit handler safely reclaims
# wlan_msa_mem after WCN3990 stops (zero XPU violation).
for r in /sys/class/remoteproc/remoteproc*; do
  [ -f "$r/state" ] || continue
  state=$(cat "$r/state" 2>/dev/null || true)
  if [ "$state" = "running" ]; then
    name=$(cat "$r/name" 2>/dev/null || basename "$r")
    echo "nixpilot-kexec-prep: stopping $(basename "$r") ($name)"
    echo stop >"$r/state" || true
  fi
done

# Unbind ath10k_snoc and qcom-venus now that MPSS is stopped and wlan0 is already down.
for pair in \
  "ath10k_snoc:18800000.wifi" \
  "qcom-venus:aa00000.video-codec"; do
  drv="${pair%%:*}"
  dev="${pair#*:}"
  if [ -e "/sys/bus/platform/drivers/$drv/$dev" ]; then
    echo "nixpilot-kexec-prep: unbinding $drv/$dev"
    echo "$dev" >"/sys/bus/platform/drivers/$drv/unbind" || true
  fi
done
