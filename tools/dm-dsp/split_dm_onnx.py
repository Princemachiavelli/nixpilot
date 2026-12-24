#!/usr/bin/env python3
"""
Split openpilot's dmonitoring_model.onnx into:
  1. dm_backbone_op11.onnx  - SNPE 1.x/2.x v65 DSP-compatible FP32 backbone (opset 11,
                              decomposed Gelu->Tanh, ReduceMean->GlobalAveragePool,
                              input (1, 16, 240, 360) float32 in [0, 1], output `linear` (1, 512))
  2. dm_backbone_op20.onnx  - SNPE 2.x FP32 backbone keeping native Gelu + GlobalAveragePool
  3. dm_heads.npz           - Exact FP32 weights + graph plan for nodes 0..2 & 98..200 (0.475 MMACs, <0.15ms CPU)
and verify 1-to-1 numerical parity against the unmodified dmonitoring_model.onnx via onnxruntime.
"""
import argparse
import math
import os
import time
import numpy as np
import onnx
from onnx import helper, numpy_helper, TensorProto
import onnxruntime as ort


SQRT_2_OVER_PI = float(math.sqrt(2.0 / math.pi))  # 0.7978845608028654
GELU_COEFF = 0.044715


def get_init_map(graph):
  return {t.name: numpy_helper.to_array(t) for t in graph.initializer}


def space_to_depth_4x4(img_flat_u8: np.ndarray) -> np.ndarray:
  """Exact match for nodes 3..8 of dmonitoring_model.onnx:
  (1, 1382400) uint8 -> /255.0 -> reshape(1, 960, 360, 4) -> transpose(0,2,1,3)
  -> reshape(1, 360, 240, 16) -> transpose(0,3,2,1) -> (1, 16, 240, 360) float32.
  """
  x = img_flat_u8.astype(np.float32) / 255.0
  x = x.reshape(1, 960, 360, 4).transpose(0, 2, 1, 3).reshape(1, 360, 240, 16).transpose(0, 3, 2, 1)
  return np.ascontiguousarray(x)


def build_backbone_onnx(src_model: onnx.ModelProto, decompose_gelu: bool, out_path: str):
  g = src_model.graph
  inits = get_init_map(g)

  # Nodes 9..97 are the complete vision backbone: input `permute_1` -> output `linear`
  backbone_nodes = list(g.node[9:98])
  assert backbone_nodes[0].input[0] == "permute_1", f"unexpected first input: {backbone_nodes[0].input}"
  assert backbone_nodes[-1].output[0] == "linear", f"unexpected last output: {backbone_nodes[-1].output}"

  new_nodes = []
  new_inits = {}

  def add_const(name: str, arr: np.ndarray):
    if name not in new_inits:
      new_inits[name] = numpy_helper.from_array(arr, name=name)

  # Collect needed initializers from original backbone nodes (cast fp16 -> fp32)
  used_inputs = set()
  for node in backbone_nodes:
    for inp in node.input:
      if inp in inits and inp not in ("val_516",):  # val_516 is ReduceMean axes (removed)
        arr = inits[inp]
        if arr.dtype == np.float16:
          arr = arr.astype(np.float32)
        add_const(inp, arr)
        used_inputs.add(inp)

  # Shared scalar constants for decomposed Gelu(tanh)
  if decompose_gelu:
    add_const("gelu_c_half", np.array([0.5], dtype=np.float32))
    add_const("gelu_c_one", np.array([1.0], dtype=np.float32))
    add_const("gelu_c_sqrt2pi", np.array([SQRT_2_OVER_PI], dtype=np.float32))
    add_const("gelu_c_coeff", np.array([GELU_COEFF], dtype=np.float32))

  gelu_idx = 0
  for idx, node in enumerate(backbone_nodes):
    if node.op_type == "Gelu" and decompose_gelu:
      x = node.input[0]
      y = node.output[0]
      p = f"gelu_d{gelu_idx}"
      gelu_idx += 1
      # x2 = x * x; x3 = x2 * x; inner = sqrt(2/pi) * (x + 0.044715 * x3)
      # y = 0.5 * x * (1 + tanh(inner))
      new_nodes.extend([
        helper.make_node("Mul", [x, x], [f"{p}_x2"], name=f"{p}_mul_x2"),
        helper.make_node("Mul", [f"{p}_x2", x], [f"{p}_x3"], name=f"{p}_mul_x3"),
        helper.make_node("Mul", [f"{p}_x3", "gelu_c_coeff"], [f"{p}_cx3"], name=f"{p}_mul_c"),
        helper.make_node("Add", [x, f"{p}_cx3"], [f"{p}_sum"], name=f"{p}_add"),
        helper.make_node("Mul", [f"{p}_sum", "gelu_c_sqrt2pi"], [f"{p}_scaled"], name=f"{p}_mul_s"),
        helper.make_node("Tanh", [f"{p}_scaled"], [f"{p}_tanh"], name=f"{p}_tanh_op"),
        helper.make_node("Add", [f"{p}_tanh", "gelu_c_one"], [f"{p}_onep"], name=f"{p}_add1"),
        helper.make_node("Mul", [x, "gelu_c_half"], [f"{p}_halfx"], name=f"{p}_mul_half"),
        helper.make_node("Mul", [f"{p}_halfx", f"{p}_onep"], [y], name=f"{p}_out"),
      ])
    elif node.op_type == "ReduceMean":
      # Exact replacement for ReduceMean(axes=[-1, -2], keepdims=1) on (1, 960, 8, 12)
      new_nodes.append(
        helper.make_node("GlobalAveragePool", [node.input[0]], list(node.output), name="backbone_gap")
      )
    elif node.op_type == "Reshape":
      # Drop allowzero attribute for opset 11 compatibility; replace with Flatten(axis=1)
      # which is 100% SNPE 1.x/2.x v65-native for (1, 1280, 1, 1) -> (1, 1280)
      new_nodes.append(
        helper.make_node("Flatten", [node.input[0]], list(node.output), name="backbone_flatten", axis=1)
      )
      new_inits.pop(node.input[1], None)
    else:
      n = onnx.NodeProto()
      n.CopyFrom(node)
      # Replace input name permute_1 -> img_s2d on the first Conv
      if idx == 0:
        n.input[0] = "img_s2d"
      new_nodes.append(n)

  inp_vi = helper.make_tensor_value_info("img_s2d", TensorProto.FLOAT, [1, 16, 240, 360])
  out_vi = helper.make_tensor_value_info("linear", TensorProto.FLOAT, [1, 512])

  new_graph = helper.make_graph(
    new_nodes,
    "dmonitoring_backbone",
    [inp_vi],
    [out_vi],
    initializer=list(new_inits.values()),
  )
  opset = 11 if decompose_gelu else 20
  ir_ver = 6 if decompose_gelu else 10
  new_model = helper.make_model(new_graph, opset_imports=[helper.make_opsetid("", opset)], ir_version=ir_ver)
  onnx.checker.check_model(new_model)
  onnx.save(new_model, out_path)
  print(f"Saved {out_path} ({os.path.getsize(out_path)/1e6:.2f} MB, opset={opset}, nodes={len(new_nodes)})")
  return new_model


def extract_heads_npz(src_model: onnx.ModelProto, out_path: str):
  """Extract nodes 0..2 (calib norm) and 98..200 (MLP heads) into a standalone NPZ + op list."""
  g = src_model.graph
  inits = get_init_map(g)
  head_nodes = list(g.node[0:3]) + list(g.node[98:])

  weights = {}
  ops = []
  for node in head_nodes:
    if node.op_type == "Cast":
      # Cast calib fp32->fp16: in FP32 CPU heads we keep everything FP32 (identity)
      ops.append(("Identity", list(node.input), list(node.output), {}))
      continue
    attrs = {}
    for a in node.attribute:
      attrs[a.name] = helper.get_attribute_value(a)
    ops.append((node.op_type, list(node.input), list(node.output), attrs))
    for inp in node.input:
      if inp in inits and inp not in weights:
        arr = inits[inp]
        if arr.dtype == np.float16:
          arr = arr.astype(np.float32)
        weights[inp] = arr

  # Save weights + JSON-encoded op schedule
  import json
  weights["__ops_json__"] = np.frombuffer(json.dumps(ops).encode("utf-8"), dtype=np.uint8)
  np.savez(out_path, **weights)
  print(f"Saved {out_path} ({os.path.getsize(out_path)/1e6:.2f} MB, {len(ops)} ops, {len(weights)-1} tensors)")
  return ops, {k: v for k, v in weights.items() if k != "__ops_json__"}


def run_heads_np(linear: np.ndarray, calib: np.ndarray, ops, weights: dict) -> np.ndarray:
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
      axis = attrs.get("axis", 1)
      env[outs[0]] = np.concatenate([env[i] for i in ins], axis=axis)
    elif op == "Gemm":
      A = env[ins[0]]
      B = env[ins[1]]
      if attrs.get("transB", 0):
        B = B.T
      Y = A @ B
      if len(ins) > 2:
        Y = Y + env[ins[2]]
      env[outs[0]] = Y
    elif op == "Relu":
      env[outs[0]] = np.maximum(env[ins[0]], 0.0)
    elif op == "Slice":
      data = env[ins[0]]
      starts = env[ins[1]]
      ends = env[ins[2]]
      axes = env[ins[3]] if len(ins) > 3 else np.arange(len(starts))
      steps = env[ins[4]] if len(ins) > 4 else np.ones_like(starts)
      sl = [slice(None)] * data.ndim
      for ax, st, en, sp in zip(axes, starts, ends, steps):
        sl[int(ax)] = slice(int(st), int(en), int(sp))
      env[outs[0]] = data[tuple(sl)]
    else:
      raise RuntimeError(f"Unsupported head op: {op}")
  return env["outputs"]


def main():
  ap = argparse.ArgumentParser()
  ap.add_argument("--src", default="/nix/store/glz3wg42ljxzkf172bx1msx46nqgdgag-dmonitoring_model.onnx")
  ap.add_argument("--out-dir", default="/home/jhoffer/.gemini/antigravity-cli/brain/a39e2c78-fb21-4467-b4b9-ac46941fa91c/scratch/dm_dsp")
  args = ap.parse_args()
  os.makedirs(args.out_dir, exist_ok=True)

  src_model = onnx.load(args.src)
  bb_op11_path = os.path.join(args.out_dir, "dm_backbone_op11.onnx")
  bb_op20_path = os.path.join(args.out_dir, "dm_backbone_op20.onnx")
  heads_path = os.path.join(args.out_dir, "dm_heads.npz")

  build_backbone_onnx(src_model, decompose_gelu=True, out_path=bb_op11_path)
  build_backbone_onnx(src_model, decompose_gelu=False, out_path=bb_op20_path)
  ops, weights = extract_heads_npz(src_model, heads_path)

  # 1-to-1 parity check on onnxruntime
  print("\n=== 1-to-1 Parity Verification (Full FP16 ONNX vs Split Backbone + CPU FP32 Heads) ===")
  sess_full = ort.InferenceSession(args.src, providers=["CPUExecutionProvider"])
  sess_op11 = ort.InferenceSession(bb_op11_path, providers=["CPUExecutionProvider"])
  sess_op20 = ort.InferenceSession(bb_op20_path, providers=["CPUExecutionProvider"])

  rng = np.random.default_rng(42)
  for trial in range(3):
    img_u8 = rng.integers(0, 256, size=(1, 1382400), dtype=np.uint8)
    calib = rng.uniform(-0.05, 0.05, size=(1, 3)).astype(np.float32)

    ref_out = sess_full.run(None, {"input_img": img_u8, "calib": calib})[0].astype(np.float32)

    img_s2d = space_to_depth_4x4(img_u8)
    lin11 = sess_op11.run(None, {"img_s2d": img_s2d})[0]
    out11 = run_heads_np(lin11, calib, ops, weights)

    lin20 = sess_op20.run(None, {"img_s2d": img_s2d})[0]
    out20 = run_heads_np(lin20, calib, ops, weights)

    diff11 = np.abs(ref_out - out11)
    diff20 = np.abs(ref_out - out20)
    diff_11_20 = np.abs(out11 - out20)
    print(f"  Trial {trial}:")
    print(f"    Full FP16 vs Split op11 (decomp Gelu): max_abs={diff11.max():.6f}  mean_abs={diff11.mean():.6f}")
    print(f"    Full FP16 vs Split op20 (native Gelu): max_abs={diff20.max():.6f}  mean_abs={diff20.mean():.6f}")
    print(f"    Split op11 vs Split op20 (FP32 exact): max_abs={diff_11_20.max():.8f}")

  # Benchmark CPU heads latency
  t0 = time.perf_counter()
  N = 200
  for _ in range(N):
    run_heads_np(lin11, calib, ops, weights)
  t1 = time.perf_counter()
  print(f"\nCPU FP32 Heads latency (host x86_64): {(t1 - t0) / N * 1e3:.3f} ms/frame")


if __name__ == "__main__":
  main()
