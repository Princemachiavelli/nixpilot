# Boot SDM845 modem remoteproc (qcom_q6v5_mss) and load ath10k_snoc once
# tqftpserv, pd-mapper, and rmtfs are listening on QRTR.
set +e
shopt -s nullglob

# Brief settle for tqftpserv/pd-mapper/rmtfs QRTR service registration
sleep 0.5
echo "wlan-modem: loading qcom_q6v5_mss"
modprobe -q qcom_q6v5_mss 2>/dev/null || echo "wlan-modem: modprobe qcom_q6v5_mss failed" >&2

modem_rp=""
start=$SECONDS
while (( SECONDS - start < 10 )); do
  for rp in /sys/class/remoteproc/remoteproc*; do
    case "$(cat "$rp/name" 2>/dev/null || true)" in
      *mss*|*mpss*|*modem*|*4080000*) modem_rp="$rp"; break 2 ;;
    esac
  done
  sleep 0.1
done

if [ -n "$modem_rp" ]; then
  [ -w "$modem_rp/recovery" ] && echo enabled > "$modem_rp/recovery" 2>/dev/null || true
  sleep 1
  state=$(cat "$modem_rp/state" 2>/dev/null || true)
  if [ "$state" = "offline" ] && [ -w "$modem_rp/state" ]; then
    echo "wlan-modem: starting modem remoteproc ($modem_rp)"
    echo start > "$modem_rp/state" 2>/dev/null || echo "wlan-modem: failed to start modem remoteproc" >&2
  fi
  start=$SECONDS
  until state=$(cat "$modem_rp/state" 2>/dev/null); [ "$state" = "running" ]; do
    (( SECONDS - start >= 15 )) && break
    sleep 0.2
  done
  echo "wlan-modem: modem remoteproc state=${state:-unknown}"
else
  echo "wlan-modem: no modem remoteproc node found" >&2
fi

# Wait briefly for WLAN QMI service 69 to load wlanmdsp.mbn via tqftpserv
sleep 2
echo "wlan-modem: loading ath10k_snoc"
modprobe -q ath10k_snoc 2>/dev/null || echo "wlan-modem: modprobe ath10k_snoc failed" >&2

for _ in $(seq 1 40); do
  if [ -d /sys/class/net/wlan0 ]; then
    if s=$(cat /sys/devices/soc0/serial_number 2>/dev/null) && [ -n "$s" ]; then
      printf -v h "%06x" $((s & 0xffffff))
      target_mac="00:0a:f5:${h:0:2}:${h:2:2}:${h:4:2}"
      cur_mac=$(cat /sys/class/net/wlan0/address 2>/dev/null || true)
      if [ "$cur_mac" != "$target_mac" ]; then
        ip link set dev wlan0 down 2>/dev/null || true
        ip link set dev wlan0 address "$target_mac" 2>/dev/null || true
        ip link set dev wlan0 up 2>/dev/null || true
      fi
      echo "wlan-modem: wlan0 ready (mac=$(cat /sys/class/net/wlan0/address 2>/dev/null || echo unknown))"
    else
      echo "wlan-modem: wlan0 ready"
    fi
    exit 0
  fi
  sleep 0.5
done
echo "wlan-modem: wlan0 not up after 20s" >&2
exit 0
