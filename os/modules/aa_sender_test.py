#!/usr/bin/env python3
"""End-to-end loopback test for aa_sender.py acting against an openauto-compatible Head Unit."""

from __future__ import annotations

import os
import socket
import ssl
import struct
import tempfile
import threading
import time
from pathlib import Path

import aa_sender as aa


class MockTouch:
    def __init__(self) -> None:
        self.extent = (0, 0)
        self.margins = (0, 0, 0, 0)
        self.events: list[tuple[int, int, int]] = []

    def set_extent(self, w: int, h: int) -> None:
        self.extent = (w, h)

    def set_margins(self, vw: int, vh: int, wm: int, hm: int) -> None:
        self.margins = (vw, vh, wm, hm)

    def inject_touch(self, x: int, y: int, action: int) -> None:
        self.events.append((x, y, action))

    def close(self) -> None:
        pass


def test_starlink_margins_and_touch() -> None:
    """Verify 2023 Subaru Ascent Starlink portrait margin & touch mapping (720p & 1080p)."""
    vp = aa.WaylandVirtualPointer()
    vp.set_extent(800, 450)
    vp.set_margins(1920, 1080, 926, 0)
    # Left visible edge (x ~= 192.9), center (x = 400), right visible edge (x ~= 607.1)
    cx_l, cy_t, ex, ey = vp.map_point(193, 0)
    assert (cx_l, cy_t, ex, ey) == (0, 0, 414, 450), (cx_l, cy_t, ex, ey)
    cx_c, cy_c, _, _ = vp.map_point(400, 225)
    assert abs(cx_c - 207) <= 1 and cy_c == 225, (cx_c, cy_c)
    cx_r, cy_b, _, _ = vp.map_point(607, 450)
    assert (cx_r, cy_b) == (414, 450), (cx_r, cy_b)
    # Out-of-bounds touches inside black letterbox margins clamp cleanly to [0, ex] x [0, ey]
    cx_oob_l, cy_oob_t, _, _ = vp.map_point(0, -10)
    assert (cx_oob_l, cy_oob_t) == (0, 0), (cx_oob_l, cy_oob_t)
    cx_oob_r, cy_oob_b, _, _ = vp.map_point(800, 600)
    assert (cx_oob_r, cy_oob_b) == (414, 450), (cx_oob_r, cy_oob_b)

    # 720p fallback margins (1280x720, width_margin=618)
    vp720 = aa.WaylandVirtualPointer()
    vp720.set_extent(800, 450)
    vp720.set_margins(1280, 720, 618, 0)
    cx720_c, cy720_c, ex720, ey720 = vp720.map_point(400, 225)
    assert ex720 == 414 and ey720 == 450 and abs(cx720_c - 207) <= 1 and cy720_c == 225
    print("OK: Subaru Starlink portrait margin touch mapping verified (1080p & 720p + OOB clamp)")


def _make_stub_session() -> tuple[aa.AASession, list[tuple[int, int, bytes]]]:
    sent: list[tuple[int, int, bytes]] = []
    s = object.__new__(aa.AASession)
    s.touch = MockTouch()
    s.video_ch = None
    s.input_ch = 2
    s.media_audio_ch = 3
    s.speech_audio_ch = 4
    s.mic_ch = 5
    s.sensor_ch = 6
    s.media_status_ch = 9
    s.nav_status_ch = 10
    s.supported_keycodes = [aa.KEYCODE_SEARCH, aa.KEYCODE_MEDIA_NEXT, aa.KEYCODE_MEDIA_PREVIOUS]
    s.supported_sensors = [
        aa.SENSOR_SPEED,
        aa.SENSOR_PARKING_BRAKE,
        aa.SENSOR_GEAR,
        aa.SENSOR_NIGHT_MODE,
        aa.SENSOR_DRIVING_STATUS,
    ]
    s.sensors = {}
    s.current_tab = "hud"
    s.last_key_event = None
    s.last_touch_event = None
    s.media_audio_max_unacked = 4
    s.speech_audio_max_unacked = 4
    s.media_audio_unacked = 2
    s.speech_audio_unacked = 1
    s.media_audio_ready = False
    s.speech_audio_ready = False
    s.audio_ack_event = threading.Event()
    s.speech_ack_event = threading.Event()
    s.mic_ready = False
    s.mic_open_event = threading.Event()
    s.mic_lock = threading.Lock()
    s.mic_recording = False
    s.mic_buf = bytearray()
    s.send_message = lambda ch, mt, body=b"", **kw: sent.append((ch, mt, body))  # type: ignore[method-assign]
    s.start_media_audio = lambda: None  # type: ignore[method-assign]
    s._write_sensors_file = lambda: None  # type: ignore[method-assign]
    return s, sent


def test_audio_mic_sensor_and_keys() -> None:
    """Verify audio sink setup/ACK, mic PCM capture, sensor decoding, and steering-wheel keys."""
    s, sent = _make_stub_session()

    # 1. Media & Speech audio sink open -> setup -> ACK
    s._handle_audio_sink(3, aa.MSG_CHANNEL_OPEN_RESP, b"", is_speech=False)
    assert sent[-1] == (3, aa.MSG_AV_SETUP_REQ, aa.pb_field_varint(1, 1))
    s._handle_audio_sink(3, aa.MSG_AV_SETUP_RESP, aa.pb_field_varint(1, 2) + aa.pb_field_varint(2, 6), is_speech=False)
    assert s.media_audio_ready is True and s.media_audio_max_unacked == 6
    s._handle_audio_sink(3, aa.MSG_AV_ACK, b"", is_speech=False)
    assert s.media_audio_unacked == 1 and s.audio_ack_event.is_set()

    s._handle_audio_sink(4, aa.MSG_CHANNEL_OPEN_RESP, b"", is_speech=True)
    s._handle_audio_sink(4, aa.MSG_AV_SETUP_RESP, aa.pb_field_varint(2, 3), is_speech=True)
    assert s.speech_audio_ready is True and s.speech_audio_max_unacked == 3
    s._handle_audio_sink(4, aa.MSG_AV_ACK, b"", is_speech=True)
    assert s.speech_audio_unacked == 0 and s.speech_ack_event.is_set()

    # 2. Microphone open + PCM frame capture + ACK
    s._handle_mic(aa.MSG_CHANNEL_OPEN_RESP, b"")
    assert s.mic_ready is True
    s.mic_recording = True
    pcm_chunk = b"\x01\x02\x03\x04\x05\x06"
    s._handle_mic(aa.MSG_AV_MEDIA_WITH_TS, struct.pack(">Q", 12345) + pcm_chunk)
    assert bytes(s.mic_buf) == pcm_chunk
    assert sent[-1][0] == 5 and sent[-1][1] == aa.MSG_AV_ACK

    # 3. Sensor subscriptions + SensorEventIndication decoding
    sent.clear()
    s._handle_sensor(aa.MSG_CHANNEL_OPEN_RESP, b"")
    sub_types = [list(aa.pb_iter_fields(b))[0][2] for ch, mt, b in sent if ch == 6 and mt == aa.MSG_SENSOR_START_REQ]
    assert set(sub_types) == {
        aa.SENSOR_NIGHT_MODE,
        aa.SENSOR_DRIVING_STATUS,
        aa.SENSOR_PARKING_BRAKE,
        aa.SENSOR_GEAR,
        aa.SENSOR_SPEED,
    }, sub_types

    sensor_ind = (
        aa.pb_field_bytes(aa.SENSOR_NIGHT_MODE, aa.pb_field_varint(1, 1))
        + aa.pb_field_bytes(aa.SENSOR_PARKING_BRAKE, aa.pb_field_varint(1, 0))
        + aa.pb_field_bytes(aa.SENSOR_GEAR, aa.pb_field_varint(1, 4))
        + aa.pb_field_bytes(aa.SENSOR_DRIVING_STATUS, aa.pb_field_varint(1, 31))
        + aa.pb_field_bytes(aa.SENSOR_SPEED, aa.pb_field_varint(1, 12345))
    )
    s._handle_sensor(aa.MSG_SENSOR_EVENT_IND, sensor_ind)
    assert s.sensors["night_mode"] is True
    assert s.sensors["parking_brake"] is False
    assert s.sensors["gear"] == 4
    assert s.sensors["driving_status"] == 31
    assert s.sensors["speed"] == 12.35

    # 4. Steering-wheel hardware key decoding via InputEventIndication (field 2 -> key_event)
    sway_calls: list[tuple[str, ...]] = []
    s._run_swaymsg = lambda *args: sway_calls.append(args)  # type: ignore[method-assign]
    key_entry = (
        aa.pb_field_varint(1, aa.KEYCODE_MEDIA_NEXT)
        + aa.pb_field_varint(2, 1)  # down=True
        + aa.pb_field_varint(4, 0)
    )
    key_report = aa.pb_field_bytes(2, aa.pb_field_bytes(1, key_entry))
    s._handle_input(aa.MSG_INPUT_REPORT, key_report)
    assert s.current_tab == "web" and sway_calls == [("workspace number 2",)]

    # Key release (down=False) must NOT toggle tab again
    key_up = aa.pb_field_varint(1, aa.KEYCODE_MEDIA_NEXT) + aa.pb_field_varint(2, 0)
    s._handle_input(aa.MSG_INPUT_REPORT, aa.pb_field_bytes(2, aa.pb_field_bytes(1, key_up)))
    assert s.current_tab == "web" and len(sway_calls) == 1
    print("OK: Audio sink, mic PCM, sensors, and steering-wheel keys verified")


def test_starlink_full_sdr_channels() -> None:
    """Replay the real 460-byte 2023 Subaru Ascent DENSO ServiceDiscoveryResponse."""
    starlink_sdr_hex = (
        "0a4e08011a4a0803221708031002189e07200028c401300138ee05409a4e48af01"
        "22160802100218ea042000288301300138ee05409a4e487522150801100218b801"
        "2000287a300138ee0540904e486d0a1d080222190a0b5457587e7f818004848004"
        "120a08a00610c203180120000a1208031a0e080110031a080880f702101018020a"
        "1108041a0d080110011a0708807d101018010a0f08052a0b0801120708807d1010"
        "18010a29080612250a0208010a0208030a0208070a0208080a02080a0a02080d0a"
        "0208140a02081510800218000a1a080732160a1139343a30393a43393a38323a36"
        "333a31331201020a04080852000a0408094a000a11080a420d08e80710011a0608"
        "3c103c18200a17080b72130a1139343a30393a63393a38353a37303a3536120653"
        "55424152551a06417363656e742204323032332a3e445553313932313030303237"
        "363733313234346633663330336334643335356632663232353534663533366434"
        "64343220239409c98570569409c982631330003a0544454e534f422332334d5920"
        "436f636b70697420436f6e74726f6c20556e6974204d6964204d6f64656c4a056d"
        "756c7469520d463631574d4d3230332d36373068077206417363656e747800"
    )
    touch = MockTouch()
    with tempfile.TemporaryDirectory() as td:
        # Use a dummy session without starting TLS encryption by stubbing send_message
        sent: list[tuple[int, int, bytes]] = []
        rfd, wfd = os.pipe()
        try:
            cert_p = Path(td) / "c.pem"
            key_p = Path(td) / "k.pem"
            # Minimal valid self-signed cert via ensure_tls_cert if openssl exists, else test parser directly
            s = object.__new__(aa.AASession)
            s.touch = touch
            s.video_ch = None
            s.input_ch = None
            s.media_audio_ch = None
            s.speech_audio_ch = None
            s.mic_ch = None
            s.sensor_ch = None
            s.media_status_ch = None
            s.nav_status_ch = None
            s.supported_keycodes = []
            s.supported_sensors = []
            s.sensors = {}
            s.video_width = 800
            s.video_height = 480
            s.video_width_margin = 0
            s.video_height_margin = 0
            s.video_codec_type = 3
            s.video_config_index = 0
            s.media_audio_rate = 48000
            s.media_audio_bits = 16
            s.media_audio_channels = 2
            s.speech_audio_rate = 16000
            s.speech_audio_bits = 16
            s.speech_audio_channels = 1
            s.send_message = lambda ch, mt, body=b"", **kw: sent.append((ch, mt, body))  # type: ignore[method-assign]
            s._parse_service_discovery(bytes.fromhex(starlink_sdr_hex))

            assert s.video_ch == 1
            assert (s.video_width, s.video_height, s.video_width_margin, s.video_config_index) == (
                1920,
                1080,
                926,
                0,
            ), (s.video_width, s.video_height, s.video_width_margin, s.video_config_index)
            assert s.input_ch == 2 and touch.extent == (800, 450)
            assert 84 in s.supported_keycodes and 87 in s.supported_keycodes and 88 in s.supported_keycodes
            assert s.media_audio_ch == 3 and (s.media_audio_rate, s.media_audio_channels) == (48000, 2)
            assert s.speech_audio_ch == 4 and (s.speech_audio_rate, s.speech_audio_channels) == (16000, 1)
            assert s.mic_ch == 5
            assert s.sensor_ch == 6 and 10 in s.supported_sensors and 13 in s.supported_sensors
            assert s.media_status_ch == 9 and s.nav_status_ch == 10
            opened_chs = {ch for ch, mt, _ in sent if mt == aa.MSG_CHANNEL_OPEN_REQ}
            assert opened_chs == {1, 2, 3, 4, 5, 6, 9, 10}, opened_chs
            print("OK: 2023 Subaru Ascent Starlink full 460B SDR parsed (8 channels opened)")
        finally:
            os.close(rfd)
            os.close(wfd)


def main() -> int:
    test_starlink_margins_and_touch()
    test_audio_mic_sensor_and_keys()
    test_starlink_full_sdr_channels()
    # Pair of sockets emulating USB bulk IN (sender->HU) and bulk OUT (HU->sender)
    hu_sock, dev_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    dev_fd = dev_sock.fileno()
    touch = MockTouch()

    with tempfile.TemporaryDirectory() as td:
        cert, key = aa.ensure_tls_cert(Path(td))
        os.environ["AA_USE_TESTSRC"] = "1"
        session = aa.AASession(dev_fd, dev_fd, cert, key, touch, wayland_runtime_dir=td)

        # Device reader thread
        def dev_loop():
            while not session.stop_event.is_set():
                try:
                    buf = os.read(dev_fd, 65536)
                    if not buf:
                        break
                    session.feed_usb_frame(buf)
                except OSError:
                    break

        t = threading.Thread(target=dev_loop, daemon=True)
        t.start()

        # --- Head Unit (TLS Client, like f1xpl/openauto) ---
        hu_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        hu_ctx.check_hostname = False
        hu_ctx.verify_mode = ssl.CERT_NONE
        in_bio = ssl.MemoryBIO()
        out_bio = ssl.MemoryBIO()
        hu_ssl = hu_ctx.wrap_bio(in_bio, out_bio, server_side=False)

        def hu_send(
            ch: int,
            msg_type: int,
            body: bytes = b"",
            encrypt: bool = True,
            control: bool = False,
        ):
            plain = struct.pack(">H", msg_type) + body
            flags = (
                aa.FLAG_BULK
                | (aa.FLAG_ENCRYPTED if encrypt else 0)
                | (aa.FLAG_CONTROL if control else 0)
            )
            if encrypt:
                hu_ssl.write(plain)
                wire = out_bio.read()
            else:
                wire = plain
            hu_sock.sendall(struct.pack(">BBH", ch, flags, len(wire)) + wire)

        rx_bufs: dict[int, bytearray] = {}

        def hu_recv(timeout: float = 5.0) -> tuple[int, int, int, bytes]:
            hu_sock.settimeout(timeout)
            while True:
                pkt = hu_sock.recv(65536)
                ch, flags, flen = struct.unpack_from(">BBH", pkt, 0)
                ftype = flags & aa.FLAG_BULK
                off = 8 if ftype == aa.FLAG_FIRST else 4
                raw = pkt[off : off + flen]
                if flags & aa.FLAG_ENCRYPTED:
                    in_bio.write(raw)
                    plain = bytearray()
                    while True:
                        try:
                            p = hu_ssl.read(65536)
                            if not p:
                                break
                            plain.extend(p)
                        except ssl.SSLWantReadError:
                            break
                    data = bytes(plain)
                else:
                    data = raw

                if ftype == aa.FLAG_BULK:
                    return ch, flags, struct.unpack_from(">H", data, 0)[0], data[2:]
                if ftype == aa.FLAG_FIRST:
                    rx_bufs[ch] = bytearray(data)
                else:
                    rx_bufs[ch].extend(data)
                    if ftype == aa.FLAG_LAST:
                        full = bytes(rx_bufs.pop(ch))
                        return ch, flags, struct.unpack_from(">H", full, 0)[0], full[2:]

        # 1. Version exchange
        hu_send(0, aa.MSG_VERSION_REQ, struct.pack(">HH", 1, 6), encrypt=False)
        ch, flags, mtype, body = hu_recv()
        assert (ch, mtype) == (0, aa.MSG_VERSION_RESP), (ch, hex(mtype))
        assert struct.unpack(">HHH", body) == (1, 6, 0)
        print("OK: Version 1.6")

        # 2. TLS Handshake (HU = Client, Sender = Server)
        while True:
            try:
                hu_ssl.do_handshake()
                done = True
            except ssl.SSLWantReadError:
                done = False
            out = out_bio.read()
            if out:
                hu_send(0, aa.MSG_SSL_HANDSHAKE, out, encrypt=False)
            if done:
                break
            ch, flags, mtype, body = hu_recv()
            assert (ch, mtype) == (0, aa.MSG_SSL_HANDSHAKE), (ch, hex(mtype))
            in_bio.write(body)
        print("OK: TLS 1.2 handshake")

        # 3. AuthComplete -> ServiceDiscoveryRequest
        hu_send(0, aa.MSG_AUTH_COMPLETE, aa.pb_field_varint(1, 0), encrypt=False)
        ch, flags, mtype, body = hu_recv()
        assert (ch, mtype) == (0, aa.MSG_SERVICE_DISCOVERY_REQ), (ch, hex(mtype))
        assert flags & aa.FLAG_ENCRYPTED
        print("OK: ServiceDiscoveryRequest received encrypted")

        # 4. Send ServiceDiscoveryResponse (Video ch=3 480p, Input ch=4 800x480)
        video_cfg = aa.pb_field_varint(1, 1)  # _480p
        av_ch = aa.pb_field_bytes(4, video_cfg)
        desc_video = aa.pb_field_varint(1, 3) + aa.pb_field_bytes(3, av_ch)
        touch_cfg = aa.pb_field_varint(1, 800) + aa.pb_field_varint(2, 480)
        in_ch = aa.pb_field_bytes(2, touch_cfg)
        desc_input = aa.pb_field_varint(1, 4) + aa.pb_field_bytes(4, in_ch)
        sd_resp = aa.pb_field_bytes(1, desc_video) + aa.pb_field_bytes(1, desc_input)
        hu_send(0, aa.MSG_SERVICE_DISCOVERY_RESP, sd_resp, encrypt=True)

        # 5. Expect ChannelOpenRequest (with CONTROL flag) for ch 3 and ch 4
        opened = set()
        for _ in range(2):
            ch, flags, mtype, body = hu_recv()
            assert mtype == aa.MSG_CHANNEL_OPEN_REQ and (flags & aa.FLAG_CONTROL), (
                ch,
                hex(flags),
                hex(mtype),
            )
            opened.add(ch)
            hu_send(
                ch,
                aa.MSG_CHANNEL_OPEN_RESP,
                aa.pb_field_varint(1, 0),
                encrypt=True,
                control=True,
            )
        assert opened == {3, 4}, opened
        print("OK: Video (ch=3) and Input (ch=4) opened with CONTROL flag")

        # 6. Expect AVChannelSetupRequest (ch=3) and BindingRequest (ch=4)
        got_setup = False
        got_bind = False
        for _ in range(2):
            ch, flags, mtype, body = hu_recv()
            if ch == 3 and mtype == aa.MSG_AV_SETUP_REQ:
                assert body == aa.pb_field_varint(1, 3), body.hex()
                got_setup = True
                hu_send(
                    3,
                    aa.MSG_AV_SETUP_RESP,
                    aa.pb_field_varint(1, 2) + aa.pb_field_varint(2, 4),
                    encrypt=True,
                )
            elif ch == 4 and mtype == aa.MSG_INPUT_BINDING_REQ:
                got_bind = True
                hu_send(
                    4, aa.MSG_INPUT_BINDING_RESP, aa.pb_field_varint(1, 0), encrypt=True
                )
        assert got_setup and got_bind
        print("OK: Video setup + Input binding")

        # 7. Expect VideoFocusRequest -> grant focus -> expect AVStart + H.264 NALUs
        ch, flags, mtype, body = hu_recv()
        assert (ch, mtype) == (3, aa.MSG_VIDEO_FOCUS_REQ), (ch, hex(mtype))
        hu_send(3, aa.MSG_VIDEO_FOCUS_IND, aa.pb_field_varint(1, 1), encrypt=True)

        got_start = False
        got_h264_frames = 0
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and got_h264_frames < 3:
            ch, flags, mtype, body = hu_recv(timeout=3.0)
            if ch == 3 and mtype == aa.MSG_AV_START_IND:
                got_start = True
            elif ch == 3 and mtype == aa.MSG_AV_MEDIA:
                assert body.startswith(b"\x00\x00\x00\x01")
            elif ch == 3 and mtype == aa.MSG_AV_MEDIA_WITH_TS:
                nal = body[8:]
                assert nal.startswith(b"\x00\x00\x00\x01")
                got_h264_frames += 1
                hu_send(
                    3,
                    aa.MSG_AV_ACK,
                    aa.pb_field_varint(1, 0) + aa.pb_field_varint(2, 1),
                    encrypt=True,
                )
        assert got_start and got_h264_frames >= 3, (got_start, got_h264_frames)
        print(f"OK: Received AVStart + {got_h264_frames} Annex-B H.264 video frames")

        # 8. Send TouchEvent (PRESS at 400, 240) and verify touch injection
        tloc = (
            aa.pb_field_varint(1, 400)
            + aa.pb_field_varint(2, 240)
            + aa.pb_field_varint(3, 0)
        )
        tev = aa.pb_field_bytes(1, tloc) + aa.pb_field_varint(3, 0)
        hu_send(4, aa.MSG_INPUT_REPORT, aa.pb_field_bytes(3, tev), encrypt=True)
        time.sleep(0.2)
        assert touch.extent == (800, 480), touch.extent
        assert (400, 240, 0) in touch.events, touch.events
        print("OK: TouchEvent (400, 240, PRESS) delivered to pointer injector")

        # 9. Plain PingRequest -> Plain PingResponse
        hu_send(0, aa.MSG_PING_REQ, aa.pb_field_varint(1, 123456), encrypt=False)
        for _ in range(10):
            ch, flags, mtype, body = hu_recv(timeout=2.0)
            if ch == 0 and mtype == aa.MSG_PING_RESP:
                assert not (flags & aa.FLAG_ENCRYPTED)
                print("OK: Plain Ping/Pong")
                break
        else:
            raise AssertionError("Did not receive PingResponse")

        session.stop_event.set()
        session.stop_video()
        hu_sock.close()
        dev_sock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
