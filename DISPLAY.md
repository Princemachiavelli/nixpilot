# Display: splash from U-Boot to the main screen

With `nixpilot.uefiBoot.splash = true`, U-Boot shows the splash and it stays on the screen until the main screen comes on. The option is off by default, and on in `examples/ascent-2023`. Details of the U-Boot part: `UBOOT2.md`, item 10 and "Splash test".

## Solved (2026-12-29, seen by a person on comma4)

| Problem | Cause | Solution |
|---|---|---|
| Black gap before the `magic` splash | Linux stopped the display clocks as unused at 0.62 s, 15 ms before the display driver took them | `sdm845-keep-boot-display-clocks.patch` |
| Flash at the handoff | The display off/on pulse, which was necessary only because of the black gap | `panel_dwo_240x536.wake_pulse_ms=-1`, set by `nixpilot.uefiBoot.splash` |
| Blue flash after the `magic` splash | The gamma curves went to the panel one register for each video frame (2.8 s), so the panel showed half-written values | `drm-msm-dsi-batch-commands.patch` and `panel-dwo-gamma-batch.patch`: all values of one color together, 83 ms |

## Accepted for now

A very short blip on the U-Boot splash, before `magic` shows its picture. It comes in most normal starts. It did not come when `magic` started late. The main UI and `brightnessd` are not the cause.

## Probably solved: slow memory

One start with the splash had memory copies at about 20 MB/s instead of about 2000 MB/s, and a black screen, until the next restart. It began at about 0.64 s, when the CPU frequency, display and GPU drivers start (`UFS.md`, section 9.2). That was 1 of 9 starts, before the clock patch. More than 500 starts without the splash did not have it.

With the clock patch, 80 of 80 measured starts were normal (1590 to 3111 MB/s). 60 of them were one series on 2026-12-29: no display error, no UFS error, no failed unit. In all 60, the first frequency change of CPU4 came less than 1 ms from the display panel probe, as in the bad start. Thus the clock patch is probably the solution, but the cause is not proven. With 80 good starts, the rate is below 4 % (95 % confidence).

## State of comma4

Generation 144: these patches with `nixpilot.uefiBoot.splash = true` (`xbl_b` = `078eaeea`). Generation 143: the same without the gamma patches.

## Plan

1. Use the splash for some days with `examples/ascent-2023`. Then decide if `nixpilot.uefiBoot.splash` is on by default.
2. If a start is slow again (black screen, all is very slow): **do not restart.** Save the full `dmesg`. Then do one step at a time and measure the memory speed after each: lower `scaling_max_freq` of policy0, set CPU4 online, blank the display. The step that repairs the speed shows the cause.
3. If it comes back: test a kernel that starts the CPU frequency driver and the display driver one after the other.

## Appendix: test tools

To see the `magic` splash longer, add `systemd.mask=nixpilot-ui.service systemd.mask=comma.service` to the options of a copy of the boot entry. Do not keep it on the screen for a long time, because the panel is an OLED.

### Memory speed: mem.py

Run it on the device: `ssh comma@ADDRESS 'nixpilot-python -' < mem.py`

```python
import time
b=bytearray(8*1024*1024); bytes(b)
t=time.perf_counter_ns()
for i in range(3): bytes(b)
print("mem_MBs=%d"%(3*8*1e9/(time.perf_counter_ns()-t)))
```

### Restart series: series.sh

`SYSTEM` is the resolved path of `/run/current-system`. Put `mem.py` in the same directory. To stop it, create the file `STOP` in its log directory.

```bash
#!/usr/bin/env bash
# HOST=comma@ADDRESS series.sh NAME COUNT SYSTEM: restart comma4 COUNT times, check the memory speed. Stops at the first bad start.
set -u
name=$1 count=$2 system=$3
S=$(dirname "$0")
D=$S/logs/series-$name; mkdir -p "$D"; out=$D/summary.txt; : >"$out"
H=(ssh -o ControlPath=none -o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 "$HOST")
stop() { echo "STOP $*" | tee -a "$out"; exit 1; }
for k in $(seq "$count"); do
  [ -e "$D/STOP" ] && stop "requested"
  read -r off old < <(timeout 20 "${H[@]}" 'echo "$(cat /data/params/d/IsOffroad) $(cat /proc/sys/kernel/random/boot_id)"') || stop "no ssh before $k"
  [ "$off" = 1 ] || stop "not offroad before $k"
  t=$SECONDS; timeout 20 "${H[@]}" 'sudo systemctl reboot' >/dev/null 2>&1
  new=
  while [ $((SECONDS - t)) -lt 300 ]; do
    sleep 2; new=$(timeout 12 "${H[@]}" 'cat /proc/sys/kernel/random/boot_id' 2>/dev/null) || new=
    [ -n "$new" ] && [ "$new" != "$old" ] && break; new=
  done
  [ -n "$new" ] || stop "$k did not come back in 300 s"
  s=$((SECONDS - t)); sleep 12
  f=$D/$(printf %02d "$k").txt
  timeout 60 "${H[@]}" 'nixpilot-python -; echo system=$(readlink -f /run/current-system); echo xbl=$(sudo sha256sum /dev/disk/by-partlabel/xbl_b | cut -c1-8); echo failed=$(systemctl --failed --no-legend | wc -l); for u in magic nixpilot-ui comma; do echo $u=$(systemctl show -p ActiveEnterTimestampMonotonic --value $u.service); done; sudo dmesg' <$S/mem.py >"$f" 2>&1
  mem=$(sed -n 's/^mem_MBs=//p' "$f"); bad=$(grep -ciE 'ufshcd_abort|ufshcd_err_handler|vblank timeout|vblank wait timed|context fault' "$f")
  ho=$(grep -c 'continuous splash handoff complete' "$f"); fr=$(sed -n 's/.*frame=\([0-9]*\) .*/\1/p' "$f" | head -1)
  echo "$k ssh_s=$s mem=${mem:-0} bad=$bad handoff=$ho frame=$fr $(grep -E '^(failed|magic|nixpilot-ui|comma|xbl)=' "$f" | tr '\n' ' ')" | tee -a "$out"
  grep -q "^system=$system" "$f" || stop "other system at $k"
  [ "${mem:-0}" -ge 800 ] || stop "slow memory at $k"
  [ "$bad" = 0 ] || stop "kernel error at $k"
done
echo DONE | tee -a "$out"
```
