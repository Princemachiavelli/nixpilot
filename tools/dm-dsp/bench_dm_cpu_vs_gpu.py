#!/usr/bin/env python3
"""
Run on comma4 (with nixpilot-powersave disabled):
  1. Benchmark GPU dm_warp_1344x760_tinygrad.pkl + dmonitoring_model_tinygrad.pkl
  2. Verify bit-exact parity of CPU libdm_prep.so vs GPU dm_warp_1344x760_tinygrad.pkl
  3. Benchmark CPU libdm_prep.so (u8 & f32 NHWC s2d) and CPU FP32 heads (dm_heads.npz) on comma4 ARM64!
"""
import ctypes, json, os, pickle, time
import numpy as np
from tinygrad.tensor import Tensor
from openpilot.selfdrive.modeld.helpers import MODELS_DIR, load_oob
from openpilot.common.transformations.model import dmonitoringmodel_intrinsics
from openpilot.common.transformations.camera import _os_fisheye
from openpilot.system.camerad.cameras.nv12_info import get_nv12_info


class DmWarpPlan(ctypes.Structure):
  _fields_ = [
    ("cam_w", ctypes.c_int), ("cam_h", ctypes.c_int), ("stride", ctypes.c_int),
    ("dst_w", ctypes.c_int), ("dst_h", ctypes.c_int), ("border_fill", ctypes.c_uint8),
    ("is_separable", ctypes.c_int),
    ("x_lut", ctypes.c_int16 * 1440),
    ("y_lut", ctypes.c_int16 * 960),
    ("full_lut", ctypes.c_int32 * (960 * 1440)),
  ]


def run_heads_np(linear, calib, ops, weights):
  env = dict(weights)
  env["linear"] = linear
  env["calib"] = calib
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
  return env["outputs"]


def main():
  cam_w, cam_h = _os_fisheye.width, _os_fisheye.height
  stride, y_height, uv_height, frame_size = get_nv12_info(cam_w, cam_h)
  M_inv = np.linalg.inv(np.dot(dmonitoringmodel_intrinsics, np.linalg.inv(_os_fisheye.intrinsics))).astype(np.float32)
  print(f"Camera: {cam_w}x{cam_h}, stride={stride}, frame_size={frame_size}")
  print(f"M_inv:\n{M_inv}")

  rng = np.random.default_rng(123)
  frame_np = rng.integers(0, 256, size=(frame_size,), dtype=np.uint8)

  # 1. GPU dm_warp reference
  with open(MODELS_DIR / f"dm_warp_{cam_w}x{cam_h}_tinygrad.pkl", "rb") as f:
    gpu_warp = pickle.load(f)["run"]
  jits = load_oob(MODELS_DIR / "dmonitoring_model_tinygrad.pkl")
  dev = jits["input_specs"]["input_img"][2]
  frame_gpu = Tensor(frame_np, device=dev).realize()
  M_npy = Tensor(M_inv, device="NPY")
  calib_gpu = Tensor(np.zeros((1, 3), dtype=np.float32), device=dev).realize()
  outputs = {k: Tensor(np.zeros(s, dtype=dt), device=d).realize() for k, (s, dt, d) in jits["output_specs"].items()}

  # Warmup + capture GPU warp output
  warped_gpu = gpu_warp(input_frame=frame_gpu, M_inv=M_npy)
  warped_gpu_np = warped_gpu.numpy().reshape(960, 1440)

  # Benchmark GPU warp & GPU model
  t_warp = []
  t_total = []
  for _ in range(20):
    t0 = time.perf_counter()
    w = gpu_warp(input_frame=frame_gpu, M_inv=M_npy)
    w.device and None
    jits["run"](output_buffers=outputs, input_img=w, calib=calib_gpu)
    out = outputs["outputs"].numpy()
    t1 = time.perf_counter()
    t_total.append((t1 - t0) * 1e3)
  for _ in range(20):
    t0 = time.perf_counter()
    w = gpu_warp(input_frame=frame_gpu, M_inv=M_npy)
    _ = w.numpy()
    t1 = time.perf_counter()
    t_warp.append((t1 - t0) * 1e3)
  print(f"GPU dm_warp (with sync):       p50={np.median(t_warp):.2f} ms  min={np.min(t_warp):.2f} ms")
  print(f"GPU dm_warp + dmonitoring:     p50={np.median(t_total):.2f} ms  min={np.min(t_total):.2f} ms")

  # 2. CPU libdm_prep.so parity & benchmark
  lib = ctypes.CDLL("/dev/shm/dm_test/libdm_prep.so")
  plan = DmWarpPlan()
  M_c = (ctypes.c_float * 9)(*M_inv.reshape(-1))
  lib.dm_warp_init(ctypes.byref(plan), cam_w, cam_h, stride, M_c, 16)
  print(f"CPU dm_warp separable={plan.is_separable}")

  warped_cpu = np.empty((960, 1440), dtype=np.uint8)
  lib.dm_warp_luma_u8(ctypes.byref(plan), frame_np.ctypes.data_as(ctypes.c_void_p),
                      warped_cpu.ctypes.data_as(ctypes.c_void_p))
  mismatches = int(np.sum(warped_cpu != warped_gpu_np))
  max_diff = int(np.max(np.abs(warped_cpu.astype(np.int16) - warped_gpu_np.astype(np.int16))))
  print(f"CPU vs GPU dm_warp parity: mismatches={mismatches}/{960*1440} max_pixel_diff={max_diff}")

  # Check fused s2d NHWC parity against ONNX nodes 3..8 reference!
  s2d_nhwc_f32 = np.empty((240, 360, 16), dtype=np.float32)
  lib.dm_warp_s2d_nhwc_f32(ctypes.byref(plan), frame_np.ctypes.data_as(ctypes.c_void_p),
                           s2d_nhwc_f32.ctypes.data_as(ctypes.c_void_p))
  ref_s2d_nchw = (warped_gpu_np.astype(np.float32) / 255.0).reshape(1, 960, 360, 4).transpose(0, 2, 1, 3).reshape(1, 360, 240, 16).transpose(0, 3, 2, 1)
  ref_s2d_nhwc = ref_s2d_nchw[0].transpose(1, 2, 0)
  print(f"Fused s2d NHWC f32 max_abs_err vs ONNX nodes 3..8: {np.max(np.abs(s2d_nhwc_f32 - ref_s2d_nhwc)):.8f}")

  # Benchmark CPU s2d f32 and u8
  s2d_nhwc_u8 = np.empty((240, 360, 16), dtype=np.uint8)
  for label, fn, buf in [
    ("CPU fused dm_warp+s2d (f32 NHWC)", lib.dm_warp_s2d_nhwc_f32, s2d_nhwc_f32),
    ("CPU fused dm_warp+s2d (u8  NHWC)", lib.dm_warp_s2d_nhwc_u8, s2d_nhwc_u8),
  ]:
    ts = []
    for _ in range(50):
      t0 = time.perf_counter()
      fn(ctypes.byref(plan), frame_np.ctypes.data_as(ctypes.c_void_p), buf.ctypes.data_as(ctypes.c_void_p))
      ts.append((time.perf_counter() - t0) * 1e3)
    print(f"{label}: p50={np.median(ts):.2f} ms  min={np.min(ts):.2f} ms")

  # 3. Benchmark CPU FP32 heads on comma4 ARM64
  npz = np.load("/dev/shm/dm_test/dm_heads.npz")
  ops = json.loads(bytes(npz["__ops_json__"]).decode("utf-8"))
  weights = {k: npz[k] for k in npz.files if k != "__ops_json__"}
  lin = rng.standard_normal((1, 512)).astype(np.float32)
  cal = np.zeros((1, 3), dtype=np.float32)
  _ = run_heads_np(lin, cal, ops, weights)
  ts = []
  for _ in range(100):
    t0 = time.perf_counter()
    _ = run_heads_np(lin, cal, ops, weights)
    ts.append((time.perf_counter() - t0) * 1e3)
  print(f"CPU FP32 Heads (comma4 ARM64): p50={np.median(ts):.3f} ms  min={np.min(ts):.3f} ms")


if __name__ == "__main__":
  main()
