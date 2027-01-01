"""openpilot and its sub-repos are in the Python environment (openpilot/python-tree.nix), without PYTHONPATH."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

TREE = Path(os.environ["OPENPILOT_TREE"])
PACKAGES = os.environ["NIXPILOT_TREE_PACKAGES"].split()
DAEMONS = [
    "openpilot.selfdrive.car.card",
    "openpilot.selfdrive.controls.controlsd",
    "openpilot.selfdrive.controls.plannerd",
    "openpilot.selfdrive.controls.radard",
    "openpilot.selfdrive.locationd.locationd",
    "openpilot.selfdrive.locationd.paramsd",
    "openpilot.selfdrive.modeld.modeld",
    "openpilot.selfdrive.pandad.pandad",
    "openpilot.selfdrive.selfdrived.selfdrived",
    "openpilot.system.athena.athenad",
    "openpilot.system.hardware.hardwared",
    "openpilot.system.manager.process_config",
]


def python(tmp_path, *args):
    """A process as below sudo: only HOME, and what tinygrad needs in the sandbox."""
    env = {k: os.environ[k] for k in ("LIBC_PATH", "M_PATH", "RT_PATH")}
    env |= {"HOME": str(tmp_path), "DEV": "CPU", "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(
        [sys.executable, *args],
        check=False,
        env=env,
        cwd="/",
        capture_output=True,
        text=True,
    )


def imported(tmp_path, module, *flags):
    code = f"import json, {module} as m; print(json.dumps(m.__file__))"
    r = python(tmp_path, *flags, "-c", code)
    assert r.returncode == 0, r.stderr
    return Path(json.loads(r.stdout.splitlines()[-1])).resolve()


@pytest.mark.parametrize("module", DAEMONS)
def test_daemon_imports_from_the_tree_with_bytecode(tmp_path, module):
    r = python(tmp_path, "-I", "-v", "-c", f"import {module}")
    assert r.returncode == 0, r.stderr[-3000:]
    # python -v: "code object from X.py" for a module that it compiled, "from X.pyc" for a cached one
    compiled = [
        line
        for line in r.stderr.splitlines()
        if line.startswith("# code object from") and line.rstrip("'").endswith(".py")
    ]
    assert not compiled, compiled


def test_basedir_is_the_tree(tmp_path):
    path = imported(tmp_path, "openpilot.common.basedir", "-I")
    assert path == TREE / "openpilot/common/basedir.py"


@pytest.mark.parametrize("name", ["msgq", "rednose", "tinygrad"])
def test_other_sub_repos_are_from_the_tree(tmp_path, name):
    assert TREE in imported(tmp_path, name, "-I").parents


@pytest.mark.parametrize("package", PACKAGES)
def test_sub_repo_packages_are_from_the_store(tmp_path, package):
    name, path = package.split("=")
    assert Path(path) in imported(tmp_path, name, "-I").parents


def test_pythonpath_comes_before_the_environment(tmp_path):
    (tmp_path / "opendbc").mkdir()
    (tmp_path / "opendbc/__init__.py").write_text("OTHER = True")
    r = subprocess.run(
        [sys.executable, "-c", "import opendbc; assert opendbc.OTHER"],
        check=False,
        env={"PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
