#!/usr/bin/env python3
"""
Compare SNPE 2.13.4 Hexagon v65 CDSP backbone outputs (+ FP32 CPU heads) 1-to-1
against the exact FP16 ONNX reference outputs across all 60 held-out posed cabin frames!
"""
import argparse, base64, json, pickle, sys
import numpy as np


def run_heads_np(linear, calib, ops, weights):
  env = dict(weights)
  env["linear"] = linear.astype(np.float32)
  env["calib"] = calib.astype(np.float32).reshape(1, 3)
  for op, ins, outs, attrs in ops:
    if op == "Identity":
      env[outs[0]] = env[ins[0]]
    elif op == "Sub":
      env[outs[0]] = env[ins[0]] - env[ins[1]]
    elif op == "Mul":
      env[outs[0]] = env[ins[0]] * env[ins[1]]
    elif op == "Concat":
      env[outs[0]] = np.concatenate([env[i] for i in ins], axis=attrs.get("axis", 1))
    elif op == "Gemm":
      B = env[ins[1]].T if attrs.get("transB", 0) else env[ins[1]]
      Y = env[ins[0]] @ B
      if len(ins) > 2:
        Y = Y + env[ins[2]]
      env[outs[0]] = Y
    elif op == "Relu":
      env[outs[0]] = np.maximum(env[ins[0]], 0.0)
    elif op == "Slice":
      data = env[ins[0]]
      starts, ends = env[ins[1]], env[ins[2]]
      axes = env[ins[3]] if len(ins) > 3 else np.arange(len(starts))
      steps = env[ins[4]] if len(ins) > 4 else np.ones_like(starts)
      sl = [slice(None)] * data.ndim
      for ax, st, en, sp in zip(axes, starts, ends, steps):
        sl[int(ax)] = slice(int(st), int(en), int(sp))
      env[outs[0]] = data[tuple(sl)]
  return env["outputs"][0]


def sig(x):
  return 1.0 / (1.0 + np.exp(-np.clip(x, -40.0, 40.0)))


def parse_all(raw_batch, slices):
  # raw_batch: (N, D)
  d = {}
  d["wheel_on_right"] = sig(raw_batch[:, slices["wheel_on_right"]][:, 0])
  fd = raw_batch[:, slices["face_descs_lhd"]]
  d["pitch_deg"] = np.degrees(fd[:, 0])
  d["yaw_deg"] = np.degrees(fd[:, 1])
  d["roll_deg"] = np.degrees(fd[:, 2])
  d["pos_x"] = fd[:, 3]
  d["pos_y"] = fd[:, 4]
  for k in ["face_prob", "left_eye_prob", "right_eye_prob", "left_blink_prob",
            "right_blink_prob", "sunglasses_prob", "using_phone_prob", "sleep_prob"]:
    d[k] = sig(raw_batch[:, slices[f"{k}_lhd"]][:, 0])
  return d


def main():
  ap = argparse.ArgumentParser()
  ap.add_argument("--eval-npz", required=True)
  ap.add_argument("--heads-npz", required=True)
  ap.add_argument("--onnx-meta", default="/nix/store/glz3wg42ljxzkf172bx1msx46nqgdgag-dmonitoring_model.onnx")
  ap.add_argument("--variants", nargs="+", required=True, help="name:path_to_linear_f32.bin")
  args = ap.parse_args()

  import onnx
  m = onnx.load(args.onnx_meta)
  slices = pickle.loads(base64.b64decode({p.key: p.value for p in m.metadata_props}["output_slices"]))

  ev = np.load(args.eval_npz)
  ref_raw = ev["ref_outputs"]  # (60, D)
  N = ref_raw.shape[0]
  ref = parse_all(ref_raw, slices)
  face_mask = ref["face_prob"] > 0.5

  h = np.load(args.heads_npz)
  ops = json.loads(bytes(h["__ops_json__"]).decode("utf-8"))
  weights = {k: h[k] for k in h.files if k != "__ops_json__"}
  calib = np.zeros((1, 3), dtype=np.float32)

  print(f"=== 1-to-1 Parity across {N} held-out posed cabin frames ({int(face_mask.sum())} face-present) ===")
  header = f"{'Variant':22s} | {'pitch°':>6s} {'yaw°':>6s} {'roll°':>6s} | {'posX':>6s} {'posY':>6s} | {'faceP':>6s} {'blinkP':>6s} {'sgP':>6s} {'phoneP':>6s} {'sleepP':>6s}"
  print(header)
  print("-" * len(header))

  for spec in args.variants:
    name, path = spec.split(":", 1)
    lin = np.fromfile(path, dtype=np.float32).reshape(N, 512)
    outs = np.stack([run_heads_np(lin[i:i+1], calib, ops, weights) for i in range(N)])
    cur = parse_all(outs, slices)
    mae = lambda k, mask=None: float(np.mean(np.abs(cur[k][mask] - ref[k][mask]))) if mask is not None else float(np.mean(np.abs(cur[k] - ref[k])))
    blink_mae = 0.5 * (mae("left_blink_prob", face_mask) + mae("right_blink_prob", face_mask))
    print(f"{name:22s} | {mae('pitch_deg', face_mask):6.2f} {mae('yaw_deg', face_mask):6.2f} {mae('roll_deg', face_mask):6.2f} | "
          f"{mae('pos_x', face_mask):6.4f} {mae('pos_y', face_mask):6.4f} | "
          f"{mae('face_prob'):6.4f} {blink_mae:6.4f} {mae('sunglasses_prob', face_mask):6.4f} "
          f"{mae('using_phone_prob', face_mask):6.4f} {mae('sleep_prob', face_mask):6.4f}")

    # Also print max errors for key safety/gaze metrics
    yaw_p95 = float(np.percentile(np.abs(cur["yaw_deg"][face_mask] - ref["yaw_deg"][face_mask]), 95))
    pitch_p95 = float(np.percentile(np.abs(cur["pitch_deg"][face_mask] - ref["pitch_deg"][face_mask]), 95))
    face_agree = float(np.mean((cur["face_prob"] > 0.5) == (ref["face_prob"] > 0.5))) * 100.0
    print(f"  -> p95 pitch={pitch_p95:.2f}° yaw={yaw_p95:.2f}° | face>0.5 agree={face_agree:.1f}% | raw_logit_mae={np.mean(np.abs(outs - ref_raw)):.4f}")


if __name__ == "__main__":
  main()
