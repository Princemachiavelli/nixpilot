"""Each module of a Python environment must have a .pyc that Python accepts.

The Nix store is read-only: without a valid .pyc, each process compiles the module again at each start. The launcher
of openpilot starts Python with `--check-hash-based-pycs never`, thus a .pyc of another source would run: compare the
hashes here. Only files are read, so this also checks the environment of the device on the PC.

usage: check_bytecode.py ENVIRONMENT
"""

import importlib.util
import os
import sys
from pathlib import Path

# not imported by a process: tests, and the programs in the root of the tree and of panda
SKIP_DIRS = {"test", "tests", "idlelib", "lib2to3", "turtledemo", "__pycache__"}
# comma-deps-acados: the code generator of the build, and the native packages (`install`)
SKIP_DIRS |= {"acados_template", "install"}
# nixpkgs changes its first line after it compiles
SKIP_FILES = {"numpy/testing/print_coercion_tables.py"}
SKIP_IN_TREE = {
    "docs",
    "examples",
    "extra",
    "scripts",
    "site_scons",
    "tools",
    "SConstruct",
}
HASH_BASED_CHECKED = 0b11


def roots(site_packages: Path) -> list[Path]:
    """The directories that the .pth files add to sys.path."""
    lines = [
        line.strip()
        for pth in sorted(site_packages.glob("*.pth"))
        for line in pth.read_text().splitlines()
    ]
    return [
        Path(line) for line in lines if line.startswith("/") and Path(line).is_dir()
    ]


def sources(root: Path, skip: set[str]):
    for directory, names, files in os.walk(root, followlinks=True):
        top = Path(directory) == root
        names[:] = [n for n in names if n not in SKIP_DIRS and not (top and n in skip)]
        for name in files:
            # a script in the root of a repo is not a module
            source = Path(directory) / name
            if (
                name.endswith(".py")
                and not (top and skip)
                and not source.as_posix().endswith(tuple(SKIP_FILES))
            ):
                yield source


def problem(source: Path) -> str | None:
    pyc = Path(importlib.util.cache_from_source(str(source)))
    if not pyc.is_file():
        return "no .pyc"
    data = pyc.read_bytes()
    if data[:4] != importlib.util.MAGIC_NUMBER:
        return "a .pyc of another Python"
    if int.from_bytes(data[4:8], "little") != HASH_BASED_CHECKED:
        return "not a checked-hash .pyc"
    if data[8:16] != importlib.util.source_hash(source.read_bytes()):
        return "a .pyc of another source"
    return None


def main() -> int:
    lib = (
        Path(sys.argv[1])
        / f"lib/python{sys.version_info.major}.{sys.version_info.minor}"
    )
    checks = [(lib, set())] + [(r, SKIP_IN_TREE) for r in roots(lib / "site-packages")]
    assert len(checks) > 1, "no openpilot tree in the environment"
    bad = 0
    for root, skip in checks:
        found = list(sources(root, skip))
        problems = [(s, p) for s in found if (p := problem(s))]
        print(f"{root}: {len(found)} modules, {len(problems)} without a valid .pyc")
        for source, text in problems:
            print(f"  {source.relative_to(root)}: {text}")
        bad += len(problems)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
