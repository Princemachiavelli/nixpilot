#!/usr/bin/env python3
"""
Capture real cabin camera frames (1344x760 Y-plane) + exact GPU FP16 reference outputs
on comma4 while Driver View is enabled (works offroad in garage!).
Stores everything in /dev/shm/dm_calib/ (zero UFS flash wear).
"""
import argparse, json, os, time
import numpy as np
from openpilot.common.params import Params
from openpilot.cereal.messaging import SubMaster
from openpilot.cereal.visionipc import VisionStreamType
from msgq.visionipc import VisionIpcClient
from openpilot.system.camerad.cameras.nv12_info import get_nv12_info


def main():
  ap = argparse.ArgumentParser()
  ap.add_argument("--count", type=int, default=150, help="Number of frames to capture")
  ap.add_argument("--stride", type=int, default=4, help="Capture every Nth cabin frame (4 = 5 Hz)")
  ap.add_argument("--out", default="/dev/shm/dm_calib")
  ap.add_argument("--enable-driverview", action="store_true")
  args = ap.parse_args()

  os.makedirs(args.out, exist_ok=True)
  params = Params()
  prev_dv = params.get_bool("IsDriverViewEnabled")
  if args.enable_driverview and not prev_dv:
    params.put_bool("IsDriverViewEnabled", True)
    print("Enabled IsDriverViewEnabled=True; waiting for camerad VISION_STREAM_CABIN...")

  try:
    vipc = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_CABIN, True)
    t_wait = time.monotonic()
    while not vipc.connect(False):
      if time.monotonic() - t_wait > 20.0:
        raise TimeoutError("Timed out waiting for camerad VISION_STREAM_CABIN")
      time.sleep(0.1)
    cam_w, cam_h = vipc.width, vipc.height
    stride, y_height, uv_height, frame_size = get_nv12_info(cam_w, cam_h)
    print(f"Connected to cabin stream: {cam_w}x{cam_h} (stride={stride}, y_height={y_height})")

    sm = SubMaster(["driverStateV2", "extrinsicsCalibration"])
    calib = np.zeros(3, dtype=np.float32)

    y_frames = np.empty((args.count, cam_h, stride), dtype=np.uint8)
    calibs = np.empty((args.count, 3), dtype=np.float32)
    meta = []

    seen = 0
    saved = 0
    # Warm up 10 frames for auto-exposure / IR LED settling
    while saved < args.count:
      buf = vipc.recv()
      if buf is None:
        continue
      sm.update(0)
      if sm.updated["extrinsicsCalibration"]:
        calib[:] = np.array(sm["extrinsicsCalibration"].rpyCalib, dtype=np.float32)
      seen += 1
      if seen <= 10 or (seen % args.stride) != 0:
        continue

      raw = np.frombuffer(buf.data, dtype=np.uint8, count=cam_h * stride).reshape(cam_h, stride)
      y_frames[saved] = raw
      calibs[saved] = calib
      ds_info = None
      if sm.alive["driverStateV2"]:
        ds = sm["driverStateV2"]
        ld = ds.leftDriverData
        ds_info = {
          "frameId": int(ds.frameId),
          "gpuExecutionTime": float(ds.gpuExecutionTime),
          "modelExecutionTime": float(ds.modelExecutionTime),
          "wheelOnRightProb": float(ds.wheelOnRightProb),
          "faceProb": float(ld.faceProb),
          "faceOrientation": [float(x) for x in ld.faceOrientation],
          "facePosition": [float(x) for x in ld.facePosition],
          "leftBlinkProb": float(ld.leftBlinkProb),
          "rightBlinkProb": float(ld.rightBlinkProb),
          "sunglassesProb": float(ld.sunglassesProb),
          "phoneProb": float(ld.phoneProb),
          "sleepProb": float(ld.sleepProb),
        }
      meta.append({
        "idx": saved,
        "vipc_frame_id": int(vipc.frame_id),
        "y_mean": float(raw[:, :cam_w].mean()),
        "y_p95": float(np.percentile(raw[:, :cam_w], 95)),
        "driverStateV2": ds_info,
      })
      saved += 1
      if saved % 25 == 0 or saved == args.count:
        fp = ds_info["faceProb"] if ds_info else -1.0
        print(f"  Captured {saved}/{args.count} frames (y_mean={meta[-1]['y_mean']:.1f}, faceProb={fp:.2f})", flush=True)

    np.save(os.path.join(args.out, "y_frames.npy"), y_frames)
    np.save(os.path.join(args.out, "calibs.npy"), calibs)
    with open(os.path.join(args.out, "meta.json"), "w") as f:
      json.dump({"cam_w": cam_w, "cam_h": cam_h, "stride": stride, "frames": meta}, f, indent=2)
    print(f"Saved {saved} frames to {args.out} ({y_frames.nbytes/1e6:.1f} MB)")
  finally:
    if args.enable_driverview and not prev_dv:
      params.put_bool("IsDriverViewEnabled", False)
      print("Restored IsDriverViewEnabled=False")


if __name__ == "__main__":
  main()
