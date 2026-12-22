# Slim SDM845 hardware-init oneshot for agnos-mainline.
# Mounts, tmpfiles, udev permissions, and hostname are handled natively by NixOS
# (fileSystems, systemd-tmpfiles, udev, networking.hostName). This script handles only:
#   1. Firmware-dependent Qualcomm drivers & ADSP remoteproc bring-up after /firmware mounts
#      (ABL boots without an initrd, so these modules cannot probe before firmware.mount).
#   2. TLMM sysfs GPIO export & asserting SOM_ST_IO (TLMM 49) high for panda/fan wake.
#   3. DSI panel fb0 blank->unblank wake quirk on mainline drm/msm.
set +e
shopt -s nullglob

# 0. Ensure root-owned /data/{etc,persist} layout (kept out of systemd-tmpfiles because /data is comma-owned).
if [ -d /data ]; then
  install -d -m 0755 /data/etc /data/etc/netplan /data/etc/NetworkManager \
    /data/persist /data/persist/hlos_rfs /data/persist/hlos_rfs/shared \
    /data/persist/rfs /data/persist/rfs/shared /data/persist/rfs/msm \
    /data/persist/rfs/msm/adsp /data/persist/rfs/msm/mpss
  install -d -m 0700 /data/etc/NetworkManager/system-connections
  install -d -m 0750 -o root -g netdev /data/etc/wpa_supplicant
  [ -e /data/etc/wifi_metered.json ] || install -m 0664 -o comma -g comma /dev/null /data/etc/wifi_metered.json
  [ -e /data/etc/wifi_tethering.json ] || install -m 0600 -o comma -g comma /dev/null /data/etc/wifi_tethering.json
  [ -e /data/etc/timezone ] || touch /data/etc/timezone
  [ -e /data/etc/localtime ] || touch /data/etc/localtime
fi

# 1. Load firmware-dependent mainline Qualcomm drivers and boot ADSP remoteproc
#    (modem remoteproc 4080000.remoteproc is brought up by nixpilot-wlan-modem.service
#    after tqftpserv/pd-mapper/rmtfs are listening).
if [ -d /firmware/image ]; then
  for mod in qrtr qrtr_smd qrtr_tun qcom_rmtfs_mem \
             qcom_q6v5_pas \
             venus_core venus_dec venus_enc \
             snd_soc_spdif_tx snd_soc_spdif_rx snd_soc_sdm845; do
    modprobe -q "$mod" 2>/dev/null || true
  done

  started=()
  for rp in /sys/class/remoteproc/remoteproc*; do
    [ -w "$rp/recovery" ] && echo enabled > "$rp/recovery" 2>/dev/null || true
    name=$(cat "$rp/name" 2>/dev/null || true)
    state=$(cat "$rp/state" 2>/dev/null || true)
    case "$name" in
      *mss*|*mpss*|*modem*|*4080000*) continue ;;
      *adsp*)
        if [ "$state" = "offline" ] && [ -w "$rp/state" ]; then
          echo "boot: starting remoteproc $name ($rp)"
          echo start > "$rp/state" 2>/dev/null && started+=("$rp") || true
        fi
        ;;
    esac
  done

  start=$SECONDS
  for rp in "${started[@]}"; do
    until [ "$(cat "$rp/state" 2>/dev/null)" = "running" ]; do
      (( SECONDS - start >= 10 )) && break
      sleep 0.05
    done
  done
fi

# 2. Export TLMM sysfs GPIOs and assert SOM_ST_IO (TLMM 49) high so panda/fan knows SOM is awake.
if [ -w /sys/class/gpio/export ]; then
  base=""
  for chip in /sys/class/gpio/gpiochip*; do
    [ -r "$chip/label" ] || continue
    case "$(cat "$chip/label" 2>/dev/null)" in
      *3400000.pinctrl*|*tlmm*) base=$(cat "$chip/base" 2>/dev/null); break ;;
    esac
  done
  if [ -n "$base" ]; then
    tlmm_pins=(49 134 50 116 124 34 52)
    grep -qa mici /sys/firmware/devicetree/base/model 2>/dev/null && tlmm_pins+=(33 32)
    nodes=()
    for p in "${tlmm_pins[@]}"; do
      n=$((base + p))
      d="/sys/class/gpio/gpio${n}"
      [ -d "$d" ] || echo "$n" > /sys/class/gpio/export 2>/dev/null || true
      [ -d "$d" ] && nodes+=("$d" "$d"/{active_low,direction,edge,value})
    done
    som_st_dir="/sys/class/gpio/gpio$((base + 49))/direction"
    [ -w "$som_st_dir" ] && echo high > "$som_st_dir" 2>/dev/null || true
    if (( ${#nodes[@]} > 0 )); then
      chgrp -f gpio "${nodes[@]}"
      chmod -f 770 "${nodes[@]}"
    fi
  fi
fi

# 3. Wake DSI panel fb0 on mainline DRM/MSM if it starts blanked.
if [ -w /sys/class/graphics/fb0/blank ] && [ "$(cat /sys/class/graphics/fb0/blank 2>/dev/null)" != "0" ]; then
  echo 4 > /sys/class/graphics/fb0/blank 2>/dev/null || true
  sleep 0.1
  echo 0 > /sys/class/graphics/fb0/blank 2>/dev/null || true
fi

exit 0
