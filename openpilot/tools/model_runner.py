"""Run openpilot's models on a tinygrad device (default CUDA:PTX) and compare them with the CPU models.

  model-runner bench [--dev CUDA:PTX] [--float16] [--frames 20] [--seeds 3]
      Seeded random inputs: time per frame and output error against the CPU reference.
  model-runner replay [--dev CUDA:PTX] [--float16] [--route R] [--segments 0-15|all] [--frames 60] [--no-cpu]
      Real camera frames of route segments (default: the public demo route) through modeld and
      dmonitoringmodeld (openpilot's process replay), on the CPU reference and on --dev. Compares the plan.
      Results for each segment: ~/.cache/nixpilot/replay/<patchset>/<route>/ (reused when the tree is the same).
  model-runner compare A B [--dev CUDA:PTX] [--route R]
      The replay results of patchsets A and B on the same segments: plan differences for each device.
  model-runner process-test [test_processes.py options, e.g. --whitelist-cars SUBARU]
      openpilot's process replay regression test (selfdrive/test/process_replay/test_processes.py): card,
      controlsd, plannerd, radard, dmonitoringd and the localizers on the CI segments of each car brand, compared
      with the reference outputs of upstream CI (github.com/commaai/ci-artifacts). Writes the logs and diff.txt
      to ~/.cache/nixpilot/process-replay/<patchset>/.
  model-runner run MODULE [--dev CUDA:PTX] [--float16]
      Start a model process (openpilot.selfdrive.modeld.modeld or .dmonitoringmodeld) with the models and warps
      for --dev, e.g. on the camera frames of `replay` (ui-replay --live).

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
PATCHSET = os.environ.get("NIXPILOT_PATCHSET", TREE.name)
MODELS = TREE / "openpilot/selfdrive/modeld/models"
COMPILER = TREE / "tinygrad_repo/examples/openpilot/compile_onnx.py"
# (onnx, reference artifact compiled by the host build)
_ARTIFACT_EXT = (
    ".safetensors"
    if (MODELS / "driving_tinygrad.safetensors").exists()
    or not (MODELS / "driving_tinygrad.pkl").exists()
    else ".pkl"
)
MODEL_FILES = {
    "driving": ("driving_supercombo.onnx", f"driving_tinygrad{_ARTIFACT_EXT}"),
    "dmonitoring": (
        "dmonitoring_model.onnx",
        f"dmonitoring_model_tinygrad{_ARTIFACT_EXT}",
    ),
}
# NIXPILOT_DRIVING_ONNX: another driving model with the inputs of the tree's model, e.g. the chestnut model of
# openpilot 1.0 (Springbok, commaai/openpilot_driving_models on Hugging Face; the tree has it only compiled for
# chestnut's AMD GPU). modeld loads it as its normal driving model (modelV2.big stays false).
DRIVING_ONNX = (
    Path(os.environ["NIXPILOT_DRIVING_ONNX"])
    if os.environ.get("NIXPILOT_DRIVING_ONNX")
    else None
)


def compile_tinygrad(
    out: Path,
    dev: str,
    float16: bool,
    args: list[str],
    env: dict[str, str] | None = None,
):
    if out.exists():
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    # tinygrad_repo first, as the modeld SConscript does (opendbc_repo also has an `examples` package)
    env = (
        os.environ
        | {
            "DEV": dev,
            "PYTHONPATH": f"{TREE / 'tinygrad_repo'}:{os.environ['PYTHONPATH']}",
        }
        | ({"FLOAT16": "1"} if float16 else {})
        | (env or {})
    )
    tmp = out.with_suffix(".tmp")
    print(f"compiling {out.name} for {dev} ...", flush=True)
    # in the cache directory: dump_pickle writes a temporary file to the current directory
    try:
        subprocess.run(
            [sys.executable, *[a.replace("{out}", str(tmp)) for a in args]],
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
            cwd=out.parent,
        )
        tmp.rename(out)
    finally:
        tmp.unlink(missing_ok=True)


def compile_model(onnx: Path, out: Path, dev: str, float16: bool):
    args = [str(COMPILER), str(onnx), "{out}", "--benchmark-runs", "1"]
    if out.suffix == ".pkl":
        args.insert(3, "--out-of-band")
    if not is_big(onnx):
        return compile_tinygrad(out, dev, float16, args)
    # a big model (Springbok, 766 MB). This tinygrad hangs, fails or cannot save it otherwise:
    # - copy=0: the DISK -> GPU copy with io_uring stages 2 chunks of 64 MB (ops_disk.py SLOTS, CHUNK_SZ), and on CUDA the
    #   GPU part starts only after the CPU part, which waits for a free slot at the third chunk: no progress after the
    #   kernel compile, with weights above 128 MB
    # - PARALLEL=0: the compile pool pickles the graph of the model (RecursionError)
    # - the JIT pickle (dump_pickle) is deeper than the recursion limit: a high limit, in a thread with a large stack
    # FLOAT16=1 as the device build (its weights are FP16): on the RTX 3070 Ti 27.8 ms for each run, 61.7 ms in FP32
    # (modeld has 50 ms at 20 Hz)
    env = {"PARALLEL": "0", "FLOAT16": "1"}
    if "copy=" not in dev:
        dev = f"{dev}{':' * (3 - dev.count(':'))}copy=0"
    compile_tinygrad(out, dev, float16, ["-c", BIG_COMPILE, *args], env)


BIG_ONNX = 256 << 20


def is_big(onnx: Path) -> bool:
    return onnx.stat().st_size > BIG_ONNX


BIG_COMPILE = """import runpy, sys, threading
sys.setrecursionlimit(1_000_000)
threading.stack_size(1 << 30)
sys.argv = sys.argv[1:]
exc = []
def _run():
    try:
        runpy.run_path(sys.argv[0], run_name="__main__")
    except BaseException as e:
        exc.append(e)
t = threading.Thread(target=_run)
t.start()
t.join()
if exc:
    raise exc[0]"""


# StarPilot: the bundled driving model ch3 is an artifact of StarPilot's compiler (with its warps), as the host
# build makes it for CPU:LLVM (pkgs/starpilot/compile_pc.py: the tinygrad of the tree, not its legacy runtime)
STARPILOT_COMPILER = TREE / "openpilot/starpilot/models/compile.py"
STARPILOT_COMPILE = """import sys
from openpilot.starpilot.models.runtime_bridge import runtime
runtime.require_compiler = lambda: None
from openpilot.starpilot.models import compile
sys.exit(compile.main())"""


def compile_starpilot(cache: Path, dev: str, float16: bool):
    out = cache / "ch3_driving_tinygrad.pkl"
    if out.exists():
        return
    # tinygrad's disk device opens the ONNX file for writing: a copy, the tree is read-only
    onnx = cache / "driving_supercombo.onnx"
    cache.mkdir(parents=True, exist_ok=True)
    try:
        onnx.write_bytes((MODELS / onnx.name).read_bytes())
        compile_tinygrad(
            out,
            dev,
            float16,
            [
                "-c",
                STARPILOT_COMPILE,
                "--model-type",
                "supercombo",
                "--model-size",
                "512x256",
                "--camera-resolutions",
                "1928x1208",
                "1344x760",
                "--behavior-version",
                "v16",
                "--output",
                "{out}",
                "--out-of-band",
                "--image-history-pipeline",
                "policy",
                "--supercombo-onnx",
                str(onnx),
            ],
        )
    finally:
        onnx.unlink(missing_ok=True)


def compile_warps(cache: Path, dev: str, float16: bool):
    # the camera frame warps of modeld and dmonitoringmodeld, as in the modeld SConscript. modeld puts the
    # frames on the device of the model, so the warps must be compiled for the same device.
    from openpilot.common.transformations.camera import _ar_ox_fisheye, _os_fisheye
    from openpilot.common.transformations.model import (
        DM_INPUT_SIZE,
        MEDMODEL_INPUT_SIZE,
    )
    from openpilot.system.camerad.cameras.nv12_info import get_nv12_info

    warp = str(COMPILER.parent / "compile_warp.py")
    for c in (_ar_ox_fisheye, _os_fisheye):
        stride, y_height, uv_height, frame_size = get_nv12_info(c.width, c.height)
        frame = f"{c.width},{c.height},{stride},{y_height},{uv_height}"
        # the driving warp gets the frame without the padding at the end, as modeld copies it (frame_copy_size)
        compile_tinygrad(
            cache / f"driving_warp_{c.width}x{c.height}_tinygrad{_ARTIFACT_EXT}",
            dev,
            float16,
            [
                warp,
                "--frame",
                f"{frame},{stride * (y_height + uv_height)}",
                "--warp-to",
                "x".join(map(str, MEDMODEL_INPUT_SIZE)),
                "--layout",
                "yuv420",
                "--frames",
                "2",
                "--output",
                "{out}",
            ],
        )
        compile_tinygrad(
            cache / f"dm_warp_{c.width}x{c.height}_tinygrad{_ARTIFACT_EXT}",
            dev,
            float16,
            [
                warp,
                "--frame",
                f"{frame},{frame_size}",
                "--warp-to",
                "x".join(map(str, DM_INPUT_SIZE)),
                "--layout",
                "luma",
                "--border-fill",
                "16",
                "--transform-device",
                "NPY",
                "--output",
                "{out}",
            ],
        )


def load(path: Path, dev: str):
    if path.suffix == ".safetensors":
        from tinygrad import Context

        with Context(DEV=dev):
            from tinygrad_repo.examples.openpilot.helpers import load_artifact

            return load_artifact(str(path))
    # tinygrad_repo/examples/openpilot/helpers.py load_pickle (as openpilot's modeld/helpers.py), with one change:
    # it copies the weights from a DISK tensor of the file to the device. On CUDA that copy is sometimes wrong
    # (some ten thousand bytes differ, also after a synchronize): the models then give NaN or wrong outputs for
    # the life of the process (modeld: about 3 of 4 starts). Read the file with numpy and copy from host memory.
    import io
    import pickle
    import struct

    from tinygrad import Context, Device, Tensor

    pkl = path
    with Context(DEV=dev):
        with open(pkl, "rb") as f:
            opcodes = f.read(struct.unpack("<q", f.read(8))[0])
            offset = f.tell()
        weights = Tensor(
            np.fromfile(pkl, dtype=np.uint8, offset=offset), device=Device.DEFAULT
        ).realize()
        Device[Device.DEFAULT].synchronize()
        if os.environ.get("NIXPILOT_NAN_DEBUG"):
            # the weights on the device must be the bytes of the file
            dev_bytes = weights.numpy().view(np.uint8).reshape(-1)
            if not np.array_equal(
                dev_bytes, np.fromfile(pkl, dtype=np.uint8, offset=offset)
            ):
                print(
                    f"nan-debug: load {pkl.name}: the weights on the device are not the bytes of the file",
                    flush=True,
                )
        buffers = weights.uop.buffer
        u = pickle.Unpickler(io.BytesIO(opcodes))
        u.persistent_load = lambda pid: buffers.view(*pid)
        return u.load()


def run(art, seed: int, frames: int):
    from tinygrad import Tensor

    rng = np.random.default_rng(seed)
    inputs = {
        k: Tensor(
            rng.standard_normal(shape).astype(dt)
            if "float" in dt
            else rng.integers(0, 2, shape).astype(dt),
            device=dev,
        ).realize()
        for k, (shape, dt, dev) in art["input_specs"].items()
    }
    outputs = {
        k: Tensor.zeros(*shape, dtype=dt, device=dev).contiguous().realize()
        for k, (shape, dt, dev) in art["output_specs"].items()
    }
    times = []
    for _ in range(frames):
        t = time.perf_counter()
        art["run"](output_buffers=outputs, **inputs)
        result = {k: v.numpy() for k, v in outputs.items()}
        times.append(time.perf_counter() - t)
    # the first frames include warm-up
    return result, float(np.median(times[len(times) // 2 :]))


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
    return (
        Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        / "nixpilot/models"
        / TREE.name
        / (
            args.dev.replace(":", "_")
            + ("-fp16" if args.float16 else "")
            + (f"-{DRIVING_ONNX.name}" if DRIVING_ONNX else "")
            + ("-fp16" if DRIVING_ONNX and is_big(DRIVING_ONNX) else "")
        )
    )


def compile_all(args) -> Path:
    cache = cache_dir(args)
    print(f"tree: {TREE}\ncache: {cache}")
    for name, (onnx, pkl) in MODEL_FILES.items():
        compile_model(
            DRIVING_ONNX if name == "driving" and DRIVING_ONNX else MODELS / onnx,
            cache / pkl,
            args.dev,
            args.float16,
        )
    if STARPILOT_COMPILER.exists():
        compile_starpilot(cache, args.dev, args.float16)
    return cache


def bench(args):
    cache = compile_all(args)
    for name, (_, ref_pkl) in MODEL_FILES.items():
        ref, test = load(MODELS / ref_pkl, "CPU:LLVM"), load(cache / ref_pkl, args.dev)
        print(f"\n{name}:")
        for seed in range(args.seeds):
            ref_out, ref_t = run(ref, seed, 3)
            test_out, test_t = run(test, seed, args.frames)
            err = np.abs(
                test_out["outputs"].astype(np.float32)
                - ref_out["outputs"].astype(np.float32)
            )
            print(
                f"  seed {seed}: {args.dev} {test_t * 1e3:7.2f} ms/frame (CPU {ref_t * 1e3:6.0f} ms), "
                f"max abs error {err.max():.2e} (output scale {np.abs(ref_out['outputs']).max():.1f}), "
                f"finite {bool(np.isfinite(test_out['outputs']).all())}"
            )


def use_models(models_dir: Path, dev: str):
    # modeld and dmonitoringmodeld load their models with helpers.load_model (or legacy load_oob) and MODELS_DIR.
    from openpilot.selfdrive.modeld import helpers

    def load_oob(path, chestnut=False):
        assert not chestnut
        return load(models_dir / Path(path).name, dev)

    def load_model(name, chestnut=False):
        assert not chestnut
        return load(models_dir / f"{name}_tinygrad{_ARTIFACT_EXT}", dev)

    helpers.load_oob = load_oob
    helpers.load_model = load_model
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
    from openpilot.selfdrive.test.process_replay.process_replay import (
        get_process_config,
        replay_process,
    )

    modeld_logs = trim_logs(
        lr,
        frames,
        {"narrowRoadCameraState", "wideRoadCameraState"},
        {
            "narrowRoadEncodeIdx",
            "wideRoadEncodeIdx",
            "carParams",
            "carState",
            "carControl",
            "controlsState",
            "can",
        },
    )
    dmodeld_logs = trim_logs(
        lr, frames, {"cabinCameraState"}, {"cabinEncodeIdx", "carParams", "can"}
    )
    # upstream default (SEND_EXTRA_INPUTS=0): no calibration from the log, but the first one as the start state
    modeld_logs = [m for m in modeld_logs if m.which() != "extrinsicsCalibration"]
    dmodeld_logs = [m for m in dmodeld_logs if m.which() != "extrinsicsCalibration"]
    for s in ("extrinsicsCalibration", "deviceState"):
        msg = next(m for m in lr if m.which() == s).as_builder()
        msg.logMonoTime = lr[0].logMonoTime
        modeld_logs.insert(1, msg.as_reader())
        dmodeld_logs.insert(1, msg.as_reader())
    return replay_process(
        get_process_config("modeld"), modeld_logs, frs
    ) + replay_process(get_process_config("dmonitoringmodeld"), dmodeld_logs, frs)


def summarize(msgs):
    model = [m.modelV2 for m in msgs if m.which() == "modelV2"]
    dm = [m.driverStateV2 for m in msgs if m.which() == "driverStateV2"]
    return {
        "plan": {k: [float(f(m)) for m in model] for k, f in PLAN_VALUES.items()},
        "modelExecutionTime": [float(m.modelExecutionTime) for m in model][1:],
        "dmExecutionTime": [float(m.modelExecutionTime) for m in dm][1:],
    }


def results_dir(patchset: str, route: str) -> Path:
    return (
        Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        / "nixpilot/replay"
        / patchset
        / route.replace("|", "_")
    )


def parse_segments(spec: str, route) -> list[int]:
    if spec == "all":
        return [s.name.segment_num for s in route.segments]
    segs = []
    for part in spec.split(","):
        a, _, b = part.partition("-")
        segs += range(int(a), int(b or a) + 1)
    return segs


def print_diffs(title: str, a: dict, b: dict):
    # a, b: value name -> list per message. Differences of a against b.
    print(f"  {title}")
    print(
        f"    {'value':20s} {'max abs diff':>12s} {'mean abs diff':>13s} {'range of b':>22s}"
    )
    for k in PLAN_VALUES:
        x, y = np.array(a[k]), np.array(b[k])
        n = min(len(x), len(y))
        if n == 0:
            continue
        d = np.abs(x[:n] - y[:n])
        print(
            f"    {k:20s} {d.max():12.2e} {d.mean():13.2e}   [{y.min():9.3f}, {y.max():9.3f}]"
        )


def replay_segment(args, route, seg: int, cache: Path) -> dict:
    from openpilot.tools.lib.framereader import FrameReader
    from openpilot.tools.lib.logreader import LogReader

    lr = list(LogReader(route.log_paths()[seg]))
    frs = {
        "narrowRoadCameraState": FrameReader(
            route.camera_paths()[seg], pix_fmt="nv12", cache_size=args.frames
        ),
        "wideRoadCameraState": FrameReader(
            route.ecamera_paths()[seg], pix_fmt="nv12", cache_size=args.frames
        ),
        "cabinCameraState": FrameReader(
            route.dcamera_paths()[seg], pix_fmt="nv12", cache_size=args.frames
        ),
    }
    for fr in frs.values():
        fr.get(0)  # decode once, both runs use the frame cache

    results = {
        "tree": TREE.name,
        "route": args.route,
        "segment": seg,
        "frames": args.frames,
    }
    runs = ([("CPU:LLVM", MODELS, "CPU:LLVM")] if not args.no_cpu else []) + [
        (args.dev, cache, args.dev)
    ]
    for label, models_dir, dev in runs:
        print(f"  replay with {label} ...", flush=True)
        use_models(models_dir, dev)
        results[label] = summarize(replay_models(lr, frs, args.frames))
    return results


def replay(args):
    from openpilot.tools.lib.route import Route

    cache = compile_all(args)
    compile_warps(cache, args.dev, args.float16)
    route = Route(args.route)
    out_dir = results_dir(PATCHSET, args.route)
    out_dir.mkdir(parents=True, exist_ok=True)
    for seg in parse_segments(args.segments, route):
        out = (
            out_dir
            / f"{seg:03d}-{args.frames}-{args.dev.replace(':', '_')}{'-fp16' if args.float16 else ''}.json"
        )
        if out.exists():
            results = json.loads(out.read_text())
            if results.get("tree") == TREE.name:
                print(f"segment {seg}: cached ({out})")
                continue
        if None in (
            route.log_paths()[seg],
            route.camera_paths()[seg],
            route.ecamera_paths()[seg],
            route.dcamera_paths()[seg],
        ):
            print(f"segment {seg}: files missing, skipped")
            continue
        print(f"segment {seg}: {args.frames} frames", flush=True)
        results = replay_segment(args, route, seg, cache)
        if "CPU:LLVM" in results:
            print_diffs(
                f"{args.dev} against CPU:LLVM",
                results[args.dev]["plan"],
                results["CPU:LLVM"]["plan"],
            )
        for k in ("modelExecutionTime", "dmExecutionTime"):
            print(
                f"  {k} {args.dev}: {np.mean(results[args.dev][k]) * 1e3:.1f} ms (mean)"
            )
        out.write_text(json.dumps(results))
    print(f"\nresults: {out_dir}")
    summary(out_dir, args.dev)


def load_results(out_dir: Path, dev: str) -> dict[int, dict]:
    return {
        r["segment"]: r
        for r in (json.loads(f.read_text()) for f in sorted(out_dir.glob("*.json")))
        if dev in r
    }


def concat(results: dict[int, dict], label: str, segs) -> dict:
    return {
        k: [x for s in segs for x in results[s][label]["plan"][k]] for k in PLAN_VALUES
    }


def summary(out_dir: Path, dev: str):
    results = load_results(out_dir, dev)
    segs = [s for s in sorted(results) if "CPU:LLVM" in results[s]]
    if segs:
        print(
            f"\nall segments ({len(segs)}: {segs}), {sum(len(results[s][dev]['plan']['desiredCurvature']) for s in segs)} modelV2 messages:"
        )
        print_diffs(
            f"{dev} against CPU:LLVM",
            concat(results, dev, segs),
            concat(results, "CPU:LLVM", segs),
        )
        for k in ("modelExecutionTime", "dmExecutionTime"):
            t = {
                lbl: np.mean([x for s in segs for x in results[s][lbl][k]]) * 1e3
                for lbl in (dev, "CPU:LLVM")
            }
            print(f"  {k}: {dev} {t[dev]:.1f} ms, CPU {t['CPU:LLVM']:.1f} ms (mean)")


def compare(args):
    # the same route segments replayed with two patchsets: differences of the plans for each device
    dirs = {ps: results_dir(ps, args.route) for ps in (args.a, args.b)}
    res = {ps: load_results(d, args.dev) for ps, d in dirs.items()}
    segs = sorted(set(res[args.a]) & set(res[args.b]))
    if not segs:
        sys.exit(
            f"no common segments in {dirs[args.a]} and {dirs[args.b]}: run `replay` with both patchsets first"
        )
    ra, rb = res[args.a], res[args.b]
    print(
        f"{args.a} (tree {ra[segs[0]]['tree']}) against {args.b} (tree {rb[segs[0]]['tree']}), segments {segs}"
    )
    for label in (args.dev, "CPU:LLVM"):
        common = [s for s in segs if label in ra[s] and label in rb[s]]
        if common:
            print_diffs(
                f"{label}: {args.a} against {args.b}",
                concat(ra, label, common),
                concat(rb, label, common),
            )
            same = all(ra[s][label]["plan"] == rb[s][label]["plan"] for s in common)
            print(f"    bit-identical plans: {same}")


def run_module(args):
    import fcntl
    import runpy

    # modeld and dmonitoringmodeld start together and use the same cache: one compiles, the other waits
    lock_path = cache_dir(args).with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cache = compile_all(args)
        compile_warps(cache, args.dev, args.float16)
    # NIXPILOT_MODELS_READY=<file>: the models are compiled (the sim starts the replay then)
    if ready := os.environ.get("NIXPILOT_MODELS_READY"):
        Path(ready).touch()
    use_models(cache, args.dev)
    sys.argv = [args.module]
    if args.module.endswith("modeld.modeld"):
        import importlib

        mod = importlib.import_module(args.module)
        if os.environ.get("NIXPILOT_NAN_DEBUG"):
            watch_non_finite(mod.ModelState)
        if os.environ.get("NIXPILOT_LOOP_PROFILE"):
            profile_loop(mod)
        mod.main()
        return
    runpy.run_module(args.module, run_name="__main__", alter_sys=True)


def profile_loop(mod):
    # NIXPILOT_LOOP_PROFILE=1: the mean time of each part of the modeld loop, every 100 model runs. The rest of the
    # loop period is the wait for frames (vipc recv) and the small parts.
    times: dict[str, float] = {}
    state = {"runs": 0, "start": None}

    def timed(name, fn):
        def wrapper(*a, **k):
            t = time.perf_counter()
            try:
                return fn(*a, **k)
            finally:
                times[name] = times.get(name, 0.0) + time.perf_counter() - t
                if name == "run":
                    state["runs"] += 1
                    if state["start"] is None:
                        state["start"], state["runs"] = time.perf_counter(), 0
                        times.clear()
                    elif state["runs"] % 100 == 0:
                        period = (time.perf_counter() - state["start"]) / state["runs"]
                        parts = ", ".join(
                            f"{n} {v / state['runs'] * 1e3:.1f}"
                            for n, v in times.items()
                        )
                        print(
                            f"loop-profile: {state['runs']} runs, period {period * 1e3:.1f} ms; ms per run: {parts}",
                            flush=True,
                        )

        return wrapper

    mod.ModelState.run = timed("run", mod.ModelState.run)
    for name in (
        "get_action_from_model",
        "fill_model_msg",
        "fill_pose_msg",
        "fill_driving_model_data",
    ):
        setattr(mod, name, timed(name, getattr(mod, name)))
    pm = mod.messaging.PubMaster
    pm.send = timed("send", pm.send)


def watch_non_finite(cls):
    # NIXPILOT_NAN_DEBUG=1: count the model runs with non-finite outputs and log the first one with its inputs.
    # With NIXPILOT_NAN_DUMP=<file.npz>, also save that frame (camera frames, transforms, inputs, recurrent state
    # before the run, raw output).
    orig = cls.run
    state = {"runs": 0, "bad": 0}
    dump = os.environ.get("NIXPILOT_NAN_DUMP")

    def run(self, bufs, transforms, inputs, *a, **k):
        pre = {}
        if dump and not state["bad"]:
            pre = {
                f"state_{name}": self.input_queues[name].numpy().copy()
                for name in self.state_pairs
            }
            pre |= {
                f"frame_{key}": np.frombuffer(
                    bufs[key].data, dtype=np.uint8, count=self.frame_copy_size
                ).copy()
                for key in self.vision_input_names
            }
        out = orig(self, bufs, transforms, inputs, *a, **k)
        if out is None:
            return out
        state["runs"] += 1
        bad = [name for name, v in out.items() if not np.all(np.isfinite(v))]
        if bad:
            state["bad"] += 1
            if state["bad"] == 1:
                print(
                    f"nan-debug: model run {state['runs']}: non-finite output {bad}; transforms={transforms} inputs={inputs}",
                    flush=True,
                )
                if dump:
                    np.savez(
                        dump,
                        raw=self.outputs["outputs"].numpy(),
                        **pre,
                        **{f"tfm_{k}": v for k, v in transforms.items()},
                        **{f"in_{k}": v for k, v in inputs.items()},
                    )
            elif state["bad"] % 100 == 0:
                print(
                    f"nan-debug: {state['bad']} of {state['runs']} model runs non-finite",
                    flush=True,
                )
        return out

    cls.run = run


def process_test(argv: list[str]):
    import runpy

    from openpilot.common import git
    from openpilot.selfdrive.test.process_replay import process_replay

    # the tree is read-only and has no .git: the logs go to the cache, the commit comes from build.json
    work = (
        Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        / "nixpilot/process-replay"
        / PATCHSET
    )
    work.mkdir(parents=True, exist_ok=True)
    process_replay.PROC_REPLAY_DIR = str(work)
    process_replay.FAKEDATA = str(work / "fakedata") + "/"
    commit = json.loads((TREE / "build.json").read_text())["openpilot"]["git_commit"]
    git.get_commit = lambda *a, **k: commit
    print(f"tree: {TREE}\nwork: {work}", flush=True)
    sys.argv = ["test_processes.py", *argv]
    runpy.run_module(
        "openpilot.selfdrive.test.process_replay.test_processes",
        run_name="__main__",
        alter_sys=True,
    )


def main():
    # process-test passes all its options to test_processes.py
    if sys.argv[1:2] == ["process-test"]:
        return process_test(sys.argv[2:])
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("bench", "replay", "compare", "run"):
        p = sub.add_parser(name)
        p.add_argument(
            "--dev",
            default="CUDA:PTX",
            help="tinygrad device (default: CUDA:PTX, needs only the NVIDIA driver)",
        )
        p.add_argument(
            "--float16",
            action="store_true",
            help="compile with FLOAT16=1, like the device build",
        )
    sub.choices["bench"].add_argument(
        "--frames", type=int, default=20, help="frames for each seed"
    )
    sub.choices["bench"].add_argument(
        "--seeds", type=int, default=3, help="number of random input sets"
    )
    for name in ("replay", "compare"):
        sub.choices[name].add_argument(
            "--route",
            default=DEMO_ROUTE,
            help="route name (default: the public demo route)",
        )
    sub.choices["replay"].add_argument(
        "--segments", default="2", help="segment numbers: 2, 0-15, 1,3,5 or all"
    )
    sub.choices["replay"].add_argument(
        "--frames",
        type=int,
        default=60,
        help="road camera frames for each segment (20 Hz)",
    )
    sub.choices["replay"].add_argument(
        "--no-cpu", action="store_true", help="only --dev, no CPU reference (faster)"
    )
    sub.choices["compare"].add_argument("a", help="patchset name, e.g. ascent-2023")
    sub.choices["compare"].add_argument("b", help="patchset name, e.g. upstream")
    sub.choices["run"].add_argument(
        "module", help="e.g. openpilot.selfdrive.modeld.modeld"
    )
    args = parser.parse_args()
    {"bench": bench, "replay": replay, "compare": compare, "run": run_module}[
        args.command
    ](args)


if __name__ == "__main__":
    main()
