"""Deterministic, Nix-native AST mutation tester for the post-model Python driving stack.

Generates targeted control-system mutants (sign/arithmetic flips, comparison boundary
flips, boolean logic/guard inversions, and safety-constant perturbations) across the
critical post-model modules and executes the fast host pytest suite in parallel to
verify that every safety branch is actually tested.

Usage:
  python3 tests/host/mutate_driving_stack.py --host-root <openpilot-host> --tests-dir <tests/host>
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import copy
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Mutant:
    rel_path: str
    lineno: int
    desc: str
    source: str


def _collect_mutants(rel_path: str, src: str, max_per_file: int) -> list[Mutant]:
    tree = ast.parse(src)
    mutants: list[Mutant] = []

    def _emit(lineno: int, desc: str, mutated_tree: ast.AST) -> None:
        try:
            code = ast.unparse(mutated_tree)
        except (ValueError, TypeError, RecursionError):
            return
        if code != src:
            mutants.append(Mutant(rel_path, lineno, desc, code))

    # Walk with indexable paths so we can mutate one node at a time on a fresh deepcopy
    candidates: list[tuple[int, str, int, callable]] = []

    for idx, node in enumerate(ast.walk(tree)):
        lineno = getattr(node, "lineno", 0)
        # 1) Comparison boundary flips (< <-> >=, <= <-> >, == <-> !=)
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            op = node.ops[0]
            swap_map = {
                ast.Lt: (ast.GtE, "< -> >="),
                ast.LtE: (ast.Gt, "<= -> >"),
                ast.Gt: (ast.LtE, "> -> <="),
                ast.GtE: (ast.Lt, ">= -> <"),
                ast.Eq: (ast.NotEq, "== -> !="),
                ast.NotEq: (ast.Eq, "!= -> =="),
            }
            for cls, (repl_cls, label) in swap_map.items():
                if isinstance(op, cls):
                    candidates.append(
                        (
                            lineno,
                            label,
                            idx,
                            lambda n, r=repl_cls: setattr(n, "ops", [r()]),
                        )
                    )
                    break
        # 2) Unary sign flip (-x -> +x) — catches lateral curvature/angle sign inversions
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            candidates.append(
                (lineno, "unary - -> +", idx, lambda n: setattr(n, "op", ast.UAdd()))
            )
        # 3) Binary +/- swap
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
            repl = ast.Sub if isinstance(node.op, ast.Add) else ast.Add
            label = "+ -> -" if isinstance(node.op, ast.Add) else "- -> +"
            candidates.append(
                (lineno, label, idx, lambda n, r=repl: setattr(n, "op", r()))
            )
        # 4) Boolean and <-> or swap
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
            repl = ast.Or if isinstance(node.op, ast.And) else ast.And
            label = "and -> or" if isinstance(node.op, ast.And) else "or -> and"
            candidates.append(
                (lineno, label, idx, lambda n, r=repl: setattr(n, "op", r()))
            )
        # 5) Guard deletion on `if not ...isfinite...:` (forces NaN guard off)
        elif isinstance(node, ast.If) and "isfinite" in ast.unparse(node.test):
            candidates.append(
                (
                    lineno,
                    "disable isfinite guard (if False)",
                    idx,
                    lambda n: setattr(n, "test", ast.Constant(value=False)),
                )
            )

    # Evenly sample across the file if above max_per_file (always keeping all isfinite guard mutants)
    guard_cands = [c for c in candidates if "isfinite" in c[1]]
    other_cands = [c for c in candidates if "isfinite" not in c[1]]
    budget = max(0, max_per_file - len(guard_cands))
    if len(other_cands) > budget > 0:
        step = len(other_cands) / budget
        other_cands = [other_cands[int(i * step)] for i in range(budget)]
    selected = guard_cands + other_cands

    for lineno, label, target_idx, mutator in selected:
        tcopy = copy.deepcopy(tree)
        for j, n in enumerate(ast.walk(tcopy)):
            if j == target_idx:
                mutator(n)
                break
        _emit(lineno, label, tcopy)

    return mutants


def _run_mutant(
    mutant: Mutant,
    host_root: str,
    test_files: list[str],
    extra_pythonpath: str,
) -> tuple[Mutant, bool, str]:
    with tempfile.TemporaryDirectory(prefix="mut_") as tmp:
        overlay = Path(tmp) / "overlay"
        target = overlay / mutant.rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        # Ensure packages along the overlay path resolve sibling modules from host_root
        parts = Path(mutant.rel_path).parts
        for depth in range(1, len(parts)):
            pkg_rel = Path(*parts[:depth])
            host_pkg = Path(host_root) / pkg_rel
            ov_pkg = overlay / pkg_rel
            ov_pkg.mkdir(parents=True, exist_ok=True)
            if host_pkg.is_dir():
                for child in host_pkg.iterdir():
                    dst = ov_pkg / child.name
                    if not dst.exists() and child.name != parts[depth]:
                        os.symlink(child, dst)
        target.write_text(mutant.source)

        env = os.environ.copy()
        env["PYTHONPATH"] = f"{overlay}:{extra_pythonpath}"
        env["HOME"] = tmp
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["HYPOTHESIS_PROFILE"] = "mutation"
        try:
            res = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-x",
                    "--tb=no",
                    "-o",
                    f"cache_dir={tmp}/pytest-cache",
                    *test_files,
                ],
                env=env,
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=60,
            )
            killed = res.returncode != 0
            tail = res.stdout.strip().splitlines()[-1] if res.stdout.strip() else ""
            return mutant, killed, tail
        except subprocess.TimeoutExpired:
            return mutant, True, "timeout (killed)"


TARGETS: list[tuple[str, list[str], float, int]] = [
    (
        "openpilot/common/filter_simple.py",
        ["test_driving_stack_properties.py"],
        0.75,
        14,
    ),
    (
        "opendbc_repo/opendbc/car/common/filter_simple.py",
        ["test_driving_stack_tier2.py"],
        0.75,
        14,
    ),
    (
        "openpilot/selfdrive/controls/lib/drive_helpers.py",
        ["test_driving_stack_properties.py", "test_modeld_turn_blend_and_blendful.py"],
        0.75,
        16,
    ),
    (
        "openpilot/selfdrive/modeld/blendful.py",
        ["test_driving_stack_properties.py", "test_modeld_turn_blend_and_blendful.py"],
        0.75,
        18,
    ),
    (
        "openpilot/selfdrive/controls/lib/latcontrol_angle.py",
        ["test_driving_stack_tier1.py"],
        0.75,
        12,
    ),
    (
        "openpilot/selfdrive/controls/controlsd.py",
        [
            "test_driving_stack_tier1.py",
            "test_controlsd_mads_and_card.py",
            "test_driving_stack_properties.py",
        ],
        0.70,
        18,
    ),
    (
        "openpilot/selfdrive/controls/lib/longcontrol.py",
        ["test_driving_stack_properties.py"],
        0.75,
        14,
    ),
    (
        "openpilot/selfdrive/controls/lib/longitudinal_planner.py",
        ["test_driving_stack_tier1.py"],
        0.70,
        16,
    ),
    (
        "openpilot/selfdrive/selfdrived/state.py",
        ["test_driving_stack_tier1.py"],
        0.75,
        14,
    ),
    (
        "openpilot/selfdrive/controls/lib/desire_helper.py",
        ["test_driving_stack_tier2.py"],
        0.70,
        16,
    ),
    (
        "opendbc_repo/opendbc/car/subaru/carcontroller.py",
        ["test_driving_stack_properties.py"],
        0.70,
        14,
    ),
    (
        "opendbc_repo/opendbc/car/subaru/carstate.py",
        ["test_driving_stack_tier2.py"],
        0.70,
        14,
    ),
    (
        "openpilot/selfdrive/locationd/paramsd.py",
        ["test_driving_stack_tier2.py"],
        0.70,
        14,
    ),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host-root", required=True)
    ap.add_argument("--opendbc-root", default=None)
    ap.add_argument("--tests-dir", required=True)
    ap.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 4))
    args = ap.parse_args()

    host_root = Path(args.host_root).resolve()
    opendbc_root = (
        Path(args.opendbc_root).resolve()
        if args.opendbc_root
        else (host_root / "opendbc_repo")
    )
    tests_dir = Path(args.tests_dir).resolve()
    base_pp = f"{opendbc_root}:{host_root}:{host_root / 'msgq_repo'}:{host_root / 'rednose_repo'}"

    # Baseline sanity check: unmutated tests must pass first
    all_tests = sorted({str(tests_dir / tf) for _, tfs, _, _ in TARGETS for tf in tfs})
    with tempfile.TemporaryDirectory(prefix="mut_base_") as tmp:
        env = os.environ.copy()
        env["PYTHONPATH"] = base_pp
        env["HOME"] = tmp
        env["HYPOTHESIS_PROFILE"] = "mutation"
        base_res = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-o",
                f"cache_dir={tmp}/pytest-cache",
                *all_tests,
            ],
            env=env,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        if base_res.returncode != 0:
            print("BASELINE TESTS FAILED:\n" + base_res.stdout, file=sys.stderr)
            return 1

    overall_killed = 0
    overall_total = 0
    failures: list[str] = []

    for rel_path, test_names, min_kill_rate, max_muts in TARGETS:
        # For opendbc_repo modules, overlay path is relative to opendbc_root
        if rel_path.startswith("opendbc_repo/"):
            ov_rel = rel_path[len("opendbc_repo/") :]
            ov_root = str(opendbc_root)
            src_path = opendbc_root / ov_rel
        else:
            ov_rel = rel_path
            ov_root = str(host_root)
            src_path = host_root / rel_path
        src = src_path.read_text()

        mutants = _collect_mutants(ov_rel, src, max_muts)
        tfiles = [str(tests_dir / tf) for tf in test_names]
        # Also include upstream unit tests when present in host_root
        if rel_path.endswith("blendful.py"):
            tb = host_root / "openpilot/selfdrive/modeld/tests/test_blendful.py"
            if tb.is_file():
                tfiles.append(str(tb))
        elif rel_path.endswith("longcontrol.py"):
            tl = host_root / "openpilot/selfdrive/controls/tests/test_longcontrol.py"
            if tl.is_file():
                tfiles.append(str(tl))
        elif rel_path.endswith("state.py"):
            tsm = (
                host_root / "openpilot/selfdrive/selfdrived/tests/test_state_machine.py"
            )
            if tsm.is_file():
                tfiles.append(str(tsm))
        elif rel_path.endswith("desire_helper.py"):
            tdh = host_root / "openpilot/selfdrive/controls/tests/test_desire_helper.py"
            if tdh.is_file():
                tfiles.append(str(tdh))
        elif rel_path.endswith("carcontroller.py"):
            ts = host_root / "opendbc_repo/opendbc/car/subaru/tests/test_subaru.py"
            if ts.is_file():
                tfiles.append(str(ts))

        killed = 0
        survivors: list[Mutant] = []
        guard_survivors: list[Mutant] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = [
                pool.submit(_run_mutant, m, ov_root, tfiles, base_pp) for m in mutants
            ]
            for fut in concurrent.futures.as_completed(futs):
                m, was_killed, _ = fut.result()
                if was_killed:
                    killed += 1
                else:
                    survivors.append(m)
                    if "isfinite" in m.desc:
                        guard_survivors.append(m)

        total = len(mutants)
        rate = killed / total if total else 1.0
        overall_killed += killed
        overall_total += total
        print(
            f"[MUTATE] {rel_path}: killed {killed}/{total} ({rate * 100:.1f}%, min {min_kill_rate * 100:.0f}%)"
        )
        for s in survivors[:5]:
            print(f"  SURVIVOR {s.rel_path}:{s.lineno} ({s.desc})")
        if guard_survivors:
            failures.append(
                f"{rel_path}: {len(guard_survivors)} isfinite guard mutant(s) survived!"
            )
        if rate < min_kill_rate:
            failures.append(
                f"{rel_path}: kill rate {rate * 100:.1f}% < {min_kill_rate * 100:.0f}%"
            )

    print(
        f"[MUTATE] TOTAL: {overall_killed}/{overall_total} ({(overall_killed / max(1, overall_total)) * 100:.1f}%)"
    )
    if failures:
        for f in failures:
            print(f"FAIL: {f}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
