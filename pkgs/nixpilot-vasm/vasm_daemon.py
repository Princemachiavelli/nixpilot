#!/usr/bin/env python3
"""Standalone NixOS daemon for StarPilot V-ASM (Visual Adjacent-Spot Monitoring) on Hexagon v65 CDSP.

Consumes the existing `camerad` cabin VisionIPC stream (never starts a camera), crops the configured
left/right side-window polygons, runs StarPilot's QAT ShuffleNetV2 batch-2 DLC on the SDM845 CDSP
via SNPE 1.61 (`libvasm_prep.so` + `dsp_runner`), applies the F0.5 EMA warning hysteresis policy,
and publishes advisory visual observations to:
  1. cereal `nixpilotVasmState` (when present in the active openpilot schema), and
  2. atomic JSON status at `/run/nixpilot/vasm.json` (always).

Safety invariant: purely advisory visual observation; never modifies OEM blindspot signals,
lane-change gating, or vehicle controls.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np
    from nixpilot_dsp.starpilot.spot_monitor.inference import VASMInference
    from nixpilot_dsp.starpilot.spot_monitor.policy import Annotation, WarningState

LOG = logging.getLogger("nixpilot.vasm")

SOURCE_TTL_NS = 500_000_000
BASE_INTERVAL_NS = 100_000_000  # 10 Hz nominal
TICK_SECONDS = 0.05
OFFROAD_TICK_SECONDS = 0.5
MODEL_RETRY_SECONDS = 5.0
CONFIG_REFRESH_SECONDS = 2.0
STATUS_HEARTBEAT_SECONDS = 1.0
OFFROAD_HEARTBEAT_SECONDS = 10.0
PARAM_KEY = "NixpilotVasmConfig"


@dataclass(frozen=True)
class VasmConfig:
    confidence: float = 0.85
    confirm_seconds: float = 0.30
    annotation: Annotation | None = None
    interval_ns: int = BASE_INTERVAL_NS
    require_onroad: bool = True
    require_forward_gear: bool = True


def _parse_annotation(doc: dict[str, Any]) -> Annotation | None:
    ann = doc.get("annotation")
    if not ann:
        return None
    from nixpilot_dsp.starpilot.spot_monitor.policy import Annotation, decode_annotation

    if isinstance(ann, Annotation):
        return ann
    if isinstance(ann, dict):
        # Accept both StarPilot's schema {"version": 1, "width", "height", "poly_left", "poly_right"}
        # and the NixOS module schema {"frameWidth", "frameHeight", "left", "right"}.
        poly_left = ann.get("poly_left", ann.get("left"))
        poly_right = ann.get("poly_right", ann.get("right"))
        if not poly_left and not poly_right:
            return None
        normalized = {
            "version": int(ann.get("version", 1)),
            "width": int(ann.get("width", ann.get("frameWidth", 1344))),
            "height": int(ann.get("height", ann.get("frameHeight", 760))),
            "poly_left": poly_left if poly_left else None,
            "poly_right": poly_right if poly_right else None,
        }
        return decode_annotation(json.dumps(normalized))
    return None


def parse_config(doc: dict[str, Any]) -> VasmConfig:
    from nixpilot_dsp.starpilot.spot_monitor.policy import WarningPolicy

    confidence = float(doc.get("confidence", 0.85))
    confirm = float(doc.get("confirmSeconds", doc.get("smoothSeconds", 0.30)))
    interval_ms = float(doc.get("intervalMs", 100.0))
    interval_ns = max(50_000_000, int(interval_ms * 1_000_000))
    annotation = _parse_annotation(doc)
    # Validate policy thresholds eagerly
    WarningPolicy(threshold=confidence, smooth_seconds=confirm)
    return VasmConfig(
        confidence=confidence,
        confirm_seconds=confirm,
        annotation=annotation,
        interval_ns=interval_ns,
        require_onroad=bool(doc.get("requireOnroad", True)),
        require_forward_gear=bool(doc.get("requireForwardGear", True)),
    )


def load_effective_config(
    config_path: Path | None, params_dir: Path | None = None
) -> VasmConfig:
    base: dict[str, Any] = {}
    if config_path is not None and config_path.is_file():
        base = json.loads(config_path.read_text())
    if params_dir is not None:
        override_path = params_dir / PARAM_KEY
        if override_path.is_file():
            try:
                raw = override_path.read_text().strip()
                if raw:
                    override = json.loads(raw)
                    if isinstance(override, dict):
                        base.update(override)
            except (OSError, ValueError, KeyError, TypeError) as err:
                LOG.warning("Ignoring invalid %s override: %s", override_path, err)
    return parse_config(base)


def extract_nv12_crops(
    raw: np.ndarray,
    *,
    width: int,
    height: int,
    stride: int,
    uv_offset: int,
    annotation: Annotation,
) -> dict[str, np.ndarray]:
    import numpy as np
    from nixpilot_dsp.starpilot.spot_monitor.policy import crop_for_side

    required = uv_offset + stride * (height // 2)
    if raw.size < required or stride < width or height <= 0 or width <= 0:
        raise ValueError("Invalid cabin NV12 VisionBuf geometry")
    y_plane = raw[: stride * height].reshape((height, stride))[:, :width]
    uv_plane = raw[uv_offset:required].reshape((height // 2, stride))[:, :width]
    crops: dict[str, np.ndarray] = {}
    for side in annotation.configured_sides:
        crop = crop_for_side(annotation, side, width, height)
        if crop is None:
            raise ValueError(f"Unconfigured polygon for side {side}")
        y_crop = y_plane[crop.y : crop.y + crop.height, crop.x : crop.x + crop.width]
        uv_crop = uv_plane[
            crop.y // 2 : (crop.y + crop.height) // 2, crop.x : crop.x + crop.width
        ]
        crops[side] = np.ascontiguousarray(np.vstack((y_crop, uv_crop)))
    return crops


def is_forward_gear(car_state: Any) -> bool:
    gear = getattr(car_state, "gearShifter", None)
    name = str(gear).lower() if gear is not None else ""
    return name not in ("park", "reverse")


def write_status_json(path: Path | None, payload: dict[str, Any]) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".vasm.", suffix=".tmp", dir=str(path.parent)
        )
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(payload, fh, separators=(",", ":"))
                fh.write("\n")
            os.chmod(tmp_name, 0o644)
            os.replace(tmp_name, path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
    except OSError as err:
        LOG.debug("Failed writing status JSON %s: %s", path, err)


class VasmService:
    """Testable controller encapsulating V-ASM inference, policy updates, and publication."""

    def __init__(
        self,
        *,
        config_loader,
        inference_factory,
        client_factory,
        submaster,
        publish_cereal=None,
        status_path: Path | None = None,
        mono_clock=time.monotonic,
        boot_clock=lambda: time.clock_gettime_ns(time.CLOCK_BOOTTIME),
    ):
        self._config_loader = config_loader
        self._inference_factory = inference_factory
        self._client_factory = client_factory
        self._sm = submaster
        self._publish_cereal = publish_cereal
        self._status_path = status_path
        self._mono = mono_clock
        self._boot_ns = boot_clock

        from nixpilot_dsp.starpilot.spot_monitor.policy import WarningPolicy

        self.config: VasmConfig = self._config_loader()
        self.policy = WarningPolicy(
            threshold=self.config.confidence, smooth_seconds=self.config.confirm_seconds
        )
        self.model: VASMInference | None = None
        self.client = None

        self._last_config_refresh = self._mono()
        self._last_model_attempt = 0.0
        self._last_infer_start = 0.0
        self._last_status_write = 0.0
        self._last_side_mono: dict[str, float | None] = {"left": None, "right": None}
        self.last_status: dict[str, Any] = {}

    def _refresh_config(self, now: float) -> None:
        if now - self._last_config_refresh < CONFIG_REFRESH_SECONDS:
            return
        self._last_config_refresh = now
        try:
            updated = self._config_loader()
        except (OSError, ValueError, KeyError, TypeError) as err:
            LOG.warning("Config reload failed: %s", err)
            return
        if updated != self.config:
            from nixpilot_dsp.starpilot.spot_monitor.policy import WarningPolicy

            self.config = updated
            self.policy = WarningPolicy(
                threshold=updated.confidence, smooth_seconds=updated.confirm_seconds
            )
            self._last_side_mono = {"left": None, "right": None}

    def _emit(
        self,
        *,
        status: str,
        now: float,
        state: WarningState | None = None,
        inference_ms: float = 0.0,
        frame_id: int = 0,
        error: str = "",
    ) -> dict[str, Any]:
        payload = {
            "status": status,
            "backend": "snpe_dsp",
            "displayLeft": bool(state.display_left) if state is not None else False,
            "displayRight": bool(state.display_right) if state is not None else False,
            "leftConfidence": round(float(state.display_left_confidence), 4)
            if state is not None
            else 0.0,
            "rightConfidence": round(float(state.display_right_confidence), 4)
            if state is not None
            else 0.0,
            "inferenceMs": round(float(inference_ms), 2),
            "frameId": int(frame_id),
            "monoTimeNs": int(now * 1e9),
            "error": error,
        }
        changed = (
            payload["status"] != self.last_status.get("status")
            or payload["displayLeft"] != self.last_status.get("displayLeft")
            or payload["displayRight"] != self.last_status.get("displayRight")
            or payload["error"] != self.last_status.get("error")
        )
        if self._publish_cereal is not None:
            self._publish_cereal(payload)
        heartbeat = (
            OFFROAD_HEARTBEAT_SECONDS
            if payload["status"] in ("offroad", "unconfigured")
            else STATUS_HEARTBEAT_SECONDS
        )
        if changed or now - self._last_status_write >= heartbeat:
            write_status_json(self._status_path, payload)
            self._last_status_write = now
        self.last_status = payload
        return payload

    def _reset_runtime(self) -> None:
        self.policy.reset()
        self._last_side_mono = {"left": None, "right": None}
        self.client = None
        if self.model is not None:
            self.model.close()
            self.model = None

    def _authority_ready(self) -> tuple[bool, str]:
        if self._sm is None:
            return True, "ok"
        self._sm.update(0)
        if self.config.require_onroad and (
            not self._sm.alive.get("deviceState", False)
            or not bool(self._sm["deviceState"].started)
        ):
            return False, "offroad"
        if (
            self.config.require_forward_gear
            and self._sm.alive.get("carState", False)
            and not is_forward_gear(self._sm["carState"])
        ):
            return False, "not_forward_gear"
        return True, "ok"

    def tick(self) -> dict[str, Any]:
        now = self._mono()
        self._refresh_config(now)

        if (
            self.config.annotation is None
            or not self.config.annotation.configured_sides
        ):
            self._reset_runtime()
            return self._emit(status="unconfigured", now=now)

        ready, reason = self._authority_ready()
        if not ready:
            self._reset_runtime()
            return self._emit(status=reason, now=now)

        if self.model is None:
            if now - self._last_model_attempt < MODEL_RETRY_SECONDS:
                return self._emit(status="waiting_dsp", now=now)
            self._last_model_attempt = now
            candidate = self._inference_factory()
            if not candidate.load():
                err = getattr(candidate, "last_error", "VASM DSP load failed")
                LOG.warning("V-ASM DSP load failed: %s", err)
                return self._emit(status="dsp_unavailable", now=now, error=err)
            self.model = candidate

        if self.client is None:
            self.client = self._client_factory()
            if self.client is None:
                return self._emit(status="waiting_camera", now=now)

        if (now - self._last_infer_start) * 1e9 < self.config.interval_ns:
            return self.last_status or self._emit(status="ready", now=now)

        buf = self.client.recv()
        if buf is None:
            return self.last_status or self._emit(status="waiting_frame", now=now)

        eof_boot_ns = int(getattr(self.client, "timestamp_eof", 0) or 0)
        frame_id = int(getattr(self.client, "frame_id", 0) or 0)
        if eof_boot_ns > 0 and (self._boot_ns() - eof_boot_ns) > SOURCE_TTL_NS:
            self.policy.reset()
            return self._emit(status="stale_frame", now=now, frame_id=frame_id)

        width = int(getattr(buf, "width", 0))
        height = int(getattr(buf, "height", 0))
        stride = int(getattr(buf, "stride", width))
        uv_offset = int(getattr(buf, "uv_offset", stride * height))
        import numpy as np

        raw = np.frombuffer(buf.data, dtype=np.uint8)
        annotation = self.config.annotation
        try:
            crops = extract_nv12_crops(
                raw,
                width=width,
                height=height,
                stride=stride,
                uv_offset=uv_offset,
                annotation=annotation,
            )
        except (ValueError, IndexError, TypeError) as err:
            self.policy.reset()
            return self._emit(
                status="invalid_frame", now=now, frame_id=frame_id, error=str(err)
            )

        t0 = self._mono()
        self._last_infer_start = t0
        scores = self.model.infer_crops(
            crops, width=width, height=height, annotation=annotation
        )
        t1 = self._mono()
        inference_ms = max(0.0, (t1 - t0) * 1000.0)

        if scores is None:
            err = getattr(self.model, "last_error", "inference failed")
            self.model.close()
            self.model = None
            self.policy.reset()
            return self._emit(
                status="inference_error",
                now=t1,
                frame_id=frame_id,
                inference_ms=inference_ms,
                error=err,
            )

        for side in annotation.configured_sides:
            prev = self._last_side_mono[side]
            dt = (t1 - prev) if (prev is not None and t1 > prev) else 0.05
            score = float(scores[side])
            self.policy.update(side, [1.0 - score, score], now=t1, dt=dt)
            self._last_side_mono[side] = t1

        state = self.policy.state(t1)
        return self._emit(
            status="valid",
            now=t1,
            state=state,
            inference_ms=inference_ms,
            frame_id=frame_id,
        )

    def close(self) -> None:
        self._reset_runtime()


def _make_cereal_publisher():
    try:
        from openpilot.cereal import messaging
        from openpilot.cereal.services import SERVICE_LIST

        if "nixpilotVasmState" not in SERVICE_LIST:
            LOG.info(
                "cereal schema has no nixpilotVasmState; publishing JSON status only"
            )
            return None
        pm = messaging.PubMaster(["nixpilotVasmState"])
    except (ImportError, OSError, RuntimeError) as err:
        LOG.info("cereal unavailable (%s); publishing JSON status only", err)
        return None

    def publish(payload: dict[str, Any]) -> None:
        msg = messaging.new_message(
            "nixpilotVasmState", valid=(payload["status"] == "valid")
        )
        ev = msg.nixpilotVasmState
        ev.active = payload["status"] == "valid"
        ev.leftWarning = payload["displayLeft"]
        ev.rightWarning = payload["displayRight"]
        ev.leftConfidence = float(payload["leftConfidence"])
        ev.rightConfidence = float(payload["rightConfidence"])
        ev.inferenceMs = float(payload["inferenceMs"])
        ev.frameId = int(payload["frameId"])
        ev.status = str(payload["status"])
        pm.send("nixpilotVasmState", msg)

    return publish


def _make_cabin_client():
    from msgq.visionipc import VisionIpcClient
    from openpilot.cereal.visionipc import VisionStreamType

    client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_CABIN, True)
    return client if client.connect(False) else None


def _make_vasm_inference(model_path: Path | None):
    from nixpilot_dsp.starpilot.spot_monitor.inference import (
        DEFAULT_MODEL_PATH,
        VASMInference,
    )

    return VASMInference(model_path if model_path is not None else DEFAULT_MODEL_PATH)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Standalone Hexagon v65 DSP V-ASM daemon"
    )
    parser.add_argument(
        "--config", type=Path, default=None, help="Path to V-ASM JSON configuration"
    )
    parser.add_argument("--model", type=Path, default=None, help="Path to vasm.dlc")
    parser.add_argument(
        "--params-dir",
        type=Path,
        default=Path("/data/params/d"),
        help="openpilot Params directory for runtime polygon overrides",
    )
    parser.add_argument(
        "--status-file",
        type=Path,
        default=Path("/run/nixpilot/vasm.json"),
        help="Atomic JSON status output path",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
    )

    try:
        os.sched_setaffinity(0, {0, 1, 2})
    except OSError:
        pass

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda _s, _f: stop.set())

    def _sd_notify(msg: bytes) -> None:
        ns = os.getenv("NOTIFY_SOCKET")
        if not ns:
            return
        try:
            import socket

            addr = ("\0" + ns[1:]) if ns.startswith("@") else ns
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
                s.sendto(msg, addr)
        except OSError:
            pass

    LOG.info(
        "Starting nixpilot-vasm daemon (model=%s, status=%s)",
        args.model,
        args.status_file,
    )
    # Notify systemd immediately so cereal/numpy/DSP imports never block multi-user.target
    # (numpy and nixpilot_dsp stay completely unloaded until the car actually goes onroad).
    _sd_notify(b"READY=1")

    from openpilot.cereal import messaging

    sm = messaging.SubMaster(
        ["deviceState", "carState"],
        ignore_alive=["carState"],
        ignore_valid=["carState"],
    )
    publish_cereal = _make_cereal_publisher()
    require_onroad = True
    try:
        require_onroad = load_effective_config(
            args.config, args.params_dir
        ).require_onroad
    except (OSError, ValueError, KeyError, TypeError) as err:
        LOG.warning("Failed reading effective V-ASM config: %s", err)

    service: VasmService | None = None
    last_wd = time.monotonic()
    last_offroad_write = -OFFROAD_HEARTBEAT_SECONDS
    try:
        while not stop.is_set():
            t0 = time.monotonic()
            if t0 - last_wd >= 10.0:
                _sd_notify(b"WATCHDOG=1")
                last_wd = t0
            idle_offroad = False
            if service is None:
                sm.update(0)
                onroad = bool(
                    sm.alive.get("deviceState", False) and sm["deviceState"].started
                )
                if not require_onroad or onroad:
                    service = VasmService(
                        config_loader=lambda: load_effective_config(
                            args.config, args.params_dir
                        ),
                        inference_factory=lambda: _make_vasm_inference(args.model),
                        client_factory=_make_cabin_client,
                        submaster=sm,
                        publish_cereal=publish_cereal,
                        status_path=args.status_file,
                    )
                    res = service.tick()
                    idle_offroad = res.get("status") in ("offroad", "unconfigured")
                else:
                    idle_offroad = True
                    payload = {
                        "status": "offroad",
                        "backend": "snpe_dsp",
                        "displayLeft": False,
                        "displayRight": False,
                        "leftConfidence": 0.0,
                        "rightConfidence": 0.0,
                        "inferenceMs": 0.0,
                        "frameId": 0,
                        "monoTimeNs": int(t0 * 1e9),
                        "error": "",
                    }
                    if publish_cereal is not None:
                        publish_cereal(payload)
                    if t0 - last_offroad_write >= OFFROAD_HEARTBEAT_SECONDS:
                        write_status_json(args.status_file, payload)
                        last_offroad_write = t0
            else:
                res = service.tick()
                idle_offroad = res.get("status") in ("offroad", "unconfigured")
            elapsed = time.monotonic() - t0
            tick = OFFROAD_TICK_SECONDS if idle_offroad else TICK_SECONDS
            stop.wait(max(0.005, tick - elapsed))
    finally:
        if service is not None:
            service.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
