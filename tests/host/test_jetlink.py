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

    # Mainline qcom-smbx typec_power_role hold/off (forces Sink/Rd on direct C-to-C, restores dual)
    typec_pr = tmp_path / "typec_power_role"
    typec_pr.write_text("dual\n")
    port_env = {**env, "JETLINK_TYPEC_POWER_ROLE": str(typec_pr)}
    r = subprocess.run(
        ["bash", str(script), "port", "hold"],
        env=port_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, f"port hold failed: {r.stderr}"
    assert typec_pr.read_text().strip() == "sink"

    r = subprocess.run(
        ["bash", str(script), "port", "off"],
        env=port_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, f"port off failed: {r.stderr}"
    assert typec_pr.read_text().strip() == "dual"


def test_jetlink_port_mainline_role_hold_and_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from jetlink.comma import gadget, port

    usb_role = tmp_path / "role"
    usb_role.write_text("host\n")
    typec_pr = tmp_path / "typec_power_role"
    typec_pr.write_text("dual\n")
    cc_orient = tmp_path / "typec_cc_orientation"
    cc_orient.write_text("2\n")

    monkeypatch.setattr(port, "POWER_ROLE", tmp_path / "missing_pr")
    monkeypatch.setattr(port, "DATA_ROLE", tmp_path / "missing_dr")
    monkeypatch.setattr(port, "MAINLINE_USB_ROLE", usb_role)
    monkeypatch.setattr(port, "MAINLINE_TYPEC_ROLE", typec_pr)
    monkeypatch.setattr(gadget, "CC_ORIENTATION", tmp_path / "missing_cc")
    monkeypatch.setattr(gadget, "MAINLINE_CC_ORIENTATION", cc_orient)
    monkeypatch.setattr(gadget, "host_attached", lambda: False)
    monkeypatch.setattr(port, "chestnut_attached", lambda _ids: False)

    calls: list[str] = []

    def fake_run_script(cmd: str) -> bool:
        calls.append(cmd)
        if cmd == "hold":
            typec_pr.write_text("sink\n")
        elif cmd == "off":
            typec_pr.write_text("dual\n")
        return True

    monkeypatch.setattr(port, "run_script", fake_run_script)

    assert port.power_role() == "source"
    assert port.data_role() == "dfp"
    assert gadget.cc_orientation() == 2

    p = port.Port(chestnut_ids=set())
    p.update(now=10.0)  # clears prior hold -> 'off', starts host timer at 10.0
    assert calls == ["off"]

    # Simulate an iPhone power-cycle blip (< UNPLUGGED=1.5s) at 12.4s -> 12.9s
    usb_role.write_text("none\n")
    p.update(now=12.4)
    usb_role.write_text("host\n")
    p.update(now=12.9)
    assert calls == ["off"]

    # At 13.1s (3.1s since initial host attach), Port must hold sink despite blip
    p.update(now=13.1)
    assert calls == ["off", "hold"]
    assert p.held is True

    # Phone reattaches as host -> comma becomes device/sink
    usb_role.write_text("device\n")
    p.update(now=14.0)
    assert p.held is True and p.settled is False

    # Unplug for > RELEASE_AFTER (5.0s) -> releases hold back to dual
    usb_role.write_text("none\n")
    p.update(now=20.0)
    p.update(now=25.5)
    assert calls == ["off", "hold", "off"]
    assert p.held is False


def test_jetlink_host_peripheral_yield_vs_drp_phone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from jetlink.comma import gadget, port

    usb_devices = tmp_path / "usb_devices"
    usb_devices.mkdir()

    # Fake sysfs tree separating internal LTE controller (a800000.usb) vs external sideport (a600000.usb)
    def add_usb_dev(
        controller: str, name: str, vid: str, pid: str, dev_class: str = "00"
    ):
        real = tmp_path / "sys_devices" / controller / "xhci" / name
        real.mkdir(parents=True, exist_ok=True)
        (real / "idVendor").write_text(vid + "\n")
        (real / "idProduct").write_text(pid + "\n")
        (real / "bDeviceClass").write_text(dev_class + "\n")
        link = usb_devices / name
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(real)
        return link

    # Internal Quectel LTE modem on a800000.usb must NEVER count as an external host peripheral
    add_usb_dev("a800000.usb", "1-1", "2c7c", "6007", "ef")
    # External Linux root hub must be ignored
    add_usb_dev("a600000.usb", "usb3", "1d6b", "0002", "09")

    usb_role = tmp_path / "role"
    usb_role.write_text("host\n")
    typec_pr = tmp_path / "typec_power_role"
    typec_pr.write_text("dual\n")

    monkeypatch.setattr(port, "USB_DEVICES", usb_devices)
    monkeypatch.setattr(port, "POWER_ROLE", tmp_path / "missing_pr")
    monkeypatch.setattr(port, "DATA_ROLE", tmp_path / "missing_dr")
    monkeypatch.setattr(port, "MAINLINE_USB_ROLE", usb_role)
    monkeypatch.setattr(port, "MAINLINE_TYPEC_ROLE", typec_pr)
    monkeypatch.setattr(gadget, "host_attached", lambda: False)
    monkeypatch.setattr(port, "chestnut_attached", lambda _ids: False)

    assert port.external_host_peripherals() == []
    assert port.host_peripheral_attached(frozenset()) is False
    assert port.external_host_mode() is True

    # 1. External Realtek USB hub + BrosTrend Wi-Fi adapter (CDROM or Wi-Fi PID) -> stays in host mode
    hub = add_usb_dev("a600000.usb", "3-1", "0bda", "5411", "09")
    wifi = add_usb_dev("a600000.usb", "3-1.1", "0bda", "1a2b", "00")
    assert sorted(port.external_host_peripherals()) == [
        (0x0BDA, 0x1A2B),
        (0x0BDA, 0x5411),
    ]
    assert port.host_peripheral_attached(frozenset()) is True

    calls: list[str] = []
    monkeypatch.setattr(port, "run_script", lambda cmd: calls.append(cmd) or True)

    p = port.Port(chestnut_ids=frozenset())
    p.update(now=10.0)
    p.update(now=14.0)  # past SWAP_AFTER (3.0s)
    assert calls == [
        "off"
    ]  # MUST NOT call 'hold' (sink) while USB Wi-Fi/hub is attached
    assert p.settled is True
    assert p.held is False

    # 2. Unplug hub + Wi-Fi, then attach Apple iPhone (05ac:12a8) -> DRP peer, MUST hold sink
    hub.unlink()
    wifi.unlink()
    usb_role.write_text("none\n")
    p.update(now=16.0)
    p.update(now=18.0)  # > UNPLUGGED (1.5s)

    add_usb_dev("a600000.usb", "3-1", "05ac", "12a8", "00")
    assert port.external_host_peripherals() == []
    assert port.host_peripheral_attached(frozenset()) is False
    usb_role.write_text("host\n")
    p.update(now=20.0)
    p.update(now=23.5)  # past SWAP_AFTER (3.0s)
    assert calls == ["off", "hold"]
    assert p.held is True

    # 3. jetlink-root.sh gadget must refuse to tear down an active host bus
    script = Path(BASEDIR) / "jetlink_repo" / "jetlink" / "comma" / "jetlink-root.sh"
    res = subprocess.run(
        ["bash", str(script), "gadget", "--ios"],
        env={
            **os.environ,
            "JETLINK_USB_ROLE": str(usb_role),
            "JETLINK_STATUS_FILE": str(tmp_path / "gadget-status"),
            "JETLINK_CONFIGFS": str(tmp_path / "configfs"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode != 0
    assert usb_role.read_text().strip() == "host"


def test_jetlink_warp_msm_no_runtime_compile(monkeypatch: pytest.MonkeyPatch):
    import sys
    import types

    import numpy as np
    from jetlink.openpilot import warp

    syncs = 0

    class MSMIface:
        def alloc(self, size: int):
            raise AssertionError(
                "make_coherent must not call MSMIface.alloc with KGSL flags"
            )

    class FakeDev:
        iface = MSMIface()

        def synchronize(self):
            nonlocal syncs
            syncs += 1

    fake_dev = FakeDev()

    class FakeDeviceRegistry:
        DEFAULT = "QCOM"

        def __getitem__(self, key: str):
            assert key == "QCOM"
            return fake_dev

    fake_device_mod = types.ModuleType("tinygrad.device")
    fake_device_mod.Device = FakeDeviceRegistry()
    fake_helpers_mod = types.ModuleType("tinygrad.helpers")
    fake_helpers_mod.PARALLEL = types.SimpleNamespace(value=8)
    fake_tinygrad_mod = types.ModuleType("tinygrad")

    def forbid_jit(*_a, **_kw):
        raise AssertionError(
            "reset_queues must not compile a TinyJit when zero-copy memoryview is available"
        )

    fake_tinygrad_mod.TinyJit = forbid_jit
    fake_tinygrad_mod.Tensor = object

    monkeypatch.setitem(sys.modules, "tinygrad", fake_tinygrad_mod)
    monkeypatch.setitem(sys.modules, "tinygrad.device", fake_device_mod)
    monkeypatch.setitem(sys.modules, "tinygrad.helpers", fake_helpers_mod)

    # 1. init_device disables PARALLEL and opens Device[Device.DEFAULT] without compiling
    class DummyLog:
        def exception(self, *args):
            raise AssertionError(f"unexpected exception: {args}")

    warp.init_device(DummyLog())
    assert fake_helpers_mod.PARALLEL.value == 0

    # 2. make_coherent is a clean no-op on MSMIface
    out_buf = types.SimpleNamespace(device="QCOM", nbytes=16)
    warp.make_coherent(out_buf)

    # 3. reset_queues zeroes GPU queue buffers in place via zero-copy memoryview
    raw = bytearray(b"\xff" * 32)

    class FakeBuffer:
        device = "QCOM"

        def is_allocated(self):
            return True

        def as_memoryview(self, allow_zero_copy=False):
            assert allow_zero_copy is True
            return memoryview(raw)

    fake_q = types.SimpleNamespace(
        uop=types.SimpleNamespace(base=types.SimpleNamespace(buffer=FakeBuffer()))
    )
    arr = np.ones((4,), dtype=np.float32)
    desire = np.ones((8,), dtype=np.float32)

    reset = warp.reset_queues([fake_q], [arr], desire)
    assert raw == bytearray(32)
    assert syncs == 1

    raw[:] = b"\xaa" * 32
    arr.fill(2.0)
    desire.fill(3.0)
    reset()
    assert raw == bytearray(32)
    assert float(arr.sum()) == 0.0
    assert float(desire.sum()) == 0.0
    assert syncs == 2


def test_jetlink_safetensors_warp_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import sys
    import types

    import numpy as np
    from jetlink.openpilot import stock, warp

    # 1. Stock.warp_path resolves .safetensors when .pkl is absent (and keeps .pkl when present)
    models = tmp_path / "openpilot" / "selfdrive" / "modeld" / "models"
    models.mkdir(parents=True)
    st_file = models / "driving_warp_1344x760_tinygrad.safetensors"
    st_file.write_bytes(b"fake-safetensors")

    op = stock.Stock()
    monkeypatch.setattr(op, "basedir", tmp_path)
    assert op.warp_path(1344, 760, 512, 256) == st_file

    warps = warp.Warps(op)
    assert warps.is_cached(1344, 760, 512, 256) is True

    # 2. Warps.load() + Warp() work with tinygrad >= 2026-12 UOp-captured TinyJit artifacts
    out_raw = bytearray(2 * 6 * 128 * 256)

    class FakeBuf:
        def __init__(
            self, buf: bytearray, device: str = "QCOM", allocated: bool = False
        ):
            self._buf = buf
            self.device = device
            self.nbytes = len(buf)
            self._allocated = allocated

        def is_allocated(self):
            return self._allocated

        def deallocate(self):
            assert self._allocated, "must not deallocate unallocated buffer"
            self._allocated = False

        def allocate(self, opaque=None):
            self._allocated = True

        def as_memoryview(self, allow_zero_copy=False):
            return memoryview(self._buf)

    out_buf = FakeBuf(out_raw, allocated=False)
    ret_uop = types.SimpleNamespace(
        shape=(2, 6, 128, 256), base=types.SimpleNamespace(buffer=out_buf)
    )
    expected_uop = types.SimpleNamespace(arg=("M_inv", "input_frame"))
    captured_uop = types.SimpleNamespace(
        src=(object(), expected_uop, object(), ret_uop)
    )

    replays: list[tuple] = []

    class FakeJit:
        captured = captured_uop

        def __call__(self, **kwargs):
            out_buf.allocate()
            return types.SimpleNamespace(shape=(2, 6, 128, 256))

        def run(self, input_uops, var_vals):
            replays.append((list(input_uops), dict(var_vals)))
            return types.SimpleNamespace(shape=(2, 6, 128, 256))

    fake_artifact = {
        "run": FakeJit(),
        "input_specs": {
            "input_frame": [[2, 1024], "|u1", "QCOM"],
            "M_inv": [[2, 3, 3], "<f4", "QCOM"],
        },
        "metadata": {},
    }

    class FakeTensor:
        def __init__(self, arr, device="QCOM"):
            self._arr = np.array(arr, copy=True)
            self._buf = FakeBuf(
                bytearray(self._arr.tobytes()), device=device, allocated=True
            )
            self.uop = types.SimpleNamespace(
                base=types.SimpleNamespace(buffer=self._buf)
            )

        def realize(self):
            return self

    class FakeContext:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class MSMIface:
        pass

    class FakeDev:
        iface = MSMIface()

        def synchronize(self):
            pass

    class FakeDeviceRegistry:
        DEFAULT = "QCOM"

        def __getitem__(self, _key):
            return FakeDev()

    fake_tg = types.ModuleType("tinygrad")
    fake_tg.Context = FakeContext
    fake_tg_dev = types.ModuleType("tinygrad.device")
    fake_tg_dev.Device = FakeDeviceRegistry()
    fake_tg_ten = types.ModuleType("tinygrad.tensor")
    fake_tg_ten.Tensor = FakeTensor
    fake_helpers = types.ModuleType("tinygrad_repo.examples.openpilot.helpers")
    fake_helpers.load_artifact = lambda p: (
        fake_artifact if str(p) == str(st_file) else None
    )

    monkeypatch.setitem(sys.modules, "tinygrad", fake_tg)
    monkeypatch.setitem(sys.modules, "tinygrad.device", fake_tg_dev)
    monkeypatch.setitem(sys.modules, "tinygrad.tensor", fake_tg_ten)
    monkeypatch.setitem(sys.modules, "tinygrad_repo", types.ModuleType("tinygrad_repo"))
    monkeypatch.setitem(
        sys.modules,
        "tinygrad_repo.examples",
        types.ModuleType("tinygrad_repo.examples"),
    )
    monkeypatch.setitem(
        sys.modules,
        "tinygrad_repo.examples.openpilot",
        types.ModuleType("tinygrad_repo.examples.openpilot"),
    )
    monkeypatch.setitem(
        sys.modules, "tinygrad_repo.examples.openpilot.helpers", fake_helpers
    )

    loaded = warps.load(1344, 760, 512, 256)
    assert loaded is fake_artifact

    w = warp.Warp(loaded, frame_size=2048)
    assert w._replay == fake_artifact["run"].run
    assert len(w.output) == 2 * 6 * 128 * 256

    f0 = np.zeros(2048, dtype=np.uint8)
    f1 = np.zeros(2048, dtype=np.uint8)
    eye = np.eye(3, dtype=np.float32)
    w.start(f0.ctypes.data, f1.ctypes.data, eye, eye)
    assert len(replays) == 1
    assert replays[0][1] == {}

    # 3. make_coherent on KGSL must not assert on an unallocated buffer
    class FakeKGSLIface:
        def alloc(self, nbytes, flags=0):
            return types.SimpleNamespace(
                meta=(types.SimpleNamespace(flags=flags), True)
            )

        def free(self, _mem):
            pass

    class FakeKGSLDev:
        iface = FakeKGSLIface()

    class FakeKGSLRegistry:
        def __getitem__(self, _k):
            return FakeKGSLDev()

    fake_tg_dev.Device = FakeKGSLRegistry()
    unalloc_buf = FakeBuf(bytearray(64), allocated=False)
    warp.make_coherent(unalloc_buf)
    assert unalloc_buf.is_allocated() is True
