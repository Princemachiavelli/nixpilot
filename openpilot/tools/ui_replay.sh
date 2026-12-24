#!/usr/bin/env bash
# ui-replay-<patchset>: replay a route and show it in the openpilot UI. The environment (OPENPILOT_TREE, Python
# paths) comes from the wrapper in openpilot/stack.nix.
#
#   ui-replay [--live] [--web] [--listen ADDR] [--port PORT] [--no-cameras] [-- <replay options>]
#
#   (default)    windows on the current display
#                In both modes the replay console (pause, seek, speed) is in this terminal.
#   --web        a virtual display (Xvfb) served as a web page (noVNC) at http://ADDR:PORT/vnc.html, for a headless
#                host. Mouse clicks and drags are touches in the UI.
#   --listen     address of the web page (default 127.0.0.1: from another computer use ssh -L PORT:localhost:PORT)
#   --no-cameras without watch3 (the three camera streams of the route)
#   --live       the decisions of this build, not the recorded ones: replay does not send the outputs of modeld,
#                radard, plannerd, controlsd and selfdrived; this build runs them on the recorded camera frames,
#                CAN, carState and localizer outputs. Open loop: the controls do not move the recorded car.
#                Models on CUDA (LIVE_DEV=<tinygrad device> for another one).
#                Process logs: $XDG_RUNTIME_DIR/replay-nixpilot-ui-<pid>/<process>.log
#   replay options: default --demo (the public demo route). See replay --help.
set -euo pipefail

web=0 listen=127.0.0.1 port=6080 cameras=1 live=0
while [ $# -gt 0 ]; do
  case "$1" in
  --web) web=1 ;;
  --listen)
    if [ $# -lt 2 ]; then
      echo "error: --listen requires an argument" >&2
      exit 2
    fi
    listen="$2"
    shift
    ;;
  --port)
    if [ $# -lt 2 ]; then
      echo "error: --port requires an argument" >&2
      exit 2
    fi
    port="$2"
    shift
    ;;
  --no-cameras) cameras=0 ;;
  --live) live=1 ;;
  --)
    shift
    break
    ;;
  *) break ;;
  esac
  shift
done
if [ $# -eq 0 ]; then set -- --demo; fi
# watch3 needs the wide road and cabin streams too
if [ $cameras = 1 ]; then set -- "$@" --wide-road --cabin; fi
# the decision processes and their outputs (system/manager/process_config.py). The model processes use the
# models for --dev (model-runner: CUDA, compiled once and cached), the CPU models are too slow for 20 Hz.
live_models=(selfdrive.modeld.modeld selfdrive.modeld.dmonitoringmodeld)
live_procs=(selfdrive.monitoring.dmonitoringd selfdrive.controls.radard selfdrive.controls.plannerd
  selfdrive.controls.controlsd selfdrive.selfdrived.selfdrived)
live_outputs=modelV2,drivingModelData,cameraOdometry,driverStateV2,driverMonitoringState,radarState,longitudinalPlan,driverAssistance,carControl,controlsState,selfdriveState,onroadEvents
if [ $live = 1 ]; then
  # modeld uses the road and the wide road camera, dmonitoringmodeld the cabin camera
  if [ $cameras = 0 ]; then set -- "$@" --wide-road --cabin; fi
  # as openpilot's process replay: selfdrived does not expect a running car interface
  export REPLAY=1
  set -- "$@" --block "$live_outputs"
fi

ui_dir="$OPENPILOT_TREE/openpilot/selfdrive/ui"
replay="$OPENPILOT_TREE/openpilot/tools/replay/replay"

# Own params and IPC namespace per run, with the first start (terms, training) done, as openpilot's UI tests do.
# The params of a prefix are in ~/.comma<prefix>. StarPilot's replay writes CarParams only in a replay- prefix.
export OPENPILOT_PREFIX=replay-nixpilot-ui-$$
# the IPC directory of the prefix (openpilot's OpenpilotPrefix makes it)
mkdir -p "/dev/shm/msgq_$OPENPILOT_PREFIX"
python - <<'EOF'
from openpilot.common.params import Params
from openpilot.common.version import terms_version, training_version
p = Params()
p.put("HasAcceptedTerms", terms_version, block=True)
p.put("CompletedTrainingVersion", training_version, block=True)
EOF

pids=()
cleanup() {
  kill "${pids[@]}" 2>/dev/null || true
  rm -rf "/dev/shm/msgq_$OPENPILOT_PREFIX" "$HOME/.comma$OPENPILOT_PREFIX"
}
trap cleanup EXIT

if [ $web = 1 ]; then
  # find a free display number
  d=90
  while [ -e /tmp/.X11-unix/X$d ]; do d=$((d + 1)); done
  export DISPLAY=:$d
  Xvfb "$DISPLAY" -screen 0 1080x240x24 -nolisten tcp &
  xvfb_pid=$!
  pids+=("$xvfb_pid")
  for _ in $(seq 1 100); do
    [ -e "/tmp/.X11-unix/X$d" ] && break
    if ! kill -0 "$xvfb_pid" 2>/dev/null; then
      echo "error: Xvfb exited unexpectedly" >&2
      exit 1
    fi
    sleep 0.1
  done
  if [ ! -e "/tmp/.X11-unix/X$d" ]; then
    echo "error: timed out waiting for Xvfb on $DISPLAY" >&2
    exit 1
  fi
  x11vnc -display "$DISPLAY" -localhost -forever -shared -nopw -quiet -rfbport $((5900 + d)) &
  pids+=($!)
  novnc --vnc localhost:$((5900 + d)) --listen "$listen:$port" >/dev/null &
  pids+=($!)
fi

(cd "$ui_dir" && exec python ui.py) &
pids+=($!)
if [ $cameras = 1 ]; then
  (cd "$ui_dir" && exec python watch3.py) &
  pids+=($!)
fi

if [ $live = 1 ]; then
  logs="${XDG_RUNTIME_DIR:-/tmp}/$OPENPILOT_PREFIX"
  mkdir -p "$logs"
  for m in "${live_models[@]}"; do
    python "$MODEL_RUNNER" run --dev "${LIVE_DEV:-CUDA:PTX}" "openpilot.$m" >"$logs/${m##*.}.log" 2>&1 &
    pids+=($!)
  done
  for m in "${live_procs[@]}"; do
    (cd "$OPENPILOT_TREE" && exec python -m "openpilot.$m") >"$logs/${m##*.}.log" 2>&1 &
    pids+=($!)
  done
  echo "live: ${live_models[*]##*.} ${live_procs[*]##*.} (logs: $logs)"
fi

if [ $web = 1 ]; then
  # no window manager: the UI at the left, the cameras at the right
  wait_and_move_window() {
    local pattern=$1 x=$2 y=$3 win=""
    for _ in $(seq 1 150); do
      win=$(xdotool search --name "$pattern" 2>/dev/null | head -n 1 || true)
      if [ -n "$win" ]; then
        xdotool windowmove "$win" "$x" "$y" >/dev/null || true
        return 0
      fi
      sleep 0.2
    done
    echo "warning: timed out waiting for X11 window matching $pattern" >&2
  }
  wait_and_move_window '^UI$' 0 0
  if [ $cameras = 1 ]; then wait_and_move_window '^watch3$' 560 0; fi
  echo "openpilot UI: http://$listen:$port/vnc.html?autoconnect=1&resize=scale"
  sleep 3
fi
"$replay" "$@"
