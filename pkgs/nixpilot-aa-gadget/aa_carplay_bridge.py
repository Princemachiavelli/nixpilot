"""CarPlay USB Dongle Bridge (CarlinKit CPC200-CCPA / CPC200-CCPM Autobox protocol).

Speaks the CarlinKit Autobox USB bulk protocol (VID 0x1314, PID 0x1520/0x1521, 16-byte
0x55AA55AA framing) over Linux usbdevfs so an iPhone connected wirelessly or wired to a
CPC200-CCPA/CCPM adapter projects full Apple CarPlay into BOTH:
  - Sway AA/CP tab & Split view (openpilot HUD + Apple Maps/CarPlay), AND
  - Zero-reencode Native Passthrough straight to the Subaru Starlink head unit.

Handles raw Annex-B H.264 video (0x06), media/navigation/Siri PCM audio (0x07),
car microphone forwarding for Siri & calls (0x07), single-touch (0x05) & multi-touch
pinch-to-zoom (0x17), steering-wheel keys & Siri trigger (0x08), headlight night-mode
sync (0x08), and 60fps/5GHz/portrait configuration (0x01 / 0x19 / 0x99).
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import glob
import json
import logging
import os
import select
import socket
import struct
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import aap_proto as aap

log = logging.getLogger("nixpilot-carplay")

# --- CarlinKit CPC200-CCPA / CPC200-CCPM USB IDs ---
CARLINKIT_VID = "1314"
CARLINKIT_PIDS = ("1520", "1521")

# --- Autobox framing constants (little-endian 16-byte header) ---
AUTOBOX_MAGIC = 0x55AA55AA
AUTOBOX_HDR_STRUCT = struct.Struct("<IIII")

# Message types
MSG_OPEN = 0x01
MSG_PLUGGED = 0x02
MSG_PHASE = 0x03
MSG_UNPLUGGED = 0x04
MSG_TOUCH = 0x05
MSG_VIDEO_DATA = 0x06
MSG_AUDIO_DATA = 0x07
MSG_COMMAND = 0x08
MSG_LOGO_TYPE = 0x09
MSG_DISCONNECT_PHONE = 0x0F
MSG_CLOSE_DONGLE = 0x15
MSG_MULTI_TOUCH = 0x17
MSG_HI_CAR_LINK = 0x18
MSG_BOX_SETTINGS = 0x19
MSG_PEER_BT_ADDR = 0x24
MSG_SEND_FILE = 0x99
MSG_HEARTBEAT = 0xAA
MSG_SW_VERSION = 0xCC

# Phone types in MSG_PLUGGED
PHONE_TYPE_ANDROID_MIRROR = 1
PHONE_TYPE_CARPLAY = 3
PHONE_TYPE_IPHONE_MIRROR = 4
PHONE_TYPE_ANDROID_AUTO = 5

PHONE_TYPE_NAMES = {
    1: "AndroidMirror",
    3: "CarPlay",
    4: "iPhoneMirror",
    5: "AndroidAuto",
}

# Command IDs in MSG_COMMAND (0x08)
CMD_START_RECORD_AUDIO = 1
CMD_STOP_RECORD_AUDIO = 2
CMD_SIRI = 5
CMD_CAR_MIC = 7
CMD_BOX_MIC = 8
CMD_REQUEST_KEYFRAME = 12
CMD_MIC_ENABLE = 15
CMD_NIGHT_MODE_ON = 16
CMD_NIGHT_MODE_OFF = 17
CMD_AUDIO_TRANSFER_ON = 22
CMD_AUDIO_TRANSFER_OFF = 23
CMD_WIFI_24G = 24
CMD_WIFI_5G = 25
CMD_KNOB_LEFT = 100
CMD_KNOB_RIGHT = 101
CMD_SELECT_DOWN = 104
CMD_SELECT_UP = 105
CMD_BACK = 106
CMD_HOME = 200
CMD_PLAY = 201
CMD_PAUSE = 202
CMD_PLAY_PAUSE = 203
CMD_NEXT = 204
CMD_PREV = 205
CMD_WIFI_ENABLE = 1000
CMD_AUTO_CONNECT_ENABLE = 1001
CMD_WIFI_CONNECT = 1002

# Single-touch actions in MSG_TOUCH (0x05)
CP_TOUCH_DOWN = 14
CP_TOUCH_MOVE = 15
CP_TOUCH_UP = 16

# Multi-touch actions in MSG_MULTI_TOUCH (0x17)
CP_MTOUCH_UP = 0
CP_MTOUCH_DOWN = 1
CP_MTOUCH_MOVE = 2

# Audio sub-commands (1-byte payload after 12-byte audio header)
AUDIO_CMD_OUTPUT_START = 1
AUDIO_CMD_OUTPUT_STOP = 2
AUDIO_CMD_INPUT_CONFIG = 3
AUDIO_CMD_PHONECALL_START = 4
AUDIO_CMD_PHONECALL_STOP = 5
AUDIO_CMD_NAVI_START = 6
AUDIO_CMD_NAVI_STOP = 7
AUDIO_CMD_SIRI_START = 8
AUDIO_CMD_SIRI_STOP = 9
AUDIO_CMD_MEDIA_START = 10
AUDIO_CMD_MEDIA_STOP = 11

# Linux usbdevfs ioctls (64-bit ABI)
USBDEVFS_BULK = 0xC0185502
USBDEVFS_CLAIMINTERFACE = 0x8004550F
USBDEVFS_RELEASEINTERFACE = 0x80045510


class _UsbBulkTransfer(ctypes.Structure):
    _fields_ = [
        ("ep", ctypes.c_uint32),
        ("len", ctypes.c_uint32),
        ("timeout", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    ]


def pack_autobox_msg(msg_type: int, payload: bytes = b"") -> bytes:
    """Pack one Autobox USB frame with 16-byte 0x55AA55AA header."""
    type_check = (~msg_type) & 0xFFFFFFFF
    return (
        AUTOBOX_HDR_STRUCT.pack(AUTOBOX_MAGIC, len(payload), msg_type, type_check)
        + payload
    )


def unpack_autobox_header(hdr: bytes) -> tuple[int, int] | None:
    """Validate 16-byte Autobox header -> (msg_type, payload_len) or None."""
    if len(hdr) != 16:
        return None
    magic, length, msg_type, check = AUTOBOX_HDR_STRUCT.unpack(hdr)
    if magic != AUTOBOX_MAGIC or ((~msg_type) & 0xFFFFFFFF) != check:
        return None
    return msg_type, length


def build_open_payload(
    width: int,
    height: int,
    fps: int = 30,
    video_format: int = 5,
    packet_max: int = 49152,
    ibox_version: int = 2,
    phone_work_mode: int = 2,
) -> bytes:
    return struct.pack(
        "<IIIIIII",
        width,
        height,
        fps,
        video_format,
        packet_max,
        ibox_version,
        phone_work_mode,
    )


def build_send_file_payload(remote_path: str, content: bytes) -> bytes:
    path_bytes = remote_path.encode("utf-8") + b"\x00"
    return (
        struct.pack("<I", len(path_bytes))
        + path_bytes
        + struct.pack("<I", len(content))
        + content
    )


def build_touch_payload(action: int, nx: float, ny: float) -> bytes:
    """Build single-touch MSG_TOUCH (0x05) payload with coordinates scaled to [0..10000]."""
    x = max(0, min(10000, round(nx * 10000.0)))
    y = max(0, min(10000, round(ny * 10000.0)))
    return struct.pack("<IIII", action, x, y, 0)


def build_multitouch_payload(points: list[tuple[float, float, int, int]]) -> bytes:
    """Build MSG_MULTI_TOUCH (0x17) payload: list of (nx, ny, cp_action, pointer_id)."""
    out = bytearray()
    for nx, ny, act, pid in points:
        out.extend(
            struct.pack(
                "<ffII",
                max(0.0, min(1.0, float(nx))),
                max(0.0, min(1.0, float(ny))),
                int(act),
                int(pid),
            )
        )
    return bytes(out)


def extract_sps_pps(annexb: bytes) -> bytes:
    """Extract concatenated SPS (7) + PPS (8) NALUs from an Annex-B buffer if present."""
    parts = bytearray()
    pos = 0
    n = len(annexb)
    while pos < n:
        idx = annexb.find(b"\x00\x00\x01", pos)
        if idx < 0:
            break
        sc_start = idx - 1 if (idx > pos and annexb[idx - 1] == 0) else idx
        nal_start = idx + 3
        nxt = annexb.find(b"\x00\x00\x01", nal_start)
        if nxt < 0:
            nal_end = n
        else:
            nal_end = nxt - 1 if (nxt > nal_start and annexb[nxt - 1] == 0) else nxt
        if nal_start < nal_end:
            nal_type = annexb[nal_start] & 0x1F
            if nal_type in (7, 8):
                parts.extend(b"\x00\x00\x00\x01")
                parts.extend(annexb[nal_start:nal_end])
        pos = nal_end if nal_end > sc_start else nal_start
    return bytes(parts)


@dataclass
class CarPlayConfig:
    width: int = 994
    height: int = 1080
    fps: int = 30
    dpi: int = 160
    wifi_5g: bool = True
    box_name: str = "nixpilot-carplay"
    hand_drive_left: bool = True
    media_delay_ms: int = 300
    use_car_mic: bool = True


class _CarPlayTransport:
    name: str = "unknown"

    def read_exact(self, n: int, timeout: float = 1.0) -> bytes | None:
        raise NotImplementedError

    def write_all(self, data: bytes) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class SocketCarPlayTransport(_CarPlayTransport):
    """Stream socket transport (used for loopback E2E testing & network/LIVI forwarding)."""

    def __init__(self, sock: socket.socket, name: str = "socket") -> None:
        self.sock = sock
        self.name = name
        self._closed = False

    def read_exact(self, n: int, timeout: float = 1.0) -> bytes | None:
        buf = bytearray()
        deadline = time.monotonic() + timeout
        while len(buf) < n:
            rem = deadline - time.monotonic()
            if rem <= 0:
                if not buf:
                    return None
                raise TimeoutError(
                    f"CarPlay socket partial-read stall ({len(buf)}/{n} bytes)"
                )
            rlist, _, _ = select.select([self.sock], [], [], min(rem, 0.5))
            if not rlist:
                if not buf and time.monotonic() >= deadline:
                    return None
                continue
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise EOFError("CarPlay transport EOF")
            buf.extend(chunk)
        return bytes(buf)

    def write_all(self, data: bytes) -> None:
        self.sock.sendall(data)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self.sock.close()
            except OSError:
                pass


class UsbCarPlayTransport(_CarPlayTransport):
    """Linux usbdevfs bulk IN/OUT transport for CarlinKit CPC200-CCPA/CCPM dongles."""

    def __init__(self, fd: int, iface: int, ep_in: int, ep_out: int, desc: str) -> None:
        self.fd = fd
        self.iface = iface
        self.ep_in = ep_in
        self.ep_out = ep_out
        self.name = f"usb-carplay:{desc}"
        self._buf = bytearray()
        self._closed = False

    def _read_chunk(self, timeout_ms: int) -> bytes | None:
        buf = ctypes.create_string_buffer(65536)
        bulk = _UsbBulkTransfer(
            ep=self.ep_in,
            len=65536,
            timeout=max(100, timeout_ms),
            data=ctypes.addressof(buf),
        )
        try:
            got = fcntl.ioctl(self.fd, USBDEVFS_BULK, bulk)
            return buf.raw[:got]
        except OSError as e:
            if e.errno in (errno.ETIMEDOUT, errno.EAGAIN, errno.EINTR):
                return None
            raise EOFError(f"CarPlay USB read error: {e}") from e

    def read_exact(self, n: int, timeout: float = 1.0) -> bytes | None:
        deadline = time.monotonic() + timeout
        while len(self._buf) < n:
            rem = deadline - time.monotonic()
            if rem <= 0:
                if not self._buf:
                    return None
                raise TimeoutError(
                    f"CarPlay USB partial-read stall ({len(self._buf)}/{n} bytes)"
                )
            chunk = self._read_chunk(int(min(rem, 0.5) * 1000))
            if chunk:
                self._buf.extend(chunk)
            elif not self._buf and time.monotonic() >= deadline:
                return None
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def write_all(self, data: bytes) -> None:
        # Split into <= 16 KiB bulk writes for reliable USB 2.0 transfers
        off = 0
        while off < len(data):
            chunk = data[off : off + 16384]
            buf = ctypes.create_string_buffer(chunk, len(chunk))
            bulk = _UsbBulkTransfer(
                ep=self.ep_out,
                len=len(chunk),
                timeout=3000,
                data=ctypes.addressof(buf),
            )
            sent = fcntl.ioctl(self.fd, USBDEVFS_BULK, bulk)
            if sent != len(chunk):
                raise EOFError(f"CarPlay USB short write {sent}/{len(chunk)}")
            off += sent

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                fcntl.ioctl(
                    self.fd, USBDEVFS_RELEASEINTERFACE, ctypes.c_uint32(self.iface)
                )
            except OSError:
                pass
            try:
                os.close(self.fd)
            except OSError:
                pass


class CarPlaySession:
    """Active session with a CarlinKit CPC200-CCPA/CCPM CarPlay dongle."""

    def __init__(
        self,
        transport: _CarPlayTransport,
        cfg: CarPlayConfig,
        on_video_config: Callable[[bytes], None] | None = None,
        on_video_frame: Callable[[int, bytes], None] | None = None,
        on_audio_pcm: Callable[[str, int, bytes], None] | None = None,
        on_audio_focus_req: Callable[[int], int] | None = None,
        on_mic_open: Callable[[bool], None] | None = None,
        on_phone_state_change: Callable[[bool], None] | None = None,
    ) -> None:
        self.transport = transport
        self.cfg = cfg
        self.on_video_config = on_video_config
        self.on_video_frame = on_video_frame
        self.on_audio_pcm = on_audio_pcm
        self.on_audio_focus_req = on_audio_focus_req
        self.on_mic_open = on_mic_open
        self.on_phone_state_change = on_phone_state_change

        self.stop_event = threading.Event()
        self.write_lock = threading.Lock()
        self.dongle_ready = False
        self.phone_connected = False
        self.phone_type = 0
        self.sw_version = ""
        self.video_width = cfg.width
        self.video_height = cfg.height
        self.video_frames_rx = 0
        self.last_sps_pps = b""
        self.mic_open = False
        self.night_mode = False

    def send_msg(self, msg_type: int, payload: bytes = b"") -> None:
        if self.stop_event.is_set():
            return
        pkt = pack_autobox_msg(msg_type, payload)
        with self.write_lock:
            self.transport.write_all(pkt)

    def send_command(self, cmd_id: int) -> None:
        self.send_msg(MSG_COMMAND, struct.pack("<I", cmd_id))

    def send_file(self, remote_path: str, content: bytes) -> None:
        self.send_msg(MSG_SEND_FILE, build_send_file_payload(remote_path, content))

    def initialize_dongle(self) -> None:
        """Send CPC200-CCPA/CCPM startup sequence (DPI, box name, 5GHz Wi-Fi, Open, BoxSettings)."""
        log.info(
            "Initializing CarPlay dongle (%s) for %dx%d@%dfps (%s)",
            self.transport.name,
            self.cfg.width,
            self.cfg.height,
            self.cfg.fps,
            "5GHz" if self.cfg.wifi_5g else "2.4GHz",
        )
        self.send_file("/tmp/screen_dpi", struct.pack("<I", self.cfg.dpi))
        self.send_file(
            "/tmp/hand_drive_mode",
            struct.pack("<I", 0 if self.cfg.hand_drive_left else 1),
        )
        self.send_file(
            "/tmp/night_mode", struct.pack("<I", 1 if self.night_mode else 0)
        )
        self.send_file("/etc/box_name", self.cfg.box_name.encode("utf-8"))
        self.send_msg(
            MSG_OPEN,
            build_open_payload(
                width=self.cfg.width,
                height=self.cfg.height,
                fps=self.cfg.fps,
            ),
        )
        box_settings = {
            "mediaDelay": self.cfg.media_delay_ms,
            "syncTime": int(time.time()),
            "androidAutoSizeW": self.cfg.width,
            "androidAutoSizeH": self.cfg.height,
            "wifiName": self.cfg.box_name,
            "btName": self.cfg.box_name,
        }
        self.send_msg(MSG_BOX_SETTINGS, json.dumps(box_settings).encode("utf-8"))
        self.send_command(CMD_WIFI_5G if self.cfg.wifi_5g else CMD_WIFI_24G)
        self.send_command(CMD_CAR_MIC if self.cfg.use_car_mic else CMD_BOX_MIC)
        self.send_command(CMD_AUDIO_TRANSFER_OFF)
        self.send_command(CMD_WIFI_ENABLE)
        self.send_command(CMD_AUTO_CONNECT_ENABLE)
        self.dongle_ready = True

    def run(self) -> None:
        """Blocking read + heartbeat loop for this CarPlay dongle session."""
        try:
            self.initialize_dongle()
            next_hb = time.monotonic() + 2.0
            while not self.stop_event.is_set():
                now = time.monotonic()
                if now >= next_hb:
                    next_hb = now + 2.0
                    self.send_msg(MSG_HEARTBEAT)

                hdr = self.transport.read_exact(16, timeout=0.5)
                if hdr is None:
                    continue
                parsed = unpack_autobox_header(hdr)
                if parsed is None:
                    log.debug("Autobox header resync (got %s)", hdr.hex())
                    continue
                msg_type, plen = parsed
                if plen > 4 * 1024 * 1024:
                    log.warning("Ignoring oversized Autobox payload (%d bytes)", plen)
                    continue
                payload = (
                    self.transport.read_exact(plen, timeout=3.0) if plen > 0 else b""
                )
                if payload is None:
                    break
                self.handle_packet(msg_type, payload)
        except (EOFError, OSError) as e:
            if not self.stop_event.is_set():
                log.info("CarPlay dongle disconnected (%s): %s", self.transport.name, e)
        finally:
            was_connected = self.phone_connected
            self.phone_connected = False
            self.dongle_ready = False
            self.close()
            if was_connected and self.on_phone_state_change is not None:
                self.on_phone_state_change(False)

    def handle_packet(self, msg_type: int, payload: bytes) -> None:
        if msg_type == MSG_VIDEO_DATA and len(payload) > 20:
            w, h, _flags, _vlen, _unk = struct.unpack_from("<IIIII", payload, 0)
            nal = payload[20:]
            if w > 0 and h > 0:
                self.video_width = w
                self.video_height = h
            if not self.phone_connected:
                self.phone_connected = True
                if self.phone_type == 0:
                    self.phone_type = PHONE_TYPE_CARPLAY
                if self.on_phone_state_change is not None:
                    self.on_phone_state_change(True)
            sps_pps = extract_sps_pps(nal)
            if sps_pps:
                self.last_sps_pps = sps_pps
                if self.on_video_config is not None:
                    self.on_video_config(sps_pps)
            self.video_frames_rx += 1
            ts_us = int(time.monotonic() * 1_000_000)
            if self.on_video_frame is not None:
                self.on_video_frame(ts_us, nal)
        elif msg_type == MSG_AUDIO_DATA and len(payload) >= 12:
            decode_type, _vol, audio_type = struct.unpack_from("<IfI", payload, 0)
            body = payload[12:]
            if len(body) == 1:
                self._handle_audio_cmd(body[0])
            elif body and self.on_audio_pcm is not None:
                stream = (
                    "speech"
                    if (audio_type in (2, 3) or decode_type in (3, 5, 6))
                    else "media"
                )
                ts_us = int(time.monotonic() * 1_000_000)
                self.on_audio_pcm(stream, ts_us, body)
        elif msg_type == MSG_PLUGGED and len(payload) >= 4:
            self.phone_type = struct.unpack_from("<I", payload, 0)[0]
            self.phone_connected = True
            log.info(
                "CarPlay dongle phone connected: type=%s (%d)",
                PHONE_TYPE_NAMES.get(self.phone_type, "unknown"),
                self.phone_type,
            )
            self.send_command(CMD_REQUEST_KEYFRAME)
            if self.on_phone_state_change is not None:
                self.on_phone_state_change(True)
        elif msg_type == MSG_UNPLUGGED:
            log.info("CarPlay dongle phone unplugged")
            was = self.phone_connected
            self.phone_connected = False
            self.phone_type = 0
            if was and self.on_phone_state_change is not None:
                self.on_phone_state_change(False)
        elif msg_type == MSG_SW_VERSION:
            self.sw_version = payload.rstrip(b"\x00").decode("utf-8", "replace")
            log.info("CarPlay dongle firmware version: %s", self.sw_version)
        elif msg_type == MSG_COMMAND and len(payload) >= 4:
            cmd = struct.unpack_from("<I", payload, 0)[0]
            if cmd == CMD_START_RECORD_AUDIO:
                self.mic_open = True
                if self.on_mic_open is not None:
                    self.on_mic_open(True)
            elif cmd == CMD_STOP_RECORD_AUDIO:
                self.mic_open = False
                if self.on_mic_open is not None:
                    self.on_mic_open(False)

    def _handle_audio_cmd(self, cmd: int) -> None:
        if cmd in (AUDIO_CMD_MEDIA_START, AUDIO_CMD_OUTPUT_START):
            if self.on_audio_focus_req is not None:
                self.on_audio_focus_req(aap.AUDIO_FOCUS_GAIN)
        elif cmd in (
            AUDIO_CMD_NAVI_START,
            AUDIO_CMD_SIRI_START,
            AUDIO_CMD_PHONECALL_START,
        ):
            if self.on_audio_focus_req is not None:
                self.on_audio_focus_req(aap.AUDIO_FOCUS_GAIN_TRANSIENT_MAY_DUCK)
            if cmd in (AUDIO_CMD_SIRI_START, AUDIO_CMD_PHONECALL_START):
                self.mic_open = True
                if self.on_mic_open is not None:
                    self.on_mic_open(True)
        elif cmd in (
            AUDIO_CMD_MEDIA_STOP,
            AUDIO_CMD_OUTPUT_STOP,
            AUDIO_CMD_NAVI_STOP,
            AUDIO_CMD_SIRI_STOP,
            AUDIO_CMD_PHONECALL_STOP,
        ):
            if cmd in (AUDIO_CMD_SIRI_STOP, AUDIO_CMD_PHONECALL_STOP):
                self.mic_open = False
                if self.on_mic_open is not None:
                    self.on_mic_open(False)
            if self.on_audio_focus_req is not None:
                self.on_audio_focus_req(aap.AUDIO_FOCUS_RELEASE)

    # --- Head-Unit -> CarPlay Dongle actions ---
    def request_keyframe(self) -> None:
        self.send_command(CMD_REQUEST_KEYFRAME)

    def set_night_mode(self, enabled: bool) -> None:
        if enabled == self.night_mode:
            return
        self.night_mode = enabled
        self.send_command(CMD_NIGHT_MODE_ON if enabled else CMD_NIGHT_MODE_OFF)

    def send_touch_normalized(
        self, points: list[tuple[float, float, int, int]]
    ) -> None:
        """Send normalized [0..1] touch event(s); uses 0x17 multi-touch when >1 pointer."""
        if not self.dongle_ready or not points:
            return
        if len(points) == 1:
            nx, ny, aap_act, _pid = points[0]
            cp_act = {
                aap.TOUCH_ACTION_DOWN: CP_TOUCH_DOWN,
                aap.TOUCH_ACTION_UP: CP_TOUCH_UP,
                aap.TOUCH_ACTION_MOVED: CP_TOUCH_MOVE,
            }.get(aap_act, CP_TOUCH_MOVE)
            self.send_msg(MSG_TOUCH, build_touch_payload(cp_act, nx, ny))
            return
        mapped = []
        for nx, ny, aap_act, pid in points:
            cp_mact = {
                aap.TOUCH_ACTION_DOWN: CP_MTOUCH_DOWN,
                aap.TOUCH_ACTION_POINTER_DOWN: CP_MTOUCH_DOWN,
                aap.TOUCH_ACTION_UP: CP_MTOUCH_UP,
                aap.TOUCH_ACTION_POINTER_UP: CP_MTOUCH_UP,
            }.get(aap_act, CP_MTOUCH_MOVE)
            mapped.append((nx, ny, cp_mact, pid))
        self.send_msg(MSG_MULTI_TOUCH, build_multitouch_payload(mapped))

    def send_key(self, keycode: int, down: bool) -> None:
        if not (self.dongle_ready and down):
            return
        cmd = {
            aap.KEYCODE_SEARCH: CMD_SIRI,
            aap.KEYCODE_MEDIA_NEXT: CMD_NEXT,
            aap.KEYCODE_MEDIA_PREVIOUS: CMD_PREV,
            aap.KEYCODE_MEDIA_PLAY: CMD_PLAY,
            aap.KEYCODE_MEDIA_PAUSE: CMD_PAUSE,
            aap.KEYCODE_MEDIA_PLAY_PAUSE: CMD_PLAY_PAUSE,
            aap.KEYCODE_BACK: CMD_BACK,
            aap.KEYCODE_HOME: CMD_HOME,
        }.get(keycode)
        if cmd is not None:
            self.send_command(cmd)

    def send_mic_pcm(self, pcm: bytes) -> None:
        if not (self.dongle_ready and self.mic_open and pcm):
            return
        hdr = struct.pack("<IfI", 5, 0.0, 3)  # decodeType=5 (16kHz mono), audioType=3
        self.send_msg(MSG_AUDIO_DATA, hdr + pcm)

    def close(self) -> None:
        self.stop_event.set()
        self.transport.close()


def _find_carlinkit_bulk_endpoints(devdir: str) -> tuple[int, int, int] | None:
    base = Path(devdir).name
    for ifdir in sorted(glob.glob(f"{devdir}/{base}:*")):
        ep_in = ep_out = -1
        for epdir in sorted(glob.glob(f"{ifdir}/ep_*")):
            try:
                if (Path(epdir) / "type").read_text().strip().lower() != "bulk":
                    continue
                addr = int((Path(epdir) / "bEndpointAddress").read_text().strip(), 16)
                if addr & 0x80:
                    ep_in = addr
                else:
                    ep_out = addr
            except OSError:
                continue
        if ep_in >= 0 and ep_out >= 0:
            try:
                iface = int((Path(ifdir) / "bInterfaceNumber").read_text().strip(), 16)
            except OSError:
                iface = 0
            return iface, ep_in, ep_out
    return None


class CarPlayBridge:
    """Auto-discovers CarlinKit CPC200-CCPA/CCPM USB-A dongles and bridges CarPlay streams."""

    def __init__(
        self,
        cfg: CarPlayConfig | None = None,
        enable_usb_watcher: bool = True,
        on_video_config: Callable[[bytes], None] | None = None,
        on_video_frame: Callable[[int, bytes], None] | None = None,
        on_audio_pcm: Callable[[str, int, bytes], None] | None = None,
        on_audio_focus_req: Callable[[int], int] | None = None,
        on_mic_open: Callable[[bool], None] | None = None,
        on_phone_state_change: Callable[[bool], None] | None = None,
    ) -> None:
        self.cfg = cfg or CarPlayConfig()
        self.enable_usb_watcher = enable_usb_watcher
        self.on_video_config = on_video_config
        self.on_video_frame = on_video_frame
        self.on_audio_pcm = on_audio_pcm
        self.on_audio_focus_req = on_audio_focus_req
        self.on_mic_open = on_mic_open
        self.on_phone_state_change = on_phone_state_change

        self.stop_event = threading.Event()
        self.session_lock = threading.Lock()
        self.active_session: CarPlaySession | None = None

    def start(self) -> None:
        if self.enable_usb_watcher:
            threading.Thread(target=self._run_usb_watcher, daemon=True).start()

    def stop(self) -> None:
        self.stop_event.set()
        with self.session_lock:
            if self.active_session is not None:
                self.active_session.close()
                self.active_session = None

    @property
    def connected(self) -> bool:
        with self.session_lock:
            return (
                self.active_session is not None and self.active_session.phone_connected
            )

    def update_dimensions(self, width: int, height: int) -> None:
        if width > 0 and height > 0:
            self.cfg.width = width & ~1
            self.cfg.height = height & ~1

    def get_status(self) -> dict[str, object]:
        with self.session_lock:
            s = self.active_session
            return {
                "dongle_attached": bool(s is not None and s.dongle_ready),
                "connected": bool(s is not None and s.phone_connected),
                "transport": s.transport.name if s is not None else None,
                "phone_type": (
                    PHONE_TYPE_NAMES.get(s.phone_type, str(s.phone_type))
                    if (s is not None and s.phone_connected)
                    else None
                ),
                "sw_version": s.sw_version if s is not None else None,
                "video_width": s.video_width if s is not None else self.cfg.width,
                "video_height": s.video_height if s is not None else self.cfg.height,
                "video_frames_rx": s.video_frames_rx if s is not None else 0,
                "mic_open": s.mic_open if s is not None else False,
            }

    def attach_transport(self, transport: _CarPlayTransport) -> CarPlaySession:
        with self.session_lock:
            if self.active_session is not None:
                self.active_session.close()
            session = CarPlaySession(
                transport=transport,
                cfg=self.cfg,
                on_video_config=self.on_video_config,
                on_video_frame=self.on_video_frame,
                on_audio_pcm=self.on_audio_pcm,
                on_audio_focus_req=self.on_audio_focus_req,
                on_mic_open=self.on_mic_open,
                on_phone_state_change=self.on_phone_state_change,
            )
            self.active_session = session
        session.run()
        with self.session_lock:
            if self.active_session is session:
                self.active_session = None
        return session

    def disconnect_phone(self) -> None:
        with self.session_lock:
            if self.active_session is not None:
                self.active_session.send_msg(MSG_DISCONNECT_PHONE)

    def _run_usb_watcher(self) -> None:
        while not self.stop_event.is_set():
            with self.session_lock:
                has_dongle = self.active_session is not None
            if has_dongle:
                self.stop_event.wait(2.0)
                continue
            for devdir in sorted(glob.glob("/sys/bus/usb/devices/*")):
                vid_p = Path(devdir) / "idVendor"
                pid_p = Path(devdir) / "idProduct"
                if not (vid_p.exists() and pid_p.exists()):
                    continue
                try:
                    vid = vid_p.read_text().strip().lower()
                    pid = pid_p.read_text().strip().lower()
                    if vid != CARLINKIT_VID or pid not in CARLINKIT_PIDS:
                        continue
                    busnum = int((Path(devdir) / "busnum").read_text().strip())
                    devnum = int((Path(devdir) / "devnum").read_text().strip())
                except OSError:
                    continue
                eps = _find_carlinkit_bulk_endpoints(devdir)
                if eps is None:
                    continue
                iface, ep_in, ep_out = eps
                devnode = f"/dev/bus/usb/{busnum:03d}/{devnum:03d}"
                fd: int | None = None
                try:
                    fd = os.open(devnode, os.O_RDWR)
                    fcntl.ioctl(fd, USBDEVFS_CLAIMINTERFACE, ctypes.c_uint32(iface))
                except OSError as e:
                    if fd is not None:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                    log.debug("Could not claim CarPlay dongle %s: %s", devnode, e)
                    continue
                log.info(
                    "Attached CarlinKit CarPlay dongle (%s:%s) at %s", vid, pid, devnode
                )
                transport = UsbCarPlayTransport(fd, iface, ep_in, ep_out, devnode)
                self.attach_transport(transport)
                break
            self.stop_event.wait(2.0)
