# ui-replay-<patchset>: replay a route and show it in the openpilot UI. The environment (OPENPILOT_TREE, Python
# paths) comes from the wrapper in nix/stack.nix.
#
#   ui-replay [--web] [--listen ADDR] [--port PORT] [--no-cameras] [-- <replay options>]
#
#   (default)    windows on the current display
#                In both modes the replay console (pause, seek, speed) is in this terminal.
#   --web        a virtual display (Xvfb) served as a web page (noVNC) at http://ADDR:PORT/vnc.html, for a headless
#                host. Mouse clicks and drags are touches in the UI.
#   --listen     address of the web page (default 127.0.0.1: from another computer use ssh -L PORT:localhost:PORT)
#   --no-cameras without watch3 (the three camera streams of the route)
#   replay options: default --demo (the public demo route). See replay --help.
set -euo pipefail

web=0 listen=127.0.0.1 port=6080 cameras=1
while [ $# -gt 0 ]; do
  case "$1" in
    --web) web=1 ;;
    --listen) listen="$2"; shift ;;
    --port) port="$2"; shift ;;
    --no-cameras) cameras=0 ;;
    --) shift; break ;;
    *) break ;;
  esac
  shift
done
if [ $# -eq 0 ]; then set -- --demo; fi
# watch3 needs the wide road and cabin streams too
if [ $cameras = 1 ]; then set -- "$@" --wide-road --cabin; fi

ui_dir="$OPENPILOT_TREE/openpilot/selfdrive/ui"
replay="$OPENPILOT_TREE/openpilot/tools/replay/replay"

# Own params and IPC namespace, with the first start (terms, training) done, as openpilot's UI tests do
export OPENPILOT_PREFIX=nixpilot-ui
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
  rm -rf "/dev/shm/msgq_$OPENPILOT_PREFIX"
}
trap cleanup EXIT

if [ $web = 1 ]; then
  # find a free display number
  d=90
  while [ -e /tmp/.X11-unix/X$d ]; do d=$((d + 1)); done
  export DISPLAY=:$d
  Xvfb "$DISPLAY" -screen 0 1080x240x24 -nolisten tcp &
  pids+=($!)
  while [ ! -e /tmp/.X11-unix/X$d ]; do sleep 0.1; done
  x11vnc -display "$DISPLAY" -localhost -forever -shared -nopw -quiet -rfbport $((5900 + d)) &
  pids+=($!)
  novnc --vnc localhost:$((5900 + d)) --listen "$listen:$port" > /dev/null &
  pids+=($!)
fi

(cd "$ui_dir" && exec python ui.py) &
pids+=($!)
if [ $cameras = 1 ]; then
  (cd "$ui_dir" && exec python watch3.py) &
  pids+=($!)
fi

if [ $web = 1 ]; then
  # no window manager: the UI at the left, the cameras at the right
  xdotool search --sync --name '^UI$' windowmove 0 0 > /dev/null
  if [ $cameras = 1 ]; then xdotool search --sync --name '^watch3$' windowmove 560 0 > /dev/null; fi
  echo "openpilot UI: http://$listen:$port/vnc.html?autoconnect=1&resize=scale"
  sleep 3
fi
"$replay" "$@"
