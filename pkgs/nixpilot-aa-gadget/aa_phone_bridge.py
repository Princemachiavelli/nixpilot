"""Android Auto Head-Unit Receiver (AAP 1.7 Client) for connecting a real Android phone.

Runs on the Jetson Orin NX alongside aa_sender.py so your real Android phone projects
full Android Auto (Google Maps, Spotify, Calls, Messages, Assistant) over either:
  1. Wireless Android Auto (BlueZ RFCOMM WPP UUID 4de17a00-52cb-11e6-bdf4-0800200c9a66
     -> Wi-Fi TCP listener on port 5288), OR
  2. USB-A Host Port (AOA v2 handshake + usbdevfs bulk IN/OUT transfers).

Speaks AAP 1.7 Head Unit role (TLS 1.2 client with Google DHU 2.1 client certificate)
to the phone and bridges video, audio, mic, touch/multi-touch, steering-wheel keys,
car sensors, and instrument cluster metadata with aa_sender.py and the Sway AA viewer.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import glob
import json
import logging
import os
import queue
import select
import socket
import ssl
import struct
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import aap_proto as aap

log = logging.getLogger("nixpilot-aa-phone")

# --- Linux usbdevfs ioctls (64-bit ABI: aarch64 / x86_64) ---
USBDEVFS_CONTROL = 0xC0185500
USBDEVFS_BULK = 0xC0185502
USBDEVFS_CLAIMINTERFACE = 0x8004550F
USBDEVFS_RELEASEINTERFACE = 0x80045510

AOA_GET_PROTOCOL = 51
AOA_SEND_STRING = 52
AOA_START = 53

MAX_RX_REASSEMBLY_BYTES = 4 * 1024 * 1024
MAX_INPUT_LINE_BUF = 65536


class _UsbCtrlTransfer(ctypes.Structure):
    _fields_ = [
        ("bRequestType", ctypes.c_uint8),
        ("bRequest", ctypes.c_uint8),
        ("wValue", ctypes.c_uint16),
        ("wIndex", ctypes.c_uint16),
        ("wLength", ctypes.c_uint16),
        ("timeout", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    ]


class _UsbBulkTransfer(ctypes.Structure):
    _fields_ = [
        ("ep", ctypes.c_uint32),
        ("len", ctypes.c_uint32),
        ("timeout", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    ]


@dataclass
class PhoneHeadUnitProfile:
    """Head-unit capabilities advertised by Orin NX to the connected Android phone."""

    make: str = "SUBARU"
    model: str = "Ascent"
    year: str = "2023"
    hu_make: str = "nixpilot"
    hu_model: str = "Orin NX AA Bridge"
    sw_version: str = "1.7"
    video_width: int = 1920
    video_height: int = 1080
    width_margin: int = 926
    height_margin: int = 0
    dpi: int = 160
    fps: int = 30
    touch_width: int = 800
    touch_height: int = 450
    bt_mac: str = "00:00:00:00:00:00"
    wifi_bssid: str = ""
    supported_keycodes: list[int] = field(
        default_factory=lambda: [
            aap.KEYCODE_HOME,
            aap.KEYCODE_BACK,
            aap.KEYCODE_CALL,
            aap.KEYCODE_ENDCALL,
            aap.KEYCODE_SEARCH,
            aap.KEYCODE_MEDIA_PLAY_PAUSE,
            aap.KEYCODE_MEDIA_NEXT,
            aap.KEYCODE_MEDIA_PREVIOUS,
            aap.KEYCODE_MEDIA_PLAY,
            aap.KEYCODE_MEDIA_PAUSE,
        ]
    )

    def build_service_discovery_response(self) -> bytes:
        """Build an AAP 1.7 ServiceDiscoveryResponse matching our active car head unit."""
        res_enum = aap.VIDEO_RES_REV.get((self.video_width, self.video_height), 3)
        fps_enum = 2 if self.fps <= 30 else 1  # 1=60fps, 2=30fps in AAP VideoFPS
        # Ch 1: Video Sink (H.264 BP)
        vcfg = (
            aap.pb_field_varint(1, res_enum)
            + aap.pb_field_varint(2, fps_enum)
            + aap.pb_field_varint(3, self.width_margin)
            + aap.pb_field_varint(4, self.height_margin)
            + aap.pb_field_varint(5, self.dpi)
            + aap.pb_field_varint(6, 1)  # additional_depth
        )
        # Offer primary resolution plus 720p and 480p fallbacks
        av_video = aap.pb_field_varint(1, aap.CODEC_VIDEO_H264_BP) + aap.pb_field_bytes(
            4, vcfg
        )
        if res_enum != 2:
            vcfg_720 = (
                aap.pb_field_varint(1, 2)
                + aap.pb_field_varint(2, 2)
                + aap.pb_field_varint(
                    3, int(self.width_margin * 1280 / max(1, self.video_width))
                )
                + aap.pb_field_varint(
                    4, int(self.height_margin * 720 / max(1, self.video_height))
                )
                + aap.pb_field_varint(5, self.dpi)
            )
            av_video += aap.pb_field_bytes(4, vcfg_720)
        ch1 = aap.pb_field_varint(1, 1) + aap.pb_field_bytes(3, av_video)

        # Ch 2: Input Source (Touch + hardware keycodes)
        tcfg = aap.pb_field_varint(1, self.touch_width) + aap.pb_field_varint(
            2, self.touch_height
        )
        in_body = b"".join(
            aap.pb_field_varint(1, kc) for kc in self.supported_keycodes
        ) + aap.pb_field_bytes(2, tcfg)
        ch2 = aap.pb_field_varint(1, 2) + aap.pb_field_bytes(4, in_body)

        # Ch 3: Media Audio Sink (48 kHz 16-bit stereo PCM)
        acfg_media = (
            aap.pb_field_varint(1, 48000)
            + aap.pb_field_varint(2, 16)
            + aap.pb_field_varint(3, 2)
        )
        av_media = (
            aap.pb_field_varint(1, aap.CODEC_AUDIO_PCM)
            + aap.pb_field_varint(2, aap.AUDIO_STREAM_MEDIA)
            + aap.pb_field_bytes(3, acfg_media)
        )
        ch3 = aap.pb_field_varint(1, 3) + aap.pb_field_bytes(3, av_media)

        # Ch 4: Guidance/Speech Audio Sink (16 kHz 16-bit mono PCM)
        acfg_mono = (
            aap.pb_field_varint(1, 16000)
            + aap.pb_field_varint(2, 16)
            + aap.pb_field_varint(3, 1)
        )
        av_speech = (
            aap.pb_field_varint(1, aap.CODEC_AUDIO_PCM)
            + aap.pb_field_varint(2, aap.AUDIO_STREAM_GUIDANCE)
            + aap.pb_field_bytes(3, acfg_mono)
        )
        ch4 = aap.pb_field_varint(1, 4) + aap.pb_field_bytes(3, av_speech)

        # Ch 5: Microphone Audio Source (16 kHz 16-bit mono PCM)
        av_mic = aap.pb_field_varint(1, aap.CODEC_AUDIO_PCM) + aap.pb_field_bytes(
            2, acfg_mono
        )
        ch5 = aap.pb_field_varint(1, 5) + aap.pb_field_bytes(5, av_mic)

        # Ch 6: Sensor Channel (location, speed, parking brake, gear, night mode, driving status)
        sensor_entries = b"".join(
            aap.pb_field_bytes(1, aap.pb_field_varint(1, st))
            for st in (
                aap.SENSOR_LOCATION,
                aap.SENSOR_SPEED,
                aap.SENSOR_PARKING_BRAKE,
                aap.SENSOR_GEAR,
                aap.SENSOR_NIGHT_MODE,
                aap.SENSOR_DRIVING_STATUS,
            )
        )
        ch6 = aap.pb_field_varint(1, 6) + aap.pb_field_bytes(2, sensor_entries)

        # Ch 7: Bluetooth Channel
        bt_ch = aap.pb_field_str(1, self.bt_mac) + aap.pb_field_varint(2, 2)  # NUMERIC
        ch7 = aap.pb_field_varint(1, 7) + aap.pb_field_bytes(6, bt_ch)

        # Ch 8: System Audio Sink (16 kHz 16-bit mono PCM — UI clicks/beeps)
        av_sys = (
            aap.pb_field_varint(1, aap.CODEC_AUDIO_PCM)
            + aap.pb_field_varint(2, aap.AUDIO_STREAM_SYSTEM)
            + aap.pb_field_bytes(3, acfg_mono)
        )
        ch8 = aap.pb_field_varint(1, 8) + aap.pb_field_bytes(3, av_sys)

        # Ch 9: Media Playback Status (cluster now-playing)
        ch9 = aap.pb_field_varint(1, 9) + aap.pb_field_bytes(9, b"")

        # Ch 10: Navigation Status (instrument cluster turn-by-turn)
        nav_cfg = aap.pb_field_varint(1, 1000) + aap.pb_field_varint(2, 1)
        ch10 = aap.pb_field_varint(1, 10) + aap.pb_field_bytes(8, nav_cfg)

        channels = [ch1, ch2, ch3, ch4, ch5, ch6, ch7, ch8, ch9, ch10]
        if self.wifi_bssid:
            wifi_ch = aap.pb_field_str(1, self.wifi_bssid)
            channels.append(
                aap.pb_field_varint(1, 11) + aap.pb_field_bytes(14, wifi_ch)
            )

        out = bytearray()
        for ch in channels:
            out.extend(aap.pb_field_bytes(1, ch))
        out.extend(aap.pb_field_str(2, self.make))
        out.extend(aap.pb_field_str(3, self.model))
        out.extend(aap.pb_field_str(4, self.year))
        out.extend(aap.pb_field_str(5, "nixpilot-orin-nx-hu"))
        out.extend(aap.pb_field_varint(6, 0))  # driver_position = LEFT
        out.extend(aap.pb_field_str(7, self.hu_make))
        out.extend(aap.pb_field_str(8, self.hu_model))
        out.extend(aap.pb_field_str(9, self.sw_version))
        out.extend(aap.pb_field_str(10, "1.7"))
        out.extend(aap.pb_field_varint(13, 1))  # can_play_native_media_during_vr
        return bytes(out)


class _StreamTransport:
    """Abstract packet/stream transport to a connected Android phone (TCP or USB bulk)."""

    name: str = "unknown"

    def read_frame(self, timeout: float = 1.0) -> bytes | None:
        raise NotImplementedError

    def write_frame(self, data: bytes) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class TcpAAPTransport(_StreamTransport):
    """TCP stream transport for Wireless Android Auto (reconstructs AAP packet boundaries)."""

    def __init__(self, sock: socket.socket, peer: str = "tcp") -> None:
        self.sock = sock
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.name = f"wireless-tcp:{peer}"
        self._closed = False

    def _recv_exact(self, n: int, timeout: float) -> bytes | None:
        buf = bytearray()
        deadline = time.monotonic() + timeout
        while len(buf) < n:
            rem = deadline - time.monotonic()
            if rem <= 0:
                if not buf:
                    return None
                raise TimeoutError(
                    f"phone TCP partial-frame stall ({len(buf)}/{n} bytes)"
                )
            rlist, _, _ = select.select([self.sock], [], [], min(rem, 0.5))
            if not rlist:
                if not buf and time.monotonic() >= deadline:
                    return None
                continue
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise EOFError("phone TCP disconnected")
            buf.extend(chunk)
        return bytes(buf)

    def read_frame(self, timeout: float = 1.0) -> bytes | None:
        hdr = self._recv_exact(4, timeout)
        if hdr is None:
            return None
        _ch, flags, frame_len = struct.unpack(">BBH", hdr)
        ftype = flags & aap.FLAG_BULK
        extra = b""
        if ftype == aap.FLAG_FIRST:
            ext = self._recv_exact(4, 2.0)
            if ext is None:
                raise EOFError("truncated AAP FIRST frame header")
            extra = ext
        payload = self._recv_exact(frame_len, 5.0) if frame_len > 0 else b""
        if payload is None:
            raise EOFError("truncated AAP frame payload")
        return hdr + extra + payload

    def write_frame(self, data: bytes) -> None:
        self.sock.sendall(data)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self.sock.close()
            except OSError:
                pass


class UsbAOATransport(_StreamTransport):
    """Linux usbdevfs bulk transport for a phone plugged into an Orin NX USB-A port."""

    def __init__(self, fd: int, iface: int, ep_in: int, ep_out: int, desc: str) -> None:
        self.fd = fd
        self.iface = iface
        self.ep_in = ep_in
        self.ep_out = ep_out
        self.name = f"usb-aoa:{desc}"
        self._closed = False

    def read_frame(self, timeout: float = 1.0) -> bytes | None:
        buf = ctypes.create_string_buffer(65536)
        bulk = _UsbBulkTransfer(
            ep=self.ep_in,
            len=65536,
            timeout=max(100, int(timeout * 1000)),
            data=ctypes.addressof(buf),
        )
        try:
            got = fcntl.ioctl(self.fd, USBDEVFS_BULK, bulk)
            return buf.raw[:got]
        except OSError as e:
            if e.errno in (errno.ETIMEDOUT, errno.EAGAIN, errno.EINTR):
                return None
            raise EOFError(f"USB bulk read error: {e}") from e

    def write_frame(self, data: bytes) -> None:
        buf = ctypes.create_string_buffer(data, len(data))
        bulk = _UsbBulkTransfer(
            ep=self.ep_out,
            len=len(data),
            timeout=3000,
            data=ctypes.addressof(buf),
        )
        sent = fcntl.ioctl(self.fd, USBDEVFS_BULK, bulk)
        if sent != len(data):
            raise EOFError(f"USB short bulk write {sent}/{len(data)}")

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


class AAPhoneSession:
    """AAP 1.7 Head-Unit client session talking to a real Android phone."""

    def __init__(
        self,
        transport: _StreamTransport,
        profile: PhoneHeadUnitProfile,
        dhu_cert: Path | None = None,
        dhu_key: Path | None = None,
        on_video_config: Callable[[bytes], None] | None = None,
        on_video_frame: Callable[[int, bytes], None] | None = None,
        on_audio_pcm: Callable[[str, int, bytes], None] | None = None,
        on_audio_focus_req: Callable[[int], int] | None = None,
        on_mic_open: Callable[[bool], None] | None = None,
        on_cluster_nav: Callable[[int, bytes], None] | None = None,
        on_cluster_media: Callable[[int, bytes], None] | None = None,
        on_ready: Callable[[AAPhoneSession], None] | None = None,
        on_disconnect: Callable[[AAPhoneSession], None] | None = None,
    ) -> None:
        self.transport = transport
        self.profile = profile
        self.dhu_cert = dhu_cert
        self.dhu_key = dhu_key
        self.on_video_config = on_video_config
        self.on_video_frame = on_video_frame
        self.on_audio_pcm = on_audio_pcm
        self.on_audio_focus_req = on_audio_focus_req
        self.on_mic_open = on_mic_open
        self.on_cluster_nav = on_cluster_nav
        self.on_cluster_media = on_cluster_media
        self.on_ready = on_ready
        self.on_disconnect = on_disconnect

        self.stop_event = threading.Event()
        self.write_lock = threading.Lock()
        self.ssl_lock = threading.Lock()
        self.rx_reassembly: dict[int, bytearray] = {}
        self.rx_flags: dict[int, int] = {}

        self.negotiated_version: tuple[int, int] = (1, 7)
        self.tls_ready = False
        self.session_ready = False
        self.phone_device_name = ""
        self.phone_instance_id = ""
        self.video_streaming = False
        self.video_frames_rx = 0
        self.last_sps_pps = b""
        self.mic_open = False
        self.subscribed_sensors: set[int] = set()
        self.last_ping_ts = 0.0

        self.ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        self.ssl_ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        self.ssl_ctx.check_hostname = False
        self.ssl_ctx.verify_mode = ssl.CERT_NONE
        if (
            self.dhu_cert is not None
            and self.dhu_key is not None
            and self.dhu_cert.exists()
            and self.dhu_key.exists()
        ):
            self.ssl_ctx.load_cert_chain(
                certfile=str(self.dhu_cert), keyfile=str(self.dhu_key)
            )
            log.info("Loaded DHU client certificate %s for phone mTLS", self.dhu_cert)
        self.in_bio = ssl.MemoryBIO()
        self.out_bio = ssl.MemoryBIO()
        self.ssl_obj = self.ssl_ctx.wrap_bio(
            self.in_bio, self.out_bio, server_side=False
        )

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
    ) -> None:
        if self.stop_event.is_set():
            return
        full_plain = struct.pack(">H", msg_type) + body
        total_len = len(full_plain)
        base_flags = (aap.FLAG_ENCRYPTED if encrypt else 0) | (
            aap.FLAG_CONTROL if control else 0
        )
        with self.write_lock:
            if total_len < aap.MAX_FRAME_PAYLOAD:
                wire = self._encrypt_chunk(full_plain) if encrypt else full_plain
                hdr = struct.pack(">BBH", ch, base_flags | aap.FLAG_BULK, len(wire))
                self.transport.write_frame(hdr + wire)
                return
            offset = 0
            while offset < total_len:
                end = min(offset + aap.MAX_FRAME_PAYLOAD, total_len)
                chunk = full_plain[offset:end]
                wire = self._encrypt_chunk(chunk) if encrypt else chunk
                if offset == 0:
                    hdr = struct.pack(
                        ">BBHI", ch, base_flags | aap.FLAG_FIRST, len(wire), total_len
                    )
                elif end >= total_len:
                    hdr = struct.pack(">BBH", ch, base_flags | aap.FLAG_LAST, len(wire))
                else:
                    hdr = struct.pack(">BBH", ch, base_flags, len(wire))
                self.transport.write_frame(hdr + wire)
                offset = end

    def _step_tls_handshake(self) -> None:
        with self.ssl_lock:
            try:
                self.ssl_obj.do_handshake()
                done = True
            except ssl.SSLWantReadError:
                done = False
            out = self.out_bio.read()
        if out:
            self.send_message(0, aap.MSG_SSL_HANDSHAKE, out, encrypt=False)
        if done and not self.tls_ready:
            self.tls_ready = True
            log.info(
                "Phone AAP %d.%d mTLS handshake complete (%s) -> sending AuthComplete",
                self.negotiated_version[0],
                self.negotiated_version[1],
                self.transport.name,
            )
            self.send_message(
                0, aap.MSG_AUTH_COMPLETE, aap.pb_field_varint(1, 0), encrypt=False
            )

    def start(self) -> None:
        """Initiate AAP 1.7 handshake (Head Unit sends VersionRequest first)."""
        log.info("Starting AAP 1.7 Head Unit session over %s", self.transport.name)
        self.send_message(
            0,
            aap.MSG_VERSION_REQ,
            struct.pack(">HH", aap.AAP_PROTOCOL_MAJOR, aap.AAP_PROTOCOL_MINOR),
            encrypt=False,
        )

    def run(self) -> None:
        """Blocking read loop for this phone session."""
        try:
            self.start()
            next_ping = time.monotonic() + 5.0
            while not self.stop_event.is_set():
                frame = self.transport.read_frame(timeout=0.5)
                if frame is not None:
                    self.feed_frame(frame)
                now = time.monotonic()
                if self.session_ready and now >= next_ping:
                    next_ping = now + 5.0
                    self.last_ping_ts = now
                    try:
                        self.send_message(
                            0,
                            aap.MSG_PING_REQ,
                            aap.pb_field_varint(1, int(now * 1_000_000)),
                            encrypt=True,
                        )
                    except OSError:
                        break
        except (EOFError, OSError, ssl.SSLError) as e:
            if not self.stop_event.is_set():
                log.info("Phone session ended (%s): %s", self.transport.name, e)
        finally:
            self.close()
            if self.on_disconnect is not None:
                self.on_disconnect(self)

    def feed_frame(self, buf: bytes) -> None:
        if len(buf) < 4:
            return
        ch, flags, flen = struct.unpack_from(">BBH", buf, 0)
        ftype = flags & aap.FLAG_BULK
        off = 8 if ftype == aap.FLAG_FIRST else 4
        raw = buf[off : off + flen]
        plain = self._decrypt_chunk(raw) if (flags & aap.FLAG_ENCRYPTED) else raw

        if ftype == aap.FLAG_BULK:
            self._handle_message(ch, flags, plain)
            return
        if ftype == aap.FLAG_FIRST:
            if len(plain) > MAX_RX_REASSEMBLY_BYTES:
                log.warning(
                    "Dropping oversized initial phone AAP fragment on ch %d (%d bytes)",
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
                    "Dropping oversized reassembled phone AAP message on ch %d (>%d bytes)",
                    ch,
                    MAX_RX_REASSEMBLY_BYTES,
                )
                self.rx_reassembly.pop(ch, None)
                self.rx_flags.pop(ch, None)
                return
            self.rx_reassembly[ch].extend(plain)
            if ftype == aap.FLAG_LAST:
                full = bytes(self.rx_reassembly.pop(ch))
                orig_flags = self.rx_flags.pop(ch, flags)
                self._handle_message(ch, orig_flags, full)

    def _handle_message(self, ch: int, flags: int, data: bytes) -> None:
        if len(data) < 2:
            return
        msg_type = struct.unpack_from(">H", data, 0)[0]
        body = data[2:]

        if ch == 0:
            self._handle_control(flags, msg_type, body)
        elif ch == 1:
            self._handle_video(msg_type, body)
        elif ch == 2:
            self._handle_input(msg_type, body)
        elif ch in (3, 4, 8):
            self._handle_audio_sink(ch, msg_type, body)
        elif ch == 5:
            self._handle_mic(msg_type, body)
        elif ch == 6:
            self._handle_sensor(msg_type, body)
        elif ch == 7:
            self._handle_bluetooth(msg_type, body)
        elif ch == 9:
            if msg_type == aap.MSG_CHANNEL_OPEN_REQ:
                self._reply_channel_open(ch)
            elif self.on_cluster_media is not None:
                self.on_cluster_media(msg_type, body)
        elif ch == 10:
            if msg_type == aap.MSG_CHANNEL_OPEN_REQ:
                self._reply_channel_open(ch)
            elif self.on_cluster_nav is not None:
                self.on_cluster_nav(msg_type, body)
        else:
            if msg_type == aap.MSG_CHANNEL_OPEN_REQ:
                self._reply_channel_open(ch)

    def _reply_channel_open(self, ch: int) -> None:
        self.send_message(
            ch,
            aap.MSG_CHANNEL_OPEN_RESP,
            aap.pb_field_varint(1, 0),
            encrypt=True,
            control=True,
        )

    def _handle_control(self, flags: int, msg_type: int, body: bytes) -> None:
        if msg_type == aap.MSG_VERSION_RESP:
            if len(body) >= 6:
                maj, minor, status = struct.unpack_from(">HHH", body, 0)
                self.negotiated_version = (maj, minor)
                log.info(
                    "Phone VersionResponse %d.%d status=%d -> starting TLS 1.2 client",
                    maj,
                    minor,
                    status,
                )
            self._step_tls_handshake()
        elif msg_type == aap.MSG_SSL_HANDSHAKE:
            with self.ssl_lock:
                self.in_bio.write(body)
            self._step_tls_handshake()
        elif msg_type == aap.MSG_SERVICE_DISCOVERY_REQ:
            for fnum, wtype, val in aap.pb_iter_fields(body):
                if fnum == 4 and wtype == 2:
                    self.phone_device_name = val.decode("utf-8", "replace")
                elif fnum == 5 and wtype == 2:
                    self.phone_instance_id = val.decode("utf-8", "replace")
            log.info(
                "Phone ServiceDiscoveryRequest (device=%r id=%r) -> replying with car profile",
                self.phone_device_name,
                self.phone_instance_id,
            )
            self.send_message(
                0,
                aap.MSG_SERVICE_DISCOVERY_RESP,
                self.profile.build_service_discovery_response(),
                encrypt=True,
            )
            self.session_ready = True
            if self.on_ready is not None:
                self.on_ready(self)
        elif msg_type == aap.MSG_PING_REQ:
            self.send_message(
                0, aap.MSG_PING_RESP, body, encrypt=bool(flags & aap.FLAG_ENCRYPTED)
            )
        elif msg_type == aap.MSG_PING_RESP:
            pass
        elif msg_type == aap.MSG_NAV_FOCUS_REQ:
            self.send_message(
                0, aap.MSG_NAV_FOCUS_RESP, aap.pb_field_varint(1, 2), encrypt=True
            )
        elif msg_type == aap.MSG_AUDIO_FOCUS_REQ:
            req_type = aap.AUDIO_FOCUS_GAIN
            for fnum, wtype, val in aap.pb_iter_fields(body):
                if fnum == 1 and wtype == 0:
                    req_type = val
            if self.on_audio_focus_req is not None:
                state = self.on_audio_focus_req(req_type)
            else:
                state = (
                    aap.AUDIO_FOCUS_STATE_LOSS
                    if req_type == aap.AUDIO_FOCUS_RELEASE
                    else aap.AUDIO_FOCUS_STATE_GAIN
                )
            self.send_message(
                0,
                aap.MSG_AUDIO_FOCUS_RESP,
                aap.pb_field_varint(1, state),
                encrypt=True,
            )
        elif msg_type == aap.MSG_SHUTDOWN_REQ:
            log.info("Phone sent ShutdownRequest")
            self.send_message(0, aap.MSG_SHUTDOWN_RESP, b"", encrypt=True)
            self.stop_event.set()
        elif msg_type == aap.MSG_VOICE_SESSION_REQ:
            log.info("Phone VoiceSessionNotification (%d bytes)", len(body))

    def _handle_video(self, msg_type: int, body: bytes) -> None:
        if msg_type == aap.MSG_CHANNEL_OPEN_REQ:
            self._reply_channel_open(1)
        elif msg_type == aap.MSG_AV_SETUP_REQ:
            # AVChannelSetupResponse: status=2 (OK), max_unacked=4, configs=[0]
            resp = (
                aap.pb_field_varint(1, 2)
                + aap.pb_field_varint(2, 4)
                + aap.pb_field_varint(3, 0)
            )
            self.send_message(1, aap.MSG_AV_SETUP_RESP, resp, encrypt=True)
        elif msg_type == aap.MSG_VIDEO_FOCUS_REQ:
            self.send_video_focus(aap.VIDEO_FOCUS_PROJECTED)
        elif msg_type == aap.MSG_AV_START_IND:
            self.video_streaming = True
            log.info("Phone started H.264 video stream")
        elif msg_type == aap.MSG_AV_STOP_IND:
            self.video_streaming = False
            log.info("Phone stopped H.264 video stream")
        elif msg_type == aap.MSG_AV_MEDIA:
            # Codec config (SPS/PPS Annex-B)
            self.last_sps_pps = body
            if self.on_video_config is not None:
                self.on_video_config(body)
            self.send_message(
                1,
                aap.MSG_AV_ACK,
                aap.pb_field_varint(1, 0) + aap.pb_field_varint(2, 1),
                encrypt=True,
            )
        elif msg_type == aap.MSG_AV_MEDIA_WITH_TS:
            if len(body) >= 8:
                ts_us = struct.unpack_from(">Q", body, 0)[0]
                nal = body[8:]
            else:
                ts_us = int(time.monotonic() * 1_000_000)
                nal = body
            self.video_frames_rx += 1
            if self.on_video_frame is not None:
                self.on_video_frame(ts_us, nal)
            self.send_message(
                1,
                aap.MSG_AV_ACK,
                aap.pb_field_varint(1, 0) + aap.pb_field_varint(2, 1),
                encrypt=True,
            )
        elif msg_type == aap.MSG_UPDATE_UI_CONFIG_REPLY:
            log.info("Phone acknowledged UpdateUiConfigReply")

    def _handle_input(self, msg_type: int, body: bytes) -> None:
        if msg_type == aap.MSG_CHANNEL_OPEN_REQ:
            self._reply_channel_open(2)
        elif msg_type == aap.MSG_INPUT_BINDING_REQ:
            self.send_message(
                2, aap.MSG_INPUT_BINDING_RESP, aap.pb_field_varint(1, 0), encrypt=True
            )

    def _handle_audio_sink(self, ch: int, msg_type: int, body: bytes) -> None:
        if msg_type == aap.MSG_CHANNEL_OPEN_REQ:
            self._reply_channel_open(ch)
        elif msg_type == aap.MSG_AV_SETUP_REQ:
            resp = (
                aap.pb_field_varint(1, 2)
                + aap.pb_field_varint(2, 4)
                + aap.pb_field_varint(3, 0)
            )
            self.send_message(ch, aap.MSG_AV_SETUP_RESP, resp, encrypt=True)
        elif msg_type in (aap.MSG_AV_MEDIA_WITH_TS, aap.MSG_AV_MEDIA):
            if msg_type == aap.MSG_AV_MEDIA_WITH_TS and len(body) >= 8:
                ts_us = struct.unpack_from(">Q", body, 0)[0]
                pcm = body[8:]
            else:
                ts_us = int(time.monotonic() * 1_000_000)
                pcm = body
            stream = {3: "media", 4: "speech", 8: "system"}.get(ch, "media")
            if self.on_audio_pcm is not None and pcm:
                self.on_audio_pcm(stream, ts_us, pcm)
            self.send_message(
                ch,
                aap.MSG_AV_ACK,
                aap.pb_field_varint(1, 0) + aap.pb_field_varint(2, 1),
                encrypt=True,
            )

    def _handle_mic(self, msg_type: int, body: bytes) -> None:
        if msg_type == aap.MSG_CHANNEL_OPEN_REQ:
            self._reply_channel_open(5)
        elif msg_type == aap.MSG_AV_INPUT_OPEN_REQ:
            want_open = False
            for fnum, wtype, val in aap.pb_iter_fields(body):
                if fnum == 1 and wtype == 0:
                    want_open = bool(val)
            self.mic_open = want_open
            self.send_message(
                5,
                aap.MSG_AV_INPUT_OPEN_RESP,
                aap.pb_field_varint(1, 0),
                encrypt=True,
            )
            if self.on_mic_open is not None:
                self.on_mic_open(want_open)

    def _handle_sensor(self, msg_type: int, body: bytes) -> None:
        if msg_type == aap.MSG_CHANNEL_OPEN_REQ:
            self._reply_channel_open(6)
        elif msg_type == aap.MSG_SENSOR_START_REQ:
            stype = 0
            for fnum, wtype, val in aap.pb_iter_fields(body):
                if fnum == 1 and wtype == 0:
                    stype = val
            if stype:
                self.subscribed_sensors.add(stype)
            self.send_message(
                6, aap.MSG_SENSOR_START_RESP, aap.pb_field_varint(1, 0), encrypt=True
            )
            # Immediately push initial safe driving status + night mode if subscribed
            if stype == aap.SENSOR_DRIVING_STATUS:
                self.send_sensor_event(
                    aap.SENSOR_DRIVING_STATUS, aap.pb_field_varint(1, 0)
                )
            elif stype == aap.SENSOR_NIGHT_MODE:
                self.send_sensor_event(aap.SENSOR_NIGHT_MODE, aap.pb_field_varint(1, 0))

    def _handle_bluetooth(self, msg_type: int, body: bytes) -> None:
        if msg_type == aap.MSG_CHANNEL_OPEN_REQ:
            self._reply_channel_open(7)
        elif msg_type == aap.MSG_BT_PAIRING_REQ:
            # Confirm already paired / ready
            self.send_message(
                7,
                aap.MSG_BT_PAIRING_RESP,
                aap.pb_field_varint(1, 1) + aap.pb_field_varint(2, 0),
                encrypt=True,
            )

    # --- Head-Unit -> Phone actions ---
    def send_video_focus(self, mode: int = aap.VIDEO_FOCUS_PROJECTED) -> None:
        self.send_message(
            1,
            aap.MSG_VIDEO_FOCUS_IND,
            aap.pb_field_varint(1, mode) + aap.pb_field_varint(2, 0),
            encrypt=True,
        )

    def send_update_ui_config(
        self, top: int = 0, bottom: int = 0, left: int = 0, right: int = 0
    ) -> None:
        margins = (
            aap.pb_field_varint(1, top)
            + aap.pb_field_varint(2, bottom)
            + aap.pb_field_varint(3, left)
            + aap.pb_field_varint(4, right)
        )
        ui_cfg = aap.pb_field_bytes(1, margins)
        self.send_message(
            1,
            aap.MSG_UPDATE_UI_CONFIG_REQ,
            aap.pb_field_bytes(1, ui_cfg),
            encrypt=True,
        )

    def send_touch(
        self, pointers: list[aap.TouchPointer], action: int, action_index: int = 0
    ) -> None:
        if not self.session_ready:
            return
        ts_us = int(time.monotonic() * 1_000_000)
        body = aap.build_input_touch_report(
            pointers, action, ts_us, action_index=action_index
        )
        self.send_message(2, aap.MSG_INPUT_REPORT, body, encrypt=True)

    def send_key(self, keycode: int, down: bool, longpress: bool = False) -> None:
        if not self.session_ready:
            return
        ts_us = int(time.monotonic() * 1_000_000)
        body = aap.build_input_key_report(keycode, down, ts_us, longpress=longpress)
        self.send_message(2, aap.MSG_INPUT_REPORT, body, encrypt=True)

    def send_mic_pcm(self, ts_us: int, pcm: bytes) -> None:
        if not (self.session_ready and self.mic_open):
            return
        self.send_message(
            5, aap.MSG_AV_MEDIA_WITH_TS, struct.pack(">Q", ts_us) + pcm, encrypt=True
        )

    def send_sensor_event(self, sensor_type: int, encoded_inner: bytes) -> None:
        if not self.session_ready:
            return
        self.send_message(
            6,
            aap.MSG_SENSOR_EVENT_IND,
            aap.pb_field_bytes(sensor_type, encoded_inner),
            encrypt=True,
        )

    def send_raw_sensor_ind(self, raw_body: bytes) -> None:
        if not self.session_ready:
            return
        self.send_message(6, aap.MSG_SENSOR_EVENT_IND, raw_body, encrypt=True)

    def close(self) -> None:
        self.stop_event.set()
        self.transport.close()


# --- Wireless Projection Protocol (WPP) RFCOMM Handshake Handler ---
@dataclass
class WirelessAPConfig:
    ip_address: str = "10.43.0.1"
    tcp_port: int = aap.AA_WIRELESS_TCP_PORT_DEFAULT
    ssid: str = "nixpilot-orin-aa"
    passphrase: str = ""
    bssid: str = "02:aa:00:00:00:01"
    psk_file: str = "/var/lib/nixpilot-aa/wireless-ap-psk"
    ap_interface: str = "aa-ap0"

    def resolve_runtime(self) -> tuple[str, str, str, str, int]:
        """Resolve live (ip, ssid, psk, bssid, port) from system files if available."""
        psk = self.passphrase
        if not psk and self.psk_file and os.path.exists(self.psk_file):
            try:
                psk = Path(self.psk_file).read_text().strip()
            except OSError:
                pass
        bssid = self.bssid
        mac_file = f"/sys/class/net/{self.ap_interface}/address"
        if os.path.exists(mac_file):
            try:
                bssid = Path(mac_file).read_text().strip().upper()
            except OSError:
                pass
        return self.ip_address, self.ssid, psk, bssid, self.tcp_port


def run_wpp_rfcomm_handshake(
    sock: socket.socket, ap_cfg: WirelessAPConfig, timeout: float = 15.0
) -> dict[str, object]:
    """Execute the WPP Bluetooth RFCOMM handshake to hand off a phone to Wi-Fi TCP.

    Sequence:
      1. HU -> Phone: WifiStartRequest(ip, port) [msg_id=1]
      2. Phone -> HU: WifiInfoRequest [msg_id=2] -> HU replies WifiInfoResponse [msg_id=3]
      3. Phone -> HU: WifiVersionRequest [msg_id=4] -> HU replies WifiVersionResponse [msg_id=5]
      4. Phone -> HU: WifiStartResponse [msg_id=7] / WifiConnectStatus [msg_id=6]
    """
    ip, ssid, psk, bssid, port = ap_cfg.resolve_runtime()
    sock.settimeout(2.0)
    sock.sendall(
        aap.pack_wpp_frame(
            aap.WPP_WIFI_START_REQ, aap.build_wpp_wifi_start_req(ip, port)
        )
    )
    log.info("WPP RFCOMM: sent WifiStartRequest (%s:%d)", ip, port)

    buf = b""
    result: dict[str, object] = {"ip": ip, "port": port, "ssid": ssid}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        except TimeoutError:
            continue
        except OSError:
            break

        while True:
            parsed = aap.unpack_wpp_frame(buf)
            if parsed is None:
                break
            msg_id, payload, buf = parsed
            if msg_id == aap.WPP_WIFI_INFO_REQ:
                log.info(
                    "WPP RFCOMM: WifiInfoRequest -> sending SSID=%r BSSID=%s",
                    ssid,
                    bssid,
                )
                sock.sendall(
                    aap.pack_wpp_frame(
                        aap.WPP_WIFI_INFO_RESP,
                        aap.build_wpp_wifi_info_resp(ssid, psk, bssid),
                    )
                )
                result["sent_wifi_info"] = True
            elif msg_id == aap.WPP_WIFI_VERSION_REQ:
                sock.sendall(
                    aap.pack_wpp_frame(
                        aap.WPP_WIFI_VERSION_RESP, aap.build_wpp_wifi_version_resp()
                    )
                )
            elif msg_id == aap.WPP_WIFI_START_RESP:
                start_resp = aap.parse_wpp_wifi_start_resp(payload)
                log.info("WPP RFCOMM: WifiStartResponse %s", start_resp)
                result["start_response"] = start_resp
            elif msg_id == aap.WPP_WIFI_CONNECT_STATUS:
                status = aap.parse_wpp_connect_status(payload)
                log.info("WPP RFCOMM: WifiConnectStatus=%d", status)
                result["connect_status"] = status
                return result
            elif msg_id == aap.WPP_WIFI_PING_REQ:
                sock.sendall(aap.pack_wpp_frame(aap.WPP_WIFI_PING_RESP, payload))
    return result


# --- USB-A Host AOA v2 Phone Discovery ---
def _usb_ctrl(
    fd: int, req_type: int, req: int, val: int, idx: int, data: bytes = b""
) -> bytes:
    is_in = bool(req_type & 0x80)
    length = val if is_in and not data else len(data)
    if is_in:
        buf = ctypes.create_string_buffer(max(length, 2))
        ctrl = _UsbCtrlTransfer(
            bRequestType=req_type,
            bRequest=req,
            wValue=val,
            wIndex=idx,
            wLength=len(buf),
            timeout=1500,
            data=ctypes.addressof(buf),
        )
        n = fcntl.ioctl(fd, USBDEVFS_CONTROL, ctrl)
        return buf.raw[:n]
    buf = ctypes.create_string_buffer(data, len(data)) if data else None
    ctrl = _UsbCtrlTransfer(
        bRequestType=req_type,
        bRequest=req,
        wValue=val,
        wIndex=idx,
        wLength=len(data),
        timeout=1500,
        data=ctypes.addressof(buf) if buf is not None else 0,
    )
    fcntl.ioctl(fd, USBDEVFS_CONTROL, ctrl)
    return b""


def _find_bulk_endpoints(devdir: str) -> tuple[int, int, int] | None:
    base = Path(devdir).name
    for ifdir in sorted(glob.glob(f"{devdir}/{base}:*")):
        ep_in = ep_out = -1
        for epdir in sorted(glob.glob(f"{ifdir}/ep_*")):
            try:
                ep_type = (Path(epdir) / "type").read_text().strip().lower()
                if ep_type != "bulk":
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


def _try_switch_phone_to_aoa(devnode: str) -> bool:
    """Attempt AOA v2 handshake on a non-AOA Android phone plugged into USB-A."""
    try:
        fd = os.open(devnode, os.O_RDWR)
    except OSError:
        return False
    try:
        raw = _usb_ctrl(fd, 0xC0, AOA_GET_PROTOCOL, 0, 0, b"\x00\x00")
        if len(raw) < 2:
            return False
        aoa_ver = struct.unpack("<H", raw[:2])[0]
        if aoa_ver < 1:
            return False
        log.info(
            "Detected AOA-capable USB phone at %s (AOA v%d) -> switching",
            devnode,
            aoa_ver,
        )
        aoa_strings = [
            b"Android\x00",  # manufacturer
            b"Android Auto\x00",  # model
            b"nixpilot Orin NX Head Unit\x00",  # description
            b"1.7\x00",  # version
            os.environ.get(
                "AA_AOA_URI", "https://github.com/commaai/openpilot"
            ).encode()
            + b"\x00",  # uri
            b"nixpilot-orin-nx-hu\x00",  # serial
        ]
        for idx, s in enumerate(aoa_strings):
            _usb_ctrl(fd, 0x40, AOA_SEND_STRING, 0, idx, s)
        _usb_ctrl(fd, 0x40, AOA_START, 0, 0, b"")
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


class AAPhoneBridge:
    """Coordinates Wireless AA (BT RFCOMM + TCP) + USB-A AOA phone sessions and fan-out."""

    def __init__(
        self,
        profile: PhoneHeadUnitProfile,
        ap_cfg: WirelessAPConfig | None = None,
        dhu_cert: Path | None = None,
        dhu_key: Path | None = None,
        enable_wireless: bool = True,
        enable_usb_host: bool = True,
        video_sock_path: str = "/run/nixpilot-aa/phone-video.sock",
        input_sock_path: str = "/run/nixpilot-aa/phone-input.sock",
        on_video_config: Callable[[bytes], None] | None = None,
        on_video_frame: Callable[[int, bytes], None] | None = None,
        on_audio_pcm: Callable[[str, int, bytes], None] | None = None,
        on_audio_focus_req: Callable[[int], int] | None = None,
        on_mic_open: Callable[[bool], None] | None = None,
        on_cluster_nav: Callable[[int, bytes], None] | None = None,
        on_cluster_media: Callable[[int, bytes], None] | None = None,
        on_phone_state_change: Callable[[bool], None] | None = None,
        on_viewer_input: Callable[[dict], None] | None = None,
    ) -> None:
        self.profile = profile
        self.ap_cfg = ap_cfg or WirelessAPConfig()
        self.dhu_cert = dhu_cert
        self.dhu_key = dhu_key
        self.enable_wireless = enable_wireless
        self.enable_usb_host = enable_usb_host
        self.video_sock_path = video_sock_path
        self.input_sock_path = input_sock_path

        self.on_video_config = on_video_config
        self.on_video_frame = on_video_frame
        self.on_audio_pcm = on_audio_pcm
        self.on_audio_focus_req = on_audio_focus_req
        self.on_mic_open = on_mic_open
        self.on_cluster_nav = on_cluster_nav
        self.on_cluster_media = on_cluster_media
        self.on_phone_state_change = on_phone_state_change
        self.on_viewer_input = on_viewer_input

        self.stop_event = threading.Event()
        self.session_lock = threading.Lock()
        self.active_session: AAPhoneSession | None = None
        self.viewer_clients_lock = threading.Lock()
        self.viewer_queues: list[queue.Queue[bytes]] = []
        self.bt_registered = False
        self.tcp_listening = False
        self._tcp_sock: socket.socket | None = None

    def start(self) -> None:
        threading.Thread(target=self._run_viewer_video_server, daemon=True).start()
        threading.Thread(target=self._run_viewer_input_server, daemon=True).start()
        if self.enable_wireless:
            threading.Thread(target=self._run_tcp_listener, daemon=True).start()
            threading.Thread(target=self._run_bt_wpp_profile, daemon=True).start()
        if self.enable_usb_host:
            threading.Thread(target=self._run_usb_host_watcher, daemon=True).start()

    def stop(self) -> None:
        self.stop_event.set()
        if self._tcp_sock is not None:
            try:
                self._tcp_sock.close()
            except OSError:
                pass
        with self.session_lock:
            if self.active_session is not None:
                self.active_session.close()
                self.active_session = None

    def update_profile_from_car(
        self,
        width: int,
        height: int,
        width_margin: int,
        height_margin: int,
        touch_width: int,
        touch_height: int,
    ) -> None:
        self.profile.video_width = width
        self.profile.video_height = height
        self.profile.width_margin = width_margin
        self.profile.height_margin = height_margin
        self.profile.touch_width = touch_width
        self.profile.touch_height = touch_height

    @property
    def connected(self) -> bool:
        with self.session_lock:
            return self.active_session is not None and self.active_session.session_ready

    def get_status(self) -> dict[str, object]:
        with self.session_lock:
            s = self.active_session
            ip, ssid, _psk, bssid, port = self.ap_cfg.resolve_runtime()
            return {
                "connected": bool(s is not None and s.session_ready),
                "transport": s.transport.name if s is not None else None,
                "protocol_version": (
                    f"{s.negotiated_version[0]}.{s.negotiated_version[1]}"
                    if s is not None
                    else None
                ),
                "device_name": s.phone_device_name if s is not None else None,
                "video_streaming": s.video_streaming if s is not None else False,
                "video_frames_rx": s.video_frames_rx if s is not None else 0,
                "mic_open": s.mic_open if s is not None else False,
                "wireless": {
                    "enabled": self.enable_wireless,
                    "tcp_listening": self.tcp_listening,
                    "bt_wpp_registered": self.bt_registered,
                    "ip": ip,
                    "port": port,
                    "ssid": ssid,
                    "bssid": bssid,
                },
                "usb_host_enabled": self.enable_usb_host,
            }

    def disconnect_phone(self) -> None:
        with self.session_lock:
            if self.active_session is not None:
                self.active_session.close()

    def attach_transport(self, transport: _StreamTransport) -> AAPhoneSession:
        """Attach a new phone transport (replaces any stale session) and run it."""
        with self.session_lock:
            if self.active_session is not None:
                self.active_session.close()
            session = AAPhoneSession(
                transport=transport,
                profile=self.profile,
                dhu_cert=self.dhu_cert,
                dhu_key=self.dhu_key,
                on_video_config=self._handle_video_config,
                on_video_frame=self._handle_video_frame,
                on_audio_pcm=self.on_audio_pcm,
                on_audio_focus_req=self.on_audio_focus_req,
                on_mic_open=self.on_mic_open,
                on_cluster_nav=self.on_cluster_nav,
                on_cluster_media=self.on_cluster_media,
                on_ready=self._handle_phone_ready,
                on_disconnect=self._handle_phone_disconnect,
            )
            self.active_session = session
        session.run()
        return session

    def _handle_phone_ready(self, session: AAPhoneSession) -> None:
        log.info("Phone Android Auto session ready (%s)", session.transport.name)
        if self.on_phone_state_change is not None:
            self.on_phone_state_change(True)

    def _handle_phone_disconnect(self, session: AAPhoneSession) -> None:
        changed = False
        with self.session_lock:
            if self.active_session is session:
                self.active_session = None
                changed = True
        if changed and self.on_phone_state_change is not None:
            self.on_phone_state_change(False)

    def push_external_video(self, data: bytes) -> None:
        """Fan out Annex-B H.264 bytes from another source (e.g. CarPlayBridge) to Sway viewers."""
        self._fanout_to_viewers(data)

    def _fanout_to_viewers(self, data: bytes) -> None:
        with self.viewer_clients_lock:
            for q in self.viewer_queues:
                try:
                    q.put_nowait(data)
                except queue.Full:
                    try:
                        q.get_nowait()
                        q.put_nowait(data)
                    except queue.Empty:
                        pass

    def _handle_video_config(self, sps_pps: bytes) -> None:
        self._fanout_to_viewers(sps_pps)
        if self.on_video_config is not None:
            self.on_video_config(sps_pps)

    def _handle_video_frame(self, ts_us: int, nal: bytes) -> None:
        self._fanout_to_viewers(nal)
        if self.on_video_frame is not None:
            self.on_video_frame(ts_us, nal)

    def _run_viewer_video_server(self) -> None:
        """Stream raw Annex-B H.264 bytes to aa_phone_viewer.py over a local UNIX socket."""
        p = Path(self.video_sock_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.video_sock_path)
        os.chmod(self.video_sock_path, 0o660)
        srv.listen(4)
        srv.settimeout(1.0)
        while not self.stop_event.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(
                target=self._serve_viewer_client, args=(conn,), daemon=True
            ).start()
        srv.close()

    def _serve_viewer_client(self, conn: socket.socket) -> None:
        q: queue.Queue[bytes] = queue.Queue(maxsize=64)
        with self.session_lock:
            if self.active_session and self.active_session.last_sps_pps:
                q.put_nowait(self.active_session.last_sps_pps)
        with self.viewer_clients_lock:
            self.viewer_queues.append(q)
        try:
            while not self.stop_event.is_set():
                try:
                    data = q.get(timeout=0.5)
                except queue.Empty:
                    continue
                conn.sendall(data)
        except OSError:
            pass
        finally:
            with self.viewer_clients_lock:
                if q in self.viewer_queues:
                    self.viewer_queues.remove(q)
            try:
                conn.close()
            except OSError:
                pass

    def _run_viewer_input_server(self) -> None:
        """Accept JSON-line touch/key events from aa_phone_viewer.py in Sway AA tab."""
        p = Path(self.input_sock_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.input_sock_path)
        os.chmod(self.input_sock_path, 0o660)
        srv.listen(4)
        srv.settimeout(1.0)
        while not self.stop_event.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(
                target=self._serve_input_client, args=(conn,), daemon=True
            ).start()
        srv.close()

    def _serve_input_client(self, conn: socket.socket) -> None:
        buf = b""
        try:
            while not self.stop_event.is_set():
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > MAX_INPUT_LINE_BUF:
                    log.warning(
                        "Phone input client exceeded %d-byte line buffer; disconnecting",
                        MAX_INPUT_LINE_BUF,
                    )
                    break
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line:
                        continue
                    try:
                        ev = json.loads(line.decode("utf-8"))
                    except ValueError:
                        continue
                    with self.session_lock:
                        s = self.active_session
                    if s is None or not s.session_ready:
                        if self.on_viewer_input is not None:
                            self.on_viewer_input(ev)
                        continue
                    kind = ev.get("type")
                    if kind == "touch":
                        # Normalized [0..1] x/y from viewer -> phone's active touch viewport
                        nx = max(0.0, min(1.0, float(ev.get("nx", 0.5))))
                        ny = max(0.0, min(1.0, float(ev.get("ny", 0.5))))
                        action = int(ev.get("action", aap.TOUCH_ACTION_MOVED))
                        pid = int(ev.get("pointer_id", 0))
                        vw = max(1, self.profile.video_width)
                        vh = max(1, self.profile.video_height)
                        off_x = (
                            self.profile.touch_width
                            * (self.profile.width_margin / 2.0)
                            / vw
                        )
                        span_x = (
                            self.profile.touch_width
                            * (vw - self.profile.width_margin)
                            / vw
                        )
                        off_y = (
                            self.profile.touch_height
                            * (self.profile.height_margin / 2.0)
                            / vh
                        )
                        span_y = (
                            self.profile.touch_height
                            * (vh - self.profile.height_margin)
                            / vh
                        )
                        tx = round(off_x + nx * span_x)
                        ty = round(off_y + ny * span_y)
                        s.send_touch([aap.TouchPointer(tx, ty, pid)], action)
                    elif kind == "key":
                        s.send_key(
                            int(ev.get("keycode", 0)),
                            bool(ev.get("down", True)),
                            bool(ev.get("longpress", False)),
                        )
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _run_tcp_listener(self) -> None:
        port = self.ap_cfg.tcp_port
        bind_ip = self.ap_cfg.ip_address or "127.0.0.1"
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            try:
                srv.bind((bind_ip, port))
            except OSError:
                if bind_ip != "127.0.0.1":
                    log.warning(
                        "Could not bind Wireless AA TCP on %s:%d; falling back to 127.0.0.1:%d",
                        bind_ip,
                        port,
                        port,
                    )
                    bind_ip = "127.0.0.1"
                    srv.bind((bind_ip, port))
                else:
                    raise
            srv.listen(4)
            srv.settimeout(1.0)
            self._tcp_sock = srv
            self.tcp_listening = True
            log.info(
                "Wireless Android Auto TCP listener active on %s:%d", bind_ip, port
            )
        except OSError as e:
            log.warning("Could not bind Wireless AA TCP %s:%d: %s", bind_ip, port, e)
            srv.close()
            return

        while not self.stop_event.is_set():
            try:
                conn, addr = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            peer = f"{addr[0]}:{addr[1]}"
            log.info("Accepted Wireless Android Auto TCP connection from %s", peer)
            transport = TcpAAPTransport(conn, peer=peer)
            threading.Thread(
                target=self.attach_transport, args=(transport,), daemon=True
            ).start()
        srv.close()
        self.tcp_listening = False

    def _run_bt_wpp_profile(self) -> None:
        """Register BlueZ RFCOMM Profile1 for Wireless Android Auto UUID via GLib/Gio D-Bus."""
        try:
            from gi.repository import Gio, GLib  # type: ignore[import-not-found]
        except ImportError as e:
            log.info(
                "PyGObject/Gio unavailable (%s); Bluetooth WPP RFCOMM skipped (TCP still active)",
                e,
            )
            return

        profile_xml = """
        <node>
          <interface name="org.bluez.Profile1">
            <method name="Release"/>
            <method name="NewConnection">
              <arg name="device" type="o" direction="in"/>
              <arg name="fd" type="h" direction="in"/>
              <arg name="fd_properties" type="a{sv}" direction="in"/>
            </method>
            <method name="RequestDisconnection">
              <arg name="device" type="o" direction="in"/>
            </method>
          </interface>
        </node>
        """
        node_info = Gio.DBusNodeInfo.new_for_xml(profile_xml)
        iface_info = node_info.interfaces[0]
        obj_path = "/org/nixpilot/aa/wireless_profile"

        def on_method_call(
            _conn, _sender, _path, _iface, method_name, parameters, invocation
        ):
            if method_name == "NewConnection":
                dev_path = parameters.get_child_value(0).get_string()
                fd_idx = parameters.get_child_value(1).get_handle()
                fd_list = invocation.get_message().get_unix_fd_list()
                raw_fd = fd_list.get(fd_idx)
                dup_fd = os.dup(raw_fd)
                invocation.return_value(None)
                log.info("BlueZ WPP RFCOMM NewConnection from %s", dev_path)
                threading.Thread(
                    target=self._handle_bt_rfcomm_fd, args=(dup_fd,), daemon=True
                ).start()
            else:
                invocation.return_value(None)

        while not self.stop_event.is_set():
            bus = None
            reg_id: int | None = None
            try:
                bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
                reg_id = bus.register_object(
                    obj_path, iface_info, on_method_call, None, None
                )
                opts = GLib.Variant(
                    "(osa{sv})",
                    (
                        obj_path,
                        aap.AA_WIRELESS_BT_UUID,
                        {
                            "Name": GLib.Variant("s", "Android Auto Wireless"),
                            "Role": GLib.Variant("s", "server"),
                            "Channel": GLib.Variant("q", 8),
                            "AutoConnect": GLib.Variant("b", True),
                        },
                    ),
                )
                bus.call_sync(
                    "org.bluez",
                    "/org/bluez",
                    "org.bluez.ProfileManager1",
                    "RegisterProfile",
                    opts,
                    None,
                    Gio.DBusCallFlags.NONE,
                    5000,
                    None,
                )
                self.bt_registered = True
                log.info(
                    "Registered BlueZ Wireless AA RFCOMM profile UUID %s",
                    aap.AA_WIRELESS_BT_UUID,
                )
                loop = GLib.MainLoop()
                while not self.stop_event.is_set():
                    ctx = loop.get_context()
                    while ctx.pending():
                        ctx.iteration(False)
                    time.sleep(0.2)
                return
            except (GLib.Error, OSError, RuntimeError) as e:
                self.bt_registered = False
                log.debug("BlueZ WPP profile registration retrying in 5s: %s", e)
                self.stop_event.wait(5.0)
            finally:
                if bus is not None and reg_id is not None:
                    try:
                        bus.unregister_object(reg_id)
                    except (GLib.Error, RuntimeError):
                        pass

    def _handle_bt_rfcomm_fd(self, raw_fd: int) -> None:
        sock = socket.fromfd(raw_fd, socket.AF_BLUETOOTH, socket.SOCK_STREAM)
        os.close(raw_fd)
        try:
            run_wpp_rfcomm_handshake(sock, self.ap_cfg)
        except OSError as e:
            log.debug("WPP RFCOMM handshake ended: %s", e)
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def _run_usb_host_watcher(self) -> None:
        """Watch Orin NX USB-A host ports for Android phones and switch them to AOA mode."""
        probed_non_aoa: dict[str, float] = {}
        while not self.stop_event.is_set():
            if self.connected:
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
                    bclass = (Path(devdir) / "bDeviceClass").read_text().strip().lower()
                    if bclass == "09":  # USB hub
                        continue
                    serial = (
                        (Path(devdir) / "serial").read_text().strip()
                        if (Path(devdir) / "serial").exists()
                        else ""
                    )
                    if serial == "nixpilot-orin-nx":
                        continue  # Never attach to our own gadget in loopback
                    busnum = int((Path(devdir) / "busnum").read_text().strip())
                    devnum = int((Path(devdir) / "devnum").read_text().strip())
                except OSError:
                    continue

                devnode = f"/dev/bus/usb/{busnum:03d}/{devnum:03d}"
                if vid == "18d1" and pid in ("2d00", "2d01"):
                    eps = _find_bulk_endpoints(devdir)
                    if eps is None:
                        continue
                    iface, ep_in, ep_out = eps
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
                        log.debug("Could not claim AOA phone %s: %s", devnode, e)
                        continue
                    log.info("Attached USB-A AOA phone at %s", devnode)
                    transport = UsbAOATransport(fd, iface, ep_in, ep_out, devnode)
                    self.attach_transport(transport)
                    break

                # Probe candidate phones (Google, Samsung, Motorola, OnePlus, Xiaomi, Sony, Nothing, Asus)
                # at most once every 15s to trigger AOA switch
                android_vids = {
                    "18d1",
                    "04e8",
                    "22b8",
                    "2a70",
                    "2717",
                    "0fce",
                    "2b4c",
                    "0b05",
                    "1004",
                    "12d1",
                }
                now = time.monotonic()
                if (
                    vid in android_vids
                    and now - probed_non_aoa.get(devnode, 0.0) > 15.0
                ):
                    probed_non_aoa[devnode] = now
                    if _try_switch_phone_to_aoa(devnode):
                        time.sleep(1.5)
                        break

            self.stop_event.wait(2.0)
