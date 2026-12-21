"""Host verification tests for Jetlink integration (zoompilot/jetlink v0.11.2, API 3).

Runs Jetlink's own conformance checks (check_adapter, check_seam, check_fallback)
against openpilot.jetlink_adapter and openpilot/selfdrive/modeld/modeld.py, verifies
the registered Params keys and offroad alert metadata, and validates mainline Linux
7.3 compatibility paths in jetlink-root.sh.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from jetlink.openpilot.testing import (
    check_adapter,
    check_fallback,
    check_seam,
    install_guard,
)
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params

from openpilot import jetlink_adapter

GUARD = install_guard()


@pytest.fixture
def _isolated_params(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    params_root = tmp_path / "params"
    (params_root / "d").mkdir(parents=True)
    monkeypatch.setenv("PARAMS_ROOT", str(params_root))
    monkeypatch.delenv("OPENPILOT_PREFIX", raising=False)
    GUARD.start()
    yield params_root
    assert GUARD.stop() == []


def test_jetlink_adapter_conformance(_isolated_params: Path):
    problems = check_adapter(
        jetlink_adapter,
        heavy=(
            "openpilot.common.params",
            "openpilot.common.swaglog",
            "openpilot.cereal",
        ),
    )
    assert problems == []


def test_modeld_jetlink_seam(_isolated_params: Path):
    modeld_path = Path(BASEDIR) / "openpilot" / "selfdrive" / "modeld" / "modeld.py"
    assert check_seam(modeld_path) == []


def test_jetlink_fallback_hooks(_isolated_params: Path):
    hooks = (
        "should_run",
        "status",
        "reason",
        "prepare",
        "attach",
        "handed_over",
        "state",
        "shutdown_step",
        "runtime",
        "swap_events",
    )
    fallback = jetlink_adapter._NoJetlink("jetlink is missing")
    assert check_fallback(fallback, hooks, link_on=jetlink_adapter.link_on) == []


def test_jetlink_params_and_offroad_alert(_isolated_params: Path):
    params = Params(str(_isolated_params))
    assert params.get("JetlinkLink", return_default=True) == 0
    assert params.get_bool("JetlinkChargePhone") is False

    params.put("JetlinkLink", 2, block=True)
    assert jetlink_adapter.link_on() is True
    params.put("JetlinkLink", 0, block=True)
    assert jetlink_adapter.link_on() is False

    alerts_path = (
        Path(BASEDIR) / "openpilot" / "selfdrive" / "selfdrived" / "alerts_offroad.json"
    )
    alerts = json.loads(alerts_path.read_text())
    assert "Offroad_JetlinkUnavailable" in alerts
    assert alerts["Offroad_JetlinkUnavailable"]["severity"] == 0


def test_jetlink_root_sh_mainline_compat(tmp_path: Path):
    script = Path(BASEDIR) / "jetlink_repo" / "jetlink" / "comma" / "jetlink-root.sh"
    assert script.is_file()

    # Syntax check
    res = subprocess.run(
        ["bash", "-n", str(script)], capture_output=True, text=True, check=False
    )
    assert res.returncode == 0, res.stderr

    # Mainline Linux 7.3 has no vm.extra_free_kbytes, no pmic-votable, and no 4.9 udc compliance knobs.
    proc_sys = tmp_path / "proc_sys"
    (proc_sys / "vm").mkdir(parents=True)
    (proc_sys / "net" / "core").mkdir(parents=True)
    (proc_sys / "vm" / "dirty_bytes").write_text("0\n")
    (proc_sys / "vm" / "dirty_ratio").write_text("20\n")
    (proc_sys / "vm" / "dirty_background_bytes").write_text("0\n")
    (proc_sys / "vm" / "dirty_background_ratio").write_text("10\n")
    (proc_sys / "net" / "core" / "wmem_max").write_text("212992\n")
    (proc_sys / "net" / "core" / "rmem_max").write_text("212992\n")

    env = {
        **os.environ,
        "JETLINK_PROC_SYS": str(proc_sys),
        "JETLINK_SYSCTL_PREV": str(tmp_path / "sysctl-prev"),
        "JETLINK_POWER_ROLE_VOTER": str(tmp_path / "missing-voter"),
        "JETLINK_USB_ICL_VOTER": str(tmp_path / "missing-icl"),
        "JETLINK_UDC_GLUE": str(tmp_path / "missing-udc"),
        "JETLINK_PE_PARAMS": str(tmp_path / "missing-pe"),
        "JETLINK_FFS_LOG_OFF": str(tmp_path / "missing-ffs-log"),
    }

    for args in (
        ["vm", "apply"],
        ["vm", "restore"],
        ["udc", "apply"],
        ["udc", "restore"],
        ["draw", "off"],
        ["draw", "on"],
    ):
        r = subprocess.run(
            ["bash", str(script), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert r.returncode == 0, f"jetlink-root.sh {args} failed: {r.stderr}"

    # Verify restore put dirty_ratio and socket buffers back
    assert (proc_sys / "vm" / "dirty_ratio").read_text().strip() == "20"
    assert (proc_sys / "net" / "core" / "wmem_max").read_text().strip() == "212992"
