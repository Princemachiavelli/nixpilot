"""Compile openpilot's models for a tinygrad device and compare them with the CPU models of the host build.

Usage: model-runner [--dev CUDA:PTX] [--float16] [--frames 20] [--seeds 3]

The host build has the models compiled for CPU:LLVM (the reference). This compiles the same ONNX files for
--dev (cached), runs both on the same seeded random inputs and prints the time per frame and the output error.
"""
import argparse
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


def compile_model(onnx: Path, out: Path, dev: str, float16: bool):
  if out.exists():
    return
  out.parent.mkdir(parents=True, exist_ok=True)
  env = os.environ | {"DEV": dev} | ({"FLOAT16": "1"} if float16 else {})
  tmp = out.with_suffix(".tmp")
  print(f"compiling {onnx.name} for {dev} ...", flush=True)
  subprocess.run([sys.executable, str(COMPILER), str(onnx), str(tmp), "--out-of-band", "--benchmark-runs", "1"],
                 env=env, check=True, stdout=subprocess.DEVNULL)
  tmp.rename(out)


def load(pkl: Path, dev: str):
  from tinygrad import Context
  from examples.openpilot.helpers import load_pickle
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


def main():
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--dev", default="CUDA:PTX", help="tinygrad device (default: CUDA:PTX, needs only the NVIDIA driver)")
  parser.add_argument("--float16", action="store_true", help="compile with FLOAT16=1, like the device build")
  parser.add_argument("--frames", type=int, default=20, help="frames to run for each seed")
  parser.add_argument("--seeds", type=int, default=3, help="number of random input sets")
  args = parser.parse_args()

  cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "nixpilot/models" / TREE.name / \
    (args.dev.replace(":", "_") + ("-fp16" if args.float16 else ""))
  print(f"tree: {TREE}\ncache: {cache}")

  for name, (onnx, ref_pkl) in MODEL_FILES.items():
    pkl = cache / ref_pkl
    compile_model(MODELS / onnx, pkl, args.dev, args.float16)
    ref, test = load(MODELS / ref_pkl, "CPU:LLVM"), load(pkl, args.dev)
    print(f"\n{name}:")
    for seed in range(args.seeds):
      ref_out, ref_t = run(ref, seed, 3)
      test_out, test_t = run(test, seed, args.frames)
      for k in ref_out:
        if k != "outputs":
          continue  # recurrent state outputs follow from the main output
        err = np.abs(test_out[k].astype(np.float32) - ref_out[k].astype(np.float32))
        scale = np.abs(ref_out[k]).max()
        print(f"  seed {seed}: {args.dev} {test_t * 1e3:7.2f} ms/frame (CPU {ref_t * 1e3:6.0f} ms), "
              f"max abs error {err.max():.2e} (output scale {scale:.1f}), finite {bool(np.isfinite(test_out[k]).all())}")


if __name__ == "__main__":
  main()
