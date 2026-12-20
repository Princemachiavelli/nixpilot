#!/usr/bin/env python3
"""Android Auto USB-Gadget (FunctionFS / AAP) sender for Jetson Orin NX.

Architecture:
  1. Writes FunctionFS v2 descriptors (1 vendor-specific interface, Bulk IN + Bulk OUT,
     with ALL_CTRL_RECIP) to /dev/ffs-aa/ep0, binds Tegra XUDC (VID 0x18D1 / PID 0x2D00),
     and runs an ep0 event thread handling USB ENABLE/DISABLE and AOA control transfers.
  2. Speaks the Android Auto Protocol (AAP) mobile-device role over ep1/ep2:
     - VersionRequest -> VersionResponse (1.6)
     - TLS 1.2 Server handshake over SSL_HANDSHAKE (0x0003) using MemoryBIO
     - Waits for AuthComplete (0x0004) -> sends encrypted ServiceDiscoveryRequest (0x0005)
     - Parses ServiceDiscoveryResponse (0x0006) for Video Sink + Input Source channels,
       negotiated video resolution, and touchscreen dimensions
     - Opens channels with MessageType::CONTROL (0x04), performs AVChannelSetup &
       InputBinding, handles VideoFocus, and responds to PingRequest with matching encryption.
  3. Streams Annex-B H.264 Access Units from the headless `cage` Wayland desktop via
     `wf-recorder` (falling back to GStreamer `videotestsrc` if Wayland is unavailable),
     using proper AAP 16 KiB multi-frame chunking and per-frame TLS encryption.
  4. Translates incoming AAP InputEventIndication TouchEvents (PRESS / DRAG / RELEASE)
     directly into Wayland `zwlr_virtual_pointer_v1` absolute pointer events on `cage`
     (with optional `/dev/uinput` fallback).
"""

from __future__ import annotations

import errno
import fcntl
import logging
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
from pathlib import Path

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

# --- AAP framing constants (verified against f1xpl/aasdk) ---
FLAG_FIRST = 0x01
FLAG_LAST = 0x02
FLAG_BULK = FLAG_FIRST | FLAG_LAST
FLAG_CONTROL = 0x04
FLAG_ENCRYPTED = 0x08
MAX_FRAME_PAYLOAD = 16384

# Control channel (0) & channel-control message types
MSG_VERSION_REQ = 0x0001
MSG_VERSION_RESP = 0x0002
MSG_SSL_HANDSHAKE = 0x0003
MSG_AUTH_COMPLETE = 0x0004
MSG_SERVICE_DISCOVERY_REQ = 0x0005
MSG_SERVICE_DISCOVERY_RESP = 0x0006
MSG_CHANNEL_OPEN_REQ = 0x0007
MSG_CHANNEL_OPEN_RESP = 0x0008
MSG_PING_REQ = 0x000B
MSG_PING_RESP = 0x000C
MSG_NAV_FOCUS_REQ = 0x000D
MSG_NAV_FOCUS_RESP = 0x000E
MSG_SHUTDOWN_REQ = 0x000F
MSG_SHUTDOWN_RESP = 0x0010

# Media / Video channel message types
MSG_AV_MEDIA_WITH_TS = 0x0000
MSG_AV_MEDIA = 0x0001
MSG_AV_SETUP_REQ = 0x8000
MSG_AV_START_IND = 0x8001
MSG_AV_STOP_IND = 0x8002
MSG_AV_SETUP_RESP = 0x8003
MSG_AV_ACK = 0x8004
MSG_VIDEO_FOCUS_REQ = 0x8007
MSG_VIDEO_FOCUS_IND = 0x8008

# Input channel message types
MSG_INPUT_REPORT = 0x8001
MSG_INPUT_BINDING_REQ = 0x8002
MSG_INPUT_BINDING_RESP = 0x8003

# VideoResolutionEnum -> (width, height)
VIDEO_RES_MAP = {
    1: (800, 480),
    2: (1280, 720),
    3: (1920, 1080),
}


# --- Minimal Protobuf wire helpers (zero external deps) ---
def pb_varint(val: int) -> bytes:
    out = bytearray()
    val &= 0xFFFFFFFFFFFFFFFF
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def pb_field_varint(field_num: int, val: int) -> bytes:
    return pb_varint((field_num << 3) | 0) + pb_varint(val)


def pb_field_bytes(field_num: int, data: bytes) -> bytes:
    return pb_varint((field_num << 3) | 2) + pb_varint(len(data)) + data


def pb_iter_fields(data: bytes):
    """Yield (field_num, wire_type, value) from a protobuf message."""
    pos = 0
    n = len(data)
    while pos < n:
        tag, pos = _pb_read_varint(data, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            val, pos = _pb_read_varint(data, pos)
            yield field_num, wire_type, val
        elif wire_type == 2:
            length, pos = _pb_read_varint(data, pos)
            yield field_num, wire_type, data[pos : pos + length]
            pos += length
        elif wire_type == 1:
            yield field_num, wire_type, data[pos : pos + 8]
            pos += 8
        elif wire_type == 5:
            yield field_num, wire_type, data[pos : pos + 4]
            pos += 4
        else:
            break


def _pb_read_varint(data: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while pos < len(data):
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
    return result, pos


# --- Pure-Python Wayland zwlr_virtual_pointer_v1 injector ---
class WaylandVirtualPointer:
    """Injects absolute mouse/touch events directly into a wlroots compositor (cage)."""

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

    def _recompute_margin_bounds(self) -> None:
        vw, vh, wm, hm = self._video_dims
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
            self._recompute_margin_bounds()

    def set_margins(
        self, video_w: int, video_h: int, width_margin: int, height_margin: int
    ) -> None:
        self._video_dims = (video_w, video_h, width_margin, height_margin)
        self._recompute_margin_bounds()

    def map_point(self, x: int, y: int) -> tuple[int, int, int, int]:
        """Map head-unit touch coordinates (in full padded frame space) to active viewport."""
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
            # Auto-detect first wayland-* socket in runtime_dir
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
            # 1: wl_display.get_registry(new_id=2), 2: wl_display.sync(new_id=3)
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

            # Bind zwlr_virtual_pointer_manager_v1 as id=4
            bind_payload = (
                struct.pack("<I", mgr_name)
                + self._wl_str(b"zwlr_virtual_pointer_manager_v1")
                + struct.pack("<II", mgr_ver, 4)
            )
            self._send_msg(2, 0, bind_payload)
            # create_virtual_pointer(seat=0 [null], id=5)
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
                # opcode 1: motion_absolute(time, x, y, x_extent, y_extent)
                self._send_msg(
                    self.vp_id,
                    1,
                    struct.pack("<IIIII", ts_ms, cx, cy, ex, ey),
                )
                if action == 0:
                    # Commit pointer motion + wl_pointer.enter in its own frame
                    self._send_msg(self.vp_id, 4)
                    time.sleep(0.002)
                    # opcode 2: button(time, BTN_LEFT, pressed=1)
                    self._send_msg(
                        self.vp_id, 2, struct.pack("<III", ts_ms, self.BTN_LEFT, 1)
                    )
                elif action == 1:
                    # opcode 2: button(time, BTN_LEFT, released=0)
                    self._send_msg(
                        self.vp_id, 2, struct.pack("<III", ts_ms, self.BTN_LEFT, 0)
                    )
                # opcode 4: frame()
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


# --- Optional Linux /dev/uinput virtual touchscreen fallback ---
class UInputTouch:
    UI_SET_EVBIT = 0x40045564
    UI_SET_KEYBIT = 0x40045565
    UI_SET_ABSBIT = 0x40045567
    UI_DEV_CREATE = 0x5501
    UI_DEV_DESTROY = 0x5502
    UI_DEV_SETUP = 0x405C5503
    UI_ABS_SETUP = 0x401C5504

    EV_SYN = 0x00
    EV_KEY = 0x01
    EV_ABS = 0x03
    SYN_REPORT = 0x00
    BTN_TOUCH = 0x14A
    ABS_X = 0x00
    ABS_Y = 0x01

    def __init__(self, width: int = 800, height: int = 480) -> None:
        self.width = width
        self.height = height
        self.fd: int | None = None
        if not os.path.exists("/dev/uinput"):
            return
        try:
            fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
            fcntl.ioctl(fd, self.UI_SET_EVBIT, self.EV_KEY)
            fcntl.ioctl(fd, self.UI_SET_KEYBIT, self.BTN_TOUCH)
            fcntl.ioctl(fd, self.UI_SET_EVBIT, self.EV_ABS)
            fcntl.ioctl(fd, self.UI_SET_ABSBIT, self.ABS_X)
            fcntl.ioctl(fd, self.UI_SET_ABSBIT, self.ABS_Y)
            fcntl.ioctl(
                fd,
                self.UI_ABS_SETUP,
                struct.pack("<Hxxiiiiii", self.ABS_X, 0, 0, width, 0, 0, 0),
            )
            fcntl.ioctl(
                fd,
                self.UI_ABS_SETUP,
                struct.pack("<Hxxiiiiii", self.ABS_Y, 0, 0, height, 0, 0, 0),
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
            log.info("Created /dev/uinput fallback touchscreen (%dx%d)", width, height)
        except OSError as e:
            log.debug("No /dev/uinput fallback available: %s", e)

    def inject_touch(self, x: int, y: int, action: int) -> None:
        if self.fd is None:
            return
        for ev_type, code, value in [
            (self.EV_ABS, self.ABS_X, max(0, min(self.width, x))),
            (self.EV_ABS, self.ABS_Y, max(0, min(self.height, y))),
            *(
                [(self.EV_KEY, self.BTN_TOUCH, 1 if action == 0 else 0)]
                if action in (0, 1)
                else []
            ),
            (self.EV_SYN, self.SYN_REPORT, 0),
        ]:
            os.write(self.fd, struct.pack("<qqHHi", 0, 0, ev_type, code, value))

    def close(self) -> None:
        if self.fd is not None:
            try:
                fcntl.ioctl(self.fd, self.UI_DEV_DESTROY)
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None


class TouchDispatcher:
    def __init__(self, runtime_dir: str) -> None:
        self.wl = WaylandVirtualPointer(runtime_dir)
        self.uinput = UInputTouch()

    def set_extent(self, width: int, height: int) -> None:
        self.wl.set_extent(width, height)

    def set_margins(
        self, video_w: int, video_h: int, width_margin: int, height_margin: int
    ) -> None:
        self.wl.set_margins(video_w, video_h, width_margin, height_margin)

    def inject_touch(self, x: int, y: int, action: int) -> None:
        self.wl.inject_touch(x, y, action)
        self.uinput.inject_touch(x, y, action)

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


# --- AAP Session ---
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
        self.stop_event = threading.Event()
        self.tx_queue: queue.Queue[bytes] = queue.Queue(maxsize=256)
        self.session_gen = 0
        self.video_proc: subprocess.Popen | None = None
        self.video_thread: threading.Thread | None = None
        self.ack_event = threading.Event()
        self.reset_state()
        threading.Thread(target=self._tx_loop, daemon=True).start()

    def _tx_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                pkt = self.tx_queue.get(timeout=0.5)
            except queue.Empty:
                continue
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

    def _drain_tx_queue(self) -> None:
        while True:
            try:
                self.tx_queue.get_nowait()
            except queue.Empty:
                break

    def reset_state(self) -> None:
        self.session_gen += 1
        self.stop_video()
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
        self.video_ch: int | None = None
        self.input_ch: int | None = None
        self.video_width = 800
        self.video_height = 480
        self.video_width_margin = 0
        self.video_height_margin = 0
        self.video_codec_type = 3  # MediaCodecType::VIDEO_H264_BP
        self.video_config_index = 0
        self.max_unacked = 4
        self.unacked = 0
        self.rx_reassembly: dict[int, bytearray] = {}
        self.rx_flags: dict[int, int] = {}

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
        """Send an AAP message with proper 16 KiB multi-frame chunking & per-frame TLS."""
        full_plain = struct.pack(">H", msg_type) + body
        total_plain_len = len(full_plain)
        base_flags = (FLAG_ENCRYPTED if encrypt else 0) | (
            FLAG_CONTROL if control else 0
        )

        with self.write_lock:
            if gen is not None and gen != self.session_gen:
                return
            if total_plain_len < MAX_FRAME_PAYLOAD:
                wire_payload = (
                    self._encrypt_chunk(full_plain) if encrypt else full_plain
                )
                header = struct.pack(
                    ">BBH", ch, base_flags | FLAG_BULK, len(wire_payload)
                )
                self.tx_queue.put(header + wire_payload)
                return

            offset = 0
            while offset < total_plain_len:
                end = min(offset + MAX_FRAME_PAYLOAD, total_plain_len)
                chunk = full_plain[offset:end]
                wire_payload = self._encrypt_chunk(chunk) if encrypt else chunk
                if offset == 0:
                    ftype = FLAG_FIRST
                    header = struct.pack(
                        ">BBHI",
                        ch,
                        base_flags | ftype,
                        len(wire_payload),
                        total_plain_len,
                    )
                elif end >= total_plain_len:
                    ftype = FLAG_LAST
                    header = struct.pack(
                        ">BBH", ch, base_flags | ftype, len(wire_payload)
                    )
                else:
                    ftype = 0
                    header = struct.pack(
                        ">BBH", ch, base_flags | ftype, len(wire_payload)
                    )
                self.tx_queue.put(header + wire_payload)
                offset = end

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
            self.rx_reassembly[ch] = bytearray(plain)
            self.rx_flags[ch] = flags
        elif ch in self.rx_reassembly:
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
            self.reset_state()
            major, minor = (
                struct.unpack_from(">HH", body, 0) if len(body) >= 4 else (1, 6)
            )
            neg_major, neg_minor = min(major, 1), min(minor, 6)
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
                    status = val - (1 << 64) if val >= (1 << 63) else val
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
        elif msg_type == MSG_PING_REQ:
            self.send_message(
                0, MSG_PING_RESP, body, encrypt=bool(flags & FLAG_ENCRYPTED)
            )
        elif msg_type == MSG_NAV_FOCUS_REQ:
            self.send_message(
                0, MSG_NAV_FOCUS_RESP, pb_field_varint(1, 2), encrypt=True
            )
        elif msg_type == MSG_SHUTDOWN_REQ:
            log.info("AAP ShutdownRequest received")
            self.stop_video()
            self.send_message(0, MSG_SHUTDOWN_RESP, b"", encrypt=True)

    def _parse_service_discovery(self, body: bytes) -> None:
        # ServiceDiscoveryResponse: repeated ChannelDescriptor channels = 1
        # ChannelDescriptor: channel_id = 1, av_channel = 3, input_channel = 4
        for fnum, wtype, val in pb_iter_fields(body):
            if fnum != 1 or wtype != 2:
                continue
            ch_id = None
            video_codec_type = 3
            video_configs: list[tuple[int, int, int, int, int]] = []
            is_input = False
            touch_dims: tuple[int, int] | None = None

            for sf, sw, sv in pb_iter_fields(val):
                if sf == 1 and sw == 0:
                    ch_id = sv
                elif sf == 3 and sw == 2:
                    # AVChannel: available_type = 1 (3 = VIDEO_H264_BP),
                    # video_configs = 4 -> VideoConfig: resolution = 1, width_margin = 3, height_margin = 4
                    for mf, mw, mv in pb_iter_fields(sv):
                        if mf == 1 and mw == 0:
                            video_codec_type = mv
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
                elif sf == 4 and sw == 2:
                    is_input = True
                    # InputChannel: touch_screen_config = 2 -> TouchConfig { width = 1, height = 2 }
                    for inf, inw, inv in pb_iter_fields(sv):
                        if inf == 2 and inw == 2:
                            tw, th = 800, 480
                            for tf, twt, tv in pb_iter_fields(inv):
                                if tf == 1 and twt == 0:
                                    tw = tv
                                elif tf == 2 and twt == 0:
                                    th = tv
                            touch_dims = (tw, th)

            if ch_id is not None and video_configs and self.video_ch is None:
                # Prefer 1280x720 (crisp, fills tall OEM screens like Subaru Starlink with low CPU),
                # falling back to 800x480 or the last advertised config.
                chosen = video_configs[-1]
                for preferred in ((1280, 720), (800, 480)):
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
                self.send_message(
                    ch_id,
                    MSG_CHANNEL_OPEN_REQ,
                    pb_field_varint(1, 0) + pb_field_varint(2, ch_id),
                    encrypt=True,
                    control=True,
                )

            if ch_id is not None and is_input and self.input_ch is None:
                self.input_ch = ch_id
                if touch_dims:
                    self.touch.set_extent(*touch_dims)
                log.info(
                    "Discovered Input Source channel=%d (touch=%s); opening",
                    ch_id,
                    touch_dims,
                )
                self.send_message(
                    ch_id,
                    MSG_CHANNEL_OPEN_REQ,
                    pb_field_varint(1, 0) + pb_field_varint(2, ch_id),
                    encrypt=True,
                    control=True,
                )

    def _handle_video(self, msg_type: int, body: bytes) -> None:
        assert self.video_ch is not None
        if msg_type == MSG_CHANNEL_OPEN_RESP:
            log.info(
                "Video channel %d open -> sending AVChannelSetupRequest (codec=%d)",
                self.video_ch,
                self.video_codec_type,
            )
            # AVChannelSetupRequest field 1 is MediaCodecType (3 = VIDEO_H264_BP)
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
            if focus_mode == 1:
                self.start_video()
            else:
                self.stop_video()
        elif msg_type == MSG_AV_ACK:
            self.unacked = max(0, self.unacked - 1)
            self.ack_event.set()
        else:
            log.warning(
                "Unhandled video channel %d message type=0x%04x len=%d",
                self.video_ch,
                msg_type,
                len(body),
            )

    def _handle_input(self, msg_type: int, body: bytes) -> None:
        assert self.input_ch is not None
        if msg_type == MSG_CHANNEL_OPEN_RESP:
            log.info("Input channel %d open -> sending BindingRequest", self.input_ch)
            self.send_message(self.input_ch, MSG_INPUT_BINDING_REQ, b"", encrypt=True)
        elif msg_type == MSG_INPUT_BINDING_RESP:
            log.info("Input channel %d bound", self.input_ch)
        elif msg_type == MSG_INPUT_REPORT:
            # InputEventIndication: touch_event = 3 -> TouchEvent { touch_location = 1, touch_action = 3 }
            for fnum, wtype, val in pb_iter_fields(body):
                if fnum == 3 and wtype == 2:
                    x, y, action = 0, 0, 2
                    for tf, tw, tv in pb_iter_fields(val):
                        if tf == 1 and tw == 2:
                            for pf, pw, pv in pb_iter_fields(tv):
                                if pf == 1 and pw == 0:
                                    x = pv
                                elif pf == 2 and pw == 0:
                                    y = pv
                        elif tf == 3 and tw == 0:
                            action = tv
                    if action in (0, 1):
                        log.info("TouchEvent x=%d y=%d action=%d", x, y, action)
                    else:
                        log.debug("TouchEvent x=%d y=%d action=%d", x, y, action)
                    self.touch.inject_touch(x, y, action)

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

    def _build_video_cmd(self) -> tuple[list[str], dict[str, str]]:
        env = dict(os.environ)
        custom = os.environ.get("AA_GST_PIPELINE")
        if custom:
            return ["gst-launch-1.0", "-q", *custom.split()], env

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
            # Match headless Sway output resolution to the head unit's visible active area
            try:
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
                )
            except Exception:
                pass
            # Single-slice, single-thread libx264: eliminates both multi-slice green corruption
            # on strict OEM decoders (DENSO/Starlink) and multi-frame thread queue lag.
            cmd = ["wf-recorder", "-y"]
            if pad_x > 0 or pad_y > 0:
                cmd += [
                    "-F",
                    f"pad={self.video_width}:{self.video_height}:{pad_x}:{pad_y}:black",
                ]
            cmd += [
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
            return cmd, env

        pipeline = (
            f"videotestsrc is-live=true pattern=ball ! video/x-raw,width={self.video_width},height={self.video_height},framerate=30/1 "
            "! timeoverlay ! x264enc tune=zerolatency speed-preset=ultrafast bframes=0 bitrate=2500 key-int-max=30 "
            "! video/x-h264,profile=baseline,stream-format=byte-stream,alignment=au ! fdsink fd=1"
        )
        return ["gst-launch-1.0", "-q", *pipeline.split()], env

    def start_video(self) -> None:
        if self.video_proc is not None or self.video_ch is None:
            return
        self.send_message(
            self.video_ch,
            MSG_AV_START_IND,
            pb_field_varint(1, 0) + pb_field_varint(2, self.video_config_index),
            encrypt=True,
        )
        cmd, env = self._build_video_cmd()
        log.info("Starting H.264 video capture: %s", " ".join(cmd))
        gen = self.session_gen
        self.video_proc = subprocess.Popen(
            cmd,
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
            ):
                break
            if len(nal) < 5:
                continue
            nal_type = nal[4] & 0x1F
            if nal_type in (7, 8):
                # SPS / PPS: buffer and send as codec config (MSG_AV_MEDIA)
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

            # Prepend SPS/PPS before IDR keyframes (type 5) for robust decoding
            payload = (bytes(sps_pps) + nal) if (nal_type == 5 and sps_pps) else nal
            if not sent_config and sps_pps:
                self.send_message(
                    self.video_ch, MSG_AV_MEDIA, bytes(sps_pps), encrypt=True, gen=gen
                )
                sent_config = True

            # Respect max_unacked with a short timeout so we never deadlock
            if self.unacked >= self.max_unacked:
                self.ack_event.clear()
                self.ack_event.wait(timeout=0.05)

            if (
                self.stop_event.is_set()
                or proc is not self.video_proc
                or gen != self.session_gen
            ):
                break

            ts_us = int(time.monotonic() * 1_000_000)
            try:
                self.unacked += 1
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
        proc = self.video_proc
        self.video_proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except Exception:
                    pass
        vt = self.video_thread
        self.video_thread = None
        if vt is not None and vt is not threading.current_thread():
            vt.join(timeout=2.0)


def run_ep0_loop(ep0_fd: int, session: AASession) -> None:
    """Drain FunctionFS ep0 events and answer USB AOA vendor control transfers."""
    while not session.stop_event.is_set():
        rlist, _, _ = select.select([ep0_fd], [], [], 1.0)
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
                session.reset_state()
            elif ev_type == FFS_EVENT_DISABLE:
                log.info("USB gadget DISABLED (host disconnected)")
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

    if udc_file.exists() and udc_bind_file.exists():
        udc = udc_file.read_text().strip()
        bind_path = Path(udc_bind_file.read_text().strip())
        if udc:
            log.info("Binding UDC %s -> %s", udc, bind_path)
            try:
                bind_path.write_text(udc + "\n")
            except OSError as e:
                if e.errno != errno.EBUSY:
                    raise

    ep1 = os.open(str(ffs_dir / "ep1"), os.O_WRONLY)
    ep2 = os.open(str(ffs_dir / "ep2"), os.O_RDONLY)
    log.info("FunctionFS ep0/ep1/ep2 open; waiting for Android Auto head unit")

    session = AASession(ep1, ep2, cert, key, touch, wayland_runtime_dir=wayland_dir)
    threading.Thread(target=run_ep0_loop, args=(ep0, session), daemon=True).start()

    def _handle_sig(_signum, _frame):
        session.stop_event.set()
        session.stop_video()
        touch.close()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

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

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
