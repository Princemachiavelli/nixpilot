#!/usr/bin/env python3
"""Standalone NixOS daemon for StarPilot Vision Speed-Limit & STOP Sign detection on Hexagon v65 CDSP.

Consumes `camerad`'s existing road VisionIPC stream (never starts a camera), runs StarPilot's
quantized US traffic-sign detector, PAN96 proposal network, face verifier, and multi-head digit
readers on the SDM845 CDSP via SNPE 1.61 (`AcceleratedSignCore`), and publishes confirmed speed-limit
and STOP-sign observations to:
  1. cereal `nixpilotVisionSigns` (when present in the active openpilot schema), and
  2. atomic JSON status at `/run/nixpilot/vision-signs.json` (always).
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

LOG = logging.getLogger("nixpilot.vision_signs")

MPH_TO_MS = 0.44704
SOURCE_TTL_NS = 1_500_000_000
TICK_SECONDS = 0.05
OFFROAD_TICK_SECONDS = 0.5
MODEL_RETRY_SECONDS = 5.0
MAX_CONSECUTIVE_INFER_ERRORS = 5
STATUS_HEARTBEAT_SECONDS = 1.0
OFFROAD_HEARTBEAT_SECONDS = 10.0


@dataclass(frozen=True)
class VisionSignsConfig:
    speed_limit_enabled: bool = True
    stop_sign_enabled: bool = True
    is_metric: bool = False
    min_speed_confidence: float = 0.70
    min_stop_confidence: float = 0.65
    speed_hold_seconds: float = 30.0
    stop_hold_seconds: float = 3.0
    interval_seconds: float = 0.20
    followup_interval_seconds: float = 0.10
    require_onroad: bool = True
    require_forward_gear: bool = True
    filter_truck_speed_signs: bool = True
    higher_speed_window_seconds: float = 180.0
    block_stop_on_motorway: bool = True
    max_stop_speed_mph: float = 55.0


def parse_config(doc: dict[str, Any]) -> VisionSignsConfig:
    return VisionSignsConfig(
        speed_limit_enabled=bool(doc.get("speedLimitEnabled", True)),
        stop_sign_enabled=bool(doc.get("stopSignEnabled", True)),
        is_metric=bool(doc.get("isMetric", False)),
        min_speed_confidence=float(doc.get("minSpeedConfidence", 0.70)),
        min_stop_confidence=float(doc.get("minStopConfidence", 0.65)),
        speed_hold_seconds=max(1.0, float(doc.get("speedHoldSeconds", 30.0))),
        stop_hold_seconds=max(0.5, float(doc.get("stopHoldSeconds", 3.0))),
        interval_seconds=max(0.05, float(doc.get("intervalSeconds", 0.20))),
        followup_interval_seconds=max(
            0.05, float(doc.get("followupIntervalSeconds", 0.10))
        ),
        require_onroad=bool(doc.get("requireOnroad", True)),
        require_forward_gear=bool(doc.get("requireForwardGear", True)),
        filter_truck_speed_signs=bool(doc.get("filterTruckSpeedSigns", True)),
        higher_speed_window_seconds=max(
            0.0, float(doc.get("higherSpeedWindowSeconds", 180.0))
        ),
        block_stop_on_motorway=bool(doc.get("blockStopOnMotorway", True)),
        max_stop_speed_mph=max(0.0, float(doc.get("maxStopSpeedMph", 55.0))),
    )


def is_likely_truck_towing_speed_sign(
    detected_mph: int,
    mapd_limit_mph: float,
    *,
    recent_higher_speed: bool = False,
) -> bool:
    """Reject California/US white 'AUTOS WITH TRAILERS / TRUCKS 55 MAXIMUM' signs on 65+ mph highways.

    StarPilot's DSP numeric classifier reads only digits (not header text), so white regulatory
    55 mph truck/trailer signs posted along 65/70 mph freeways look identical to a normal 55 sign.
    Suppress 55 mph vision reads when mapd confirms the highway limit is >= 65 mph OR when a
    higher speed limit (> 55 mph) was seen recently (the passenger 65/70 and truck 55 signs are
    almost always posted near each other, even on stretches where OSM has no maxspeed tag).
    """
    if detected_mph != 55:
        return False
    if mapd_limit_mph >= 64.5:
        return True
    if 0.0 < mapd_limit_mph <= 60.0:
        return False
    return recent_higher_speed


def nv12_to_bgr(
    raw: np.ndarray,
    *,
    width: int,
    height: int,
    stride: int,
    uv_offset: int,
    cv2_module=None,
) -> np.ndarray:
    if cv2_module is None:
        import cv2 as cv2_module  # type: ignore[no-redef]
    required = uv_offset + stride * (height // 2)
    if raw.size < required or stride < width or width <= 0 or height <= 0:
        raise ValueError("Invalid road NV12 VisionBuf geometry")
    y = raw[: stride * height].reshape((height, stride))[:, :width]
    uv = raw[uv_offset:required].reshape((height // 2, stride))[:, :width]
    return cv2_module.cvtColorTwoPlane(
        y, uv.reshape(height // 2, width // 2, 2), cv2_module.COLOR_YUV2BGR_NV12
    )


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
            prefix=".vision-signs.", suffix=".tmp", dir=str(path.parent)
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


class VisionSignsService:
    """Testable controller encapsulating DSP speed-limit + STOP sign inference and expiry."""

    def __init__(
        self,
        *,
        config: VisionSignsConfig,
        core_factory,
        client_factory,
        submaster,
        publish_cereal=None,
        status_path: Path | None = None,
        frame_converter=nv12_to_bgr,
        mono_clock=time.monotonic,
        boot_clock=lambda: time.clock_gettime_ns(time.CLOCK_BOOTTIME),
    ):
        self.config = config
        self._core_factory = core_factory
        self._client_factory = client_factory
        self._sm = submaster
        self._publish_cereal = publish_cereal
        self._status_path = status_path
        self._convert_frame = frame_converter
        self._mono = mono_clock
        self._boot_ns = boot_clock

        self.core = None
        self.client = None
        self._last_core_attempt: float | None = None
        self._consecutive_infer_errors = 0
        self._last_infer = 0.0
        self._last_candidate = 0.0
        self._last_status_write = 0.0

        self._speed_mph: int = 0
        self._speed_conf: float = 0.0
        self._speed_expiry: float = 0.0
        self._last_higher_speed_time: float | None = None
        self._stop_conf: float = 0.0
        self._stop_bbox: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._stop_expiry: float = 0.0
        self.last_status: dict[str, Any] = {}

    def _clear_holds(self) -> None:
        self._speed_mph = 0
        self._speed_conf = 0.0
        self._speed_expiry = 0.0
        self._last_higher_speed_time = None
        self._stop_conf = 0.0
        self._stop_bbox = (0, 0, 0, 0)
        self._stop_expiry = 0.0

    def _reset_runtime(self) -> None:
        self._clear_holds()
        self._consecutive_infer_errors = 0
        self.client = None
        if self.core is not None:
            close = getattr(self.core, "close", None)
            if close is not None:
                close()
            self.core = None

    def _mapd_speed_limit_mph(self) -> float:
        if self._sm is None or not self._sm.alive.get("mapdOut", False):
            return 0.0
        mp = self._sm["mapdOut"]
        if not bool(getattr(mp, "tileLoaded", True)):
            return 0.0
        mps = float(getattr(mp, "speedLimit", 0.0) or 0.0)
        return (mps / MPH_TO_MS) if mps > 0.0 else 0.0

    def _is_motorway(self) -> bool:
        if self._sm is None or not self._sm.alive.get("mapdOut", False):
            return False
        mp = self._sm["mapdOut"]
        if not bool(getattr(mp, "tileLoaded", True)):
            return False
        return str(getattr(mp, "highwayClass", "")).lower() == "motorway"

    def _ego_speed_mph(self) -> float:
        if self._sm is None or not self._sm.alive.get("carState", False):
            return 0.0
        v_ego = float(getattr(self._sm["carState"], "vEgo", 0.0) or 0.0)
        return (v_ego / MPH_TO_MS) if v_ego > 0.0 else 0.0

    def _stop_sign_blocked(self) -> bool:
        if self.config.block_stop_on_motorway and self._is_motorway():
            return True
        limit = self.config.max_stop_speed_mph
        return limit > 0.0 and self._ego_speed_mph() > limit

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

    def _emit(
        self,
        *,
        status: str,
        now: float,
        used_dsp: bool = False,
        inference_ms: float = 0.0,
        frame_id: int = 0,
        error: str = "",
    ) -> dict[str, Any]:
        speed_valid = (
            self.config.speed_limit_enabled
            and self._speed_mph > 0
            and now <= self._speed_expiry
        )
        stop_valid = (
            self.config.stop_sign_enabled
            and self._stop_conf > 0.0
            and now <= self._stop_expiry
        )
        speed_mph = self._speed_mph if speed_valid else 0
        speed_mps = round(speed_mph * MPH_TO_MS, 3) if speed_valid else 0.0

        payload = {
            "status": status,
            "usedDsp": bool(used_dsp),
            "speedLimitValid": bool(speed_valid),
            "speedLimitMph": int(speed_mph),
            "speedLimitMps": float(speed_mps),
            "speedConfidence": round(float(self._speed_conf), 4)
            if speed_valid
            else 0.0,
            "stopSignDetected": bool(stop_valid),
            "stopConfidence": round(float(self._stop_conf), 4) if stop_valid else 0.0,
            "stopBbox": list(self._stop_bbox) if stop_valid else [0, 0, 0, 0],
            "inferenceMs": round(float(inference_ms), 2),
            "frameId": int(frame_id),
            "monoTimeNs": int(now * 1e9),
            "error": error,
        }
        changed = any(
            payload[k] != self.last_status.get(k)
            for k in ("status", "usedDsp", "speedLimitMph", "stopSignDetected", "error")
        )
        if self._publish_cereal is not None:
            self._publish_cereal(payload)
        heartbeat = (
            OFFROAD_HEARTBEAT_SECONDS
            if payload["status"] in ("offroad", "disabled")
            else STATUS_HEARTBEAT_SECONDS
        )
        if changed or now - self._last_status_write >= heartbeat:
            write_status_json(self._status_path, payload)
            self._last_status_write = now
        self.last_status = payload
        return payload

    def tick(self) -> dict[str, Any]:
        now = self._mono()
        if not self.config.speed_limit_enabled and not self.config.stop_sign_enabled:
            self._reset_runtime()
            return self._emit(status="disabled", now=now)

        ready, reason = self._authority_ready()
        if not ready:
            self._reset_runtime()
            return self._emit(status=reason, now=now)

        if self.core is None:
            if (
                self._last_core_attempt is not None
                and (now - self._last_core_attempt) < MODEL_RETRY_SECONDS
            ):
                return self._emit(status="waiting_dsp", now=now)
            self._last_core_attempt = now
            try:
                self.core = self._core_factory()
            except Exception as err:  # noqa: BLE001 - isolate DSP/OpenCV init faults in daemon loop
                LOG.warning("Failed to initialize vision sign core: %s", err)
                return self._emit(status="init_error", now=now, error=str(err))

        if self.client is None:
            self.client = self._client_factory()
            if self.client is None:
                return self._emit(status="waiting_camera", now=now)

        interval = (
            self.config.followup_interval_seconds
            if (self._last_candidate > 0.0 and (now - self._last_candidate) < 2.0)
            else self.config.interval_seconds
        )
        if now - self._last_infer < interval:
            return self.last_status or self._emit(status="ready", now=now)

        buf = self.client.recv()
        if buf is None:
            return self.last_status or self._emit(status="waiting_frame", now=now)

        eof_boot_ns = int(getattr(self.client, "timestamp_eof", 0) or 0)
        frame_id = int(getattr(self.client, "frame_id", 0) or 0)
        if eof_boot_ns > 0 and (self._boot_ns() - eof_boot_ns) > SOURCE_TTL_NS:
            return self._emit(status="stale_frame", now=now, frame_id=frame_id)

        width = int(getattr(buf, "width", 0))
        height = int(getattr(buf, "height", 0))
        stride = int(getattr(buf, "stride", width))
        uv_offset = int(getattr(buf, "uv_offset", stride * height))
        import numpy as np

        raw = np.frombuffer(buf.data, dtype=np.uint8)
        try:
            frame_bgr = self._convert_frame(
                raw, width=width, height=height, stride=stride, uv_offset=uv_offset
            )
        except (ValueError, IndexError, TypeError, RuntimeError) as err:
            return self._emit(
                status="invalid_frame", now=now, frame_id=frame_id, error=str(err)
            )

        t0 = self._mono()
        self._last_infer = t0
        try:
            detection = self.core.infer(frame_bgr)
        except Exception as err:  # noqa: BLE001 - isolate SNPE/OpenCV inference faults in daemon loop
            err_now = self._mono()
            self._consecutive_infer_errors += 1
            LOG.warning(
                "Vision sign inference error (%d/%d): %s",
                self._consecutive_infer_errors,
                MAX_CONSECUTIVE_INFER_ERRORS,
                err,
            )
            if self._consecutive_infer_errors >= MAX_CONSECUTIVE_INFER_ERRORS:
                close = getattr(self.core, "close", None)
                if close is not None:
                    try:
                        close()
                    except Exception as close_err:  # noqa: BLE001
                        LOG.debug("Vision sign core close error: %s", close_err)
                self.core = None
                self._consecutive_infer_errors = 0
                self._last_core_attempt = err_now
            return self._emit(
                status="inference_error",
                now=err_now,
                frame_id=frame_id,
                error=str(err),
            )
        self._consecutive_infer_errors = 0
        t1 = self._mono()
        inference_ms = max(0.0, (t1 - t0) * 1000.0)
        used_dsp = bool(getattr(self.core, "last_inference_used_dsp", False))

        mapd_mph = self._mapd_speed_limit_mph()
        if mapd_mph > 55.5:
            self._last_higher_speed_time = t1
        elif 0.0 < mapd_mph <= 55.5:
            self._last_higher_speed_time = None

        if self.config.speed_limit_enabled and detection is not None:
            conf = float(getattr(detection, "confidence", 0.0))
            strong = bool(getattr(detection, "strong_consensus", False))
            mph = int(getattr(detection, "speed_limit_mph", 0))
            if mph > 0 and (conf >= self.config.min_speed_confidence or strong):
                recent_higher = (
                    self._last_higher_speed_time is not None
                    and (t1 - self._last_higher_speed_time)
                    <= self.config.higher_speed_window_seconds
                )
                if (
                    self.config.filter_truck_speed_signs
                    and is_likely_truck_towing_speed_sign(
                        mph, mapd_mph, recent_higher_speed=recent_higher
                    )
                ):
                    LOG.debug(
                        "Filtered likely truck/towing %d mph sign (mapd=%.1f mph, recent_higher=%s)",
                        mph,
                        mapd_mph,
                        recent_higher,
                    )
                else:
                    if mph > 55:
                        self._last_higher_speed_time = t1
                    elif mph < 55 and not self._is_motorway():
                        self._last_higher_speed_time = None
                    self._speed_mph = mph
                    self._speed_conf = conf
                    self._speed_expiry = t1 + self.config.speed_hold_seconds
                    self._last_candidate = t1

        if self.config.stop_sign_enabled:
            if self._stop_sign_blocked():
                self._stop_conf = 0.0
                self._stop_bbox = (0, 0, 0, 0)
                self._stop_expiry = 0.0
            else:
                stops = getattr(self.core, "stop_detections", None) or ()
                best = max(
                    stops,
                    key=lambda s: float(getattr(s, "confidence", 0.0)),
                    default=None,
                )
                if (
                    best is not None
                    and float(best.confidence) >= self.config.min_stop_confidence
                ):
                    self._stop_conf = float(best.confidence)
                    bbox = getattr(best, "bbox", (0, 0, 0, 0))
                    self._stop_bbox = tuple(int(v) for v in bbox[:4])  # type: ignore[assignment]
                    self._stop_expiry = t1 + self.config.stop_hold_seconds
                    self._last_candidate = t1

        return self._emit(
            status="valid",
            now=t1,
            used_dsp=used_dsp,
            inference_ms=inference_ms,
            frame_id=frame_id,
        )

    def close(self) -> None:
        self._reset_runtime()


def _make_cereal_publisher():
    try:
        from openpilot.cereal import messaging
        from openpilot.cereal.services import SERVICE_LIST

        if "nixpilotVisionSigns" not in SERVICE_LIST:
            LOG.info(
                "cereal schema has no nixpilotVisionSigns; publishing JSON status only"
            )
            return None
        pm = messaging.PubMaster(["nixpilotVisionSigns"])
    except (ImportError, OSError, RuntimeError) as err:
        LOG.info("cereal unavailable (%s); publishing JSON status only", err)
        return None

    def publish(payload: dict[str, Any]) -> None:
        msg = messaging.new_message(
            "nixpilotVisionSigns", valid=(payload["status"] == "valid")
        )
        ev = msg.nixpilotVisionSigns
        ev.active = payload["status"] == "valid"
        ev.usedDsp = payload["usedDsp"]
        ev.speedLimitValid = payload["speedLimitValid"]
        ev.speedLimitMph = int(payload["speedLimitMph"])
        ev.speedLimitMps = float(payload["speedLimitMps"])
        ev.speedConfidence = float(payload["speedConfidence"])
        ev.stopSignDetected = payload["stopSignDetected"]
        ev.stopConfidence = float(payload["stopConfidence"])
        ev.inferenceMs = float(payload["inferenceMs"])
        ev.frameId = int(payload["frameId"])
        ev.status = str(payload["status"])
        pm.send("nixpilotVisionSigns", msg)

    return publish


def _make_road_client():
    from msgq.visionipc import VisionIpcClient
    from openpilot.cereal.visionipc import VisionStreamType

    # Prefer narrow road stream when available (comma 3X), falling back to wide road
    # on single-front-camera devices (comma four / mici).
    candidates = [
        getattr(VisionStreamType, name, None)
        for name in (
            "VISION_STREAM_NARROW_ROAD",
            "VISION_STREAM_ROAD",
            "VISION_STREAM_WIDE_ROAD",
        )
    ]
    available = (
        set(VisionIpcClient.available_streams("camerad", False))
        if hasattr(VisionIpcClient, "available_streams")
        else None
    )
    if available is not None and not available:
        return None
    for stream in candidates:
        if stream is None or (available is not None and stream not in available):
            continue
        client = VisionIpcClient("camerad", stream, True)
        if client.connect(False):
            LOG.info("Connected to camerad VisionIPC stream %s", stream)
            return client
    return None


def _make_sign_core(config: VisionSignsConfig):
    try:
        import cv2

        cv2.setNumThreads(1)
    except ImportError:
        pass
    from nixpilot_dsp.starpilot.speed_limits.vision.dsp_signs import AcceleratedSignCore

    return AcceleratedSignCore(
        is_metric=config.is_metric, speed_enabled=config.speed_limit_enabled
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Standalone Hexagon v65 DSP Speed-Limit & STOP Sign daemon"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to vision-signs JSON configuration",
    )
    parser.add_argument(
        "--status-file",
        type=Path,
        default=Path("/run/nixpilot/vision-signs.json"),
        help="Atomic JSON status output path",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
    )

    try:
        os.sched_setaffinity(0, {0, 1})
    except OSError:
        pass

    cfg_doc = (
        json.loads(args.config.read_text())
        if (args.config is not None and args.config.is_file())
        else {}
    )
    config = parse_config(cfg_doc)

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
        "Starting nixpilot-vision-signs daemon (speed=%s, stop=%s, status=%s)",
        config.speed_limit_enabled,
        config.stop_sign_enabled,
        args.status_file,
    )
    # Notify systemd immediately so heavy cereal/OpenCV/DSP imports never block multi-user.target
    # (numpy, cv2, and nixpilot_dsp remain completely unloaded while offroad).
    _sd_notify(b"READY=1")

    from openpilot.cereal import messaging
    from openpilot.cereal.services import SERVICE_LIST

    sub_topics = ["deviceState", "carState"]
    ignore_topics = ["carState"]
    if "mapdOut" in SERVICE_LIST:
        sub_topics.append("mapdOut")
        ignore_topics.append("mapdOut")

    sm = messaging.SubMaster(
        sub_topics,
        ignore_alive=ignore_topics,
        ignore_valid=ignore_topics,
    )
    service = VisionSignsService(
        config=config,
        core_factory=lambda: _make_sign_core(config),
        client_factory=_make_road_client,
        submaster=sm,
        publish_cereal=_make_cereal_publisher(),
        status_path=args.status_file,
    )

    last_wd = time.monotonic()
    try:
        while not stop.is_set():
            t0 = time.monotonic()
            if t0 - last_wd >= 10.0:
                _sd_notify(b"WATCHDOG=1")
                last_wd = t0
            res = service.tick()
            elapsed = time.monotonic() - t0
            tick = (
                OFFROAD_TICK_SECONDS
                if res.get("status") in ("offroad", "disabled")
                else TICK_SECONDS
            )
            stop.wait(max(0.005, tick - elapsed))
    finally:
        service.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
