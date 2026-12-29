#!/usr/bin/env python3
"""Compile missing tinygrad QCOM:IR3 model artifacts (safetensors) on a comma device or offline cross-builder.

Mirrors openpilot/selfdrive/modeld/SConscript for comma_arm64, plus optional fused
driving (`driving_fused_1344x760`) and fused driver monitoring (`dm_fused_1344x760`)
artifacts when supported by tinygrad's `compile_onnx.py` (both KGSL/AGNOS and MSM).
"""

import argparse
import ast
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path


def _eval_int_expr(node: ast.AST) -> int:
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.FloorDiv):
        return _eval_int_expr(node.left) // _eval_int_expr(node.right)
    raise ValueError(f"unsupported expression in model geometry: {ast.dump(node)}")


def load_model_geometry(
    basedir: Path,
) -> tuple[list[tuple[int, int]], tuple[int, int], tuple[int, int], object]:
    """Load camera dimensions, model input sizes, and get_nv12_info without requiring Cython extensions."""
    nv12_spec = importlib.util.spec_from_file_location(
        "nv12_info", basedir / "openpilot/system/camerad/cameras/nv12_info.py"
    )
    assert nv12_spec and nv12_spec.loader
    nv12_mod = importlib.util.module_from_spec(nv12_spec)
    nv12_spec.loader.exec_module(nv12_mod)

    cam_tree = ast.parse(
        (basedir / "openpilot/common/transformations/camera.py").read_text()
    )
    cams: dict[str, tuple[int, int]] = {}
    for stmt in cam_tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
        ):
            name = stmt.targets[0].id
            if name in ("_ar_ox_fisheye", "_os_fisheye") and isinstance(
                stmt.value, ast.Call
            ):
                cams[name] = (
                    _eval_int_expr(stmt.value.args[0]),
                    _eval_int_expr(stmt.value.args[1]),
                )

    mod_tree = ast.parse(
        (basedir / "openpilot/common/transformations/model.py").read_text()
    )
    sizes: dict[str, tuple[int, int]] = {}
    for stmt in mod_tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
        ):
            name = stmt.targets[0].id
            if name in ("MEDMODEL_INPUT_SIZE", "DM_INPUT_SIZE") and isinstance(
                stmt.value, ast.Tuple
            ):
                sizes[name] = (
                    _eval_int_expr(stmt.value.elts[0]),
                    _eval_int_expr(stmt.value.elts[1]),
                )

    camera_configs = [cams["_ar_ox_fisheye"], cams["_os_fisheye"]]
    return (
        camera_configs,
        sizes["MEDMODEL_INPUT_SIZE"],
        sizes["DM_INPUT_SIZE"],
        nv12_mod.get_nv12_info,
    )


QCOM_ENV = {
    "IMAGE": "1",
    "FLOAT16": "1",
    "OPENPILOT_HACKS": "1",
}


def run_compile(
    cmd: list[str],
    target: Path,
    tmp: Path,
    cwd: Path,
    env: dict[str, str],
    dry_run: bool,
) -> None:
    print(f"nixpilot: compiling {target.name}", flush=True)
    if dry_run:
        print("  " + " ".join(cmd), flush=True)
        return
    tmp.unlink(missing_ok=True)
    try:
        subprocess.run(cmd, cwd=cwd, env=env, check=True)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("basedir", type=Path, help="openpilot tree directory")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print compile commands without running them",
    )
    parser.add_argument(
        "--retargetable",
        action="store_true",
        help="pass --retargetable to compile_onnx.py / compile_warp.py",
    )
    parser.add_argument(
        "--skip-verify",
        action="store_true",
        help="pass --skip-verify for offline cross-compilation without a physical QCOM GPU",
    )
    parser.add_argument(
        "--cross-cpu-arch",
        help="cross-compile CPU HCQ submitter ELF to target arch (e.g. arm64,cortex-a75)",
    )
    args = parser.parse_args()

    basedir = args.basedir.resolve()
    # StarPilot manages its own QCOM model artifacts (openpilot/starpilot/models/catalog.py).
    if (basedir / "openpilot/starpilot/models/catalog.py").exists():
        return 0

    models_dir = basedir / "openpilot/selfdrive/modeld/models"
    compiler_dir = basedir / "tinygrad_repo/examples/openpilot"
    if not (models_dir.is_dir() and compiler_dir.is_dir()):
        return 0

    camera_configs, (model_w, model_h), (dm_w, dm_h), get_nv12_info = (
        load_model_geometry(basedir)
    )

    env = os.environ.copy()
    env.update(QCOM_ENV)
    env.setdefault("DEV", "QCOM:IR3")
    py_paths = [str(basedir), str(basedir / "tinygrad_repo")]
    if existing := env.get("PYTHONPATH"):
        py_paths.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(py_paths)

    taskset = ["taskset", "-c", "0-7"] if shutil.which("taskset") else []
    compile_onnx = str(compiler_dir / "compile_onnx.py")
    compile_warp = str(compiler_dir / "compile_warp.py")
    compile_warp_src = (compiler_dir / "compile_warp.py").read_text()
    compile_onnx_src = (compiler_dir / "compile_onnx.py").read_text()
    has_bilinear = "--bilinear" in compile_warp_src
    has_fused_warp = "--fused-warp" in compile_onnx_src
    has_fused_dm_warp = "--fused-dm-warp" in compile_onnx_src
    has_split_dm_part = "--split-dm-part" in compile_onnx_src
    extra_flags = [
        *(["--retargetable"] if args.retargetable else []),
        *(["--skip-verify"] if args.skip_verify else []),
        *(["--cross-cpu-arch", args.cross_cpu_arch] if args.cross_cpu_arch else []),
    ]

    for onnx_name, out_name in [
        ("dmonitoring_model.onnx", "dmonitoring_model_tinygrad.safetensors"),
        ("driving_supercombo.onnx", "driving_tinygrad.safetensors"),
    ]:
        onnx_path = models_dir / onnx_name
        target = models_dir / out_name
        if target.exists() or not onnx_path.exists():
            continue
        tmp = target.with_name(f"{target.name}.tmp")
        cmd = [
            *taskset,
            sys.executable,
            compile_onnx,
            str(onnx_path),
            str(tmp),
            "--benchmark-runs",
            "1",
            *extra_flags,
        ]
        run_compile(cmd, target, tmp, models_dir, env, args.dry_run)

    for cam_w, cam_h in camera_configs:
        target = models_dir / f"driving_warp_{cam_w}x{cam_h}_tinygrad.safetensors"
        if target.exists():
            continue
        stride, y_height, uv_height, _ = get_nv12_info(cam_w, cam_h)
        tmp = target.with_name(f"{target.name}.tmp")
        cmd = [
            *taskset,
            sys.executable,
            compile_warp,
            "--frame",
            f"{cam_w},{cam_h},{stride},{y_height},{uv_height},{stride * (y_height + uv_height)}",
            "--warp-to",
            f"{model_w}x{model_h}",
            "--layout",
            "yuv420",
            "--frames",
            "2",
            *(["--bilinear"] if has_bilinear else []),
            "--output",
            str(tmp),
            *extra_flags,
        ]
        run_compile(cmd, target, tmp, models_dir, env, args.dry_run)

    driving_onnx = models_dir / "driving_supercombo.onnx"
    if has_fused_warp and driving_onnx.exists():
        for cam_w, cam_h in camera_configs:
            if (cam_w, cam_h) != (1344, 760):
                continue
            target = models_dir / f"driving_fused_{cam_w}x{cam_h}_tinygrad.safetensors"
            if target.exists():
                continue
            stride, y_height, uv_height, _ = get_nv12_info(cam_w, cam_h)
            tmp = target.with_name(f"{target.name}.tmp")
            cmd = [
                *taskset,
                sys.executable,
                compile_onnx,
                str(driving_onnx),
                str(tmp),
                "--ring-state-img",
                "--fused-warp",
                f"{cam_w},{cam_h},{stride},{y_height},{uv_height},{stride * (y_height + uv_height)}",
                "--warp-to",
                f"{model_w}x{model_h}",
                *(["--bilinear"] if has_bilinear else []),
                "--benchmark-runs",
                "1",
                *extra_flags,
            ]
            run_compile(cmd, target, tmp, models_dir, env, args.dry_run)

    dm_onnx = models_dir / "dmonitoring_model.onnx"
    if has_fused_dm_warp and dm_onnx.exists():
        for cam_w, cam_h in camera_configs:
            if (cam_w, cam_h) != (1344, 760):
                continue
            target = models_dir / f"dm_fused_{cam_w}x{cam_h}_tinygrad.safetensors"
            if target.exists():
                continue
            stride, y_height, uv_height, frame_size = get_nv12_info(cam_w, cam_h)
            tmp = target.with_name(f"{target.name}.tmp")
            cmd = [
                *taskset,
                sys.executable,
                compile_onnx,
                str(dm_onnx),
                str(tmp),
                "--fused-dm-warp",
                f"{cam_w},{cam_h},{stride},{y_height},{uv_height},{frame_size}",
                "--warp-to",
                f"{dm_w}x{dm_h}",
                "--border-fill",
                "16",
                "--benchmark-runs",
                "1",
                *extra_flags,
            ]
            run_compile(cmd, target, tmp, models_dir, env, args.dry_run)

        if has_split_dm_part:
            for cam_w, cam_h in camera_configs:
                if (cam_w, cam_h) != (1344, 760):
                    continue
                stride, y_height, uv_height, frame_size = get_nv12_info(cam_w, cam_h)
                for part in (1, 2):
                    target = (
                        models_dir
                        / f"dm_fused_{cam_w}x{cam_h}_p{part}_tinygrad.safetensors"
                    )
                    if target.exists():
                        continue
                    tmp = target.with_name(f"{target.name}.tmp")
                    cmd = [
                        *taskset,
                        sys.executable,
                        compile_onnx,
                        str(dm_onnx),
                        str(tmp),
                        "--fused-dm-warp",
                        f"{cam_w},{cam_h},{stride},{y_height},{uv_height},{frame_size}",
                        "--split-dm-part",
                        str(part),
                        "--warp-to",
                        f"{dm_w}x{dm_h}",
                        "--border-fill",
                        "16",
                        "--benchmark-runs",
                        "1",
                        *extra_flags,
                    ]
                    run_compile(cmd, target, tmp, models_dir, env, args.dry_run)

    for cam_w, cam_h in camera_configs:
        target = models_dir / f"dm_warp_{cam_w}x{cam_h}_tinygrad.safetensors"
        if target.exists():
            continue
        stride, y_height, uv_height, frame_size = get_nv12_info(cam_w, cam_h)
        tmp = target.with_name(f"{target.name}.tmp")
        cmd = [
            sys.executable,
            compile_warp,
            "--frame",
            f"{cam_w},{cam_h},{stride},{y_height},{uv_height},{frame_size}",
            "--warp-to",
            f"{dm_w}x{dm_h}",
            "--layout",
            "luma",
            "--border-fill",
            "16",
            "--transform-device",
            "NPY",
            "--output",
            str(tmp),
            *extra_flags,
        ]
        run_compile(cmd, target, tmp, models_dir, env, args.dry_run)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
