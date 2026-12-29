#!/usr/bin/env python3
"""Host unit & integration tests for standalone DSP V-ASM, Vision Signs, and openpilot HUD/SLC wiring."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


REPO_ROOT = Path(__file__).resolve().parents[2]
VASM_PATH = Path(
    os.environ.get("VASM_DAEMON_PATH", REPO_ROOT / "pkgs/nixpilot-vasm/vasm_daemon.py")
)
SIGNS_PATH = Path(
    os.environ.get(
        "VISION_SIGNS_DAEMON_PATH",
        REPO_ROOT / "pkgs/nixpilot-vision-signs/vision_signs_daemon.py",
    )
)
VASM_MOD = _load_module("nixpilot_vasm_daemon", VASM_PATH)
SIGNS_MOD = _load_module("nixpilot_vision_signs_daemon", SIGNS_PATH)


class FakeSubMaster:
    def __init__(
        self,
        *,
        started: bool = True,
        gear: str = "drive",
        alive: dict[str, bool] | None = None,
    ):
        self.data = {
            "deviceState": SimpleNamespace(started=started),
            "carState": SimpleNamespace(gearShifter=gear, vEgo=15.0),
        }
        self.alive = {"deviceState": True, "carState": True}
        if alive:
            self.alive.update(alive)

    def update(self, _timeout: int = 0) -> None:
        pass

    def __getitem__(self, key: str):
        return self.data[key]


class FakeVisionBuf:
    def __init__(
        self,
        width: int,
        height: int,
        stride: int | None = None,
        uv_offset: int | None = None,
    ):
        self.width = width
        self.height = height
        self.stride = stride or width
        self.uv_offset = uv_offset if uv_offset is not None else self.stride * height
        total = self.uv_offset + self.stride * (height // 2)
        arr = np.full(total, 128, dtype=np.uint8)
        arr[: self.stride * height] = 100
        self.data = memoryview(arr)


class FakeVisionClient:
    def __init__(
        self,
        buf: FakeVisionBuf | None,
        *,
        frame_id: int = 1,
        eof_boot_ns: int = 10_000_000_000,
    ):
        self._buf = buf
        self.frame_id = frame_id
        self.timestamp_eof = eof_boot_ns

    def recv(self):
        return self._buf


class FakeVasmInference:
    def __init__(
        self, scores: dict[str, float] | None = None, *, fail_load: bool = False
    ):
        self.scores = scores or {"left": 0.0, "right": 0.0}
        self.fail_load = fail_load
        self.loaded = False
        self.closed = False
        self.last_error = "mock DSP error" if fail_load else ""

    def load(self) -> bool:
        if self.fail_load:
            return False
        self.loaded = True
        return True

    def infer_crops(self, crops, *, width: int, height: int, annotation):
        assert set(crops) == set(annotation.configured_sides)
        return dict(self.scores)

    def close(self) -> None:
        self.closed = True
        self.loaded = False


class FakeSignCore:
    def __init__(self, *, detection=None, stops=(), used_dsp: bool = True):
        self.detection = detection
        self.stop_detections = list(stops)
        self.last_inference_used_dsp = used_dsp
        self.closed = False

    def infer(self, frame_bgr):
        assert frame_bgr.ndim == 3 and frame_bgr.shape[2] == 3
        return self.detection

    def close(self) -> None:
        self.closed = True


class TestDspAssetsIntegrity(unittest.TestCase):
    def test_vasm_runtime_manifest_and_native_prep(self):
        from nixpilot_dsp.starpilot.spot_monitor import dsp, inference

        # Regenerated NixOS runtime.json must pass StarPilot's strict SHA-256 verification
        dsp.verify_runtime()
        self.assertTrue(inference.DEFAULT_MODEL_PATH.is_file())
        # Compiled libvasm_prep.so must load cleanly on host
        prep = inference._native_prepare()
        self.assertIsNotNone(
            prep, "libvasm_prep.so compiled from vasm_prep.cc should load"
        )

    def test_signs_manifest_and_supported_gate(self):
        from nixpilot_dsp.starpilot.speed_limits.vision import dsp_signs, traffic_signs
        from nixpilot_dsp.starpilot.vision_dsp import BUNDLED_DIRECTORY

        manifest_path = (
            traffic_signs.TrafficSignModelCore.ASSET_DIR / "dsp_manifest.json"
        )
        checked = dsp_signs.checked_file(manifest_path, dsp_signs.MANIFEST_SHA256)
        manifest = json.loads(checked.read_text())
        for name, digest in manifest["runtime"].items():
            dsp_signs.checked_file(BUNDLED_DIRECTORY / name, digest)

        # Verify STARPILOT_SIGNS_DSP override works without AGNOS 20.8.3 /VERSION file
        old = os.environ.get("STARPILOT_SIGNS_DSP")
        try:
            os.environ["STARPILOT_SIGNS_DSP"] = "1"
            self.assertTrue(dsp_signs.supported(is_metric=False))
            self.assertFalse(dsp_signs.supported(is_metric=True))
            os.environ["STARPILOT_SIGNS_DSP"] = "0"
            self.assertFalse(dsp_signs.supported(is_metric=False))
        finally:
            if old is None:
                os.environ.pop("STARPILOT_SIGNS_DSP", None)
            else:
                os.environ["STARPILOT_SIGNS_DSP"] = old


class TestVasmDaemon(unittest.TestCase):
    def _sample_config_doc(self):
        return {
            "confidence": 0.85,
            "confirmSeconds": 0.30,
            "intervalMs": 100,
            "annotation": {
                "version": 1,
                "frameWidth": 640,
                "frameHeight": 480,
                "left": [[40, 120], [220, 120], [220, 340], [40, 340]],
                "right": [[420, 120], [600, 120], [600, 340], [420, 340]],
            },
        }

    def test_config_and_params_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "vasm.json"
            params_dir = Path(tmp) / "params"
            params_dir.mkdir()
            cfg_path.write_text(
                json.dumps({"confidence": 0.85, "confirmSeconds": 0.30})
            )

            cfg = VASM_MOD.load_effective_config(cfg_path, params_dir)
            self.assertIsNone(cfg.annotation)

            # Runtime override via /data/params/d/NixpilotVasmConfig adds polygons & raises confidence
            override = {
                "confidence": 0.90,
                "annotation": self._sample_config_doc()["annotation"],
            }
            (params_dir / VASM_MOD.PARAM_KEY).write_text(json.dumps(override))
            cfg2 = VASM_MOD.load_effective_config(cfg_path, params_dir)
            self.assertAlmostEqual(cfg2.confidence, 0.90)
            self.assertIsNotNone(cfg2.annotation)
            self.assertEqual(cfg2.annotation.configured_sides, ("left", "right"))

    def test_nv12_crop_extraction_with_padded_stride(self):
        cfg = VASM_MOD.parse_config(self._sample_config_doc())
        assert cfg.annotation is not None
        # Padded stride > width and extra uv_offset gap (like real Qualcomm Venus/CAMSS buffers)
        buf = FakeVisionBuf(width=640, height=480, stride=768, uv_offset=768 * 512)
        crops = VASM_MOD.extract_nv12_crops(
            np.frombuffer(buf.data, dtype=np.uint8),
            width=buf.width,
            height=buf.height,
            stride=buf.stride,
            uv_offset=buf.uv_offset,
            annotation=cfg.annotation,
        )
        self.assertEqual(set(crops), {"left", "right"})
        for arr in crops.values():
            self.assertEqual(arr.dtype, np.uint8)
            self.assertEqual(arr.ndim, 2)
            self.assertEqual(arr.shape[0] % 3, 0)

    def test_vasm_hysteresis_camera_mirror_and_gating(self):
        now = [100.0]
        boot_ns = [10_000_000_000]
        cfg = VASM_MOD.parse_config(self._sample_config_doc())
        inf = FakeVasmInference(scores={"left": 0.99, "right": 0.01})
        sm = FakeSubMaster(started=True, gear="drive")
        buf = FakeVisionBuf(640, 480)
        client = FakeVisionClient(buf, frame_id=7, eof_boot_ns=boot_ns[0])
        published = []

        with tempfile.TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "vasm.json"
            svc = VASM_MOD.VasmService(
                config_loader=lambda: cfg,
                inference_factory=lambda: inf,
                client_factory=lambda: client,
                submaster=sm,
                publish_cereal=published.append,
                status_path=status_file,
                mono_clock=lambda: now[0],
                boot_clock=lambda: boot_ns[0],
            )

            # Feed 10 Hz high camera-left score -> must confirm displayRight after >= 0.30s
            for step in range(6):
                now[0] += 0.11
                boot_ns[0] += 110_000_000
                client.timestamp_eof = boot_ns[0]
                client.frame_id = 10 + step
                res = svc.tick()
            self.assertEqual(res["status"], "valid")
            self.assertFalse(res["displayLeft"])
            self.assertTrue(
                res["displayRight"],
                "camera-left vehicle must map to display-right warning",
            )
            self.assertTrue(status_file.is_file())
            self.assertTrue(json.loads(status_file.read_text())["displayRight"])
            self.assertGreaterEqual(len(published), 6)

            # Shift into reverse -> clears warning and tears down runtime
            sm.data["carState"] = SimpleNamespace(gearShifter="reverse", vEgo=0.0)
            now[0] += 0.11
            res_rev = svc.tick()
            self.assertEqual(res_rev["status"], "not_forward_gear")
            self.assertFalse(res_rev["displayRight"])
            self.assertTrue(inf.closed)


class TestVisionSignsDaemon(unittest.TestCase):
    def test_speed_and_stop_detection_and_expiry(self):
        now = [200.0]
        boot_ns = [20_000_000_000]
        cfg = SIGNS_MOD.parse_config(
            {
                "speedLimitEnabled": True,
                "stopSignEnabled": True,
                "minSpeedConfidence": 0.70,
                "minStopConfidence": 0.65,
                "speedHoldSeconds": 10.0,
                "stopHoldSeconds": 2.0,
                "intervalSeconds": 0.20,
            }
        )
        det = SimpleNamespace(
            speed_limit_mph=45, confidence=0.92, strong_consensus=True
        )
        stop = SimpleNamespace(confidence=0.88, bbox=(100, 120, 180, 200))
        core = FakeSignCore(detection=det, stops=[stop], used_dsp=True)
        sm = FakeSubMaster(started=True, gear="drive")
        buf = FakeVisionBuf(320, 240)
        client = FakeVisionClient(buf, frame_id=42, eof_boot_ns=boot_ns[0])
        published = []

        with tempfile.TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "vision-signs.json"
            svc = SIGNS_MOD.VisionSignsService(
                config=cfg,
                core_factory=lambda: core,
                client_factory=lambda: client,
                submaster=sm,
                publish_cereal=published.append,
                status_path=status_file,
                frame_converter=lambda raw, **kw: np.zeros(
                    (240, 320, 3), dtype=np.uint8
                ),
                mono_clock=lambda: now[0],
                boot_clock=lambda: boot_ns[0],
            )

            now[0] += 0.25
            res = svc.tick()
            self.assertEqual(res["status"], "valid")
            self.assertTrue(res["usedDsp"])
            self.assertTrue(res["speedLimitValid"])
            self.assertEqual(res["speedLimitMph"], 45)
            self.assertAlmostEqual(res["speedLimitMps"], 45 * 0.44704, places=2)
            self.assertTrue(res["stopSignDetected"])
            self.assertEqual(res["stopBbox"], [100, 120, 180, 200])
            self.assertEqual(json.loads(status_file.read_text())["speedLimitMph"], 45)

            # Advance 3s with no detections: STOP sign (2s hold) expires, speed limit (10s hold) persists
            core.detection = None
            core.stop_detections = []
            now[0] += 3.0
            boot_ns[0] += 3_000_000_000
            client.timestamp_eof = boot_ns[0]
            res2 = svc.tick()
            self.assertTrue(res2["speedLimitValid"])
            self.assertEqual(res2["speedLimitMph"], 45)
            self.assertFalse(res2["stopSignDetected"])

            # Advance another 8s: speed limit (10s hold) also expires
            now[0] += 8.0
            boot_ns[0] += 8_000_000_000
            client.timestamp_eof = boot_ns[0]
            res3 = svc.tick()
            self.assertFalse(res3["speedLimitValid"])
            self.assertEqual(res3["speedLimitMph"], 0)

    def test_truck_towing_55_mph_sign_filtered_on_65_plus_freeway(self):
        now = [200.0]
        boot_ns = [200_000_000_000]
        cfg = SIGNS_MOD.parse_config(
            {"speedHoldSeconds": 10.0, "intervalSeconds": 0.20}
        )
        det_55 = SimpleNamespace(
            speed_limit_mph=55, confidence=0.95, strong_consensus=True
        )
        det_65 = SimpleNamespace(
            speed_limit_mph=65, confidence=0.94, strong_consensus=True
        )
        core = FakeSignCore(detection=det_65, stops=[], used_dsp=True)
        sm = FakeSubMaster(started=True, gear="drive")
        sm.alive["mapdOut"] = True
        sm.data["mapdOut"] = SimpleNamespace(tileLoaded=True, speedLimit=65.0 * 0.44704)
        buf = FakeVisionBuf(320, 240)
        client = FakeVisionClient(buf, frame_id=10, eof_boot_ns=boot_ns[0])

        svc = SIGNS_MOD.VisionSignsService(
            config=cfg,
            core_factory=lambda: core,
            client_factory=lambda: client,
            submaster=sm,
            frame_converter=lambda raw, **kw: np.zeros((240, 320, 3), dtype=np.uint8),
            mono_clock=lambda: now[0],
            boot_clock=lambda: boot_ns[0],
        )

        # Confirm 65 mph freeway sign is accepted
        now[0] += 0.25
        res = svc.tick()
        self.assertEqual(res["speedLimitMph"], 65)

        # California 'TRUCKS / AUTOS WITH TRAILERS 55 MAXIMUM' sign on 65 mph highway -> rejected, 65 hold preserved
        core.detection = det_55
        now[0] += 0.5
        boot_ns[0] += 500_000_000
        client.timestamp_eof = boot_ns[0]
        res2 = svc.tick()
        self.assertEqual(res2["speedLimitMph"], 65)

        # Legitimate 55 mph highway (mapd says 55 mph) -> 55 mph sign IS accepted
        sm.data["mapdOut"] = SimpleNamespace(tileLoaded=True, speedLimit=55.0 * 0.44704)
        now[0] += 0.5
        boot_ns[0] += 500_000_000
        client.timestamp_eof = boot_ns[0]
        res3 = svc.tick()
        self.assertEqual(res3["speedLimitMph"], 55)

    def test_truck_55_mph_blocked_after_recent_higher_speed_without_mapd_limit(self):
        now = [300.0]
        boot_ns = [300_000_000_000]
        cfg = SIGNS_MOD.parse_config(
            {
                "speedHoldSeconds": 10.0,
                "intervalSeconds": 0.20,
                "higherSpeedWindowSeconds": 120.0,
            }
        )
        det_55 = SimpleNamespace(
            speed_limit_mph=55, confidence=0.95, strong_consensus=True
        )
        det_65 = SimpleNamespace(
            speed_limit_mph=65, confidence=0.94, strong_consensus=True
        )
        core = FakeSignCore(detection=det_65, stops=[], used_dsp=True)
        sm = FakeSubMaster(started=True, gear="drive")
        # mapd has motorway tile loaded but no OSM maxspeed tag (speedLimit == 0, like CA-14 seg 16/17)
        sm.alive["mapdOut"] = True
        sm.data["mapdOut"] = SimpleNamespace(
            tileLoaded=True, speedLimit=0.0, highwayClass="motorway"
        )
        buf = FakeVisionBuf(320, 240)
        client = FakeVisionClient(buf, frame_id=10, eof_boot_ns=boot_ns[0])

        svc = SIGNS_MOD.VisionSignsService(
            config=cfg,
            core_factory=lambda: core,
            client_factory=lambda: client,
            submaster=sm,
            frame_converter=lambda raw, **kw: np.zeros((240, 320, 3), dtype=np.uint8),
            mono_clock=lambda: now[0],
            boot_clock=lambda: boot_ns[0],
        )

        # See 65 mph passenger sign
        now[0] += 0.25
        res = svc.tick()
        self.assertEqual(res["speedLimitMph"], 65)

        # 30s later (even after 10s HUD hold expired), adjacent 55 mph truck sign is blocked
        core.detection = det_55
        now[0] += 30.0
        boot_ns[0] += 30_000_000_000
        client.timestamp_eof = boot_ns[0]
        res2 = svc.tick()
        self.assertFalse(res2["speedLimitValid"])
        self.assertEqual(res2["speedLimitMph"], 0)

        # After the higher-speed window expires (>120s), a 55 mph reading IS accepted
        now[0] += 100.0
        boot_ns[0] += 100_000_000_000
        client.timestamp_eof = boot_ns[0]
        res3 = svc.tick()
        self.assertTrue(res3["speedLimitValid"])
        self.assertEqual(res3["speedLimitMph"], 55)

    def test_stop_sign_blocked_on_motorway_and_above_55_mph(self):
        now = [400.0]
        boot_ns = [400_000_000_000]
        cfg = SIGNS_MOD.parse_config(
            {
                "stopHoldSeconds": 3.0,
                "intervalSeconds": 0.20,
                "blockStopOnMotorway": True,
                "maxStopSpeedMph": 55.0,
            }
        )
        stop = SimpleNamespace(confidence=0.82, bbox=(10, 20, 60, 80))
        core = FakeSignCore(detection=None, stops=[stop], used_dsp=True)
        sm = FakeSubMaster(started=True, gear="drive")
        sm.alive["mapdOut"] = True
        buf = FakeVisionBuf(320, 240)
        client = FakeVisionClient(buf, frame_id=10, eof_boot_ns=boot_ns[0])

        svc = SIGNS_MOD.VisionSignsService(
            config=cfg,
            core_factory=lambda: core,
            client_factory=lambda: client,
            submaster=sm,
            frame_converter=lambda raw, **kw: np.zeros((240, 320, 3), dtype=np.uint8),
            mono_clock=lambda: now[0],
            boot_clock=lambda: boot_ns[0],
        )

        # 1) On motorway even at 25 mph (traffic jam on I-405) -> blocked
        sm.data["carState"] = SimpleNamespace(gearShifter="drive", vEgo=25.0 * 0.44704)
        sm.data["mapdOut"] = SimpleNamespace(
            tileLoaded=True, speedLimit=65.0 * 0.44704, highwayClass="motorway"
        )
        now[0] += 0.25
        res_mw = svc.tick()
        self.assertFalse(res_mw["stopSignDetected"])

        # 2) Non-motorway rural highway at 60 mph (> 55 mph) -> blocked
        sm.data["carState"] = SimpleNamespace(gearShifter="drive", vEgo=60.0 * 0.44704)
        sm.data["mapdOut"] = SimpleNamespace(
            tileLoaded=True, speedLimit=65.0 * 0.44704, highwayClass="trunk"
        )
        now[0] += 0.25
        boot_ns[0] += 250_000_000
        client.timestamp_eof = boot_ns[0]
        res_fast = svc.tick()
        self.assertFalse(res_fast["stopSignDetected"])

        # 3) Surface street at 30 mph -> accepted
        sm.data["carState"] = SimpleNamespace(gearShifter="drive", vEgo=30.0 * 0.44704)
        sm.data["mapdOut"] = SimpleNamespace(
            tileLoaded=True, speedLimit=35.0 * 0.44704, highwayClass="residential"
        )
        now[0] += 0.25
        boot_ns[0] += 250_000_000
        client.timestamp_eof = boot_ns[0]
        res_city = svc.tick()
        self.assertTrue(res_city["stopSignDetected"])

        # 4) Accelerating onto motorway clears any lingering STOP hold immediately
        sm.data["mapdOut"] = SimpleNamespace(
            tileLoaded=True, speedLimit=65.0 * 0.44704, highwayClass="motorway"
        )
        now[0] += 0.25
        boot_ns[0] += 250_000_000
        client.timestamp_eof = boot_ns[0]
        res_clr = svc.tick()
        self.assertFalse(res_clr["stopSignDetected"])


class TestOpenpilotPatchIntegration:
    def test_cereal_schema_and_hud_state(self, monkeypatch: pytest.MonkeyPatch):
        from openpilot.cereal import messaging
        from openpilot.cereal.services import SERVICE_LIST

        assert "nixpilotVasmState" in SERVICE_LIST
        assert "nixpilotVisionSigns" in SERVICE_LIST

        m1 = messaging.new_message("nixpilotVasmState", valid=True)
        m1.nixpilotVasmState.active = True
        m1.nixpilotVasmState.leftWarning = True
        m1.nixpilotVasmState.rightWarning = False
        m1.nixpilotVasmState.leftConfidence = 0.94
        m1.nixpilotVasmState.status = "valid"
        rt1 = messaging.log_from_bytes(m1.to_bytes())
        assert rt1.nixpilotVasmState.active
        assert rt1.nixpilotVasmState.leftWarning
        assert rt1.nixpilotVasmState.leftConfidence == pytest.approx(0.94, abs=1e-3)

        m2 = messaging.new_message("nixpilotVisionSigns", valid=True)
        m2.nixpilotVisionSigns.active = True
        m2.nixpilotVisionSigns.usedDsp = True
        m2.nixpilotVisionSigns.speedLimitValid = True
        m2.nixpilotVisionSigns.speedLimitMph = 35
        m2.nixpilotVisionSigns.speedLimitMps = 35 * 0.44704
        m2.nixpilotVisionSigns.stopSignDetected = True
        rt2 = messaging.log_from_bytes(m2.to_bytes())
        assert rt2.nixpilotVisionSigns.speedLimitMph == 35
        assert rt2.nixpilotVisionSigns.stopSignDetected
        assert rt2.nixpilotVisionSigns.usedDsp

        # Verify DspVisionHud state logic with isolated monkeypatched stubs on headless runners
        monkeypatch.setitem(
            sys.modules,
            "pyray",
            SimpleNamespace(
                Rectangle=object, Font=object, Color=object, Vector2=object
            ),
        )
        monkeypatch.setitem(
            sys.modules,
            "openpilot.system.ui.lib.text_measure",
            SimpleNamespace(
                measure_text_cached=lambda *_a, **_kw: SimpleNamespace(x=20.0, y=20.0)
            ),
        )
        monkeypatch.delitem(
            sys.modules, "openpilot.selfdrive.ui.onroad.dsp_vision_hud", raising=False
        )
        from openpilot.selfdrive.ui.onroad.dsp_vision_hud import DspVisionHud

        class FakeUiSm:
            def __init__(self):
                self.alive = {"nixpilotVasmState": True, "nixpilotVisionSigns": True}

            def __getitem__(self, key):
                return (
                    rt1.nixpilotVasmState
                    if key == "nixpilotVasmState"
                    else rt2.nixpilotVisionSigns
                )

        hud = DspVisionHud()
        fake_ui = SimpleNamespace(
            is_metric=False,
            sm=FakeUiSm(),
            received_since_started=lambda k: True,
        )
        hud.update(fake_ui)
        assert hud.vasm_left
        assert not hud.vasm_right
        assert hud.speed_limit == pytest.approx(35.0, abs=0.1)
        assert hud.stop_detected
        assert hud.used_dsp


if __name__ == "__main__":
    unittest.main()
