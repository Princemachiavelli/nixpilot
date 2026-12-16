"""Measure the running openpilot (tests/sim-container/openpilot.nix) and compare it with the recorded drive.

Usage: check.py <route dir> [--seconds 30] [--expect-engaged]

Subscribes for --seconds: rate of the outputs of this build, model execution time, selfdrived state and the
controls output. Then the same values of the recorded drive (rlog of the route dir, the comma device that drove
it), for the same camera frames. Prints JSON. Exit code 1 when a process sends nothing, or with --expect-engaged when selfdrived does not
engage.
"""

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

SERVICES = [
    "modelV2",
    "driverStateV2",
    "driverMonitoringState",
    "radarState",
    "longitudinalPlan",
    "controlsState",
    "carControl",
    "selfdriveState",
    "carState",
]


def live(seconds: float) -> dict:
    from openpilot.cereal import messaging

    sm = messaging.SubMaster(SERVICES)
    counts = dict.fromkeys(SERVICES, 0)
    v = Values()
    frames = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        sm.update(100)
        for s in SERVICES:
            if sm.updated[s]:
                counts[s] += 1
                v.add(s, sm[s])
        if sm.updated["modelV2"]:
            frames.append(sm["modelV2"].frameId)
    return v.summary({s: c / seconds for s, c in counts.items()}), (
        min(frames),
        max(frames),
    ) if frames else None


def recorded(route_dir: Path, frames: tuple[int, int] | None) -> dict:
    # frames: the camera frame ids of the live window (modelV2.frameId; replay sends the recorded frames). Only the
    # recorded messages from the same part of the drive count. None: the full drive.
    from openpilot.tools.lib.logreader import LogReader

    counts = dict.fromkeys(SERVICES, 0)
    v = Values()
    t0 = t1 = None
    frame = None
    for rlog in sorted(route_dir.glob("*/rlog.zst")):
        for m in LogReader(str(rlog)):
            w = m.which()
            if w == "modelV2":
                frame = m.modelV2.frameId
            if w not in counts or (
                frames and (frame is None or not frames[0] <= frame <= frames[1])
            ):
                continue
            # the time span of the outputs (initData and other first messages have older times)
            t0 = m.logMonoTime if t0 is None else t0
            t1 = m.logMonoTime
            counts[w] += 1
            v.add(w, getattr(m, w))
    seconds = (t1 - t0) / 1e9
    # older logs have driverMonitoringStateDEPRECATED: its rate is 0 here
    return v.summary({s: c / seconds for s, c in counts.items()})


class Values:
    def __init__(self):
        (
            self.exec_ms,
            self.dm_ms,
            self.face,
            self.dm_alert,
            self.force_decel,
            self.enabled,
        ) = [], [], [], [], [], []
        self.lat_active, self.curvature, self.accel = [], [], []
        self.ui_accel, self.uf_accel = [], []
        (
            self.model_accel,
            self.a_target,
            self.has_lead,
            self.lead_d,
            self.v_ego,
            self.v_cruise,
        ) = [], [], [], [], [], []
        self.alerts: dict[str, int] = {}

    def add(self, service, msg):
        if service == "modelV2":
            self.exec_ms.append(msg.modelExecutionTime * 1e3)
            self.model_accel.append(msg.action.desiredAcceleration)
        elif service == "controlsState":
            self.ui_accel.append(msg.uiAccelCmd)
            self.uf_accel.append(msg.ufAccelCmd)
        elif service == "longitudinalPlan":
            self.a_target.append(msg.aTarget)
            self.has_lead.append(msg.hasLead)
        elif service == "radarState":
            if msg.leadOne.present:
                self.lead_d.append(msg.leadOne.dRel)
        elif service == "carState":
            self.v_ego.append(msg.vEgo)
            self.v_cruise.append(msg.cruiseState.speed)
        elif service == "driverStateV2":
            self.dm_ms.append(msg.modelExecutionTime * 1e3)
            self.face.append(msg.leftDriverData.faceProb)
        elif service == "driverMonitoringState":
            self.dm_alert.append(msg.alertLevel.raw)
            self.force_decel.append(msg.noResponseForceDecel)
        elif service == "selfdriveState":
            self.enabled.append(msg.enabled)
            if msg.alertText1:
                self.alerts[msg.alertText1] = self.alerts.get(msg.alertText1, 0) + 1
        elif service == "carControl":
            self.lat_active.append(msg.latActive)
            self.curvature.append(msg.actuators.curvature)
            self.accel.append(msg.actuators.accel)

    def summary(self, rates) -> dict:
        def stats(x):
            return (
                {"mean": float(np.mean(x)), "p95": float(np.percentile(x, 95))}
                if len(x)
                else None
            )

        def fraction(x):
            return float(np.mean(x)) if x else 0.0

        return {
            "rate_hz": {s: round(r, 1) for s, r in rates.items()},
            "modelExecutionTime_ms": stats(self.exec_ms),
            "dmExecutionTime_ms": stats(self.dm_ms),
            "faceProb_mean": fraction(self.face),
            "dmAlertLevel_max": max(self.dm_alert) if self.dm_alert else None,
            "dmForceDecel_fraction": fraction(self.force_decel),
            "engaged_fraction": fraction(self.enabled),
            "latActive_fraction": fraction(self.lat_active),
            "alerts": dict(sorted(self.alerts.items(), key=lambda a: -a[1])[:5]),
            "curvature": stats(np.abs(self.curvature)),
            "accel": stats(self.accel),
            # the inputs of the longitudinal decision
            "model_desiredAcceleration": stats(self.model_accel),
            "plan_aTarget": stats(self.a_target),
            "plan_hasLead_fraction": fraction(self.has_lead),
            "lead_dRel": stats(self.lead_d),
            "vEgo": stats(self.v_ego),
            "cruiseSpeed": stats(self.v_cruise),
            # LongControl PID: integral and feedforward parts of the accel output
            "long_integral": stats(self.ui_accel),
            "long_feedforward": stats(self.uf_accel),
        }


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("route_dir", type=Path)
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--expect-engaged", action="store_true")
    args = parser.parse_args()

    measured, frames = live(args.seconds)
    result = {
        "live": measured,
        "frames": frames,
        "recorded": recorded(args.route_dir, frames),
    }
    print(json.dumps(result, indent=2))
    silent = [s for s, r in result["live"]["rate_hz"].items() if r == 0]
    if silent:
        print(f"no messages: {silent}", file=sys.stderr)
        sys.exit(1)
    if args.expect_engaged:
        measured = result["live"]
        if min(measured["engaged_fraction"], measured["latActive_fraction"]) < 0.5:
            print(
                "selfdrived did not engage, or lateral control was not active",
                file=sys.stderr,
            )
            sys.exit(1)
        # a controller without a usable plan (for example NaN from the model) gives zero curvature and the accel limit
        if measured["curvature"]["p95"] == 0 or measured["accel"]["mean"] >= 2.0:
            print(
                "controls output is flat or at the limit: no usable plan",
                file=sys.stderr,
            )
            sys.exit(1)


if __name__ == "__main__":
    main()
