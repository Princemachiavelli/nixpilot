"""Run openpilot's models on a tinygrad device (default CUDA:PTX) and compare them with the CPU models.

  model-runner bench [--dev CUDA:PTX] [--float16] [--frames 20] [--seeds 3]
      Seeded random inputs: time per frame and output error against the CPU reference.
  model-runner replay [--dev CUDA:PTX] [--float16] [--route R] [--segment N] [--frames 60]
      Real camera frames of a route segment (default: the public demo route) through modeld and
      dmonitoringmodeld (openpilot's process replay), on the CPU reference and on --dev. Compares the plan.

The host build has the models compiled for CPU:LLVM (the reference). The models for --dev are compiled from the
same ONNX files and cached.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

TREE = Path(os.environ["OPENPILOT_TREE"])
MODELS = TREE / "openpilot/selfdrive/modeld/models"
COMPILER = TREE / "tinygrad_repo/examples/openpilot/compile_onnx.py"
# (onnx, reference pkl compiled by the host build)
MODEL_FILES = {
  "driving": ("driving_supercombo.onnx", "driving_tinygrad.pkl"),
  "dmonitoring": ("dmonitoring_model.onnx", "dmonitoring_model_tinygrad.pkl"),
}


def compile_tinygrad(out: Path, dev: str, float16: bool, args: list[str]):
  if out.exists():
    return
  out.parent.mkdir(parents=True, exist_ok=True)
  # tinygrad_repo first, as the modeld SConscript does (opendbc_repo also has an `examples` package)
  env = os.environ | {"DEV": dev, "PYTHONPATH": f"{TREE / 'tinygrad_repo'}:{os.environ['PYTHONPATH']}"} | ({"FLOAT16": "1"} if float16 else {})
  tmp = out.with_suffix(".tmp")
  print(f"compiling {out.name} for {dev} ...", flush=True)
  subprocess.run([sys.executable, *[a.replace("{out}", str(tmp)) for a in args]], env=env, check=True, stdout=subprocess.DEVNULL)
  tmp.rename(out)


def compile_model(onnx: Path, out: Path, dev: str, float16: bool):
  compile_tinygrad(out, dev, float16, [str(COMPILER), str(onnx), "{out}", "--out-of-band", "--benchmark-runs", "1"])


def compile_warps(cache: Path, dev: str, float16: bool):
  # the camera frame warps of modeld and dmonitoringmodeld, as in the modeld SConscript. modeld puts the
  # frames on the device of the model, so the warps must be compiled for the same device.
  from openpilot.common.transformations.camera import _ar_ox_fisheye, _os_fisheye
  from openpilot.common.transformations.model import MEDMODEL_INPUT_SIZE, DM_INPUT_SIZE
  from openpilot.system.camerad.cameras.nv12_info import get_nv12_info
  warp = str(COMPILER.parent / "compile_warp.py")
  for c in (_ar_ox_fisheye, _os_fisheye):
    stride, y_height, uv_height, frame_size = get_nv12_info(c.width, c.height)
    frame = f"{c.width},{c.height},{stride},{y_height},{uv_height}"
    # the driving warp gets the frame without the padding at the end, as modeld copies it (frame_copy_size)
    compile_tinygrad(cache / f"driving_warp_{c.width}x{c.height}_tinygrad.pkl", dev, float16,
                     [warp, "--frame", f"{frame},{stride * (y_height + uv_height)}", "--warp-to", "x".join(map(str, MEDMODEL_INPUT_SIZE)),
                      "--layout", "yuv420", "--frames", "2", "--output", "{out}"])
    compile_tinygrad(cache / f"dm_warp_{c.width}x{c.height}_tinygrad.pkl", dev, float16,
                     [warp, "--frame", f"{frame},{frame_size}", "--warp-to", "x".join(map(str, DM_INPUT_SIZE)),
                      "--layout", "luma", "--border-fill", "16", "--transform-device", "NPY", "--output", "{out}"])


def load(pkl: Path, dev: str):
  from tinygrad import Context
  from tinygrad_repo.examples.openpilot.helpers import load_pickle  # as openpilot's modeld/helpers.py
  with Context(DEV=dev):
    return load_pickle(pkl, out_of_band=True)


def run(art, seed: int, frames: int):
  from tinygrad import Tensor
  rng = np.random.default_rng(seed)
  inputs = {k: Tensor(rng.standard_normal(shape).astype(dt) if "float" in dt else rng.integers(0, 2, shape).astype(dt), device=dev).realize()
            for k, (shape, dt, dev) in art["input_specs"].items()}
  outputs = {k: Tensor.zeros(*shape, dtype=dt, device=dev).contiguous().realize() for k, (shape, dt, dev) in art["output_specs"].items()}
  times = []
  for _ in range(frames):
    t = time.perf_counter()
    art["run"](output_buffers=outputs, **inputs)
    result = {k: v.numpy() for k, v in outputs.items()}
    times.append(time.perf_counter() - t)
  # the first frames include warm-up
  return result, float(np.median(times[len(times) // 2:]))


DEMO_ROUTE = "5beb9b58bd12b691|0000010a--a51155e496"  # tools/replay/replay.h

# values for each modelV2 message: name -> function
PLAN_VALUES = {
  "desiredCurvature": lambda m: m.action.desiredCurvature,
  "desiredAcceleration": lambda m: m.action.desiredAcceleration,
  "velocity.x[0]": lambda m: m.velocity.x[0],
  "leadsV3[0].x[0]": lambda m: m.leadsV3[0].x[0],
  "leadsV3[0].prob": lambda m: m.leadsV3[0].prob,
  "laneLines[1].y[0]": lambda m: m.laneLines[1].y[0],
  "laneLineProbs[1]": lambda m: m.laneLineProbs[1],
}


def cache_dir(args) -> Path:
  return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "nixpilot/models" / TREE.name / \
    (args.dev.replace(":", "_") + ("-fp16" if args.float16 else ""))


def compile_all(args) -> Path:
  cache = cache_dir(args)
  print(f"tree: {TREE}\ncache: {cache}")
  for onnx, pkl in MODEL_FILES.values():
    compile_model(MODELS / onnx, cache / pkl, args.dev, args.float16)
  return cache


def bench(args):
  cache = compile_all(args)
  for name, (_, ref_pkl) in MODEL_FILES.items():
    ref, test = load(MODELS / ref_pkl, "CPU:LLVM"), load(cache / ref_pkl, args.dev)
    print(f"\n{name}:")
    for seed in range(args.seeds):
      ref_out, ref_t = run(ref, seed, 3)
      test_out, test_t = run(test, seed, args.frames)
      err = np.abs(test_out["outputs"].astype(np.float32) - ref_out["outputs"].astype(np.float32))
      print(f"  seed {seed}: {args.dev} {test_t * 1e3:7.2f} ms/frame (CPU {ref_t * 1e3:6.0f} ms), "
            f"max abs error {err.max():.2e} (output scale {np.abs(ref_out['outputs']).max():.1f}), "
            f"finite {bool(np.isfinite(test_out['outputs']).all())}")


def use_models(models_dir: Path, dev: str):
  # modeld and dmonitoringmodeld load their models with helpers.load_oob and the warps from helpers.MODELS_DIR.
  # replay_process starts them with multiprocessing (fork) and they import the helpers names after the fork,
  # so they get these values.
  import openpilot.selfdrive.modeld.helpers as helpers
  def load_oob(path, chestnut=False):
    assert not chestnut
    return load(models_dir / Path(path).name, dev)
  helpers.load_oob = load_oob
  helpers.MODELS_DIR = models_dir


def trim_logs(logs, frames, cameras, include_types):
  # as in openpilot/selfdrive/test/process_replay/model_replay.py, from the start of the segment
  msgs, counts = [], dict.fromkeys(cameras, 0)
  for m in sorted(logs, key=lambda m: m.logMonoTime):
    if m.which() in cameras:
      counts[m.which()] += 1
    msgs.append(m)
    if all(c == frames for c in counts.values()):
      break
  return msgs + [m for m in logs if m.which() in include_types]


def replay_models(lr, frs, frames):
  from openpilot.selfdrive.test.process_replay.process_replay import get_process_config, replay_process
  modeld_logs = trim_logs(lr, frames, {"narrowRoadCameraState", "wideRoadCameraState"},
                          {"narrowRoadEncodeIdx", "wideRoadEncodeIdx", "carParams", "carState", "carControl", "controlsState", "can"})
  dmodeld_logs = trim_logs(lr, frames, {"cabinCameraState"}, {"cabinEncodeIdx", "carParams", "can"})
  # upstream default (SEND_EXTRA_INPUTS=0): no calibration from the log, but the first one as the start state
  modeld_logs = [m for m in modeld_logs if m.which() != "extrinsicsCalibration"]
  dmodeld_logs = [m for m in dmodeld_logs if m.which() != "extrinsicsCalibration"]
  for s in ("extrinsicsCalibration", "deviceState"):
    msg = next(m for m in lr if m.which() == s).as_builder()
    msg.logMonoTime = lr[0].logMonoTime
    modeld_logs.insert(1, msg.as_reader())
    dmodeld_logs.insert(1, msg.as_reader())
  return (replay_process(get_process_config("modeld"), modeld_logs, frs) +
          replay_process(get_process_config("dmonitoringmodeld"), dmodeld_logs, frs))


def summarize(msgs):
  model = [m.modelV2 for m in msgs if m.which() == "modelV2"]
  dm = [m.driverStateV2 for m in msgs if m.which() == "driverStateV2"]
  return {
    "plan": {k: [float(f(m)) for m in model] for k, f in PLAN_VALUES.items()},
    "modelExecutionTime": [float(m.modelExecutionTime) for m in model][1:],
    "dmExecutionTime": [float(m.modelExecutionTime) for m in dm][1:],
  }


def replay(args):
  from openpilot.tools.lib.framereader import FrameReader
  from openpilot.tools.lib.logreader import LogReader
  from openpilot.tools.lib.route import Route

  cache = compile_all(args)
  compile_warps(cache, args.dev, args.float16)
  route = Route(args.route)
  seg = args.segment
  print(f"route {args.route}, segment {seg}, {args.frames} frames")
  lr = list(LogReader(route.log_paths()[seg]))
  frs = {
    "narrowRoadCameraState": FrameReader(route.camera_paths()[seg], pix_fmt="nv12", cache_size=args.frames),
    "wideRoadCameraState": FrameReader(route.ecamera_paths()[seg], pix_fmt="nv12", cache_size=args.frames),
    "cabinCameraState": FrameReader(route.dcamera_paths()[seg], pix_fmt="nv12", cache_size=args.frames),
  }
  for fr in frs.values():
    fr.get(0)  # decode once, both runs use the frame cache

  results = {}
  for label, models_dir, dev in (("CPU:LLVM", MODELS, "CPU:LLVM"), (args.dev, cache, args.dev)):
    print(f"\nreplay with {label} ...", flush=True)
    use_models(models_dir, dev)
    results[label] = summarize(replay_models(lr, frs, args.frames))

  ref, test = results["CPU:LLVM"], results[args.dev]
  print(f"\n{len(test['plan']['desiredCurvature'])} modelV2 messages. {args.dev} against CPU:LLVM:")
  print(f"  {'value':20s} {'max abs diff':>12s} {'mean abs diff':>13s} {'CPU range':>22s}")
  for k in PLAN_VALUES:
    a, b = np.array(test["plan"][k]), np.array(ref["plan"][k])
    n = min(len(a), len(b))
    d = np.abs(a[:n] - b[:n])
    print(f"  {k:20s} {d.max():12.2e} {d.mean():13.2e}   [{b.min():9.3f}, {b.max():9.3f}]")
  for k in ("modelExecutionTime", "dmExecutionTime"):
    print(f"  {k}: {args.dev} {np.mean(test[k]) * 1e3:.1f} ms, CPU {np.mean(ref[k]) * 1e3:.1f} ms (mean)")

  out = cache / f"replay-{args.route.replace('|', '_')}-{seg}-{args.frames}.json"
  out.write_text(json.dumps(results))
  print(f"\nresults: {out}")


def main():
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  sub = parser.add_subparsers(dest="command", required=True)
  for name in ("bench", "replay"):
    p = sub.add_parser(name)
    p.add_argument("--dev", default="CUDA:PTX", help="tinygrad device (default: CUDA:PTX, needs only the NVIDIA driver)")
    p.add_argument("--float16", action="store_true", help="compile with FLOAT16=1, like the device build")
  sub.choices["bench"].add_argument("--frames", type=int, default=20, help="frames for each seed")
  sub.choices["bench"].add_argument("--seeds", type=int, default=3, help="number of random input sets")
  sub.choices["replay"].add_argument("--route", default=DEMO_ROUTE, help="route name (default: the public demo route)")
  sub.choices["replay"].add_argument("--segment", type=int, default=2)
  sub.choices["replay"].add_argument("--frames", type=int, default=60, help="road camera frames (20 Hz)")
  args = parser.parse_args()
  {"bench": bench, "replay": replay}[args.command](args)


if __name__ == "__main__":
  main()
