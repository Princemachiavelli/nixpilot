#!/usr/bin/env python3
"""Android Auto USB-Gadget (FunctionFS / AAP 1.7) sender + Dual-Mode Phone Bridge for Jetson Orin NX.

Architecture:
  1. Writes FunctionFS v2 descriptors (1 vendor-specific interface, Bulk IN + Bulk OUT,
     with ALL_CTRL_RECIP) to /dev/ffs-aa/ep0, binds Tegra XUDC (VID 0x18D1 / PID 0x2D00),
     and runs an ep0 event thread handling USB ENABLE/DISABLE and AOA control transfers.
  2. Speaks full Android Auto Protocol (AAP 1.7, backwards-compatible with 1.5/1.6)
     mobile-device role over ep1/ep2:
     - VersionRequest -> VersionResponse (up to 1.7)
     - TLS 1.2 Server handshake over SSL_HANDSHAKE (0x0003) using MemoryBIO
     - ServiceDiscoveryRequest/Response across all AAP channels: Video Sink (H.264/H.265,
       10 resolutions incl. 1440p/4K/portrait, UpdateUiConfig 0x8009/0x800A), Input Source
       (multi-touch + steering-wheel keys), Media/Speech/System Audio Sinks, Car Microphone
       Source, Sensor Channel (all 21 sensor types), Bluetooth Channel, Media Browser,
       Cluster Media/Nav Status, and Wi-Fi Projection.
  3. Dual-Mode Display Multiplexer:
     - "sway" mode: streams Annex-B H.264 from the headless Sway Wayland desktop
       (HUD, Web, AA Phone Viewer tab, Split HUD+AA, Waydroid Android Apps, Term, OSK)
       using Jetson hardware NVENC (nvv4l2h264enc) with single-slice libx264 fallback.
     - "passthrough" mode: forwards raw Annex-B H.264 frames directly from a real
       Android phone connected via AAPhoneBridge (Wireless AA Bluetooth+Wi-Fi TCP or
       USB-A AOA host) with zero decode/re-encode latency! Double-tapping the top-left
       escape corner or long-pressing steering-wheel NEXT/PREV/VOICE returns to Sway
       without disconnecting the phone's Android Auto session.
  4. Bridges phone audio/mic/sensors/cluster metadata bidirectionally with the car head
     unit in BOTH Sway and Passthrough modes.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import logging
import math
import os
import queue
import select
import signal
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

# Ensure sibling modules (aap_proto, aa_phone_bridge) are importable when run directly.
_MOD_DIR = str(Path(__file__).resolve().parent)
if _MOD_DIR not in sys.path:
    sys.path.insert(0, _MOD_DIR)

from aa_carplay_bridge import CarPlayBridge, CarPlayConfig
from aa_phone_bridge import (
    AAPhoneBridge,
    PhoneHeadUnitProfile,
    WirelessAPConfig,
)
from aap_proto import (
    AAP_PROTOCOL_MAJOR,
    AAP_PROTOCOL_MINOR,
    AUDIO_FOCUS_GAIN,
    AUDIO_FOCUS_GAIN_TRANSIENT,
    AUDIO_FOCUS_GAIN_TRANSIENT_MAY_DUCK,
    AUDIO_FOCUS_RELEASE,
    AUDIO_STREAM_GUIDANCE,
    AUDIO_STREAM_MEDIA,
    AUDIO_STREAM_SYSTEM,
    CODEC_AUDIO_PCM,
    CODEC_VIDEO_H264_BP,
    FLAG_BULK,
    FLAG_CONTROL,
    FLAG_ENCRYPTED,
    FLAG_FIRST,
    FLAG_LAST,
    KEYCODE_MEDIA_NEXT,
    KEYCODE_MEDIA_PAUSE,
    KEYCODE_MEDIA_PLAY,
    KEYCODE_MEDIA_PREVIOUS,
    KEYCODE_SEARCH,
    MAX_FRAME_PAYLOAD,
    MSG_AUDIO_FOCUS_REQ,
    MSG_AUDIO_FOCUS_RESP,
    MSG_AUTH_COMPLETE,
    MSG_AV_ACK,
    MSG_AV_INPUT_OPEN_REQ,
    MSG_AV_INPUT_OPEN_RESP,
    MSG_AV_MEDIA,
    MSG_AV_MEDIA_WITH_TS,
    MSG_AV_SETUP_REQ,
    MSG_AV_SETUP_RESP,
    MSG_AV_START_IND,
    MSG_AV_STOP_IND,
    MSG_BATTERY_STATUS_NOTIF,
    MSG_BT_AUTH_DATA,
    MSG_BT_AUTH_RESULT,
    MSG_BT_PAIRING_REQ,
    MSG_BT_PAIRING_RESP,
    MSG_CALL_AVAILABILITY_STATUS,
    MSG_CHANNEL_OPEN_REQ,
    MSG_CHANNEL_OPEN_RESP,
    MSG_INPUT_BINDING_REQ,
    MSG_INPUT_BINDING_RESP,
    MSG_INPUT_REPORT,
    MSG_MEDIA_PLAYBACK_METADATA,
    MSG_MEDIA_PLAYBACK_STATUS,
    MSG_NAV_DISTANCE_EVENT,
    MSG_NAV_FOCUS_REQ,
    MSG_NAV_FOCUS_RESP,
    MSG_NAV_STATUS,
    MSG_NAV_TURN_EVENT,
    MSG_PING_REQ,
    MSG_PING_RESP,
    MSG_SENSOR_EVENT_IND,
    MSG_SENSOR_START_REQ,
    MSG_SENSOR_START_RESP,
    MSG_SERVICE_DISCOVERY_REQ,
    MSG_SERVICE_DISCOVERY_RESP,
    MSG_SERVICE_DISCOVERY_UPDATE,
    MSG_SHUTDOWN_REQ,
    MSG_SHUTDOWN_RESP,
    MSG_SSL_HANDSHAKE,
    MSG_UPDATE_UI_CONFIG_REPLY,
    MSG_UPDATE_UI_CONFIG_REQ,
    MSG_VERSION_REQ,
    MSG_VERSION_RESP,
    MSG_VIDEO_FOCUS_IND,
    MSG_VIDEO_FOCUS_REQ,
    MSG_VOICE_SESSION_REQ,
    MSG_WIFI_CRED_REQ,
    MSG_WIFI_CRED_RESP,
    SENSOR_DRIVING_STATUS,
    SENSOR_GEAR,
    SENSOR_LOCATION,
    SENSOR_NAMES,
    SENSOR_NIGHT_MODE,
    SENSOR_PARKING_BRAKE,
    SENSOR_SPEED,
    TOUCH_ACTION_DOWN,
    TOUCH_ACTION_MOVED,
    TOUCH_ACTION_POINTER_DOWN,
    TOUCH_ACTION_POINTER_UP,
    TOUCH_ACTION_UP,
    VIDEO_FOCUS_PROJECTED,
    VIDEO_RES_MAP,
    TouchPointer,
    build_update_ui_config_reply,
    parse_touch_event,
    parse_update_ui_config_req,
    pb_field_bytes,
    pb_field_varint,
    pb_iter_fields,
    pb_packed_varints,
    pb_signed,
    pb_varint,
)

__all__ = [
    "AAP_PROTOCOL_MAJOR",
    "AAP_PROTOCOL_MINOR",
    "AUDIO_FOCUS_GAIN",
    "AUDIO_FOCUS_GAIN_TRANSIENT",
    "AUDIO_FOCUS_GAIN_TRANSIENT_MAY_DUCK",
    "AUDIO_FOCUS_RELEASE",
    "FLAG_BULK",
    "FLAG_CONTROL",
    "FLAG_ENCRYPTED",
    "FLAG_FIRST",
    "FLAG_LAST",
    "KEYCODE_MEDIA_NEXT",
    "KEYCODE_MEDIA_PAUSE",
    "KEYCODE_MEDIA_PLAY",
    "KEYCODE_MEDIA_PREVIOUS",
    "KEYCODE_SEARCH",
    "MAX_FRAME_PAYLOAD",
    "MSG_AUDIO_FOCUS_REQ",
    "MSG_AUDIO_FOCUS_RESP",
    "MSG_AUTH_COMPLETE",
    "MSG_AV_ACK",
    "MSG_AV_INPUT_OPEN_REQ",
    "MSG_AV_INPUT_OPEN_RESP",
    "MSG_AV_MEDIA",
    "MSG_AV_MEDIA_WITH_TS",
    "MSG_AV_SETUP_REQ",
    "MSG_AV_SETUP_RESP",
    "MSG_AV_START_IND",
    "MSG_AV_STOP_IND",
    "MSG_BT_PAIRING_REQ",
    "MSG_BT_PAIRING_RESP",
    "MSG_CHANNEL_OPEN_REQ",
    "MSG_CHANNEL_OPEN_RESP",
    "MSG_INPUT_BINDING_REQ",
    "MSG_INPUT_BINDING_RESP",
    "MSG_INPUT_REPORT",
    "MSG_MEDIA_PLAYBACK_METADATA",
    "MSG_MEDIA_PLAYBACK_STATUS",
    "MSG_NAV_DISTANCE_EVENT",
    "MSG_NAV_FOCUS_REQ",
    "MSG_NAV_FOCUS_RESP",
    "MSG_NAV_STATUS",
    "MSG_NAV_TURN_EVENT",
    "MSG_PING_REQ",
    "MSG_PING_RESP",
    "MSG_SENSOR_EVENT_IND",
    "MSG_SENSOR_START_REQ",
    "MSG_SENSOR_START_RESP",
    "MSG_SERVICE_DISCOVERY_REQ",
    "MSG_SERVICE_DISCOVERY_RESP",
    "MSG_SHUTDOWN_REQ",
    "MSG_SHUTDOWN_RESP",
    "MSG_SSL_HANDSHAKE",
    "MSG_UPDATE_UI_CONFIG_REPLY",
    "MSG_UPDATE_UI_CONFIG_REQ",
    "MSG_VERSION_REQ",
    "MSG_VERSION_RESP",
    "MSG_VIDEO_FOCUS_IND",
    "MSG_VIDEO_FOCUS_REQ",
    "MSG_VOICE_SESSION_REQ",
    "SENSOR_DRIVING_STATUS",
    "SENSOR_GEAR",
    "SENSOR_LOCATION",
    "SENSOR_NAMES",
    "SENSOR_NIGHT_MODE",
    "SENSOR_PARKING_BRAKE",
    "SENSOR_SPEED",
    "VIDEO_RES_MAP",
    "AASession",
    "TouchDispatcher",
    "WaylandVirtualPointer",
    "ensure_tls_cert",
    "pb_field_bytes",
    "pb_field_varint",
    "pb_iter_fields",
    "pb_packed_varints",
    "pb_varint",
]

logging.basicConfig(
    level=os.environ.get("AA_LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("nixpilot-aa-sender")

# --- FunctionFS v2 constants ---
FUNCTIONFS_DESCRIPTORS_MAGIC_V2 = 3
FUNCTIONFS_STRINGS_MAGIC = 2
FUNCTIONFS_HAS_FS_DESC = 1
FUNCTIONFS_HAS_HS_DESC = 2
FUNCTIONFS_HAS_SS_DESC = 4
FUNCTIONFS_ALL_CTRL_RECIP = 64

FFS_EVENT_BIND = 0
FFS_EVENT_UNBIND = 1
FFS_EVENT_ENABLE = 2
FFS_EVENT_DISABLE = 3
FFS_EVENT_SETUP = 4

# AOA USB vendor control requests
AOA_GET_PROTOCOL = 51
AOA_SEND_STRING = 52
AOA_START = 53

_NVENC_AVAILABLE_CACHE: bool | None = None


def probe_nvenc_available() -> bool:
    """Return True if Jetson GStreamer nvv4l2h264enc (Tegra NVENC) works on this host."""
    global _NVENC_AVAILABLE_CACHE
    if _NVENC_AVAILABLE_CACHE is not None:
        return _NVENC_AVAILABLE_CACHE
    mode = os.environ.get("AA_VIDEO_ENCODER", "auto").lower()
    if mode == "x264":
        _NVENC_AVAILABLE_CACHE = False
        return False
    env = dict(os.environ)
    ld_extra = "/run/opengl-driver/lib"
    if os.path.isdir(ld_extra) and ld_extra not in env.get("LD_LIBRARY_PATH", ""):
        env["LD_LIBRARY_PATH"] = (
            f"{ld_extra}:{env['LD_LIBRARY_PATH']}"
            if env.get("LD_LIBRARY_PATH")
            else ld_extra
        )
    try:
        r = subprocess.run(
            [
                "gst-launch-1.0",
                "-q",
                "videotestsrc",
                "num-buffers=2",
                "!",
                "video/x-raw,width=320,height=240,framerate=30/1,format=NV12",
                "!",
                "nvvidconv",
                "!",
                "video/x-raw(memory:NVMM),format=NV12",
                "!",
                "nvv4l2h264enc",
                "profile=0",
                "!",
                "fakesink",
            ],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        _NVENC_AVAILABLE_CACHE = r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        _NVENC_AVAILABLE_CACHE = False
    log.info(
        "Video encoder probe: nvv4l2h264enc available=%s (AA_VIDEO_ENCODER=%s)",
        _NVENC_AVAILABLE_CACHE,
        mode,
    )
    return _NVENC_AVAILABLE_CACHE


# --- Pure-Python Wayland zwlr_virtual_pointer_v1 injector ---
class WaylandVirtualPointer:
    """Injects absolute mouse/touch events directly into a wlroots compositor (Sway/cage)."""

    BTN_LEFT = 0x110

    def __init__(
        self,
        runtime_dir: str = "/run/nixpilot-aa/wayland",
        display_name: str = "wayland-0",
    ) -> None:
        self.runtime_dir = runtime_dir
        self.display_name = display_name
        self.sock: socket.socket | None = None
        self.vp_id: int | None = None
        self.lock = threading.Lock()
        self.touch_width = 800
        self.touch_height = 480
        self.margin_x_offset = 0.0
        self.margin_x_span = 800.0
        self.margin_y_offset = 0.0
        self.margin_y_span = 480.0
        self._video_dims = (800, 480, 0, 0)
        self.touch_space = os.environ.get("AA_TOUCH_SPACE", "auto").lower()
        self._active_space = False

    def _active_dims(self) -> tuple[int, int]:
        vw, vh, wm, hm = self._video_dims
        aw = (vw - wm) if (vw > 0 and 0 < wm < vw) else max(1, vw)
        ah = (vh - hm) if (vh > 0 and 0 < hm < vh) else max(1, vh)
        return aw, ah

    def _recompute_margin_bounds(self) -> None:
        vw, vh, wm, hm = self._video_dims
        aw, ah = self._active_dims()
        # Subaru Starlink (DENSO CP1.5) advertises legacy TouchConfig=(800, 450) in
        # ServiceDiscovery while emitting TouchEvents in active video pixel space
        # (0..active_w, 0..active_h) with margins already stripped.
        use_active = self.touch_space == "active" or (
            self.touch_space == "auto"
            and (
                self._active_space
                or (
                    vw > 0
                    and vh > 0
                    and (self.touch_width < aw or self.touch_height < ah)
                )
            )
        )
        self._active_space = use_active
        if use_active:
            self.margin_x_offset = 0.0
            self.margin_x_span = float(aw)
            self.margin_y_offset = 0.0
            self.margin_y_span = float(ah)
            return

        if vw > 0 and wm > 0 and wm < vw:
            self.margin_x_offset = self.touch_width * (wm / 2.0) / vw
            self.margin_x_span = self.touch_width * (vw - wm) / vw
        else:
            self.margin_x_offset = 0.0
            self.margin_x_span = float(self.touch_width)
        if vh > 0 and hm > 0 and hm < vh:
            self.margin_y_offset = self.touch_height * (hm / 2.0) / vh
            self.margin_y_span = self.touch_height * (vh - hm) / vh
        else:
            self.margin_y_offset = 0.0
            self.margin_y_span = float(self.touch_height)

    def set_extent(self, width: int, height: int) -> None:
        if width > 0 and height > 0:
            self.touch_width = width
            self.touch_height = height
            self._active_space = False
            self._recompute_margin_bounds()

    def set_margins(
        self, video_w: int, video_h: int, width_margin: int, height_margin: int
    ) -> None:
        self._video_dims = (video_w, video_h, width_margin, height_margin)
        self._active_space = False
        self._recompute_margin_bounds()

    def map_point(self, x: int, y: int) -> tuple[int, int, int, int]:
        """Map head-unit touch coordinates to active viewport [0..ex] x [0..ey]."""
        # Runtime self-healing in auto mode: if a head unit sends coords outside its
        # advertised TouchConfig or inside the supposed black margin, it's using
        # active viewport coordinates with margins already stripped.
        if (
            self.touch_space == "auto"
            and not self._active_space
            and (
                (self.margin_x_offset > 16 and x < self.margin_x_offset * 0.5)
                or x > self.touch_width
                or y > self.touch_height
            )
        ):
            log.info(
                "Touch (%d, %d) outside padded bounds (extent=%dx%d, offset_x=%.1f) -> switching to active viewport space %dx%d",
                x,
                y,
                self.touch_width,
                self.touch_height,
                self.margin_x_offset,
                *self._active_dims(),
            )
            self._active_space = True
            self._recompute_margin_bounds()
        ex = max(1, round(self.margin_x_span))
        ey = max(1, round(self.margin_y_span))
        cx = max(0, min(ex, round(x - self.margin_x_offset)))
        cy = max(0, min(ey, round(y - self.margin_y_offset)))
        return cx, cy, ex, ey

    @staticmethod
    def _wl_str(s: bytes) -> bytes:
        s_nul = s + b"\x00"
        pad = (4 - (len(s_nul) % 4)) % 4
        return struct.pack("<I", len(s_nul)) + s_nul + (b"\x00" * pad)

    def _send_msg(self, obj_id: int, opcode: int, payload: bytes = b"") -> None:
        assert self.sock is not None
        size = 8 + len(payload)
        self.sock.sendall(struct.pack("<II", obj_id, (size << 16) | opcode) + payload)

    def _connect(self) -> bool:
        if self.sock is not None and self.vp_id is not None:
            return True
        sock_path = os.path.join(self.runtime_dir, self.display_name)
        if not os.path.exists(sock_path):
            try:
                candidates = sorted(
                    f
                    for f in os.listdir(self.runtime_dir)
                    if f.startswith("wayland-") and not f.endswith(".lock")
                )
            except OSError:
                return False
            if not candidates:
                return False
            sock_path = os.path.join(self.runtime_dir, candidates[0])

        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(sock_path)
            s.settimeout(1.0)
            self.sock = s
            self._send_msg(1, 1, struct.pack("<I", 2))
            self._send_msg(1, 0, struct.pack("<I", 3))

            mgr_name: int | None = None
            mgr_ver = 1
            buf = b""
            done = False
            while not done:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while len(buf) >= 8:
                    obj, word = struct.unpack_from("<II", buf, 0)
                    sz = word >> 16
                    op = word & 0xFFFF
                    if sz < 8 or len(buf) < sz:
                        break
                    msg = buf[8:sz]
                    buf = buf[sz:]
                    if obj == 2 and op == 0 and len(msg) >= 12:
                        name, slen = struct.unpack_from("<II", msg, 0)
                        iface = msg[8 : 8 + slen - 1]
                        ver_off = 8 + ((slen + 3) & ~3)
                        ver = (
                            struct.unpack_from("<I", msg, ver_off)[0]
                            if len(msg) >= ver_off + 4
                            else 1
                        )
                        if iface == b"zwlr_virtual_pointer_manager_v1":
                            mgr_name = name
                            mgr_ver = min(ver, 2)
                    elif obj == 3 and op == 0:
                        done = True

            if mgr_name is None:
                log.warning(
                    "Wayland compositor at %s lacks zwlr_virtual_pointer_manager_v1",
                    sock_path,
                )
                self.close()
                return False

            bind_payload = (
                struct.pack("<I", mgr_name)
                + self._wl_str(b"zwlr_virtual_pointer_manager_v1")
                + struct.pack("<II", mgr_ver, 4)
            )
            self._send_msg(2, 0, bind_payload)
            self._send_msg(4, 0, struct.pack("<II", 0, 5))
            self.vp_id = 5
            s.settimeout(None)
            log.info("Connected Wayland zwlr_virtual_pointer_v1 to %s", sock_path)
            return True
        except OSError as e:
            log.warning("Wayland virtual pointer connect failed: %s", e)
            self.close()
            return False

    def inject_touch(self, x: int, y: int, action: int) -> None:
        """action: 0=PRESS, 1=RELEASE, 2=DRAG."""
        with self.lock:
            if not self._connect():
                return
            assert self.vp_id is not None
            ts_ms = int(time.monotonic() * 1000) & 0xFFFFFFFF
            cx, cy, ex, ey = self.map_point(x, y)
            try:
                self._send_msg(
                    self.vp_id,
                    1,
                    struct.pack("<IIIII", ts_ms, cx, cy, ex, ey),
                )
                if action == 0:
                    self._send_msg(self.vp_id, 4)
                    self._send_msg(
                        self.vp_id, 2, struct.pack("<III", ts_ms, self.BTN_LEFT, 1)
                    )
                elif action == 1:
                    self._send_msg(
                        self.vp_id, 2, struct.pack("<III", ts_ms, self.BTN_LEFT, 0)
                    )
                self._send_msg(self.vp_id, 4)
            except OSError as e:
                log.warning(
                    "Wayland virtual pointer write error (%s); will reconnect", e
                )
                self.close()

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self.vp_id = None


# --- Linux /dev/uinput Type-B multi-touch virtual touchscreen ---
class UInputTouch:
    UI_SET_EVBIT = 0x40045564
    UI_SET_KEYBIT = 0x40045565
    UI_SET_ABSBIT = 0x40045567
    UI_SET_PROPBIT = 0x4004556E
    UI_DEV_CREATE = 0x5501
    UI_DEV_DESTROY = 0x5502
    UI_DEV_SETUP = 0x405C5503
    UI_ABS_SETUP = 0x401C5504

    INPUT_PROP_DIRECT = 0x01

    EV_SYN = 0x00
    EV_KEY = 0x01
    EV_ABS = 0x03
    SYN_REPORT = 0x00
    BTN_TOUCH = 0x14A

    ABS_X = 0x00
    ABS_Y = 0x01
    ABS_MT_SLOT = 0x2F
    ABS_MT_POSITION_X = 0x35
    ABS_MT_POSITION_Y = 0x36
    ABS_MT_TRACKING_ID = 0x39

    ABS_MAX = 32767
    # ~220 units/mm matches the 11.6" Starlink active portrait area (~145mm wide)
    # so libinput swipe/pinch/tap thresholds match real finger travel in mm.
    ABS_RES = 220
    MAX_SLOTS = 10

    def __init__(
        self,
        width: int = 800,
        height: int = 480,
        open_device: bool = True,
    ) -> None:
        self.width = width
        self.height = height
        self.fd: int | None = None
        self.lock = threading.Lock()
        self._active_slots: dict[int, int] = {}
        self._slot_coords: dict[int, tuple[int, int]] = {}
        self._next_tracking_id = 1
        if not open_device or not os.path.exists("/dev/uinput"):
            return
        fd: int | None = None
        try:
            fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
            fcntl.ioctl(fd, self.UI_SET_EVBIT, self.EV_KEY)
            fcntl.ioctl(fd, self.UI_SET_KEYBIT, self.BTN_TOUCH)
            fcntl.ioctl(fd, self.UI_SET_EVBIT, self.EV_ABS)
            fcntl.ioctl(fd, self.UI_SET_PROPBIT, self.INPUT_PROP_DIRECT)
            for abs_code in (
                self.ABS_X,
                self.ABS_Y,
                self.ABS_MT_SLOT,
                self.ABS_MT_POSITION_X,
                self.ABS_MT_POSITION_Y,
                self.ABS_MT_TRACKING_ID,
            ):
                fcntl.ioctl(fd, self.UI_SET_ABSBIT, abs_code)

            for abs_code in (
                self.ABS_X,
                self.ABS_Y,
                self.ABS_MT_POSITION_X,
                self.ABS_MT_POSITION_Y,
            ):
                fcntl.ioctl(
                    fd,
                    self.UI_ABS_SETUP,
                    struct.pack(
                        "<Hxxiiiiii",
                        abs_code,
                        0,
                        0,
                        self.ABS_MAX,
                        0,
                        0,
                        self.ABS_RES,
                    ),
                )
            fcntl.ioctl(
                fd,
                self.UI_ABS_SETUP,
                struct.pack(
                    "<Hxxiiiiii",
                    self.ABS_MT_SLOT,
                    0,
                    0,
                    self.MAX_SLOTS - 1,
                    0,
                    0,
                    0,
                ),
            )
            fcntl.ioctl(
                fd,
                self.UI_ABS_SETUP,
                struct.pack(
                    "<Hxxiiiiii",
                    self.ABS_MT_TRACKING_ID,
                    0,
                    0,
                    65535,
                    0,
                    0,
                    0,
                ),
            )
            name = b"nixpilot-aa-touch".ljust(80, b"\x00")
            setup = (
                struct.pack("<HHHH", 0x06, 0x18D1, 0x2D00, 1)
                + name
                + struct.pack("<I", 0)
            )
            fcntl.ioctl(fd, self.UI_DEV_SETUP, setup)
            fcntl.ioctl(fd, self.UI_DEV_CREATE)
            self.fd = fd
            log.info(
                "Created /dev/uinput Type-B multi-touch device (0..%d, %d slots)",
                self.ABS_MAX,
                self.MAX_SLOTS,
            )
        except OSError as e:
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
            log.warning("Could not open /dev/uinput multi-touch device: %s", e)

    def _scale_coord(self, c: int, extent: int) -> int:
        return max(0, min(self.ABS_MAX, round(c * self.ABS_MAX / max(1, extent))))

    def _alloc_slot(self) -> int | None:
        used = set(self._active_slots.values())
        for slot in range(self.MAX_SLOTS):
            if slot not in used:
                return slot
        return None

    def _alloc_tracking_id(self) -> int:
        tid = self._next_tracking_id
        self._next_tracking_id = (tid % 65535) + 1
        return tid

    def build_multitouch_events(
        self,
        pointers: list[TouchPointer],
        action: int,
        action_index: int = 0,
        map_fn=None,
    ) -> list[tuple[int, int, int]]:
        """Translate an AAP TouchEvent into Linux Type-B multi-touch input_event tuples."""
        events: list[tuple[int, int, int]] = []
        if not pointers and not self._active_slots:
            return events

        def _map(pt: TouchPointer) -> tuple[int, int]:
            if map_fn is not None:
                cx, cy, ex, ey = map_fn(pt.x, pt.y)
                return self._scale_coord(cx, ex), self._scale_coord(cy, ey)
            return (
                self._scale_coord(pt.x, self.width),
                self._scale_coord(pt.y, self.height),
            )

        if action == TOUCH_ACTION_UP:
            for pid, slot in list(self._active_slots.items()):
                events.append((self.EV_ABS, self.ABS_MT_SLOT, slot))
                events.append((self.EV_ABS, self.ABS_MT_TRACKING_ID, -1))
                self._active_slots.pop(pid, None)
                self._slot_coords.pop(slot, None)
            events.append((self.EV_KEY, self.BTN_TOUCH, 0))
            events.append((self.EV_SYN, self.SYN_REPORT, 0))
            return events

        if action == TOUCH_ACTION_POINTER_UP:
            lifting_pid: int | None = None
            if pointers:
                idx = (
                    action_index
                    if 0 <= action_index < len(pointers)
                    else len(pointers) - 1
                )
                lifting_pid = pointers[idx].pointer_id
            incoming_pids = {pt.pointer_id for pt in pointers}
            for pt in pointers:
                if pt.pointer_id == lifting_pid:
                    continue
                ux, uy = _map(pt)
                slot = self._active_slots.get(pt.pointer_id)
                if slot is None:
                    slot = self._alloc_slot()
                    if slot is None:
                        continue
                    self._active_slots[pt.pointer_id] = slot
                    events.append((self.EV_ABS, self.ABS_MT_SLOT, slot))
                    events.append(
                        (
                            self.EV_ABS,
                            self.ABS_MT_TRACKING_ID,
                            self._alloc_tracking_id(),
                        )
                    )
                else:
                    events.append((self.EV_ABS, self.ABS_MT_SLOT, slot))
                events.append((self.EV_ABS, self.ABS_MT_POSITION_X, ux))
                events.append((self.EV_ABS, self.ABS_MT_POSITION_Y, uy))
                self._slot_coords[slot] = (ux, uy)

            to_release = [
                pid
                for pid in list(self._active_slots)
                if pid == lifting_pid or pid not in incoming_pids
            ]
            for pid in to_release:
                slot = self._active_slots.pop(pid)
                self._slot_coords.pop(slot, None)
                events.append((self.EV_ABS, self.ABS_MT_SLOT, slot))
                events.append((self.EV_ABS, self.ABS_MT_TRACKING_ID, -1))

            if not self._active_slots:
                events.append((self.EV_KEY, self.BTN_TOUCH, 0))
            else:
                first_slot = next(iter(self._active_slots.values()))
                px, py = self._slot_coords.get(first_slot, (0, 0))
                events.append((self.EV_ABS, self.ABS_X, px))
                events.append((self.EV_ABS, self.ABS_Y, py))
            events.append((self.EV_SYN, self.SYN_REPORT, 0))
            return events

        # TOUCH_ACTION_DOWN, TOUCH_ACTION_POINTER_DOWN, TOUCH_ACTION_MOVED
        was_empty = len(self._active_slots) == 0
        incoming_pids = {pt.pointer_id for pt in pointers}
        for pid in list(self._active_slots):
            if pid not in incoming_pids:
                slot = self._active_slots.pop(pid)
                self._slot_coords.pop(slot, None)
                events.append((self.EV_ABS, self.ABS_MT_SLOT, slot))
                events.append((self.EV_ABS, self.ABS_MT_TRACKING_ID, -1))

        primary_xy: tuple[int, int] | None = None
        for pt in pointers:
            ux, uy = _map(pt)
            slot = self._active_slots.get(pt.pointer_id)
            if slot is None:
                slot = self._alloc_slot()
                if slot is None:
                    continue
                self._active_slots[pt.pointer_id] = slot
                events.append((self.EV_ABS, self.ABS_MT_SLOT, slot))
                events.append(
                    (self.EV_ABS, self.ABS_MT_TRACKING_ID, self._alloc_tracking_id())
                )
            else:
                events.append((self.EV_ABS, self.ABS_MT_SLOT, slot))
            events.append((self.EV_ABS, self.ABS_MT_POSITION_X, ux))
            events.append((self.EV_ABS, self.ABS_MT_POSITION_Y, uy))
            self._slot_coords[slot] = (ux, uy)
            if primary_xy is None:
                primary_xy = (ux, uy)

        if self._active_slots and primary_xy is not None:
            if was_empty:
                events.append((self.EV_KEY, self.BTN_TOUCH, 1))
            events.append((self.EV_ABS, self.ABS_X, primary_xy[0]))
            events.append((self.EV_ABS, self.ABS_Y, primary_xy[1]))
        elif not was_empty and not self._active_slots:
            events.append((self.EV_KEY, self.BTN_TOUCH, 0))

        if events:
            events.append((self.EV_SYN, self.SYN_REPORT, 0))
        return events

    def inject_multitouch(
        self,
        pointers: list[TouchPointer],
        action: int,
        action_index: int = 0,
        map_fn=None,
    ) -> None:
        with self.lock:
            if self.fd is None:
                return
            events = self.build_multitouch_events(
                pointers, action, action_index=action_index, map_fn=map_fn
            )
            if not events:
                return
            payload = b"".join(
                struct.pack("<qqHHi", 0, 0, ev_type, code, value)
                for ev_type, code, value in events
            )
            try:
                os.write(self.fd, payload)
            except OSError as e:
                log.warning("/dev/uinput write error: %s", e)

    def inject_touch(self, x: int, y: int, action: int, map_fn=None) -> None:
        self.inject_multitouch(
            [TouchPointer(x=x, y=y, pointer_id=0)],
            action,
            action_index=0,
            map_fn=map_fn,
        )

    def close(self) -> None:
        with self.lock:
            if self.fd is not None:
                try:
                    fcntl.ioctl(self.fd, self.UI_DEV_DESTROY)
                    os.close(self.fd)
                except OSError:
                    pass
                self.fd = None
            self._active_slots.clear()
            self._slot_coords.clear()


class TouchDispatcher:
    def __init__(self, runtime_dir: str, backend: str | None = None) -> None:
        self.wl = WaylandVirtualPointer(runtime_dir)
        self.uinput = UInputTouch()
        self.backend = (
            (
                backend
                if backend is not None
                else os.environ.get("AA_TOUCH_BACKEND", "auto")
            )
            .strip()
            .lower()
        )
        log.info(
            "TouchDispatcher initialized (backend=%s, uinput_ready=%s)",
            self.backend,
            self.uinput.fd is not None,
        )

    def _prefer_uinput(self) -> bool:
        return self.backend in ("auto", "uinput") and self.uinput.fd is not None

    def set_extent(self, width: int, height: int) -> None:
        self.wl.set_extent(width, height)

    def set_margins(
        self, video_w: int, video_h: int, width_margin: int, height_margin: int
    ) -> None:
        self.wl.set_margins(video_w, video_h, width_margin, height_margin)

    def map_point(self, x: int, y: int) -> tuple[int, int, int, int]:
        return self.wl.map_point(x, y)

    def inject_multitouch(
        self,
        pointers: list[TouchPointer],
        action: int,
        action_index: int = 0,
    ) -> None:
        if not pointers:
            return
        if self._prefer_uinput():
            self.uinput.inject_multitouch(
                pointers,
                action,
                action_index=action_index,
                map_fn=self.wl.map_point,
            )
            return
        idx = action_index if 0 <= action_index < len(pointers) else 0
        primary = (
            pointers[idx]
            if action in (TOUCH_ACTION_DOWN, TOUCH_ACTION_UP)
            else pointers[0]
        )
        wl_action = (
            TOUCH_ACTION_DOWN
            if action in (TOUCH_ACTION_DOWN, TOUCH_ACTION_POINTER_DOWN)
            else TOUCH_ACTION_UP
            if action == TOUCH_ACTION_UP
            else TOUCH_ACTION_MOVED
        )
        self.wl.inject_touch(primary.x, primary.y, wl_action)
        if self.wl.vp_id is None and self.uinput.fd is not None:
            self.uinput.inject_multitouch(
                pointers,
                action,
                action_index=action_index,
                map_fn=self.wl.map_point,
            )

    def inject_touch(self, x: int, y: int, action: int) -> None:
        self.inject_multitouch(
            [TouchPointer(x=x, y=y, pointer_id=0)], action, action_index=0
        )

    def close(self) -> None:
        self.wl.close()
        self.uinput.close()


# --- FunctionFS v2 descriptor builder ---
def build_ffs_descriptors() -> bytes:
    intf = struct.pack("<BBBBBBBBB", 9, 4, 0, 0, 2, 0xFF, 0xFF, 0x00, 1)
    ep_in_fs = struct.pack("<BBBBHB", 7, 5, 0x81, 0x02, 64, 0)
    ep_out_fs = struct.pack("<BBBBHB", 7, 5, 0x02, 0x02, 64, 0)
    ep_in_hs = struct.pack("<BBBBHB", 7, 5, 0x81, 0x02, 512, 0)
    ep_out_hs = struct.pack("<BBBBHB", 7, 5, 0x02, 0x02, 512, 0)
    ep_in_ss = struct.pack("<BBBBHB", 7, 5, 0x81, 0x02, 1024, 0)
    ep_out_ss = struct.pack("<BBBBHB", 7, 5, 0x02, 0x02, 1024, 0)
    ss_comp = struct.pack("<BBBBH", 6, 0x30, 0, 0, 0)

    fs_descs = intf + ep_in_fs + ep_out_fs
    hs_descs = intf + ep_in_hs + ep_out_hs
    ss_descs = intf + ep_in_ss + ss_comp + ep_out_ss + ss_comp

    flags = (
        FUNCTIONFS_HAS_FS_DESC
        | FUNCTIONFS_HAS_HS_DESC
        | FUNCTIONFS_HAS_SS_DESC
        | FUNCTIONFS_ALL_CTRL_RECIP
    )
    body = struct.pack("<III", 3, 3, 5) + fs_descs + hs_descs + ss_descs
    total_len = 12 + len(body)
    return struct.pack("<III", FUNCTIONFS_DESCRIPTORS_MAGIC_V2, total_len, flags) + body


def build_ffs_strings() -> bytes:
    s = b"Android Accessory Interface\x00"
    lang_block = struct.pack("<H", 0x0409) + s
    total_len = 16 + len(lang_block)
    return struct.pack("<IIII", FUNCTIONFS_STRINGS_MAGIC, total_len, 1, 1) + lang_block


def _spawn_reaped(cmd: list[str], **kwargs) -> subprocess.Popen:
    """Spawn a fire-and-forget subprocess and reap it asynchronously so it never becomes a zombie."""
    proc = subprocess.Popen(cmd, **kwargs)

    def _reaper() -> None:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            proc.wait()

    threading.Thread(target=_reaper, daemon=True).start()
    return proc


def ensure_tls_cert(state_dir: Path) -> tuple[Path, Path]:
    env_cert = os.environ.get("AA_TLS_CERT")
    env_key = os.environ.get("AA_TLS_KEY")
    if env_cert and env_key:
        return Path(env_cert), Path(env_key)
    state_dir.mkdir(parents=True, exist_ok=True)
    cert = state_dir / "aa-cert.pem"
    key = state_dir / "aa-key.pem"
    if not (cert.exists() and key.exists()):
        log.info("Generating self-signed TLS certificate for AAP in %s", state_dir)
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-keyout",
                str(key),
                "-out",
                str(cert),
                "-days",
                "3650",
                "-nodes",
                "-subj",
                "/CN=nixpilot-orin-nx",
            ],
            check=True,
        )
    if key.exists():
        with contextlib.suppress(OSError):
            os.chmod(key, 0o600)
    return cert, key


# --- Annex-B H.264 Access Unit splitter ---
def _find_start_code(buf: bytearray, start: int = 0) -> tuple[int, int]:
    """Return (start_idx, sc_len) for the next 3- or 4-byte Annex-B start code, or (-1, 0)."""
    idx = buf.find(b"\x00\x00\x01", start)
    if idx < 0:
        return -1, 0
    if idx > start and buf[idx - 1] == 0:
        return idx - 1, 4
    return idx, 3


def iter_annexb_nals(stream):
    """Yield complete Annex-B NAL units normalized with 4-byte 00 00 00 01 start code."""
    buf = bytearray()
    while True:
        chunk = stream.read(16384)
        if not chunk:
            pos, sc_len = _find_start_code(buf, 0)
            if pos >= 0 and pos + sc_len < len(buf):
                yield b"\x00\x00\x00\x01" + bytes(buf[pos + sc_len :])
            return
        buf.extend(chunk)
        pos, sc_len = _find_start_code(buf, 0)
        if pos < 0:
            if len(buf) > 4:
                del buf[:-4]
            continue
        if pos > 0:
            del buf[:pos]
            pos = 0
        while True:
            nxt, nxt_len = _find_start_code(buf, sc_len)
            if nxt < 0:
                break
            body = bytes(buf[sc_len:nxt])
            del buf[:nxt]
            sc_len = nxt_len
            if body:
                yield b"\x00\x00\x00\x01" + body


MAX_RX_REASSEMBLY_BYTES = 4 * 1024 * 1024


# --- AAP 1.7 Session + Dual-Mode Multiplexer ---
class AASession:
    def __init__(
        self,
        ep_in_fd: int,
        ep_out_fd: int,
        cert: Path,
        key: Path,
        touch: TouchDispatcher,
        wayland_runtime_dir: str = "/run/nixpilot-aa/wayland",
    ) -> None:
        self.ep_in_fd = ep_in_fd
        self.ep_out_fd = ep_out_fd
        self.cert = cert
        self.key = key
        self.touch = touch
        self.wayland_runtime_dir = wayland_runtime_dir
        self.write_lock = threading.Lock()
        self.ssl_lock = threading.Lock()
        self.mode_lock = threading.Lock()
        self._unacked_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.tx_queue: queue.Queue[tuple[int, int, bytes, bool, bool, int]] = (
            queue.Queue(maxsize=256)
        )
        self.session_gen = 0
        self.video_proc: subprocess.Popen | None = None
        self.video_src_proc: subprocess.Popen | None = None
        self.video_thread: threading.Thread | None = None
        self.ack_event = threading.Event()
        self.audio_proc: subprocess.Popen | None = None
        self.audio_thread: threading.Thread | None = None
        self.audio_focus_event = threading.Event()
        self.audio_ack_event = threading.Event()
        self.speech_ack_event = threading.Event()
        self.system_ack_event = threading.Event()
        self.mic_open_event = threading.Event()
        self.mic_lock = threading.Lock()
        self.mic_buf = bytearray()
        self.mic_recording = False
        self.udc_rebind_cb = None
        self.got_version_req = False
        self.last_key_event: dict | None = None
        self.last_touch_event: dict | None = None

        # Dual-mode display multiplexer ("sway" | "passthrough") + optional phone/CarPlay bridges
        self.display_mode = "sway"
        self.phone_bridge: AAPhoneBridge | None = None
        self.carplay_bridge: CarPlayBridge | None = None
        self.phone_audio_active_until = 0.0
        self._phone_audio_started: set[str] = set()
        self._passthrough_video_started = False
        self._escape_tap_ts = 0.0
        self._car_video_focused = False

        self.reset_state()
        threading.Thread(target=self._tx_loop, daemon=True).start()

    def attach_phone_bridge(self, bridge: AAPhoneBridge) -> None:
        """Bind an AAPhoneBridge so real phone AA can project via Sway tab OR zero-reencode passthrough."""
        self.phone_bridge = bridge
        bridge.on_video_config = self._on_phone_video_config
        bridge.on_video_frame = self._on_phone_video_frame
        bridge.on_audio_pcm = self._on_phone_audio_pcm
        bridge.on_audio_focus_req = self._on_phone_audio_focus_req
        bridge.on_mic_open = self._on_phone_mic_open
        bridge.on_cluster_nav = self._on_phone_cluster_nav
        bridge.on_cluster_media = self._on_phone_cluster_media
        bridge.on_phone_state_change = self._on_phone_state_change
        bridge.on_viewer_input = self._on_viewer_input

    def attach_carplay_bridge(self, bridge: CarPlayBridge) -> None:
        """Bind a CarlinKit CPC200-CCPA/CCPM CarPlayBridge into the same dual-mode pipeline."""
        self.carplay_bridge = bridge
        bridge.on_video_config = self._on_carplay_video_config
        bridge.on_video_frame = self._on_carplay_video_frame
        bridge.on_audio_pcm = self._on_phone_audio_pcm
        bridge.on_audio_focus_req = self._on_phone_audio_focus_req
        bridge.on_mic_open = self._on_phone_mic_open
        bridge.on_phone_state_change = self._on_phone_state_change

    def active_projection_source(self) -> str | None:
        """Return 'android_auto', 'carplay', or None based on currently connected phone."""
        if self.phone_bridge is not None and self.phone_bridge.connected:
            return "android_auto"
        if self.carplay_bridge is not None and self.carplay_bridge.connected:
            return "carplay"
        return None

    def _unacked_guard(self):
        lock = getattr(self, "_unacked_lock", None)
        return lock if lock is not None else contextlib.nullcontext()

    def _encode_frames(
        self,
        ch: int,
        msg_type: int,
        body: bytes,
        encrypt: bool,
        control: bool,
        gen: int,
    ) -> list[bytes]:
        """Chunk and TLS-encrypt one AAP message under ssl_lock so TLS record order stays strict."""
        full_plain = struct.pack(">H", msg_type) + body
        total_plain_len = len(full_plain)
        base_flags = (FLAG_ENCRYPTED if encrypt else 0) | (
            FLAG_CONTROL if control else 0
        )
        frames: list[bytes] = []
        with self.ssl_lock:
            if gen != self.session_gen:
                return frames
            if total_plain_len < MAX_FRAME_PAYLOAD:
                if encrypt:
                    self.ssl_obj.write(full_plain)
                    wire_payload = self.out_bio.read()
                else:
                    wire_payload = full_plain
                header = struct.pack(
                    ">BBH", ch, base_flags | FLAG_BULK, len(wire_payload)
                )
                frames.append(header + wire_payload)
                return frames

            offset = 0
            while offset < total_plain_len:
                end = min(offset + MAX_FRAME_PAYLOAD, total_plain_len)
                chunk = full_plain[offset:end]
                if encrypt:
                    self.ssl_obj.write(chunk)
                    wire_payload = self.out_bio.read()
                else:
                    wire_payload = chunk
                if offset == 0:
                    header = struct.pack(
                        ">BBHI",
                        ch,
                        base_flags | FLAG_FIRST,
                        len(wire_payload),
                        total_plain_len,
                    )
                elif end >= total_plain_len:
                    header = struct.pack(
                        ">BBH", ch, base_flags | FLAG_LAST, len(wire_payload)
                    )
                else:
                    header = struct.pack(">BBH", ch, base_flags, len(wire_payload))
                frames.append(header + wire_payload)
                offset = end
        return frames

    def _tx_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                item = self.tx_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            ch, msg_type, body, encrypt, control, gen = item
            try:
                frames = self._encode_frames(ch, msg_type, body, encrypt, control, gen)
            except ssl.SSLError as e:
                log.warning("TLS encrypt error on ch %d: %s", ch, e)
                continue
            for pkt in frames:
                try:
                    os.write(self.ep_in_fd, pkt)
                except OSError as e:
                    if e.errno in (
                        errno.ESHUTDOWN,
                        errno.EINTR,
                        errno.EAGAIN,
                        errno.EPIPE,
                        errno.ENODEV,
                    ):
                        log.debug("ep_in write transient error: %s", e)
                    else:
                        log.warning("ep_in write error: %s", e)
                    break

    def _drain_tx_queue(self) -> None:
        while True:
            try:
                self.tx_queue.get_nowait()
            except queue.Empty:
                break

    def reset_state(self) -> None:
        self.session_gen += 1
        self.stop_video()
        self.stop_media_audio()
        self._drain_tx_queue()
        with self.ssl_lock:
            self.ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            self.ssl_ctx.maximum_version = ssl.TLSVersion.TLSv1_2
            self.ssl_ctx.load_cert_chain(certfile=str(self.cert), keyfile=str(self.key))
            self.in_bio = ssl.MemoryBIO()
            self.out_bio = ssl.MemoryBIO()
            self.ssl_obj = self.ssl_ctx.wrap_bio(
                self.in_bio, self.out_bio, server_side=True
            )
            self.tls_ready = False
        self.negotiated_version: tuple[int, int] = (
            AAP_PROTOCOL_MAJOR,
            AAP_PROTOCOL_MINOR,
        )
        self.video_ch: int | None = None
        self.input_ch: int | None = None
        self.media_audio_ch: int | None = None
        self.media_audio_ready = False
        self.media_audio_rate = 48000
        self.media_audio_bits = 16
        self.media_audio_channels = 2
        self.media_audio_max_unacked = 4
        self.media_audio_unacked = 0
        self.speech_audio_ch: int | None = None
        self.speech_audio_ready = False
        self.speech_audio_rate = 16000
        self.speech_audio_bits = 16
        self.speech_audio_channels = 1
        self.speech_audio_max_unacked = 4
        self.speech_audio_unacked = 0
        self.system_audio_ch: int | None = None
        self.system_audio_ready = False
        self.system_audio_rate = 16000
        self.system_audio_bits = 16
        self.system_audio_channels = 1
        self.system_audio_max_unacked = 4
        self.system_audio_unacked = 0
        self.mic_ch: int | None = None
        self.mic_ready = False
        self.mic_forwarded_to_phone = False
        self.sensor_ch: int | None = None
        self.supported_sensors: list[int] = []
        self.sensors: dict[str, object] = {}
        self.bt_ch: int | None = None
        self.bt_ready = False
        self.car_bt_mac: str = ""
        self.media_browser_ch: int | None = None
        self.media_browser_ready = False
        self.media_status_ch: int | None = None
        self.media_status_ready = False
        self.nav_status_ch: int | None = None
        self.nav_status_ready = False
        self.wifi_proj_ch: int | None = None
        self.wifi_proj_ready = False
        self.car_wifi_bssid: str = ""
        self.supported_keycodes: list[int] = []
        self.audio_focus_state = 3  # LOSS
        self.audio_focus_event.clear()
        self.video_width = 800
        self.video_height = 480
        self.video_width_margin = 0
        self.video_height_margin = 0
        self.video_codec_type = CODEC_VIDEO_H264_BP
        self.video_config_index = 0
        self.video_encoder_name = "x264"
        self.ui_config_updates: dict[str, int] = {}
        self.max_unacked = 4
        self.unacked = 0
        self.rx_reassembly: dict[int, bytearray] = {}
        self.rx_flags: dict[int, int] = {}
        self.current_tab = "hud"
        self._car_video_focused = False
        self._passthrough_video_started = False
        self._phone_audio_started.clear()

    def _encrypt_chunk(self, plain: bytes) -> bytes:
        with self.ssl_lock:
            self.ssl_obj.write(plain)
            return self.out_bio.read()

    def _decrypt_chunk(self, enc: bytes) -> bytes:
        with self.ssl_lock:
            self.in_bio.write(enc)
            out = bytearray()
            while True:
                try:
                    part = self.ssl_obj.read(65536)
                    if not part:
                        break
                    out.extend(part)
                except ssl.SSLWantReadError:
                    break
            return bytes(out)

    def send_message(
        self,
        ch: int,
        msg_type: int,
        body: bytes = b"",
        encrypt: bool = True,
        control: bool = False,
        gen: int | None = None,
    ) -> None:
        """Enqueue an AAP message for ordered 16 KiB chunking & per-frame TLS in _tx_loop."""
        if self.stop_event.is_set():
            return
        msg_gen = self.session_gen if gen is None else gen
        if msg_gen != self.session_gen:
            return
        try:
            self.tx_queue.put(
                (ch, msg_type, body, encrypt, control, msg_gen), timeout=1.0
            )
        except queue.Full:
            log.warning("tx_queue full; dropping ch=%d msg_type=0x%04x", ch, msg_type)

    def feed_usb_frame(self, buf: bytes) -> None:
        """Process one raw USB frame (handling multi-frame reassembly & per-frame decryption)."""
        if len(buf) < 4:
            return
        ch, flags, frame_len = struct.unpack_from(">BBH", buf, 0)
        ftype = flags & FLAG_BULK
        offset = 8 if ftype == FLAG_FIRST else 4
        raw = buf[offset : offset + frame_len]

        plain = self._decrypt_chunk(raw) if (flags & FLAG_ENCRYPTED) else raw

        if ftype == FLAG_BULK:
            self.handle_message(ch, flags, plain)
            return

        if ftype == FLAG_FIRST:
            if len(plain) > MAX_RX_REASSEMBLY_BYTES:
                log.warning(
                    "Dropping oversized initial AAP fragment on ch %d (%d bytes)",
                    ch,
                    len(plain),
                )
                self.rx_reassembly.pop(ch, None)
                self.rx_flags.pop(ch, None)
                return
            self.rx_reassembly[ch] = bytearray(plain)
            self.rx_flags[ch] = flags
        elif ch in self.rx_reassembly:
            if len(self.rx_reassembly[ch]) + len(plain) > MAX_RX_REASSEMBLY_BYTES:
                log.warning(
                    "Dropping oversized reassembled AAP message on ch %d (>%d bytes)",
                    ch,
                    MAX_RX_REASSEMBLY_BYTES,
                )
                self.rx_reassembly.pop(ch, None)
                self.rx_flags.pop(ch, None)
                return
            self.rx_reassembly[ch].extend(plain)
            if ftype == FLAG_LAST:
                full = bytes(self.rx_reassembly.pop(ch))
                orig_flags = self.rx_flags.pop(ch, flags)
                self.handle_message(ch, orig_flags, full)

    def handle_message(self, ch: int, flags: int, data: bytes) -> None:
        if len(data) < 2:
            return
        msg_type = struct.unpack_from(">H", data, 0)[0]
        body = data[2:]

        if ch == 0:
            self._handle_control(flags, msg_type, body)
        elif ch == self.video_ch:
            self._handle_video(msg_type, body)
        elif ch == self.input_ch:
            self._handle_input(msg_type, body)
        elif ch == self.media_audio_ch:
            self._handle_audio_sink(ch, msg_type, body, stream="media")
        elif ch == self.speech_audio_ch:
            self._handle_audio_sink(ch, msg_type, body, stream="speech")
        elif ch == self.system_audio_ch:
            self._handle_audio_sink(ch, msg_type, body, stream="system")
        elif ch == self.mic_ch:
            self._handle_mic(msg_type, body)
        elif ch == self.sensor_ch:
            self._handle_sensor(msg_type, body)
        elif ch == self.bt_ch:
            self._handle_bluetooth(msg_type, body)
        elif ch == self.media_browser_ch:
            if msg_type == MSG_CHANNEL_OPEN_RESP:
                self.media_browser_ready = True
                log.info("MediaBrowser channel %d open", ch)
        elif ch == self.media_status_ch:
            if msg_type == MSG_CHANNEL_OPEN_RESP:
                self.media_status_ready = True
                log.info("MediaPlaybackStatus channel %d open", ch)
        elif ch == self.nav_status_ch:
            if msg_type == MSG_CHANNEL_OPEN_RESP:
                self.nav_status_ready = True
                log.info("NavigationStatus channel %d open", ch)
        elif ch == self.wifi_proj_ch:
            self._handle_wifi_projection(msg_type, body)
        else:
            log.debug(
                "Unhandled message ch=%d flags=0x%02x type=0x%04x len=%d",
                ch,
                flags,
                msg_type,
                len(body),
            )

    def _handle_control(self, flags: int, msg_type: int, body: bytes) -> None:
        if msg_type == MSG_VERSION_REQ:
            self.got_version_req = True
            self.reset_state()
            major, minor = (
                struct.unpack_from(">HH", body, 0)
                if len(body) >= 4
                else (AAP_PROTOCOL_MAJOR, AAP_PROTOCOL_MINOR)
            )
            neg_major = min(major, AAP_PROTOCOL_MAJOR)
            neg_minor = (
                min(minor, AAP_PROTOCOL_MINOR)
                if neg_major == AAP_PROTOCOL_MAJOR
                else minor
            )
            self.negotiated_version = (neg_major, neg_minor)
            log.info(
                "AAP VersionRequest %d.%d -> replying %d.%d OK",
                major,
                minor,
                neg_major,
                neg_minor,
            )
            self.send_message(
                0,
                MSG_VERSION_RESP,
                struct.pack(">HHH", neg_major, neg_minor, 0),
                encrypt=False,
            )
        elif msg_type == MSG_SSL_HANDSHAKE:
            with self.ssl_lock:
                self.in_bio.write(body)
                try:
                    self.ssl_obj.do_handshake()
                    self.tls_ready = True
                    log.info("AAP TLS server handshake complete")
                except ssl.SSLWantReadError:
                    pass
                out = self.out_bio.read()
            if out:
                self.send_message(0, MSG_SSL_HANDSHAKE, out, encrypt=False)
        elif msg_type == MSG_AUTH_COMPLETE:
            status = 0
            for fnum, wtype, val in pb_iter_fields(body):
                if fnum == 1 and wtype == 0:
                    status = pb_signed(val)
            if status != 0:
                log.warning(
                    "AAP AuthComplete rejected by head unit (status=%d; -3 = certificate trust/date error)",
                    status,
                )
                return
            log.info(
                "AAP AuthComplete from head unit (status=0) -> sending ServiceDiscoveryRequest"
            )
            req = pb_field_bytes(4, b"nixpilot-orin-nx") + pb_field_bytes(
                5, b"nixpilot"
            )
            self.send_message(0, MSG_SERVICE_DISCOVERY_REQ, req, encrypt=True)
        elif msg_type == MSG_SERVICE_DISCOVERY_RESP:
            log.info("AAP ServiceDiscoveryResponse received (%d bytes)", len(body))
            self._parse_service_discovery(body)
        elif msg_type == MSG_SERVICE_DISCOVERY_UPDATE:
            log.info("AAP 1.7 ServiceDiscoveryUpdate received (%d bytes)", len(body))
            self._parse_service_discovery(body)
        elif msg_type == MSG_PING_REQ:
            self.send_message(
                0, MSG_PING_RESP, body, encrypt=bool(flags & FLAG_ENCRYPTED)
            )
        elif msg_type == MSG_NAV_FOCUS_REQ:
            self.send_message(
                0, MSG_NAV_FOCUS_RESP, pb_field_varint(1, 2), encrypt=True
            )
        elif msg_type == MSG_AUDIO_FOCUS_RESP:
            state = 3
            for fnum, wtype, val in pb_iter_fields(body):
                if fnum == 1 and wtype == 0:
                    state = val
            self.audio_focus_state = state
            self.audio_focus_event.set()
            log.info("AudioFocusNotification state=%d", state)
        elif msg_type == MSG_VOICE_SESSION_REQ:
            log.info("AAP VoiceSessionRequest received (%d bytes)", len(body))
            if self.phone_bridge and self.phone_bridge.active_session:
                self.phone_bridge.active_session.send_key(KEYCODE_SEARCH, True)
                self.phone_bridge.active_session.send_key(KEYCODE_SEARCH, False)
        elif msg_type == MSG_CALL_AVAILABILITY_STATUS:
            log.debug("AAP CallAvailabilityStatus (%d bytes)", len(body))
        elif msg_type == MSG_BATTERY_STATUS_NOTIF:
            log.debug("AAP BatteryStatusNotification (%d bytes)", len(body))
        elif msg_type == MSG_SHUTDOWN_REQ:
            log.info("AAP ShutdownRequest received")
            self.stop_video()
            self.stop_media_audio()
            self.send_message(0, MSG_SHUTDOWN_RESP, b"", encrypt=True)

    def _open_channel(self, ch_id: int) -> None:
        self.send_message(
            ch_id,
            MSG_CHANNEL_OPEN_REQ,
            pb_field_varint(1, 0) + pb_field_varint(2, ch_id),
            encrypt=True,
            control=True,
        )

    def _parse_service_discovery(self, body: bytes) -> None:
        # ServiceDiscoveryResponse: repeated ChannelDescriptor channels = 1
        # ChannelDescriptor: 1=channel_id, 2=sensor, 3=av_sink, 4=input, 5=av_source,
        # 6=bluetooth, 8=nav_status, 9=media_playback_status, 10=media_browser, 14=wifi_proj
        touch_dims_found: tuple[int, int] | None = None
        for fnum, wtype, val in pb_iter_fields(body):
            if fnum != 1 or wtype != 2:
                continue
            ch_id = None
            video_codec_type = CODEC_VIDEO_H264_BP
            video_configs: list[tuple[int, int, int, int, int]] = []
            audio_type: int | None = None
            audio_cfg: tuple[int, int, int] | None = None
            is_input = False
            touch_dims: tuple[int, int] | None = None
            keycodes: list[int] = []
            is_mic = False
            sensor_types: list[int] = []
            bt_mac: str | None = None
            is_nav_status = False
            is_media_status = False
            is_media_browser = False
            wifi_bssid: str | None = None

            for sf, sw, sv in pb_iter_fields(val):
                if sf == 1 and sw == 0:
                    ch_id = sv
                elif sf == 2 and sw == 2:
                    for ssf, ssw, ssv in pb_iter_fields(sv):
                        if ssf == 1 and ssw == 2:
                            for tf, twt, tv in pb_iter_fields(ssv):
                                if tf == 1 and twt == 0:
                                    sensor_types.append(tv)
                elif sf == 3 and sw == 2:
                    av_codec = None
                    for mf, mw, mv in pb_iter_fields(sv):
                        if mf == 1 and mw == 0:
                            av_codec = mv
                        elif mf == 2 and mw == 0:
                            audio_type = mv
                        elif mf == 3 and mw == 2:
                            rate, bits, chans = 48000, 16, 2
                            for af, aw, av in pb_iter_fields(mv):
                                if af == 1 and aw == 0:
                                    rate = av
                                elif af == 2 and aw == 0:
                                    bits = av
                                elif af == 3 and aw == 0:
                                    chans = av
                            audio_cfg = (rate, bits, chans)
                        elif mf == 4 and mw == 2:
                            res_enum, w_margin, h_margin = 1, 0, 0
                            for vf, vw, vv in pb_iter_fields(mv):
                                if vf == 1 and vw == 0:
                                    res_enum = vv
                                elif vf == 3 and vw == 0:
                                    w_margin = vv
                                elif vf == 4 and vw == 0:
                                    h_margin = vv
                            vw_px, vh_px = VIDEO_RES_MAP.get(res_enum, (800, 480))
                            video_configs.append(
                                (len(video_configs), vw_px, vh_px, w_margin, h_margin)
                            )
                    if av_codec is not None and video_configs:
                        video_codec_type = av_codec
                elif sf == 4 and sw == 2:
                    is_input = True
                    for inf, inw, inv in pb_iter_fields(sv):
                        if inf == 1 and inw == 2:
                            keycodes.extend(pb_packed_varints(inv))
                        elif inf == 1 and inw == 0:
                            keycodes.append(inv)
                        elif inf == 2 and inw == 2:
                            tw, th = 800, 480
                            for tf, twt, tv in pb_iter_fields(inv):
                                if tf == 1 and twt == 0:
                                    tw = tv
                                elif tf == 2 and twt == 0:
                                    th = tv
                            touch_dims = (tw, th)
                elif sf == 5 and sw == 2:
                    is_mic = True
                elif sf == 6 and sw == 2:
                    bt_mac = ""
                    for bf, bw, bv in pb_iter_fields(sv):
                        if bf == 1 and bw == 2:
                            bt_mac = bv.decode("utf-8", "replace")
                elif sf == 8 and sw == 2:
                    is_nav_status = True
                elif sf == 9 and sw == 2:
                    is_media_status = True
                elif sf == 10 and sw == 2:
                    is_media_browser = True
                elif sf == 14 and sw == 2:
                    wifi_bssid = ""
                    for wf, ww, wv in pb_iter_fields(sv):
                        if wf == 1 and ww == 2:
                            wifi_bssid = wv.decode("utf-8", "replace")

            if ch_id is None:
                continue

            if video_configs and self.video_ch is None:
                pref_env = os.environ.get("AA_PREFER_RES", "1080p").lower()
                pref_order = {
                    "4k": (
                        (3840, 2160),
                        (2560, 1440),
                        (1920, 1080),
                        (1280, 720),
                        (800, 480),
                    ),
                    "1440p": (
                        (2560, 1440),
                        (1920, 1080),
                        (1280, 720),
                        (800, 480),
                    ),
                    "720p": ((1280, 720), (1920, 1080), (800, 480)),
                    "480p": ((800, 480), (1280, 720), (1920, 1080)),
                }.get(
                    pref_env,
                    (
                        (1920, 1080),
                        (1080, 1920),
                        (1280, 720),
                        (720, 1280),
                        (800, 480),
                    ),
                )
                chosen = video_configs[-1]
                for preferred in pref_order:
                    match = next(
                        (c for c in video_configs if (c[1], c[2]) == preferred), None
                    )
                    if match is not None:
                        chosen = match
                        break
                (
                    self.video_config_index,
                    self.video_width,
                    self.video_height,
                    self.video_width_margin,
                    self.video_height_margin,
                ) = chosen
                self.video_ch = ch_id
                self.video_codec_type = video_codec_type
                if hasattr(self.touch, "set_margins"):
                    self.touch.set_margins(
                        self.video_width,
                        self.video_height,
                        self.video_width_margin,
                        self.video_height_margin,
                    )
                log.info(
                    "Discovered Video Sink channel=%d (%dx%d margin=%dx%d, codec=%d, config_index=%d); opening",
                    ch_id,
                    self.video_width,
                    self.video_height,
                    self.video_width_margin,
                    self.video_height_margin,
                    self.video_codec_type,
                    self.video_config_index,
                )
                self._open_channel(ch_id)

            if is_input and self.input_ch is None:
                self.input_ch = ch_id
                self.supported_keycodes = keycodes
                if touch_dims:
                    touch_dims_found = touch_dims
                    self.touch.set_extent(*touch_dims)
                log.info(
                    "Discovered Input Source channel=%d (touch=%s, keycodes=%s); opening",
                    ch_id,
                    touch_dims,
                    keycodes,
                )
                self._open_channel(ch_id)

            if audio_cfg is not None and not video_configs:
                if audio_type == AUDIO_STREAM_MEDIA and self.media_audio_ch is None:
                    self.media_audio_ch = ch_id
                    (
                        self.media_audio_rate,
                        self.media_audio_bits,
                        self.media_audio_channels,
                    ) = audio_cfg
                    log.info(
                        "Discovered Media Audio Sink channel=%d (%dHz %dbit %dch); opening",
                        ch_id,
                        *audio_cfg,
                    )
                    self._open_channel(ch_id)
                elif (
                    audio_type == AUDIO_STREAM_GUIDANCE and self.speech_audio_ch is None
                ):
                    self.speech_audio_ch = ch_id
                    (
                        self.speech_audio_rate,
                        self.speech_audio_bits,
                        self.speech_audio_channels,
                    ) = audio_cfg
                    log.info(
                        "Discovered Speech Audio Sink channel=%d (%dHz %dbit %dch); opening",
                        ch_id,
                        *audio_cfg,
                    )
                    self._open_channel(ch_id)
                elif audio_type == AUDIO_STREAM_SYSTEM and self.system_audio_ch is None:
                    self.system_audio_ch = ch_id
                    (
                        self.system_audio_rate,
                        self.system_audio_bits,
                        self.system_audio_channels,
                    ) = audio_cfg
                    log.info(
                        "Discovered System Audio Sink channel=%d (%dHz %dbit %dch); opening",
                        ch_id,
                        *audio_cfg,
                    )
                    self._open_channel(ch_id)

            if is_mic and self.mic_ch is None:
                self.mic_ch = ch_id
                log.info("Discovered Microphone Source channel=%d; opening", ch_id)
                self._open_channel(ch_id)

            if sensor_types and self.sensor_ch is None:
                self.sensor_ch = ch_id
                self.supported_sensors = sensor_types
                log.info(
                    "Discovered Sensor channel=%d (types=%s); opening",
                    ch_id,
                    sensor_types,
                )
                self._open_channel(ch_id)

            if bt_mac is not None and self.bt_ch is None:
                self.bt_ch = ch_id
                self.car_bt_mac = bt_mac
                log.info(
                    "Discovered Bluetooth channel=%d (car_mac=%s); opening",
                    ch_id,
                    bt_mac,
                )
                self._open_channel(ch_id)

            if is_media_browser and self.media_browser_ch is None:
                self.media_browser_ch = ch_id
                log.info("Discovered MediaBrowser channel=%d; opening", ch_id)
                self._open_channel(ch_id)

            if is_media_status and self.media_status_ch is None:
                self.media_status_ch = ch_id
                log.info("Discovered MediaPlaybackStatus channel=%d; opening", ch_id)
                self._open_channel(ch_id)

            if is_nav_status and self.nav_status_ch is None:
                self.nav_status_ch = ch_id
                log.info("Discovered NavigationStatus channel=%d; opening", ch_id)
                self._open_channel(ch_id)

            if wifi_bssid is not None and self.wifi_proj_ch is None:
                self.wifi_proj_ch = ch_id
                self.car_wifi_bssid = wifi_bssid
                log.info(
                    "Discovered Wi-Fi Projection channel=%d (bssid=%s); opening",
                    ch_id,
                    wifi_bssid,
                )
                self._open_channel(ch_id)

        # Mirror car head-unit capabilities to PhoneBridge & CarPlayBridge so connected phones
        # render at the exact native aspect ratio/margins of Subaru Starlink!
        if self.video_ch is not None:
            tw, th = touch_dims_found or (self.video_width, self.video_height)
            if self.phone_bridge is not None:
                self.phone_bridge.update_profile_from_car(
                    width=self.video_width,
                    height=self.video_height,
                    width_margin=self.video_width_margin,
                    height_margin=self.video_height_margin,
                    touch_width=tw,
                    touch_height=th,
                )
            if self.carplay_bridge is not None:
                active_w = max(480, self.video_width - self.video_width_margin)
                active_h = max(320, self.video_height - self.video_height_margin)
                self.carplay_bridge.update_dimensions(active_w, active_h)

    def _handle_video(self, msg_type: int, body: bytes) -> None:
        assert self.video_ch is not None
        if msg_type == MSG_CHANNEL_OPEN_RESP:
            log.info(
                "Video channel %d open -> sending AVChannelSetupRequest (codec=%d)",
                self.video_ch,
                self.video_codec_type,
            )
            self.send_message(
                self.video_ch,
                MSG_AV_SETUP_REQ,
                pb_field_varint(1, self.video_codec_type),
                encrypt=True,
            )
        elif msg_type == MSG_AV_SETUP_RESP:
            accepted_configs: list[int] = []
            for fnum, wtype, val in pb_iter_fields(body):
                if fnum == 2 and wtype == 0 and val > 0:
                    self.max_unacked = val
                elif fnum == 3 and wtype == 0:
                    accepted_configs.append(val)
            if accepted_configs and self.video_config_index not in accepted_configs:
                self.video_config_index = accepted_configs[0]
            log.info(
                "Video setup OK (max_unacked=%d, config_index=%d) -> requesting VideoFocus",
                self.max_unacked,
                self.video_config_index,
            )
            self.send_message(
                self.video_ch,
                MSG_VIDEO_FOCUS_REQ,
                pb_field_varint(1, 0) + pb_field_varint(2, 1) + pb_field_varint(3, 1),
                encrypt=True,
            )
        elif msg_type == MSG_VIDEO_FOCUS_IND:
            focus_mode = 1
            for fnum, wtype, val in pb_iter_fields(body):
                if fnum == 1 and wtype == 0:
                    focus_mode = val
            log.info("VideoFocusIndication focus_mode=%d", focus_mode)
            if focus_mode in (1, 4):
                self._car_video_focused = True
                if (
                    self.display_mode == "passthrough"
                    and self.active_projection_source() is not None
                ):
                    self._start_passthrough_video()
                else:
                    self.display_mode = "sway"
                    self.start_video()
            else:
                self._car_video_focused = False
                self._passthrough_video_started = False
                self.stop_video()
        elif msg_type == MSG_UPDATE_UI_CONFIG_REQ:
            parsed = parse_update_ui_config_req(body)
            self.ui_config_updates = parsed
            log.info("AAP 1.7 UpdateUiConfigRequest: %s", parsed)
            if "margin_left" in parsed or "margin_right" in parsed:
                wm = parsed.get("margin_left", 0) + parsed.get("margin_right", 0)
                hm = parsed.get("margin_top", 0) + parsed.get("margin_bottom", 0)
                if 0 <= wm < self.video_width and 0 <= hm < self.video_height:
                    self.video_width_margin = wm
                    self.video_height_margin = hm
                    if hasattr(self.touch, "set_margins"):
                        self.touch.set_margins(
                            self.video_width,
                            self.video_height,
                            self.video_width_margin,
                            self.video_height_margin,
                        )
            if self.phone_bridge and self.phone_bridge.active_session:
                self.phone_bridge.active_session.send_update_ui_config(
                    top=parsed.get("margin_top", 0),
                    bottom=parsed.get("margin_bottom", 0),
                    left=parsed.get("margin_left", 0),
                    right=parsed.get("margin_right", 0),
                )
            self.send_message(
                self.video_ch,
                MSG_UPDATE_UI_CONFIG_REPLY,
                build_update_ui_config_reply(True),
                encrypt=True,
            )
        elif msg_type == MSG_AV_ACK:
            ack_count = 1
            for fnum, wtype, val in pb_iter_fields(body):
                if fnum == 2 and wtype == 0 and val > 0:
                    ack_count = val
            with self._unacked_guard():
                self.unacked = max(0, self.unacked - ack_count)
            self.ack_event.set()
        else:
            log.warning(
                "Unhandled video channel %d message type=0x%04x len=%d",
                self.video_ch,
                msg_type,
                len(body),
            )

    def _run_swaymsg(self, *args: str) -> None:
        """Fire-and-forget swaymsg helper against the headless Sway compositor."""
        try:
            socks = sorted(
                f
                for f in os.listdir(self.wayland_runtime_dir)
                if f.startswith("sway-ipc.") and f.endswith(".sock")
            )
            if not socks:
                return
            env = dict(os.environ)
            env["SWAYSOCK"] = os.path.join(self.wayland_runtime_dir, socks[0])
            env["XDG_RUNTIME_DIR"] = self.wayland_runtime_dir
            _spawn_reaped(
                ["swaymsg", *args],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as e:
            log.debug("swaymsg %s failed: %s", args, e)

    # --- Dual-mode display multiplexer (Sway vs Native Zero-Reencode Passthrough) ---
    def _start_passthrough_video(self) -> None:
        src = self.active_projection_source()
        if self.video_ch is None or src is None:
            return
        self.stop_video()
        if not self._passthrough_video_started:
            self.send_message(
                self.video_ch,
                MSG_AV_START_IND,
                pb_field_varint(1, 0) + pb_field_varint(2, self.video_config_index),
                encrypt=True,
            )
            self._passthrough_video_started = True
        if (
            src == "android_auto"
            and self.phone_bridge
            and self.phone_bridge.active_session
        ):
            phone = self.phone_bridge.active_session
            if phone.last_sps_pps:
                self.send_message(
                    self.video_ch, MSG_AV_MEDIA, phone.last_sps_pps, encrypt=True
                )
            phone.send_video_focus(VIDEO_FOCUS_PROJECTED)
            self.video_encoder_name = "phone-passthrough"
            log.info("Switched to native zero-reencode Android Auto passthrough mode")
        elif (
            src == "carplay"
            and self.carplay_bridge
            and self.carplay_bridge.active_session
        ):
            cp = self.carplay_bridge.active_session
            if cp.last_sps_pps:
                self.send_message(
                    self.video_ch, MSG_AV_MEDIA, cp.last_sps_pps, encrypt=True
                )
            cp.request_keyframe()
            self.video_encoder_name = "carplay-passthrough"
            log.info("Switched to native zero-reencode CarPlay passthrough mode")

    def set_display_mode(self, mode: str) -> dict:
        """Switch between 'sway' (Waybar + tabs/split) and 'passthrough' (native phone/CarPlay H.264)."""
        with self.mode_lock:
            target = mode.lower().strip()
            if target == "toggle":
                target = "sway" if self.display_mode == "passthrough" else "passthrough"
            if target not in ("sway", "passthrough"):
                return {"ok": False, "error": f"invalid mode: {mode}"}
            if target == "passthrough":
                src = self.active_projection_source()
                if src is None:
                    return {
                        "ok": False,
                        "error": "no Android Auto or CarPlay phone connected",
                        "mode": self.display_mode,
                    }
                self.display_mode = "passthrough"
                if self._car_video_focused:
                    self._start_passthrough_video()
                return {"ok": True, "mode": "passthrough", "source": src}

            # Switch back to Sway custom desktop
            self.display_mode = "sway"
            self._passthrough_video_started = False
            if self._car_video_focused and self.video_ch is not None:
                self.start_video()
            log.info("Switched display mode to Sway desktop (tabs/split)")
            return {"ok": True, "mode": "sway"}

    # --- PhoneBridge & CarPlayBridge callbacks ---
    def _on_phone_state_change(self, connected: bool) -> None:
        log.info(
            "Projection state changed: connected=%s active_source=%s",
            connected,
            self.active_projection_source(),
        )
        if (
            not connected
            and self.active_projection_source() is None
            and self.display_mode == "passthrough"
        ):
            log.info(
                "All phones disconnected while in passthrough -> auto-falling back to Sway"
            )
            self.set_display_mode("sway")

    def _on_carplay_video_config(self, sps_pps: bytes) -> None:
        if self.phone_bridge is not None:
            self.phone_bridge.push_external_video(sps_pps)
        if self.active_projection_source() == "carplay":
            self._on_phone_video_config(sps_pps)

    def _on_carplay_video_frame(self, ts_us: int, nal: bytes) -> None:
        if self.phone_bridge is not None:
            self.phone_bridge.push_external_video(nal)
        if self.active_projection_source() == "carplay":
            self._on_phone_video_frame(ts_us, nal)

    def _on_viewer_input(self, ev: dict) -> None:
        """Route Sway AA/CP viewer touch & key events to CarPlayBridge when CarPlay is active."""
        if not (
            self.carplay_bridge
            and self.carplay_bridge.active_session
            and self.carplay_bridge.connected
        ):
            return
        cp = self.carplay_bridge.active_session
        kind = ev.get("type")
        if kind == "touch":
            nx = max(0.0, min(1.0, float(ev.get("nx", 0.5))))
            ny = max(0.0, min(1.0, float(ev.get("ny", 0.5))))
            act = int(ev.get("action", 2))
            pid = int(ev.get("pointer_id", 0))
            cp.send_touch_normalized([(nx, ny, act, pid)])
        elif kind == "key":
            cp.send_key(int(ev.get("keycode", 0)), bool(ev.get("down", True)))

    def _on_phone_video_config(self, sps_pps: bytes) -> None:
        if (
            self.display_mode != "passthrough"
            or self.video_ch is None
            or not self._car_video_focused
        ):
            return
        try:
            self.send_message(self.video_ch, MSG_AV_MEDIA, sps_pps, encrypt=True)
        except (OSError, ssl.SSLError) as e:
            log.debug("Passthrough SPS/PPS forward error: %s", e)

    def _on_phone_video_frame(self, ts_us: int, nal: bytes) -> None:
        if (
            self.display_mode != "passthrough"
            or self.video_ch is None
            or not self._car_video_focused
        ):
            return
        with self._unacked_guard():
            over_limit = self.unacked >= self.max_unacked
        if over_limit:
            self.ack_event.clear()
            self.ack_event.wait(timeout=0.03)
        try:
            with self._unacked_guard():
                self.unacked += 1
            self.send_message(
                self.video_ch,
                MSG_AV_MEDIA_WITH_TS,
                struct.pack(">Q", ts_us) + nal,
                encrypt=True,
            )
        except (OSError, ssl.SSLError) as e:
            log.debug("Passthrough video frame forward error: %s", e)

    def _on_phone_audio_focus_req(self, focus_type: int) -> int:
        if not self.tls_ready:
            return 1 if focus_type != AUDIO_FOCUS_RELEASE else 3
        state = self._request_audio_focus(focus_type, timeout=1.0)
        if focus_type == AUDIO_FOCUS_RELEASE:
            self._phone_audio_started.clear()
        return state

    def _on_phone_audio_pcm(self, stream: str, ts_us: int, pcm: bytes) -> None:
        if not self.tls_ready:
            return
        ch_map = {
            "media": (self.media_audio_ch, self.media_audio_ready),
            "speech": (self.speech_audio_ch, self.speech_audio_ready),
            "system": (
                self.system_audio_ch or self.speech_audio_ch,
                self.system_audio_ready or self.speech_audio_ready,
            ),
        }
        ch, ready = ch_map.get(stream, (None, False))
        if ch is None or not ready:
            return
        if stream == "media":
            self.phone_audio_active_until = time.monotonic() + 2.0
        if stream not in self._phone_audio_started:
            self.send_message(
                ch,
                MSG_AV_START_IND,
                pb_field_varint(1, 0) + pb_field_varint(2, 0),
                encrypt=True,
            )
            self._phone_audio_started.add(stream)
        try:
            self.send_message(
                ch,
                MSG_AV_MEDIA_WITH_TS,
                struct.pack(">Q", ts_us) + pcm,
                encrypt=True,
            )
        except (OSError, ssl.SSLError) as e:
            log.debug("Phone audio forward error (%s): %s", stream, e)

    def _on_phone_mic_open(self, want_open: bool) -> None:
        if self.mic_ch is None or not self.mic_ready:
            return
        self.mic_forwarded_to_phone = want_open
        body = (
            pb_field_varint(1, 1)
            + pb_field_varint(2, 0)
            + pb_field_varint(3, 0)
            + pb_field_varint(4, 1)
            if want_open
            else pb_field_varint(1, 0)
        )
        self.send_message(self.mic_ch, MSG_AV_INPUT_OPEN_REQ, body, encrypt=True)
        log.info(
            "Phone mic bridge %s on car mic channel %d",
            "OPEN" if want_open else "CLOSE",
            self.mic_ch,
        )

    def _on_phone_cluster_nav(self, msg_type: int, body: bytes) -> None:
        if self.nav_status_ch is not None and self.nav_status_ready:
            self.send_message(self.nav_status_ch, msg_type, body, encrypt=True)

    def _on_phone_cluster_media(self, msg_type: int, body: bytes) -> None:
        if self.media_status_ch is not None and self.media_status_ready:
            self.send_message(self.media_status_ch, msg_type, body, encrypt=True)

    def _handle_hardware_key(self, keycode: int, down: bool, longpress: bool) -> None:
        self.last_key_event = {
            "keycode": keycode,
            "down": down,
            "longpress": longpress,
            "ts": time.time(),
        }
        log.info(
            "KeyEvent keycode=%d (0x%x) down=%s longpress=%s mode=%s",
            keycode,
            keycode,
            down,
            longpress,
            self.display_mode,
        )
        if self.display_mode == "passthrough":
            # Long-press steering wheel NEXT / PREV / SEARCH escapes passthrough back to Sway
            if (
                down
                and longpress
                and keycode
                in (
                    KEYCODE_MEDIA_NEXT,
                    KEYCODE_MEDIA_PREVIOUS,
                    KEYCODE_SEARCH,
                )
            ):
                log.info("Steering wheel long-press -> exiting passthrough to Sway")
                self.set_display_mode("sway")
                return
            # Otherwise forward normal presses straight to the connected phone (AA or CarPlay)
            src = self.active_projection_source()
            if (
                src == "android_auto"
                and self.phone_bridge
                and self.phone_bridge.active_session
            ):
                self.phone_bridge.active_session.send_key(keycode, down, longpress)
            elif (
                src == "carplay"
                and self.carplay_bridge
                and self.carplay_bridge.active_session
            ):
                self.carplay_bridge.active_session.send_key(keycode, down)
            return

        if not down:
            return
        if keycode in (KEYCODE_MEDIA_NEXT, KEYCODE_MEDIA_PREVIOUS):
            if longpress and self.active_projection_source() is not None:
                self.set_display_mode("passthrough")
                return
            self.current_tab = "web" if self.current_tab == "hud" else "hud"
            ws = "2" if self.current_tab == "web" else "1"
            log.info("Steering wheel button -> switching tab to %s", self.current_tab)
            self._run_swaymsg(f"workspace number {ws}")
        elif keycode == KEYCODE_SEARCH:
            try:
                Path("/run/nixpilot-aa/voice-trigger").write_text(
                    f"{time.time():.3f}\n"
                )
            except OSError:
                pass
            _spawn_reaped(
                ["pkill", "-SIGRTMIN", "wvkbd-mobintl"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def _check_passthrough_escape_corner(
        self, pointers: list[TouchPointer], action: int
    ) -> bool:
        """Double-tap top-left 15% x 12% of active viewport exits passthrough back to Sway."""
        if action != TOUCH_ACTION_DOWN or not pointers:
            return False
        p = pointers[0]
        if hasattr(self.touch, "map_point"):
            cx, cy, ex, ey = self.touch.map_point(p.x, p.y)
        else:
            cx, cy, ex, ey = (
                p.x,
                p.y,
                max(1, self.video_width),
                max(1, self.video_height),
            )
        in_corner = cx <= max(48, int(ex * 0.15)) and cy <= max(40, int(ey * 0.12))
        if not in_corner:
            self._escape_tap_ts = 0.0
            return False
        now = time.monotonic()
        if now - self._escape_tap_ts <= 0.8:
            self._escape_tap_ts = 0.0
            log.info("Top-left corner double-tap -> exiting passthrough to Sway")
            self.set_display_mode("sway")
            return True
        self._escape_tap_ts = now
        return False

    def _handle_input(self, msg_type: int, body: bytes) -> None:
        assert self.input_ch is not None
        if msg_type == MSG_CHANNEL_OPEN_RESP:
            bind_body = b"".join(
                pb_field_varint(1, kc) for kc in self.supported_keycodes
            )
            log.info(
                "Input channel %d open -> sending BindingRequest (keycodes=%s)",
                self.input_ch,
                self.supported_keycodes,
            )
            self.send_message(
                self.input_ch, MSG_INPUT_BINDING_REQ, bind_body, encrypt=True
            )
        elif msg_type == MSG_INPUT_BINDING_RESP:
            log.info("Input channel %d bound", self.input_ch)
        elif msg_type == MSG_INPUT_REPORT:
            # InputEventIndication: key_event = 2, touch_event = 3
            for fnum, wtype, val in pb_iter_fields(body):
                if fnum == 2 and wtype == 2:
                    for kf, kw, kv in pb_iter_fields(val):
                        if kf == 1 and kw == 2:
                            kc, down, longpress = 0, False, False
                            for ef, ew, ev in pb_iter_fields(kv):
                                if ef == 1 and ew == 0:
                                    kc = ev
                                elif ef == 2 and ew == 0:
                                    down = bool(ev)
                                elif ef == 4 and ew == 0:
                                    longpress = bool(ev)
                            self._handle_hardware_key(kc, down, longpress)
                elif fnum == 3 and wtype == 2:
                    pointers, action_index, action = parse_touch_event(val)
                    if not pointers:
                        continue
                    primary = (
                        pointers[action_index]
                        if 0 <= action_index < len(pointers)
                        else pointers[0]
                    )
                    self.last_touch_event = {
                        "x": primary.x,
                        "y": primary.y,
                        "action": action,
                        "pointers": len(pointers),
                        "ts": time.time(),
                    }
                    if action in (TOUCH_ACTION_DOWN, TOUCH_ACTION_UP):
                        if hasattr(self.touch, "map_point"):
                            mcx, mcy, mex, may = self.touch.map_point(
                                primary.x, primary.y
                            )
                            log.info(
                                "TouchEvent x=%d y=%d -> (%d,%d)/(%dx%d) action=%d pointers=%d mode=%s",
                                primary.x,
                                primary.y,
                                mcx,
                                mcy,
                                mex,
                                may,
                                action,
                                len(pointers),
                                self.display_mode,
                            )
                        else:
                            log.info(
                                "TouchEvent x=%d y=%d action=%d pointers=%d mode=%s",
                                primary.x,
                                primary.y,
                                action,
                                len(pointers),
                                self.display_mode,
                            )
                    else:
                        log.debug(
                            "TouchEvent x=%d y=%d action=%d pointers=%d",
                            primary.x,
                            primary.y,
                            action,
                            len(pointers),
                        )

                    if self.display_mode == "passthrough":
                        if self._check_passthrough_escape_corner(pointers, action):
                            continue
                        src = self.active_projection_source()
                        if (
                            src == "android_auto"
                            and self.phone_bridge
                            and self.phone_bridge.active_session
                        ):
                            self.phone_bridge.active_session.send_touch(
                                pointers, action, action_index=action_index
                            )
                        elif (
                            src == "carplay"
                            and self.carplay_bridge
                            and self.carplay_bridge.active_session
                        ):
                            norm_pts = []
                            for pt in pointers:
                                if hasattr(self.touch, "map_point"):
                                    cx, cy, ex, ey = self.touch.map_point(pt.x, pt.y)
                                else:
                                    cx, cy, ex, ey = (
                                        pt.x,
                                        pt.y,
                                        max(1, self.video_width),
                                        max(1, self.video_height),
                                    )
                                norm_pts.append(
                                    (
                                        cx / max(1, ex),
                                        cy / max(1, ey),
                                        action,
                                        pt.pointer_id,
                                    )
                                )
                            self.carplay_bridge.active_session.send_touch_normalized(
                                norm_pts
                            )
                        continue

                    if hasattr(self.touch, "inject_multitouch"):
                        self.touch.inject_multitouch(
                            pointers, action, action_index=action_index
                        )
                    else:
                        self.touch.inject_touch(primary.x, primary.y, action)

    def _handle_audio_sink(
        self,
        ch: int,
        msg_type: int,
        body: bytes,
        is_speech: bool | None = None,
        stream: str | None = None,
    ) -> None:
        # Backwards-compatible signature: accepts either is_speech=bool or stream="media"|"speech"|"system"
        if stream is None:
            stream = "speech" if is_speech else "media"
        label = stream.capitalize()
        if msg_type == MSG_CHANNEL_OPEN_RESP:
            log.info(
                "%s Audio channel %d open -> sending AVChannelSetupRequest (codec=1 PCM)",
                label,
                ch,
            )
            self.send_message(
                ch, MSG_AV_SETUP_REQ, pb_field_varint(1, CODEC_AUDIO_PCM), encrypt=True
            )
        elif msg_type == MSG_AV_SETUP_RESP:
            max_unacked = 4
            for fnum, wtype, val in pb_iter_fields(body):
                if fnum == 2 and wtype == 0 and val > 0:
                    max_unacked = val
            if stream == "speech":
                self.speech_audio_max_unacked = max_unacked
                self.speech_audio_ready = True
            elif stream == "system":
                self.system_audio_max_unacked = max_unacked
                self.system_audio_ready = True
            else:
                self.media_audio_max_unacked = max_unacked
                self.media_audio_ready = True
                self.start_media_audio()
            log.info(
                "%s Audio channel %d setup OK (max_unacked=%d)", label, ch, max_unacked
            )
        elif msg_type == MSG_AV_ACK:
            ack_count = 1
            for fnum, wtype, val in pb_iter_fields(body):
                if fnum == 2 and wtype == 0 and val > 0:
                    ack_count = val
            with self._unacked_guard():
                if stream == "speech":
                    self.speech_audio_unacked = max(
                        0, self.speech_audio_unacked - ack_count
                    )
                    self.speech_ack_event.set()
                elif stream == "system":
                    self.system_audio_unacked = max(
                        0, self.system_audio_unacked - ack_count
                    )
                    self.system_ack_event.set()
                else:
                    self.media_audio_unacked = max(
                        0, self.media_audio_unacked - ack_count
                    )
                    self.audio_ack_event.set()

    def _handle_mic(self, msg_type: int, body: bytes) -> None:
        assert self.mic_ch is not None
        if msg_type == MSG_CHANNEL_OPEN_RESP:
            self.mic_ready = True
            log.info(
                "Microphone channel %d open (ready for AV_INPUT_OPEN_REQ)", self.mic_ch
            )
        elif msg_type == MSG_AV_INPUT_OPEN_RESP:
            log.info("Microphone AV_INPUT_OPEN_RESP received (%d bytes)", len(body))
            self.mic_open_event.set()
        elif msg_type in (MSG_AV_MEDIA_WITH_TS, MSG_AV_MEDIA):
            if msg_type == MSG_AV_MEDIA_WITH_TS and len(body) >= 8:
                ts_us = struct.unpack_from(">Q", body, 0)[0]
                pcm = body[8:]
            else:
                ts_us = int(time.monotonic() * 1_000_000)
                pcm = body
            with self.mic_lock:
                if self.mic_recording:
                    self.mic_buf.extend(pcm)
            if self.mic_forwarded_to_phone:
                src = self.active_projection_source()
                if (
                    src == "android_auto"
                    and self.phone_bridge
                    and self.phone_bridge.active_session
                ):
                    self.phone_bridge.active_session.send_mic_pcm(ts_us, pcm)
                elif (
                    src == "carplay"
                    and self.carplay_bridge
                    and self.carplay_bridge.active_session
                ):
                    self.carplay_bridge.active_session.send_mic_pcm(pcm)
            self.send_message(
                self.mic_ch,
                MSG_AV_ACK,
                pb_field_varint(1, 0) + pb_field_varint(2, 1),
                encrypt=True,
            )

    def _handle_bluetooth(self, msg_type: int, body: bytes) -> None:
        assert self.bt_ch is not None
        if msg_type == MSG_CHANNEL_OPEN_RESP:
            self.bt_ready = True
            log.info(
                "Bluetooth channel %d open (car_mac=%s)", self.bt_ch, self.car_bt_mac
            )
        elif msg_type == MSG_BT_PAIRING_REQ:
            log.info("Car BluetoothPairingRequest received -> confirming paired")
            self.send_message(
                self.bt_ch,
                MSG_BT_PAIRING_RESP,
                pb_field_varint(1, 1) + pb_field_varint(2, 0),
                encrypt=True,
            )
        elif msg_type == MSG_BT_AUTH_DATA:
            self.send_message(
                self.bt_ch, MSG_BT_AUTH_RESULT, pb_field_varint(1, 0), encrypt=True
            )

    def _handle_wifi_projection(self, msg_type: int, body: bytes) -> None:
        assert self.wifi_proj_ch is not None
        if msg_type == MSG_CHANNEL_OPEN_RESP:
            self.wifi_proj_ready = True
            log.info(
                "Wi-Fi Projection channel %d open (car_bssid=%s)",
                self.wifi_proj_ch,
                self.car_wifi_bssid,
            )
        elif msg_type == MSG_WIFI_CRED_REQ:
            log.debug("Car Wi-Fi CredentialsRequest received (%d bytes)", len(body))
        elif msg_type == MSG_WIFI_CRED_RESP:
            log.debug("Car Wi-Fi CredentialsResponse received (%d bytes)", len(body))

    def _write_sensors_file(self) -> None:
        try:
            p = Path("/run/nixpilot-aa/sensors.json")
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.sensors, indent=2) + "\n")
            tmp.replace(p)
        except OSError:
            pass

    def _handle_sensor(self, msg_type: int, body: bytes) -> None:
        assert self.sensor_ch is not None
        if msg_type == MSG_CHANNEL_OPEN_RESP:
            wanted = [
                s
                for s in (
                    SENSOR_NIGHT_MODE,
                    SENSOR_DRIVING_STATUS,
                    SENSOR_PARKING_BRAKE,
                    SENSOR_GEAR,
                    SENSOR_SPEED,
                    SENSOR_LOCATION,
                )
                if s in self.supported_sensors
            ]
            log.info(
                "Sensor channel %d open -> subscribing to %s", self.sensor_ch, wanted
            )
            for stype in wanted:
                self.send_message(
                    self.sensor_ch,
                    MSG_SENSOR_START_REQ,
                    pb_field_varint(1, stype) + pb_field_varint(2, 0),
                    encrypt=True,
                )
        elif msg_type == MSG_SENSOR_START_RESP:
            log.debug("SensorStartResponse (%d bytes)", len(body))
        elif msg_type == MSG_SENSOR_EVENT_IND:
            # Forward raw SensorEventIndication directly to connected phone so Maps night mode,
            # driving status, speed, and GPS stay 100% in sync with the car!
            if self.phone_bridge and self.phone_bridge.active_session:
                self.phone_bridge.active_session.send_raw_sensor_ind(body)

            updated = False
            for fnum, wtype, val in pb_iter_fields(body):
                if wtype != 2:
                    continue
                name = SENSOR_NAMES.get(fnum, f"sensor_{fnum}")
                inner = list(pb_iter_fields(val))
                if fnum == SENSOR_NIGHT_MODE and inner:
                    night = bool(inner[0][2])
                    self.sensors[name] = night
                    if self.carplay_bridge and self.carplay_bridge.active_session:
                        self.carplay_bridge.active_session.set_night_mode(night)
                    updated = True
                elif fnum == SENSOR_PARKING_BRAKE and inner:
                    self.sensors[name] = bool(inner[0][2])
                    updated = True
                elif (
                    fnum == SENSOR_GEAR
                    and inner
                    or fnum == SENSOR_DRIVING_STATUS
                    and inner
                ):
                    self.sensors[name] = int(inner[0][2])
                    updated = True
                elif fnum == SENSOR_SPEED and inner:
                    self.sensors[name] = round(int(inner[0][2]) / 1000.0, 2)
                    updated = True
                else:
                    self.sensors[name] = val.hex()
                    updated = True
            if updated:
                now = time.time()
                prev_ts = self.sensors.get("updated_ts", 0.0)
                self.sensors["updated_ts"] = now
                log.debug("Sensors updated: %s", self.sensors)
                if now - prev_ts >= 1.0:
                    self._write_sensors_file()

    def _find_wayland_display(self) -> str | None:
        try:
            socks = sorted(
                f
                for f in os.listdir(self.wayland_runtime_dir)
                if f.startswith("wayland-") and not f.endswith(".lock")
            )
            return socks[0] if socks else None
        except OSError:
            return None

    def _build_video_pipeline(
        self,
    ) -> tuple[list[str], list[str] | None, dict[str, str]]:
        """Return (primary_cmd, optional_pipe_cmd, env)."""
        env = dict(os.environ)
        custom = os.environ.get("AA_GST_PIPELINE")
        if custom:
            self.video_encoder_name = "custom"
            return ["gst-launch-1.0", "-q", *custom.split()], None, env

        wl_disp = self._find_wayland_display()
        if wl_disp and os.environ.get("AA_USE_TESTSRC", "0") != "1":
            env["XDG_RUNTIME_DIR"] = self.wayland_runtime_dir
            env["WAYLAND_DISPLAY"] = wl_disp
            active_w = (self.video_width - self.video_width_margin) & ~1
            active_h = (self.video_height - self.video_height_margin) & ~1
            if active_w <= 0 or active_h <= 0:
                active_w, active_h = self.video_width, self.video_height
            pad_x = (self.video_width - active_w) // 2
            pad_y = (self.video_height - active_h) // 2
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(
                    [
                        "wlr-randr",
                        "--output",
                        "HEADLESS-1",
                        "--custom-mode",
                        f"{active_w}x{active_h}@30Hz",
                    ],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                    check=False,
                )

            # -D (--no-damage) keeps frames flowing at 30fps even when Sway is idle so
            # downstream V4L2/NVENC buffers never trap a tap's frame waiting for more damage.
            wf_base = ["wf-recorder", "-y", "-D"]

            if probe_nvenc_available():
                # Offload BGRx->NV12 color conversion and margin padding from CPU wf-recorder
                # onto Jetson hardware VIC (nvvidconv + nvcompositor) for much lower CPU & latency.
                # Clamp/pad captured frames to exact active_w x active_h because fractional Wayland
                # scaling (e.g. 994 / 1.5 = 662 -> 992px) makes wf-recorder emit 2px narrower raw
                # frames, which would otherwise misalign rawvideoparse's row stride.
                self.video_encoder_name = "nvv4l2h264enc"
                frame_bytes = active_w * active_h * 4
                src_cmd = [
                    *wf_base,
                    "-c",
                    "rawvideo",
                    "-x",
                    "bgr0",
                    "-r",
                    "30",
                    "-F",
                    f"crop=min(iw\\,{active_w}):min(ih\\,{active_h}),pad={active_w}:{active_h}:(ow-iw)/2:(oh-ih)/2:black",
                    "-m",
                    "rawvideo",
                    "-f",
                    "/dev/stdout",
                ]
                enc_cmd = [
                    "gst-launch-1.0",
                    "-q",
                    "fdsrc",
                    f"blocksize={frame_bytes}",
                    "!",
                    "rawvideoparse",
                    "format=bgrx",
                    f"width={active_w}",
                    f"height={active_h}",
                    "framerate=30/1",
                    "!",
                    "queue",
                    "max-size-buffers=1",
                    "leaky=downstream",
                    "!",
                ]
                if pad_x > 0 or pad_y > 0:
                    enc_cmd += [
                        "nvvidconv",
                        "!",
                        f"video/x-raw(memory:NVMM),format=RGBA,width={active_w},height={active_h}",
                        "!",
                        "comp.sink_0",
                        "nvcompositor",
                        "name=comp",
                        "background=1",
                        f"sink_0::xpos={pad_x}",
                        f"sink_0::ypos={pad_y}",
                        f"sink_0::width={active_w}",
                        f"sink_0::height={active_h}",
                        "!",
                        f"video/x-raw(memory:NVMM),format=RGBA,width={self.video_width},height={self.video_height}",
                        "!",
                        "nvvidconv",
                        "!",
                        f"video/x-raw(memory:NVMM),format=NV12,width={self.video_width},height={self.video_height}",
                        "!",
                    ]
                else:
                    enc_cmd += [
                        "nvvidconv",
                        "!",
                        f"video/x-raw(memory:NVMM),format=NV12,width={self.video_width},height={self.video_height}",
                        "!",
                    ]
                enc_cmd += [
                    "nvv4l2h264enc",
                    "profile=0",
                    "preset-level=1",
                    "poc-type=2",
                    "num-B-Frames=0",
                    "insert-sps-pps=true",
                    "idrinterval=30",
                    "iframeinterval=30",
                    "maxperf-enable=true",
                    "bitrate=6000000",
                    "!",
                    "video/x-h264,stream-format=byte-stream",
                    "!",
                    "fdsink",
                    "fd=1",
                    "sync=false",
                ]
                return src_cmd, enc_cmd, env

            if pad_x > 0 or pad_y > 0:
                wf_base += [
                    "-F",
                    f"pad={self.video_width}:{self.video_height}:{pad_x}:{pad_y}:black",
                ]

            self.video_encoder_name = "libx264"
            cmd = [
                *wf_base,
                "-c",
                "libx264",
                "-x",
                "yuv420p",
                "-r",
                "30",
                "-p",
                "preset=ultrafast",
                "-p",
                "profile=baseline",
                "-p",
                "bf=0",
                "-p",
                "g=30",
                "-p",
                "x264-params=threads=1:sliced-threads=0:slices=1:rc-lookahead=0:sync-lookahead=0:bframes=0:scenecut=0:repeat-headers=1",
                "-m",
                "h264",
                "-f",
                "/dev/stdout",
            ]
            return cmd, None, env

        self.video_encoder_name = "gst-testsrc"
        pipeline = (
            f"videotestsrc is-live=true pattern=ball ! video/x-raw,width={self.video_width},height={self.video_height},framerate=30/1 "
            "! timeoverlay ! x264enc tune=zerolatency speed-preset=ultrafast bframes=0 bitrate=2500 key-int-max=30 "
            "! video/x-h264,profile=baseline,stream-format=byte-stream,alignment=au ! fdsink fd=1"
        )
        return ["gst-launch-1.0", "-q", *pipeline.split()], None, env

    def start_video(self) -> None:
        if self.video_proc is not None or self.video_ch is None:
            return
        self.send_message(
            self.video_ch,
            MSG_AV_START_IND,
            pb_field_varint(1, 0) + pb_field_varint(2, self.video_config_index),
            encrypt=True,
        )
        src_cmd, enc_cmd, env = self._build_video_pipeline()
        gen = self.session_gen
        if enc_cmd is not None:
            log.info(
                "Starting H.264 hardware NVENC capture: %s | %s",
                " ".join(src_cmd),
                " ".join(enc_cmd),
            )
            src_proc = subprocess.Popen(
                src_cmd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            enc_proc = subprocess.Popen(
                enc_cmd,
                env=env,
                stdin=src_proc.stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            if src_proc.stdout is not None:
                src_proc.stdout.close()
            self.video_src_proc = src_proc
            self.video_proc = enc_proc
        else:
            log.info("Starting H.264 video capture: %s", " ".join(src_cmd))
            self.video_src_proc = None
            self.video_proc = subprocess.Popen(
                src_cmd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        self.video_thread = threading.Thread(
            target=self._pump_video, args=(self.video_proc, gen), daemon=True
        )
        self.video_thread.start()

    def _pump_video(self, proc: subprocess.Popen, gen: int) -> None:
        assert proc.stdout is not None and self.video_ch is not None
        sps_pps = bytearray()
        sent_config = False
        for nal in iter_annexb_nals(proc.stdout):
            if (
                self.stop_event.is_set()
                or proc is not self.video_proc
                or gen != self.session_gen
                or self.display_mode != "sway"
            ):
                break
            if len(nal) < 5:
                continue
            nal_type = nal[4] & 0x1F
            if nal_type in (7, 8):
                if nal_type == 7:
                    sps_pps = bytearray(nal)
                else:
                    sps_pps.extend(nal)
                    if not sent_config:
                        try:
                            self.send_message(
                                self.video_ch,
                                MSG_AV_MEDIA,
                                bytes(sps_pps),
                                encrypt=True,
                                gen=gen,
                            )
                            sent_config = True
                        except (OSError, ssl.SSLError) as e:
                            log.warning("Video config write error: %s", e)
                            break
                continue
            if nal_type in (6, 9):
                continue

            payload = (bytes(sps_pps) + nal) if (nal_type == 5 and sps_pps) else nal
            if not sent_config and sps_pps:
                self.send_message(
                    self.video_ch, MSG_AV_MEDIA, bytes(sps_pps), encrypt=True, gen=gen
                )
                sent_config = True

            with self._unacked_guard():
                over_limit = self.unacked >= self.max_unacked
            if over_limit:
                self.ack_event.clear()
                self.ack_event.wait(timeout=0.05)

            if (
                self.stop_event.is_set()
                or proc is not self.video_proc
                or gen != self.session_gen
                or self.display_mode != "sway"
            ):
                break

            ts_us = int(time.monotonic() * 1_000_000)
            try:
                with self._unacked_guard():
                    self.unacked = min(self.max_unacked, self.unacked + 1)
                self.send_message(
                    self.video_ch,
                    MSG_AV_MEDIA_WITH_TS,
                    struct.pack(">Q", ts_us) + payload,
                    encrypt=True,
                    gen=gen,
                )
            except (OSError, ssl.SSLError) as e:
                log.warning("Video frame write error: %s", e)
                break

    def stop_video(self) -> None:
        src_proc = self.video_src_proc
        self.video_src_proc = None
        proc = self.video_proc
        self.video_proc = None
        for p in (src_proc, proc):
            if p is not None:
                try:
                    p.terminate()
                    p.wait(timeout=2)
                except (OSError, subprocess.SubprocessError):
                    with contextlib.suppress(OSError):
                        p.kill()
                    with contextlib.suppress(OSError, subprocess.SubprocessError):
                        p.wait(timeout=2)
                if p.stdout is not None:
                    with contextlib.suppress(OSError):
                        p.stdout.close()
        vt = self.video_thread
        self.video_thread = None
        if vt is not None and vt is not threading.current_thread():
            vt.join(timeout=2.0)

    # --- Audio Streaming (PipeWire virtual sink -> Ch 3 Media PCM) ---
    def _request_audio_focus(self, focus_type: int, timeout: float = 1.5) -> int:
        self.audio_focus_event.clear()
        self.send_message(
            0, MSG_AUDIO_FOCUS_REQ, pb_field_varint(1, focus_type), encrypt=True
        )
        self.audio_focus_event.wait(timeout=timeout)
        return self.audio_focus_state

    def start_media_audio(self) -> None:
        if (
            self.audio_proc is not None
            or self.media_audio_ch is None
            or not self.media_audio_ready
            or os.environ.get("AA_ENABLE_AUDIO", "1") == "0"
        ):
            return
        pw_sock = os.path.join(self.wayland_runtime_dir, "pipewire-0")
        if not os.path.exists(pw_sock):
            log.info(
                "PipeWire socket not present at %s; skipping automatic media audio bridge",
                pw_sock,
            )
            return
        env = dict(os.environ)
        env["XDG_RUNTIME_DIR"] = self.wayland_runtime_dir
        cmd = [
            "pw-cat",
            "--record",
            "--raw",
            "--target",
            "aa-car-audio",
            "-P",
            "stream.capture.sink=true",
            "--format",
            "s16",
            "--rate",
            str(self.media_audio_rate),
            "--channels",
            str(self.media_audio_channels),
            "-",
        ]
        try:
            gen = self.session_gen
            self.audio_proc = subprocess.Popen(
                cmd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            log.info("Started PipeWire car audio bridge: %s", " ".join(cmd))
            self.audio_thread = threading.Thread(
                target=self._pump_media_audio, args=(self.audio_proc, gen), daemon=True
            )
            self.audio_thread.start()
        except FileNotFoundError:
            log.info("pw-cat not found; skipping automatic PipeWire media audio bridge")

    def _pump_media_audio(self, proc: subprocess.Popen, gen: int) -> None:
        assert proc.stdout is not None and self.media_audio_ch is not None
        bytes_per_sample = (self.media_audio_bits // 8) * self.media_audio_channels
        chunk_bytes = int(self.media_audio_rate * 0.02) * bytes_per_sample
        streaming = False
        silent_since: float | None = None
        while (
            not self.stop_event.is_set()
            and proc is self.audio_proc
            and gen == self.session_gen
        ):
            buf = proc.stdout.read(chunk_bytes)
            if not buf:
                break
            now = time.monotonic()
            # Yield cleanly to connected phone's media audio stream to avoid PCM collision
            if now < self.phone_audio_active_until:
                streaming = False
                continue
            peak = 0
            for i in range(0, len(buf) - 1, 16):
                v = abs(struct.unpack_from("<h", buf, i)[0])
                peak = max(peak, v)
            is_silent = peak < 32
            if not is_silent:
                silent_since = None
                if not streaming:
                    state = self._request_audio_focus(AUDIO_FOCUS_GAIN)
                    if state in (1, 6):
                        self.send_message(
                            self.media_audio_ch,
                            MSG_AV_START_IND,
                            pb_field_varint(1, 0) + pb_field_varint(2, 0),
                            encrypt=True,
                            gen=gen,
                        )
                        streaming = True
                        log.info(
                            "Media audio streaming started (focus_state=%d)", state
                        )
            elif streaming:
                if silent_since is None:
                    silent_since = now
                elif now - silent_since >= 5.0:
                    self.send_message(
                        self.media_audio_ch, MSG_AV_STOP_IND, b"", encrypt=True, gen=gen
                    )
                    self._request_audio_focus(AUDIO_FOCUS_RELEASE, timeout=0.5)
                    streaming = False
                    log.info("Media audio idle 5s -> released AudioFocus")
                    continue

            if not streaming:
                continue

            with self._unacked_guard():
                over_limit = self.media_audio_unacked >= self.media_audio_max_unacked
            if over_limit:
                self.audio_ack_event.clear()
                self.audio_ack_event.wait(timeout=0.05)

            ts_us = int(time.monotonic() * 1_000_000)
            try:
                with self._unacked_guard():
                    self.media_audio_unacked += 1
                self.send_message(
                    self.media_audio_ch,
                    MSG_AV_MEDIA_WITH_TS,
                    struct.pack(">Q", ts_us) + buf,
                    encrypt=True,
                    gen=gen,
                )
            except (OSError, ssl.SSLError) as e:
                log.warning("Media audio write error: %s", e)
                break

    def stop_media_audio(self) -> None:
        proc = self.audio_proc
        self.audio_proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1)
            except (OSError, subprocess.SubprocessError):
                with contextlib.suppress(OSError):
                    proc.kill()
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    proc.wait(timeout=2)
            if proc.stdout is not None:
                with contextlib.suppress(OSError):
                    proc.stdout.close()
        at = self.audio_thread
        self.audio_thread = None
        if at is not None and at is not threading.current_thread():
            at.join(timeout=1.5)

    # --- Control Socket Commands (for nixpilot-aa-car-test & Waybar/HUD integration) ---
    def play_test_tone(
        self, channel: str = "media", freq: float = 440.0, duration: float = 1.0
    ) -> dict:
        is_speech = channel == "speech"
        ch = self.speech_audio_ch if is_speech else self.media_audio_ch
        ready = self.speech_audio_ready if is_speech else self.media_audio_ready
        if ch is None or not ready:
            return {"ok": False, "error": f"{channel} audio channel not ready"}
        rate = self.speech_audio_rate if is_speech else self.media_audio_rate
        chans = self.speech_audio_channels if is_speech else self.media_audio_channels
        focus_req = (
            AUDIO_FOCUS_GAIN_TRANSIENT_MAY_DUCK if is_speech else AUDIO_FOCUS_GAIN
        )
        state = self._request_audio_focus(focus_req)
        gen = self.session_gen
        self.send_message(
            ch,
            MSG_AV_START_IND,
            pb_field_varint(1, 0) + pb_field_varint(2, 0),
            encrypt=True,
            gen=gen,
        )
        chunk_frames = int(rate * 0.02)
        total_chunks = max(1, int(duration / 0.02))
        sent_chunks = 0
        for cidx in range(total_chunks):
            samples = bytearray()
            for i in range(chunk_frames):
                t = (cidx * chunk_frames + i) / rate
                val = int(12000 * math.sin(2.0 * math.pi * freq * t))
                for _ in range(chans):
                    samples.extend(struct.pack("<h", val))
            ts_us = int(time.monotonic() * 1_000_000)
            self.send_message(
                ch,
                MSG_AV_MEDIA_WITH_TS,
                struct.pack(">Q", ts_us) + bytes(samples),
                encrypt=True,
                gen=gen,
            )
            sent_chunks += 1
            time.sleep(0.018)
        self.send_message(ch, MSG_AV_STOP_IND, b"", encrypt=True, gen=gen)
        self._request_audio_focus(AUDIO_FOCUS_RELEASE, timeout=0.5)
        return {
            "ok": True,
            "channel": channel,
            "ch_id": ch,
            "focus_state": state,
            "chunks_sent": sent_chunks,
            "rate": rate,
            "channels": chans,
        }

    def record_mic_wav(
        self, duration: float = 3.0, out_path: str = "/tmp/car-mic.wav"
    ) -> dict:
        if self.mic_ch is None or not self.mic_ready:
            return {"ok": False, "error": "microphone channel not ready"}
        with self.mic_lock:
            self.mic_buf = bytearray()
            self.mic_recording = True
        self.mic_open_event.clear()
        self.send_message(
            self.mic_ch,
            MSG_AV_INPUT_OPEN_REQ,
            pb_field_varint(1, 1)
            + pb_field_varint(2, 0)
            + pb_field_varint(3, 0)
            + pb_field_varint(4, 1),
            encrypt=True,
        )
        opened = self.mic_open_event.wait(timeout=1.5)
        time.sleep(max(0.1, min(duration, 30.0)))
        self.send_message(
            self.mic_ch,
            MSG_AV_INPUT_OPEN_REQ,
            pb_field_varint(1, 0),
            encrypt=True,
        )
        with self.mic_lock:
            self.mic_recording = False
            pcm = bytes(self.mic_buf)
        with wave.open(out_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(pcm)
        return {
            "ok": True,
            "mic_ch": self.mic_ch,
            "opened_ack": opened,
            "bytes": len(pcm),
            "out": out_path,
        }

    def send_cluster_nav(
        self, road: str = "nixpilot HUD", meters: int = 150, maneuver: int = 1
    ) -> dict:
        if self.nav_status_ch is None or not self.nav_status_ready:
            return {"ok": False, "error": "nav status channel not ready"}
        self.send_message(
            self.nav_status_ch,
            MSG_NAV_STATUS,
            pb_field_varint(1, 1),
            encrypt=True,
        )
        turn_body = (
            pb_field_bytes(1, road.encode("utf-8"))
            + pb_field_varint(2, 3)
            + pb_field_varint(3, maneuver)
        )
        self.send_message(
            self.nav_status_ch, MSG_NAV_TURN_EVENT, turn_body, encrypt=True
        )
        dist_body = (
            pb_field_varint(1, max(0, int(meters)))
            + pb_field_varint(2, max(1, int(meters // 10)))
            + pb_field_varint(3, 1)
        )
        self.send_message(
            self.nav_status_ch, MSG_NAV_DISTANCE_EVENT, dist_body, encrypt=True
        )
        return {
            "ok": True,
            "nav_status_ch": self.nav_status_ch,
            "road": road,
            "meters": meters,
        }

    def send_cluster_media(
        self,
        title: str = "openpilot HUD",
        artist: str = "nixpilot",
        album: str = "Orin NX",
    ) -> dict:
        if self.media_status_ch is None or not self.media_status_ready:
            return {"ok": False, "error": "media playback status channel not ready"}
        self.send_message(
            self.media_status_ch,
            MSG_MEDIA_PLAYBACK_STATUS,
            pb_field_varint(1, 2) + pb_field_bytes(2, b"nixpilot"),
            encrypt=True,
        )
        meta = (
            pb_field_bytes(1, title.encode("utf-8"))
            + pb_field_bytes(2, artist.encode("utf-8"))
            + pb_field_bytes(3, album.encode("utf-8"))
        )
        self.send_message(
            self.media_status_ch, MSG_MEDIA_PLAYBACK_METADATA, meta, encrypt=True
        )
        return {"ok": True, "media_status_ch": self.media_status_ch, "title": title}

    def get_status_dict(self) -> dict:
        return {
            "ok": True,
            "aap_version": f"{self.negotiated_version[0]}.{self.negotiated_version[1]}",
            "display_mode": self.display_mode,
            "tls_ready": self.tls_ready,
            "video": {
                "ch": self.video_ch,
                "width": self.video_width,
                "height": self.video_height,
                "width_margin": self.video_width_margin,
                "height_margin": self.video_height_margin,
                "active_width": self.video_width - self.video_width_margin,
                "active_height": self.video_height - self.video_height_margin,
                "config_index": self.video_config_index,
                "encoder": self.video_encoder_name,
                "streaming": self.video_proc is not None
                or self._passthrough_video_started,
                "ui_config_updates": self.ui_config_updates,
            },
            "input": {
                "ch": self.input_ch,
                "supported_keycodes": self.supported_keycodes,
                "last_key": self.last_key_event,
                "last_touch": self.last_touch_event,
            },
            "audio": {
                "focus_state": self.audio_focus_state,
                "media_ch": self.media_audio_ch,
                "media_ready": self.media_audio_ready,
                "media_rate": self.media_audio_rate,
                "speech_ch": self.speech_audio_ch,
                "speech_ready": self.speech_audio_ready,
                "system_ch": self.system_audio_ch,
                "system_ready": self.system_audio_ready,
                "mic_ch": self.mic_ch,
                "mic_ready": self.mic_ready,
            },
            "sensors": {
                "ch": self.sensor_ch,
                "supported": self.supported_sensors,
                "values": self.sensors,
            },
            "bluetooth": {
                "ch": self.bt_ch,
                "ready": self.bt_ready,
                "car_mac": self.car_bt_mac,
            },
            "wifi_projection": {
                "ch": self.wifi_proj_ch,
                "ready": self.wifi_proj_ready,
                "car_bssid": self.car_wifi_bssid,
            },
            "cluster": {
                "media_browser_ch": self.media_browser_ch,
                "media_browser_ready": self.media_browser_ready,
                "media_status_ch": self.media_status_ch,
                "media_status_ready": self.media_status_ready,
                "nav_status_ch": self.nav_status_ch,
                "nav_status_ready": self.nav_status_ready,
            },
            "active_source": self.active_projection_source(),
            "phone_bridge": (
                self.phone_bridge.get_status()
                if self.phone_bridge is not None
                else None
            ),
            "carplay_bridge": (
                self.carplay_bridge.get_status()
                if self.carplay_bridge is not None
                else None
            ),
        }


def run_control_server(
    session: AASession, sock_path: str = "/run/nixpilot-aa/control.sock"
) -> None:
    """Serve JSON-line control/test commands over a local AF_UNIX socket."""
    p = Path(sock_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        try:
            p.unlink()
        except OSError:
            pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    os.chmod(sock_path, 0o660)
    srv.listen(4)
    srv.settimeout(1.0)
    log.info("Control socket listening at %s", sock_path)
    while not session.stop_event.is_set():
        try:
            conn, _ = srv.accept()
        except TimeoutError:
            continue
        except OSError:
            break
        with conn:
            conn.settimeout(5.0)
            try:
                raw = conn.recv(8192).decode("utf-8", "replace").strip()
                req = json.loads(raw) if raw else {"cmd": "status"}
                cmd = req.get("cmd", "status")
                if cmd == "status":
                    resp = session.get_status_dict()
                elif cmd == "set_mode":
                    resp = session.set_display_mode(str(req.get("mode", "toggle")))
                elif cmd == "phone_status":
                    resp = {
                        "ok": True,
                        "display_mode": session.display_mode,
                        "active_source": session.active_projection_source(),
                        "phone": (
                            session.phone_bridge.get_status()
                            if session.phone_bridge is not None
                            else None
                        ),
                        "carplay": (
                            session.carplay_bridge.get_status()
                            if session.carplay_bridge is not None
                            else None
                        ),
                    }
                elif cmd == "phone_disconnect":
                    if session.phone_bridge is not None:
                        session.phone_bridge.disconnect_phone()
                    if session.carplay_bridge is not None:
                        session.carplay_bridge.disconnect_phone()
                    resp = {"ok": True}
                elif cmd == "audio_tone":
                    dur = max(0.05, min(10.0, float(req.get("duration", 1.0))))
                    resp = session.play_test_tone(
                        channel=str(req.get("channel", "media")),
                        freq=float(req.get("freq", 440.0)),
                        duration=dur,
                    )
                elif cmd == "mic_record":
                    mic_dir = Path("/tmp/nixpilot-aa-mic")
                    mic_dir.mkdir(parents=True, exist_ok=True)
                    raw_name = Path(str(req.get("out", "car-mic.wav"))).name
                    if not raw_name or raw_name in (".", ".."):
                        raw_name = "car-mic.wav"
                    safe_out = str(mic_dir / raw_name)
                    dur = max(0.1, min(30.0, float(req.get("duration", 3.0))))
                    resp = session.record_mic_wav(
                        duration=dur,
                        out_path=safe_out,
                    )
                elif cmd == "cluster_nav":
                    resp = session.send_cluster_nav(
                        road=str(req.get("road", "nixpilot HUD")),
                        meters=int(req.get("meters", 150)),
                        maneuver=int(req.get("maneuver", 1)),
                    )
                elif cmd == "cluster_media":
                    resp = session.send_cluster_media(
                        title=str(req.get("title", "openpilot HUD")),
                        artist=str(req.get("artist", "nixpilot")),
                        album=str(req.get("album", "Orin NX")),
                    )
                elif cmd == "rebind_udc":
                    if session.udc_rebind_cb is not None:
                        session.udc_rebind_cb("manual control command")
                        resp = {"ok": True}
                    else:
                        resp = {"ok": False, "error": "UDC rebind unavailable"}
                else:
                    resp = {"ok": False, "error": f"unknown cmd: {cmd}"}
            except (OSError, ValueError, KeyError, TypeError, ssl.SSLError) as e:
                resp = {"ok": False, "error": str(e)}
            try:
                conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
            except OSError:
                pass
    srv.close()


def run_ep0_loop(ep0_fd: int, session: AASession) -> None:
    """Drain FunctionFS ep0 events, answer USB AOA vendor transfers, and run cold-boot watchdog."""
    aoa_probe_ts: float | None = None
    rebind_attempts = 0
    watchdog_secs = float(os.environ.get("AA_COLD_BOOT_WATCHDOG_SECS", "8.0"))

    while not session.stop_event.is_set():
        rlist, _, _ = select.select([ep0_fd], [], [], 1.0)
        if (
            aoa_probe_ts is not None
            and not session.got_version_req
            and rebind_attempts < 2
            and session.udc_rebind_cb is not None
            and (time.monotonic() - aoa_probe_ts) >= watchdog_secs
        ):
            rebind_attempts += 1
            aoa_probe_ts = None
            log.warning(
                "Cold-boot watchdog: AOA GET_PROTOCOL seen without VersionRequest for %.1fs -> toggling UDC (attempt %d/2)",
                watchdog_secs,
                rebind_attempts,
            )
            session.udc_rebind_cb("cold-boot AOA watchdog")
            continue

        if not rlist:
            continue
        try:
            data = os.read(ep0_fd, 12 * 8)
        except OSError as e:
            if e.errno in (errno.EAGAIN, errno.EINTR):
                continue
            log.warning("ep0 read error: %s", e)
            time.sleep(0.2)
            continue

        for off in range(0, len(data) - 11, 12):
            bReqType, bReq, wVal, wIdx, wLen, ev_type = struct.unpack_from(
                "<BBHHHB", data, off
            )
            if ev_type == FFS_EVENT_ENABLE:
                log.info("USB gadget ENABLED (host connected)")
                session.got_version_req = False
                session.reset_state()
            elif ev_type == FFS_EVENT_DISABLE:
                log.info("USB gadget DISABLED (host disconnected)")
                session.got_version_req = False
                aoa_probe_ts = None
                session.reset_state()
            elif ev_type == FFS_EVENT_SETUP:
                log.info(
                    "USB ep0 SETUP: reqType=0x%02x req=%d val=%d idx=%d len=%d",
                    bReqType,
                    bReq,
                    wVal,
                    wIdx,
                    wLen,
                )
                try:
                    if bReq == AOA_GET_PROTOCOL:
                        if not session.got_version_req:
                            aoa_probe_ts = time.monotonic()
                        os.write(ep0_fd, struct.pack("<H", 2))
                    elif bReq == AOA_SEND_STRING and wLen > 0:
                        s = os.read(ep0_fd, wLen)
                        log.info("AOA string[%d] = %r", wIdx, s.rstrip(b"\x00"))
                    elif bReq == AOA_START:
                        os.read(ep0_fd, 0)
                    elif bReqType & 0x80:
                        os.write(ep0_fd, b"\x00" * wLen)
                    else:
                        os.read(ep0_fd, wLen)
                except OSError as e:
                    log.debug("ep0 setup response error: %s", e)


def _create_phone_bridge_from_env() -> AAPhoneBridge | None:
    if os.environ.get("AA_PHONE_BRIDGE_ENABLE", "1") == "0":
        return None
    dhu_cert = (
        Path(os.environ["AA_DHU_TLS_CERT"])
        if os.environ.get("AA_DHU_TLS_CERT")
        else None
    )
    dhu_key = (
        Path(os.environ["AA_DHU_TLS_KEY"]) if os.environ.get("AA_DHU_TLS_KEY") else None
    )
    ap_cfg = WirelessAPConfig(
        ip_address=os.environ.get("AA_PHONE_AP_IP", "10.43.0.1"),
        tcp_port=int(os.environ.get("AA_PHONE_TCP_PORT", "5288")),
        ssid=os.environ.get("AA_PHONE_AP_SSID", "nixpilot-orin-aa"),
        psk_file=os.environ.get(
            "AA_PHONE_AP_PSK_FILE", "/var/lib/nixpilot-aa/wireless-ap-psk"
        ),
        ap_interface=os.environ.get("AA_PHONE_AP_IFACE", "aa-ap0"),
    )
    profile = PhoneHeadUnitProfile()
    return AAPhoneBridge(
        profile=profile,
        ap_cfg=ap_cfg,
        dhu_cert=dhu_cert,
        dhu_key=dhu_key,
        enable_wireless=os.environ.get("AA_PHONE_WIRELESS", "1") != "0",
        enable_usb_host=os.environ.get("AA_PHONE_USB_HOST", "1") != "0",
    )


def _create_carplay_bridge_from_env() -> CarPlayBridge | None:
    if os.environ.get("AA_CARPLAY_ENABLE", "1") == "0":
        return None
    cfg = CarPlayConfig(
        width=int(os.environ.get("AA_CARPLAY_WIDTH", "994")),
        height=int(os.environ.get("AA_CARPLAY_HEIGHT", "1080")),
        fps=int(os.environ.get("AA_CARPLAY_FPS", "30")),
        dpi=int(os.environ.get("AA_CARPLAY_DPI", "160")),
        wifi_5g=os.environ.get("AA_CARPLAY_WIFI_5G", "1") != "0",
        box_name=os.environ.get("AA_CARPLAY_NAME", "nixpilot-carplay"),
    )
    return CarPlayBridge(cfg=cfg, enable_usb_watcher=True)


def main() -> int:
    ffs_dir = Path(os.environ.get("AA_FFS_DIR", "/dev/ffs-aa"))
    udc_file = Path("/run/nixpilot-aa/udc")
    udc_bind_file = Path("/run/nixpilot-aa/udc_bind_path")
    state_dir = Path("/var/lib/nixpilot-aa")
    wayland_dir = os.environ.get("AA_WAYLAND_DIR", "/run/nixpilot-aa/wayland")

    cert, key = ensure_tls_cert(state_dir)
    touch = TouchDispatcher(wayland_dir)

    ep0_path = ffs_dir / "ep0"
    log.info("Opening FunctionFS ep0 at %s", ep0_path)
    ep0 = os.open(str(ep0_path), os.O_RDWR)
    os.write(ep0, build_ffs_descriptors())
    os.write(ep0, build_ffs_strings())

    udc_name = ""
    udc_bind_path: Path | None = None
    if udc_file.exists() and udc_bind_file.exists():
        udc_name = udc_file.read_text().strip()
        udc_bind_path = Path(udc_bind_file.read_text().strip())
        if udc_name:
            log.info("Binding UDC %s -> %s", udc_name, udc_bind_path)
            try:
                udc_bind_path.write_text(udc_name + "\n")
            except OSError as e:
                if e.errno != errno.EBUSY:
                    raise

    ep1 = os.open(str(ffs_dir / "ep1"), os.O_WRONLY)
    ep2 = os.open(str(ffs_dir / "ep2"), os.O_RDONLY)
    log.info(
        "FunctionFS ep0/ep1/ep2 open; waiting for Android Auto head unit (AAP 1.7)"
    )

    session = AASession(ep1, ep2, cert, key, touch, wayland_runtime_dir=wayland_dir)

    phone_bridge = _create_phone_bridge_from_env()
    if phone_bridge is not None:
        session.attach_phone_bridge(phone_bridge)
        phone_bridge.start()

    carplay_bridge = _create_carplay_bridge_from_env()
    if carplay_bridge is not None:
        session.attach_carplay_bridge(carplay_bridge)
        carplay_bridge.start()

    def _rebind_udc(reason: str) -> None:
        if not udc_name or udc_bind_path is None:
            return
        log.info("Rebinding UDC %s (%s)", udc_name, reason)
        try:
            udc_bind_path.write_text("\n")
        except OSError as e:
            log.warning("UDC unbind failed: %s", e)
        time.sleep(0.6)
        try:
            udc_bind_path.write_text(udc_name + "\n")
        except OSError as e:
            if e.errno != errno.EBUSY:
                log.warning("UDC rebind failed: %s", e)

    session.udc_rebind_cb = _rebind_udc
    threading.Thread(target=run_ep0_loop, args=(ep0, session), daemon=True).start()
    threading.Thread(target=run_control_server, args=(session,), daemon=True).start()

    def _handle_sig(_signum, _frame):
        # Signal handlers must be async-signal-safe: only set stop_event; cleanup runs below.
        session.stop_event.set()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    try:
        while not session.stop_event.is_set():
            rlist, _, _ = select.select([ep2], [], [], 1.0)
            if not rlist:
                continue
            try:
                buf = os.read(ep2, 65536)
            except OSError as e:
                if e.errno in (errno.ESHUTDOWN, errno.EAGAIN, errno.EINTR):
                    time.sleep(0.2)
                    continue
                raise
            if not buf:
                continue
            try:
                session.feed_usb_frame(buf)
            except Exception:
                log.exception("Error handling AAP USB frame (len=%d)", len(buf))
    finally:
        session.stop_event.set()
        if phone_bridge is not None:
            phone_bridge.stop()
        if carplay_bridge is not None:
            carplay_bridge.stop()
        session.stop_video()
        session.stop_media_audio()
        touch.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
