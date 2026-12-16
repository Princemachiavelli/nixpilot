"""LongControl of controlsd in a closed loop on the live plan of the Nix build.

Usage: longcontrol_closed_loop.py <series.json>

series.json: rows [modelV2 frameId, longitudinalPlan.aTarget, controlsState.uiAccelCmd, carState.aEgo,
carControl.longActive, selfdriveState.enabled], one for each controlsState message (100 Hz) of a ui-replay --live
run. In the replay aEgo is the recorded value, so the PID integral runs open-loop. Here the car follows the accel
command with a first-order lag (tau), and the window of check.py (frames 3791-4390) is compared.
"""

import json
import sys
from types import SimpleNamespace

import numpy as np
from opendbc.car.structs import car
from openpilot.selfdrive.controls.lib.longcontrol import LongControl

with open(sys.argv[1]) as f:
    live = np.array(json.load(f), dtype=float)
live = live[live[:, 4] > 0]  # longActive
CP = car.CarParams.new_message(
    longitudinalTuning={"kiBP": [0.0], "kiV": [0.5]}, stopAccel=-2.0
)  # Ford: route carParams
for tau in (0.3, 0.6, 1.0):
    lc = LongControl(CP)
    a_ego = live[0, 3]
    out = []
    ints = []
    for frame, a_target, _, _, _, _ in live:
        CS = SimpleNamespace(
            aEgo=a_ego,
            vEgo=12.0,
            brakePressed=False,
            cruiseState=SimpleNamespace(standstill=False),
        )
        acc = lc.update(True, CS, a_target, False, (-3.5, 2.0))
        a_ego += (acc - a_ego) * 0.01 / tau
        if 3791 <= frame <= 4390:
            out.append(acc)
            ints.append(lc.pid.i)
    print(
        f"tau {tau}: window accel mean {np.mean(out):.3f} p95 {np.percentile(out, 95):.3f}, integral mean {np.mean(ints):.3f}"
    )
w = live[(live[:, 0] >= 3791) & (live[:, 0] <= 4390)]
print(
    f"open loop (live run): accel n/a here, integral mean {w[:, 2].mean():.3f}; plan aTarget mean {w[:, 1].mean():.3f}"
)
print("recorded: accel mean -0.092 p95 0.312, integral mean -0.048")
