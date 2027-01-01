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

import aa_carplay_bridge as cp
import aa_phone_bridge as bridge
import aa_sender as aa
import aap_proto as aap


def connect_viewer(pbridge: bridge.AAPhoneBridge, path: str) -> socket.socket:
    """Connect a Sway viewer and wait until the bridge sends frames to it.

    The bridge makes the socket in a thread, so the socket can be missing at first. connect()
    returns before the bridge adds the viewer, and a frame that the phone sends before that does
    not go to the viewer.
    """
    deadline = time.monotonic() + 10.0
    viewers = len(pbridge.viewer_queues)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(10.0)
    while sock.connect_ex(path) != 0:
        assert time.monotonic() < deadline, "the bridge did not make the viewer socket"
        time.sleep(0.01)
    while len(pbridge.viewer_queues) == viewers:
        assert time.monotonic() < deadline, "the bridge did not add the viewer"
        time.sleep(0.01)
    return sock


def close_session(
    session: aa.AASession, hu_sock: socket.socket, dev_sock: socket.socket
) -> None:
    """Stop a session and its USB sockets.

    The threads of the session can run for a short time after this, and they use the number of the
    dev_sock file descriptor. Thus do not close it: the socket of the next test would get the same
    number, and the old session would write to it.
    """
    session.stop_event.set()
    session.stop_video()
    dev_sock.shutdown(socket.SHUT_RDWR)
    dev_sock.detach()
    hu_sock.close()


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
    """Verify 2023 Subaru Ascent Starlink portrait margin & touch mapping (active & padded modes)."""
    # Real 2023 Ascent Starlink advertises legacy touch=(800, 450) while negotiating
    # 1920x1080 with margin=926x0 (active 994x1080) and emitting TouchEvents in active
    # viewport space (0..994, 0..1080) with margins already stripped.
    vp = aa.WaylandVirtualPointer()
    vp.set_extent(800, 450)
    vp.set_margins(1920, 1080, 926, 0)
    assert vp.map_point(23, 34) == (23, 34, 994, 1080)
    assert vp.map_point(497, 540) == (497, 540, 994, 1080)
    assert vp.map_point(814, 759) == (814, 759, 994, 1080)
    assert vp.map_point(716, 929) == (716, 929, 994, 1080)
    assert vp.map_point(1200, 1200) == (994, 1080, 994, 1080)

    # Explicit padded mode (e.g. head unit sending touches in full padded letterbox space)
    vp_pad = aa.WaylandVirtualPointer()
    vp_pad.touch_space = "padded"
    vp_pad.set_extent(800, 450)
    vp_pad.set_margins(1920, 1080, 926, 0)
    cx_l, cy_t, ex, ey = vp_pad.map_point(193, 0)
    assert (cx_l, cy_t, ex, ey) == (0, 0, 414, 450), (cx_l, cy_t, ex, ey)
    cx_c, cy_c, _, _ = vp_pad.map_point(400, 225)
    assert abs(cx_c - 207) <= 1 and cy_c == 225, (cx_c, cy_c)
    cx_r, cy_b, _, _ = vp_pad.map_point(607, 450)
    assert (cx_r, cy_b) == (414, 450), (cx_r, cy_b)
    cx_oob_l, cy_oob_t, _, _ = vp_pad.map_point(0, -10)
    assert (cx_oob_l, cy_oob_t) == (0, 0), (cx_oob_l, cy_oob_t)
    cx_oob_r, cy_oob_b, _, _ = vp_pad.map_point(800, 600)
    assert (cx_oob_r, cy_oob_b) == (414, 450), (cx_oob_r, cy_oob_b)

    # Auto mode with full-frame touch extent (1920x1080) starts padded, and self-heals to
    # active space if a touch lands inside the supposed left margin (x < offset/2).
    vp_auto = aa.WaylandVirtualPointer()
    vp_auto.set_extent(1920, 1080)
    vp_auto.set_margins(1920, 1080, 926, 0)
    assert vp_auto.map_point(960, 540) == (497, 540, 994, 1080)
    assert vp_auto.map_point(23, 34) == (23, 34, 994, 1080)
    print(
        "OK: Subaru Starlink portrait touch mapping verified (active auto-detect, padded, self-heal)"
    )


def _make_stub_session() -> tuple[aa.AASession, list[tuple[int, int, bytes]]]:
    sent: list[tuple[int, int, bytes]] = []
    s = object.__new__(aa.AASession)
    s.touch = MockTouch()
    s.video_ch = None
    s.input_ch = 2
    s.media_audio_ch = 3
    s.speech_audio_ch = 4
    s.system_audio_ch = 8
    s.mic_ch = 5
    s.sensor_ch = 6
    s.bt_ch = 7
    s.car_bt_mac = "94:09:C9:82:63:13"
    s.bt_ready = False
    s.media_browser_ch = None
    s.media_browser_ready = False
    s.media_status_ch = 9
    s.nav_status_ch = 10
    s.wifi_proj_ch = 11
    s.wifi_proj_ready = False
    s.car_wifi_bssid = ""
    s.supported_keycodes = [
        aa.KEYCODE_SEARCH,
        aa.KEYCODE_MEDIA_NEXT,
        aa.KEYCODE_MEDIA_PREVIOUS,
    ]
    s.supported_sensors = [
        aa.SENSOR_SPEED,
        aa.SENSOR_PARKING_BRAKE,
        aa.SENSOR_GEAR,
        aa.SENSOR_NIGHT_MODE,
        aa.SENSOR_DRIVING_STATUS,
    ]
    s.sensors = {}
    s.current_tab = "hud"
    s.display_mode = "sway"
    s.phone_bridge = None
    s.carplay_bridge = None
    s.last_key_event = None
    s.last_touch_event = None
    s.media_audio_max_unacked = 4
    s.speech_audio_max_unacked = 4
    s.system_audio_max_unacked = 4
    s.media_audio_unacked = 2
    s.speech_audio_unacked = 1
    s.system_audio_unacked = 1
    s.media_audio_ready = False
    s.speech_audio_ready = False
    s.system_audio_ready = False
    s.audio_ack_event = threading.Event()
    s.speech_ack_event = threading.Event()
    s.system_ack_event = threading.Event()
    s.mic_ready = False
    s.mic_forwarded_to_phone = False
    s.mic_open_event = threading.Event()
    s.mic_lock = threading.Lock()
    s.mic_recording = False
    s.mic_buf = bytearray()
    s.ui_config_updates = {}
    s.video_width = 1920
    s.video_height = 1080
    s.video_width_margin = 926
    s.video_height_margin = 0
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
    s._handle_audio_sink(
        3,
        aa.MSG_AV_SETUP_RESP,
        aa.pb_field_varint(1, 2) + aa.pb_field_varint(2, 6),
        is_speech=False,
    )
    assert s.media_audio_ready is True and s.media_audio_max_unacked == 6
    s._handle_audio_sink(3, aa.MSG_AV_ACK, b"", is_speech=False)
    assert s.media_audio_unacked == 1 and s.audio_ack_event.is_set()

    s._handle_audio_sink(4, aa.MSG_CHANNEL_OPEN_RESP, b"", is_speech=True)
    s._handle_audio_sink(
        4, aa.MSG_AV_SETUP_RESP, aa.pb_field_varint(2, 3), is_speech=True
    )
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
    sub_types = [
        next(iter(aa.pb_iter_fields(b)))[2]
        for ch, mt, b in sent
        if ch == 6 and mt == aa.MSG_SENSOR_START_REQ
    ]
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
    s._handle_input(
        aa.MSG_INPUT_REPORT, aa.pb_field_bytes(2, aa.pb_field_bytes(1, key_up))
    )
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
    sent: list[tuple[int, int, bytes]] = []
    s = object.__new__(aa.AASession)
    s.touch = touch
    s.phone_bridge = None
    s.carplay_bridge = None
    s.video_ch = None
    s.input_ch = None
    s.media_audio_ch = None
    s.speech_audio_ch = None
    s.system_audio_ch = None
    s.mic_ch = None
    s.sensor_ch = None
    s.bt_ch = None
    s.car_bt_mac = ""
    s.media_browser_ch = None
    s.media_status_ch = None
    s.nav_status_ch = None
    s.wifi_proj_ch = None
    s.car_wifi_bssid = ""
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
    s.system_audio_rate = 16000
    s.system_audio_bits = 16
    s.system_audio_channels = 1
    s.send_message = lambda ch, mt, body=b"", **kw: sent.append((ch, mt, body))  # type: ignore[method-assign]
    s._parse_service_discovery(bytes.fromhex(starlink_sdr_hex))

    assert s.video_ch == 1
    assert (
        s.video_width,
        s.video_height,
        s.video_width_margin,
        s.video_config_index,
    ) == (
        1920,
        1080,
        926,
        0,
    ), (s.video_width, s.video_height, s.video_width_margin, s.video_config_index)
    assert s.input_ch == 2 and touch.extent == (800, 450)
    assert (
        84 in s.supported_keycodes
        and 87 in s.supported_keycodes
        and 88 in s.supported_keycodes
    )
    assert s.media_audio_ch == 3 and (s.media_audio_rate, s.media_audio_channels) == (
        48000,
        2,
    )
    assert s.speech_audio_ch == 4 and (
        s.speech_audio_rate,
        s.speech_audio_channels,
    ) == (16000, 1)
    assert s.mic_ch == 5
    assert s.sensor_ch == 6 and 10 in s.supported_sensors and 13 in s.supported_sensors
    assert s.bt_ch == 7 and s.car_bt_mac == "94:09:C9:82:63:13", (s.bt_ch, s.car_bt_mac)
    assert s.media_browser_ch == 8
    assert s.media_status_ch == 9 and s.nav_status_ch == 10
    assert s.wifi_proj_ch == 11 and s.car_wifi_bssid == "94:09:c9:85:70:56", (
        s.wifi_proj_ch,
        s.car_wifi_bssid,
    )
    opened_chs = {ch for ch, mt, _ in sent if mt == aa.MSG_CHANNEL_OPEN_REQ}
    assert opened_chs == {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11}, opened_chs
    print(
        "OK: 2023 Subaru Ascent Starlink full 460B SDR parsed (all 11 channels incl. BT/MediaBrowser/WiFi opened)"
    )


def test_aap_17_features() -> None:
    """Verify AAP 1.7 resolutions, UpdateUiConfigRequest/Reply, multi-touch, system audio & BT."""
    # 1. All 10 AAP 1.7 landscape & portrait resolutions present
    assert aap.VIDEO_RES_MAP[4] == (2560, 1440)
    assert aap.VIDEO_RES_MAP[5] == (3840, 2160)
    assert aap.VIDEO_RES_MAP[8] == (1080, 1920)
    assert aap.VIDEO_RES_MAP[10] == (2160, 3840)

    # 2. Multi-touch roundtrip
    pts = [aap.TouchPointer(120, 240, 0), aap.TouchPointer(600, 350, 1)]
    raw_tev = aap.build_touch_event(pts, aap.TOUCH_ACTION_POINTER_DOWN, action_index=1)
    parsed_pts, idx, act = aap.parse_touch_event(raw_tev)
    assert parsed_pts == pts and idx == 1 and act == aap.TOUCH_ACTION_POINTER_DOWN

    # 3. AAP 1.7 UpdateUiConfigRequest (0x8009) -> UpdateUiConfigReply (0x800A) + margin update
    s, sent = _make_stub_session()
    s.video_ch = 1
    margins = (
        aap.pb_field_varint(1, 20)
        + aap.pb_field_varint(2, 40)
        + aap.pb_field_varint(3, 400)
        + aap.pb_field_varint(4, 400)
    )
    ui_req = aap.pb_field_bytes(1, aap.pb_field_bytes(1, margins))
    s._handle_video(aap.MSG_UPDATE_UI_CONFIG_REQ, ui_req)
    assert (s.video_width_margin, s.video_height_margin) == (800, 60)
    assert sent[-1][0] == 1 and sent[-1][1] == aap.MSG_UPDATE_UI_CONFIG_REPLY

    # 4. System Audio Sink & Bluetooth Pairing Response
    sent.clear()
    s._handle_audio_sink(8, aap.MSG_CHANNEL_OPEN_RESP, b"", stream="system")
    assert sent[-1] == (8, aap.MSG_AV_SETUP_REQ, aap.pb_field_varint(1, 1))
    s._handle_audio_sink(
        8, aap.MSG_AV_SETUP_RESP, aap.pb_field_varint(2, 4), stream="system"
    )
    assert s.system_audio_ready is True

    s._handle_bluetooth(aap.MSG_CHANNEL_OPEN_RESP, b"")
    assert s.bt_ready is True
    s._handle_bluetooth(aap.MSG_BT_PAIRING_REQ, b"")
    assert sent[-1][0] == 7 and sent[-1][1] == aap.MSG_BT_PAIRING_RESP
    print(
        "OK: AAP 1.7 resolutions, UpdateUiConfig, multi-touch, system audio & BT verified"
    )


def test_wpp_rfcomm_handshake() -> None:
    """Verify Wireless Android Auto Bluetooth RFCOMM WPP handshake protobuf sequence."""
    hu_sock, phone_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    ap_cfg = bridge.WirelessAPConfig(
        ip_address="10.43.0.1",
        tcp_port=5288,
        ssid="nixpilot-orin-aa",
        passphrase="test-wpa2-passphrase",
        bssid="02:AA:BB:CC:DD:EE",
        psk_file="",
        ap_interface="nonexistent0",
    )
    hu_result: dict[str, object] = {}

    def hu_worker() -> None:
        hu_result.update(bridge.run_wpp_rfcomm_handshake(hu_sock, ap_cfg, timeout=5.0))

    t = threading.Thread(target=hu_worker, daemon=True)
    t.start()

    try:
        phone_sock.settimeout(3.0)
        buf = phone_sock.recv(4096)
        parsed = aap.unpack_wpp_frame(buf)
        assert parsed is not None
        msg_id, payload, _ = parsed
        assert msg_id == aap.WPP_WIFI_START_REQ
        fields = {f: v for f, _, v in aap.pb_iter_fields(payload)}
        assert fields[1] == b"10.43.0.1" and fields[2] == 5288

        # Phone asks for Wi-Fi credentials
        phone_sock.sendall(aap.pack_wpp_frame(aap.WPP_WIFI_INFO_REQ, b""))
        buf = phone_sock.recv(4096)
        parsed = aap.unpack_wpp_frame(buf)
        assert parsed is not None
        msg_id, payload, _ = parsed
        assert msg_id == aap.WPP_WIFI_INFO_RESP
        info = {f: v for f, _, v in aap.pb_iter_fields(payload)}
        assert info[1] == b"nixpilot-orin-aa"
        assert info[2] == b"test-wpa2-passphrase"
        assert info[3] == b"02:AA:BB:CC:DD:EE"
        assert info[4] == aap.WPP_SECURITY_WPA2_PERSONAL

        # Phone confirms start + Wi-Fi connected
        phone_sock.sendall(
            aap.pack_wpp_frame(
                aap.WPP_WIFI_START_RESP,
                aap.pb_field_str(1, "10.43.0.10")
                + aap.pb_field_varint(2, 5288)
                + aap.pb_field_varint(3, 0),
            )
            + aap.pack_wpp_frame(aap.WPP_WIFI_CONNECT_STATUS, aap.pb_field_varint(1, 0))
        )
        t.join(timeout=3.0)
        assert hu_result.get("sent_wifi_info") is True
        assert hu_result.get("connect_status") == 0
        print("OK: Wireless Android Auto Bluetooth RFCOMM WPP handshake verified")
    finally:
        hu_sock.close()
        phone_sock.close()


def test_phone_bridge_dual_mode_e2e() -> None:
    """Full 3-party E2E: Mock Phone (AAP 1.7) <-> Orin NX PhoneBridge <-> AASession <-> Mock Car HU."""
    hu_sock, dev_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    dev_fd = dev_sock.fileno()
    touch = MockTouch()

    with tempfile.TemporaryDirectory() as td:
        cert, key = aa.ensure_tls_cert(Path(td))
        os.environ["AA_USE_TESTSRC"] = "1"
        session = aa.AASession(dev_fd, dev_fd, cert, key, touch, wayland_runtime_dir=td)

        # Pick an ephemeral localhost TCP port for Wireless AA PhoneBridge
        probe_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe_sock.bind(("127.0.0.1", 0))
        tcp_port = probe_sock.getsockname()[1]
        probe_sock.close()

        video_sock_path = os.path.join(td, "phone-video.sock")
        input_sock_path = os.path.join(td, "phone-input.sock")
        pbridge = bridge.AAPhoneBridge(
            profile=bridge.PhoneHeadUnitProfile(
                video_width=800,
                video_height=480,
                width_margin=0,
                height_margin=0,
                touch_width=800,
                touch_height=480,
            ),
            ap_cfg=bridge.WirelessAPConfig(
                ip_address="127.0.0.1", tcp_port=tcp_port, psk_file=""
            ),
            dhu_cert=cert,
            dhu_key=key,
            enable_wireless=True,
            enable_usb_host=False,
            video_sock_path=video_sock_path,
            input_sock_path=input_sock_path,
        )
        session.attach_phone_bridge(pbridge)
        pbridge.start()

        # Device reader thread for AASession <-> Car HU
        def dev_loop() -> None:
            while not session.stop_event.is_set():
                try:
                    buf = os.read(dev_fd, 65536)
                    if not buf:
                        break
                    session.feed_usb_frame(buf)
                except OSError:
                    break

        threading.Thread(target=dev_loop, daemon=True).start()

        # --- Bring up Mock Car Head Unit (AAP 1.7) <-> AASession ---
        hu_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        hu_ctx.check_hostname = False
        hu_ctx.verify_mode = ssl.CERT_NONE
        hu_in, hu_out = ssl.MemoryBIO(), ssl.MemoryBIO()
        hu_ssl = hu_ctx.wrap_bio(hu_in, hu_out, server_side=False)

        def hu_send(
            ch: int,
            msg_type: int,
            body: bytes = b"",
            encrypt: bool = True,
            control: bool = False,
        ) -> None:
            plain = struct.pack(">H", msg_type) + body
            flags = (
                aap.FLAG_BULK
                | (aap.FLAG_ENCRYPTED if encrypt else 0)
                | (aap.FLAG_CONTROL if control else 0)
            )
            if encrypt:
                hu_ssl.write(plain)
                wire = hu_out.read()
            else:
                wire = plain
            hu_sock.sendall(struct.pack(">BBH", ch, flags, len(wire)) + wire)

        hu_rx: dict[int, bytearray] = {}

        def hu_recv(timeout: float = 4.0) -> tuple[int, int, int, bytes]:
            hu_sock.settimeout(timeout)
            while True:
                pkt = hu_sock.recv(65536)
                ch, flags, flen = struct.unpack_from(">BBH", pkt, 0)
                ftype = flags & aap.FLAG_BULK
                off = 8 if ftype == aap.FLAG_FIRST else 4
                raw = pkt[off : off + flen]
                if flags & aap.FLAG_ENCRYPTED:
                    hu_in.write(raw)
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
                if ftype == aap.FLAG_BULK:
                    return ch, flags, struct.unpack_from(">H", data, 0)[0], data[2:]
                if ftype == aap.FLAG_FIRST:
                    hu_rx[ch] = bytearray(data)
                else:
                    hu_rx[ch].extend(data)
                    if ftype == aap.FLAG_LAST:
                        full = bytes(hu_rx.pop(ch))
                        return ch, flags, struct.unpack_from(">H", full, 0)[0], full[2:]

        # Car HU Version 1.7 + TLS 1.2 + ServiceDiscovery (Video=1, Input=2, MediaAudio=3, Sensor=6, NavCluster=10)
        hu_send(0, aap.MSG_VERSION_REQ, struct.pack(">HH", 1, 7), encrypt=False)
        ch, _, mt, body = hu_recv()
        assert (ch, mt) == (0, aap.MSG_VERSION_RESP) and struct.unpack(
            ">HHH", body
        ) == (1, 7, 0)

        while True:
            try:
                hu_ssl.do_handshake()
                done = True
            except ssl.SSLWantReadError:
                done = False
            out = hu_out.read()
            if out:
                hu_send(0, aap.MSG_SSL_HANDSHAKE, out, encrypt=False)
            if done:
                break
            _, _, _, body = hu_recv()
            hu_in.write(body)

        hu_send(0, aap.MSG_AUTH_COMPLETE, aap.pb_field_varint(1, 0), encrypt=False)
        _, _, mt, _ = hu_recv()
        assert mt == aap.MSG_SERVICE_DISCOVERY_REQ

        car_profile = bridge.PhoneHeadUnitProfile(
            video_width=800,
            video_height=480,
            width_margin=0,
            height_margin=0,
            touch_width=800,
            touch_height=480,
        )
        hu_send(
            0,
            aap.MSG_SERVICE_DISCOVERY_RESP,
            car_profile.build_service_discovery_response(),
            encrypt=True,
        )

        # Drain channel opens + setups + grant VideoFocus on car HU
        car_focused = False
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and not car_focused:
            ch, _flags, mt, body = hu_recv(timeout=2.0)
            if mt == aap.MSG_CHANNEL_OPEN_REQ:
                hu_send(
                    ch,
                    aap.MSG_CHANNEL_OPEN_RESP,
                    aap.pb_field_varint(1, 0),
                    control=True,
                )
            elif mt == aap.MSG_AV_SETUP_REQ:
                hu_send(
                    ch,
                    aap.MSG_AV_SETUP_RESP,
                    aap.pb_field_varint(1, 2) + aap.pb_field_varint(2, 4),
                )
            elif mt == aap.MSG_INPUT_BINDING_REQ:
                hu_send(ch, aap.MSG_INPUT_BINDING_RESP, aap.pb_field_varint(1, 0))
            elif mt == aap.MSG_VIDEO_FOCUS_REQ:
                hu_send(ch, aap.MSG_VIDEO_FOCUS_IND, aap.pb_field_varint(1, 1))
                car_focused = True
            elif mt == aap.MSG_SENSOR_START_REQ:
                hu_send(ch, aap.MSG_SENSOR_START_RESP, aap.pb_field_varint(1, 0))
        assert car_focused

        # --- Connect Mock Real Android Phone (AAP 1.7 TLS Server) over TCP to PhoneBridge ---
        for _ in range(30):
            if pbridge.tcp_listening:
                break
            time.sleep(0.05)
        assert pbridge.tcp_listening

        phone_sock = socket.create_connection(("127.0.0.1", tcp_port), timeout=3.0)
        phone_transport = bridge.TcpAAPTransport(phone_sock, peer="mock-phone")
        ph_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ph_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ph_ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        ph_ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
        ph_in, ph_out = ssl.MemoryBIO(), ssl.MemoryBIO()
        ph_ssl = ph_ctx.wrap_bio(ph_in, ph_out, server_side=True)

        def ph_send(
            ch: int,
            msg_type: int,
            body: bytes = b"",
            encrypt: bool = True,
            control: bool = False,
        ) -> None:
            plain = struct.pack(">H", msg_type) + body
            flags = (
                aap.FLAG_BULK
                | (aap.FLAG_ENCRYPTED if encrypt else 0)
                | (aap.FLAG_CONTROL if control else 0)
            )
            if encrypt:
                ph_ssl.write(plain)
                wire = ph_out.read()
            else:
                wire = plain
            phone_transport.write_frame(
                struct.pack(">BBH", ch, flags, len(wire)) + wire
            )

        def ph_recv(timeout: float = 3.0) -> tuple[int, int, int, bytes]:
            pkt = phone_transport.read_frame(timeout=timeout)
            assert pkt is not None
            ch, flags, flen = struct.unpack_from(">BBH", pkt, 0)
            off = 8 if (flags & aap.FLAG_BULK) == aap.FLAG_FIRST else 4
            raw = pkt[off : off + flen]
            if flags & aap.FLAG_ENCRYPTED:
                ph_in.write(raw)
                plain = bytearray()
                while True:
                    try:
                        p = ph_ssl.read(65536)
                        if not p:
                            break
                        plain.extend(p)
                    except ssl.SSLWantReadError:
                        break
                data = bytes(plain)
            else:
                data = raw
            return ch, flags, struct.unpack_from(">H", data, 0)[0], data[2:]

        # Phone <-> PhoneBridge AAP 1.7 + mTLS handshake
        ch, _, mt, body = ph_recv()
        assert (ch, mt) == (0, aap.MSG_VERSION_REQ) and struct.unpack(">HH", body) == (
            1,
            7,
        )
        ph_send(0, aap.MSG_VERSION_RESP, struct.pack(">HHH", 1, 7, 0), encrypt=False)

        while True:
            ch, _, mt, body = ph_recv()
            assert mt == aap.MSG_SSL_HANDSHAKE
            ph_in.write(body)
            try:
                ph_ssl.do_handshake()
                done = True
            except ssl.SSLWantReadError:
                done = False
            out = ph_out.read()
            if out:
                ph_send(0, aap.MSG_SSL_HANDSHAKE, out, encrypt=False)
            if done:
                break

        ch, _, mt, _ = ph_recv()
        assert (ch, mt) == (0, aap.MSG_AUTH_COMPLETE)
        ph_send(
            0,
            aap.MSG_SERVICE_DISCOVERY_REQ,
            aap.pb_field_str(4, "Pixel 9 Pro") + aap.pb_field_str(5, "pixel-9"),
        )
        ch, _, mt, _ = ph_recv()
        assert (ch, mt) == (0, aap.MSG_SERVICE_DISCOVERY_RESP)

        # Phone opens Video(1), Input(2), MediaAudio(3), Sensor(6), ClusterNav(10)
        for c in (1, 2, 3, 6, 10):
            ph_send(
                c, aap.MSG_CHANNEL_OPEN_REQ, aap.pb_field_varint(2, c), control=True
            )
            rc, _, rmt, _ = ph_recv()
            assert (rc, rmt) == (c, aap.MSG_CHANNEL_OPEN_RESP)

        # Connect a Sway viewer client to phone-video.sock to verify Sway AA tab streaming
        viewer_sock = connect_viewer(pbridge, video_sock_path)

        # Phone sends SPS/PPS + synthetic IDR NALU marker
        phone_sps_pps = b"\x00\x00\x00\x01\x67PHONE_SPS\x00\x00\x00\x01\x68PHONE_PPS"
        phone_idr = b"\x00\x00\x00\x01\x65PHONE_RAW_PASSTHROUGH_FRAME"
        ph_send(1, aap.MSG_AV_MEDIA, phone_sps_pps)
        assert ph_recv()[2] == aap.MSG_AV_ACK
        ph_send(1, aap.MSG_AV_MEDIA_WITH_TS, struct.pack(">Q", 999000) + phone_idr)
        assert ph_recv()[2] == aap.MSG_AV_ACK

        # 1. Verify Sway AA viewer socket received raw H.264 bytes in "sway" mode
        viewer_bytes = b""
        while b"PHONE_RAW_PASSTHROUGH_FRAME" not in viewer_bytes:
            viewer_bytes += viewer_sock.recv(4096)
        assert (
            b"PHONE_SPS" in viewer_bytes
            and b"PHONE_RAW_PASSTHROUGH_FRAME" in viewer_bytes
        )
        print("OK: Sway AA phone viewer socket received live H.264 stream")

        # 2. Toggle into Native Zero-Reencode Passthrough mode!
        res = session.set_display_mode("passthrough")
        assert res == {
            "ok": True,
            "mode": "passthrough",
            "source": "android_auto",
        }, res
        # Drain the VideoFocus refresh sent by PhoneBridge
        fch, _, fmt, _ = ph_recv()
        assert (fch, fmt) == (1, aap.MSG_VIDEO_FOCUS_IND)

        # Send a fresh phone frame + cluster nav + media PCM and verify Car HU receives them directly!
        phone_idr2 = b"\x00\x00\x00\x01\x65PASSTHROUGH_ZERO_REENCODE_OK"
        ph_send(1, aap.MSG_AV_MEDIA_WITH_TS, struct.pack(">Q", 1001000) + phone_idr2)
        assert ph_recv()[2] == aap.MSG_AV_ACK
        ph_send(10, aap.MSG_NAV_STATUS, aap.pb_field_varint(1, 1))
        ph_send(
            3,
            aap.MSG_AV_MEDIA_WITH_TS,
            struct.pack(">Q", 1002000) + b"\x11\x22\x33\x44",
        )
        assert ph_recv()[2] == aap.MSG_AV_ACK

        got_phone_video = False
        got_phone_nav = False
        got_phone_audio = False
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not (
            got_phone_video and got_phone_nav and got_phone_audio
        ):
            ch, _, mt, body = hu_recv(timeout=2.0)
            if (
                ch == 1
                and mt == aap.MSG_AV_MEDIA_WITH_TS
                and b"PASSTHROUGH_ZERO_REENCODE_OK" in body
            ):
                got_phone_video = True
            elif ch == 10 and mt == aap.MSG_NAV_STATUS:
                got_phone_nav = True
            elif (
                ch == 3
                and mt == aap.MSG_AV_MEDIA_WITH_TS
                and body[8:] == b"\x11\x22\x33\x44"
            ):
                got_phone_audio = True
        assert got_phone_video and got_phone_nav and got_phone_audio, (
            got_phone_video,
            got_phone_nav,
            got_phone_audio,
        )
        print(
            "OK: Zero-reencode Passthrough video + phone audio + cluster nav delivered to Car HU"
        )

        # 3. Multi-touch from Car HU in passthrough mode forwards straight to Mock Phone!
        pts = [aap.TouchPointer(400, 240, 0), aap.TouchPointer(500, 300, 1)]
        hu_send(
            2,
            aap.MSG_INPUT_REPORT,
            aap.build_input_touch_report(pts, aap.TOUCH_ACTION_DOWN, 1234),
        )
        pch, _, pmt, pbody = ph_recv()
        assert (pch, pmt) == (2, aap.MSG_INPUT_REPORT)
        assert b"" != pbody
        print(
            "OK: Car multi-touch forwarded directly to connected phone in Passthrough mode"
        )

        # 4. Car SensorEventIndication (night mode=True) forwards straight to Mock Phone!
        hu_send(
            6,
            aap.MSG_SENSOR_EVENT_IND,
            aap.pb_field_bytes(aap.SENSOR_NIGHT_MODE, aap.pb_field_varint(1, 1)),
        )
        sch, _, smt, _ = ph_recv()
        assert (sch, smt) == (6, aap.MSG_SENSOR_EVENT_IND)
        print("OK: Car night-mode sensor forwarded live to connected phone")

        # 5. Double-tap top-left escape corner returns from Passthrough -> Sway automatically!
        corner = [aap.TouchPointer(10, 10, 0)]
        hu_send(
            2,
            aap.MSG_INPUT_REPORT,
            aap.build_input_touch_report(corner, aap.TOUCH_ACTION_DOWN, 2000),
        )
        time.sleep(0.05)
        hu_send(
            2,
            aap.MSG_INPUT_REPORT,
            aap.build_input_touch_report(corner, aap.TOUCH_ACTION_DOWN, 2050),
        )
        for _ in range(30):
            if session.display_mode == "sway":
                break
            time.sleep(0.05)
        assert session.display_mode == "sway", session.display_mode
        assert pbridge.connected is True  # Phone stays connected while back in Sway!
        print(
            "OK: Top-left corner double-tap exited Passthrough -> Sway without dropping phone"
        )

        # 6. Disconnecting phone while in Passthrough auto-falls back to Sway!
        assert session.set_display_mode("passthrough")["ok"] is True
        phone_transport.close()
        for _ in range(40):
            if session.display_mode == "sway":
                break
            time.sleep(0.05)
        assert session.display_mode == "sway"
        print("OK: Phone disconnect auto-fell back from Passthrough -> Sway")

        viewer_sock.close()
        pbridge.stop()
        close_session(session, hu_sock, dev_sock)


def test_carplay_bridge_dual_mode_e2e() -> None:
    """Full E2E: Mock CarlinKit CPC200-CCPA CarPlay dongle <-> CarPlayBridge <-> AASession <-> Mock Car HU."""
    hu_sock, dev_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    dev_fd = dev_sock.fileno()
    dongle_sock, host_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    touch = MockTouch()

    with tempfile.TemporaryDirectory() as td:
        cert, key = aa.ensure_tls_cert(Path(td))
        os.environ["AA_USE_TESTSRC"] = "1"
        session = aa.AASession(dev_fd, dev_fd, cert, key, touch, wayland_runtime_dir=td)

        # Attach both PhoneBridge (for shared Sway viewer socket) and CarPlayBridge
        video_sock_path = os.path.join(td, "cp-video.sock")
        input_sock_path = os.path.join(td, "cp-input.sock")
        pbridge = bridge.AAPhoneBridge(
            profile=bridge.PhoneHeadUnitProfile(),
            enable_wireless=False,
            enable_usb_host=False,
            video_sock_path=video_sock_path,
            input_sock_path=input_sock_path,
        )
        cpbridge = cp.CarPlayBridge(
            cfg=cp.CarPlayConfig(width=800, height=480, fps=30),
            enable_usb_watcher=False,
        )
        session.attach_phone_bridge(pbridge)
        session.attach_carplay_bridge(cpbridge)
        pbridge.start()

        def dev_loop() -> None:
            while not session.stop_event.is_set():
                try:
                    buf = os.read(dev_fd, 65536)
                    if not buf:
                        break
                    session.feed_usb_frame(buf)
                except OSError:
                    break

        threading.Thread(target=dev_loop, daemon=True).start()

        # Start CarPlayBridge session on socketpair
        cp_transport = cp.SocketCarPlayTransport(host_sock, name="mock-cpc200")
        threading.Thread(
            target=cpbridge.attach_transport, args=(cp_transport,), daemon=True
        ).start()

        def dongle_recv(timeout: float = 3.0) -> tuple[int, bytes]:
            dongle_sock.settimeout(timeout)
            hdr = b""
            while len(hdr) < 16:
                hdr += dongle_sock.recv(16 - len(hdr))
            parsed = cp.unpack_autobox_header(hdr)
            assert parsed is not None
            mtype, plen = parsed
            body = b""
            while len(body) < plen:
                body += dongle_sock.recv(plen - len(body))
            return mtype, body

        def dongle_send(mtype: int, payload: bytes = b"") -> None:
            dongle_sock.sendall(cp.pack_autobox_msg(mtype, payload))

        # 1. Verify dongle init sequence (Open + BoxSettings + 5GHz + WiFiEnable)
        seen_init: set[int] = set()
        seen_cmds: set[int] = set()
        for _ in range(11):
            mt, payload = dongle_recv()
            seen_init.add(mt)
            if mt == cp.MSG_COMMAND and len(payload) >= 4:
                seen_cmds.add(struct.unpack_from("<I", payload, 0)[0])
        assert cp.MSG_OPEN in seen_init and cp.MSG_BOX_SETTINGS in seen_init
        assert cp.CMD_WIFI_5G in seen_cmds and cp.CMD_WIFI_ENABLE in seen_cmds
        print(
            "OK: CarlinKit CPC200-CCPA init sequence (Open/BoxSettings/5GHz/WiFiEnable) verified"
        )

        # 2. Bring up Mock Car HU <-> AASession (AAP 1.7)
        hu_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        hu_ctx.check_hostname = False
        hu_ctx.verify_mode = ssl.CERT_NONE
        hu_in, hu_out = ssl.MemoryBIO(), ssl.MemoryBIO()
        hu_ssl = hu_ctx.wrap_bio(hu_in, hu_out, server_side=False)

        def hu_send(
            ch: int,
            msg_type: int,
            body: bytes = b"",
            encrypt: bool = True,
            control: bool = False,
        ) -> None:
            plain = struct.pack(">H", msg_type) + body
            flags = (
                aap.FLAG_BULK
                | (aap.FLAG_ENCRYPTED if encrypt else 0)
                | (aap.FLAG_CONTROL if control else 0)
            )
            if encrypt:
                hu_ssl.write(plain)
                wire = hu_out.read()
            else:
                wire = plain
            hu_sock.sendall(struct.pack(">BBH", ch, flags, len(wire)) + wire)

        hu_rx: dict[int, bytearray] = {}

        def hu_recv(timeout: float = 3.0) -> tuple[int, int, int, bytes]:
            hu_sock.settimeout(timeout)
            while True:
                pkt = hu_sock.recv(65536)
                ch, flags, flen = struct.unpack_from(">BBH", pkt, 0)
                ftype = flags & aap.FLAG_BULK
                off = 8 if ftype == aap.FLAG_FIRST else 4
                raw = pkt[off : off + flen]
                if flags & aap.FLAG_ENCRYPTED:
                    hu_in.write(raw)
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
                if ftype == aap.FLAG_BULK:
                    return ch, flags, struct.unpack_from(">H", data, 0)[0], data[2:]
                if ftype == aap.FLAG_FIRST:
                    hu_rx[ch] = bytearray(data)
                else:
                    hu_rx[ch].extend(data)
                    if ftype == aap.FLAG_LAST:
                        full = bytes(hu_rx.pop(ch))
                        return ch, flags, struct.unpack_from(">H", full, 0)[0], full[2:]

        hu_send(0, aap.MSG_VERSION_REQ, struct.pack(">HH", 1, 7), encrypt=False)
        hu_recv()
        while True:
            try:
                hu_ssl.do_handshake()
                done = True
            except ssl.SSLWantReadError:
                done = False
            out = hu_out.read()
            if out:
                hu_send(0, aap.MSG_SSL_HANDSHAKE, out, encrypt=False)
            if done:
                break
            _, _, _, body = hu_recv()
            hu_in.write(body)
        hu_send(0, aap.MSG_AUTH_COMPLETE, aap.pb_field_varint(1, 0), encrypt=False)
        hu_recv()
        hu_send(
            0,
            aap.MSG_SERVICE_DISCOVERY_RESP,
            bridge.PhoneHeadUnitProfile(
                video_width=800,
                video_height=480,
                width_margin=0,
                height_margin=0,
                touch_width=800,
                touch_height=480,
            ).build_service_discovery_response(),
        )
        car_focused = False
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and not car_focused:
            ch, _f, mt, _b = hu_recv(timeout=2.0)
            if mt == aap.MSG_CHANNEL_OPEN_REQ:
                hu_send(
                    ch,
                    aap.MSG_CHANNEL_OPEN_RESP,
                    aap.pb_field_varint(1, 0),
                    control=True,
                )
            elif mt == aap.MSG_AV_SETUP_REQ:
                hu_send(
                    ch,
                    aap.MSG_AV_SETUP_RESP,
                    aap.pb_field_varint(1, 2) + aap.pb_field_varint(2, 4),
                )
            elif mt == aap.MSG_INPUT_BINDING_REQ:
                hu_send(ch, aap.MSG_INPUT_BINDING_RESP, aap.pb_field_varint(1, 0))
            elif mt == aap.MSG_VIDEO_FOCUS_REQ:
                hu_send(ch, aap.MSG_VIDEO_FOCUS_IND, aap.pb_field_varint(1, 1))
                car_focused = True
            elif mt == aap.MSG_SENSOR_START_REQ:
                hu_send(ch, aap.MSG_SENSOR_START_RESP, aap.pb_field_varint(1, 0))
        assert car_focused

        # 3. Connect Sway viewer & simulate iPhone CarPlay plugging into CPC200-CCPA
        viewer_sock = connect_viewer(pbridge, video_sock_path)

        dongle_send(cp.MSG_SW_VERSION, b"2026.05.12.1422-CCPA\x00")
        dongle_send(cp.MSG_PLUGGED, struct.pack("<II", cp.PHONE_TYPE_CARPLAY, 1))
        # Drain CMD_REQUEST_KEYFRAME sent on plug
        mt, payload = dongle_recv()
        assert (
            mt == cp.MSG_COMMAND
            and struct.unpack("<I", payload)[0] == cp.CMD_REQUEST_KEYFRAME
        )

        # Send SPS/PPS + IDR CarPlay frame and verify Sway viewer receives it!
        cp_h264 = (
            b"\x00\x00\x00\x01\x67CARPLAY_SPS"
            b"\x00\x00\x00\x01\x68CARPLAY_PPS"
            b"\x00\x00\x00\x01\x65CARPLAY_SWAY_FRAME"
        )
        dongle_send(
            cp.MSG_VIDEO_DATA,
            struct.pack("<IIIII", 800, 480, 0, len(cp_h264), 0) + cp_h264,
        )
        vbytes = b""
        while b"CARPLAY_SWAY_FRAME" not in vbytes:
            vbytes += viewer_sock.recv(4096)
        assert (
            b"CARPLAY_SPS" in vbytes and session.active_projection_source() == "carplay"
        )
        print("OK: CarPlay H.264 stream delivered to Sway AA/CP viewer socket")

        # 4. Toggle zero-reencode CarPlay Passthrough!
        res = session.set_display_mode("passthrough")
        assert res == {"ok": True, "mode": "passthrough", "source": "carplay"}, res
        mt, payload = dongle_recv()
        assert (
            mt == cp.MSG_COMMAND
            and struct.unpack("<I", payload)[0] == cp.CMD_REQUEST_KEYFRAME
        )

        cp_pass_nal = b"\x00\x00\x00\x01\x65CARPLAY_PASSTHROUGH_ZERO_REENCODE"
        dongle_send(
            cp.MSG_VIDEO_DATA,
            struct.pack("<IIIII", 800, 480, 0, len(cp_pass_nal), 0) + cp_pass_nal,
        )
        dongle_send(
            cp.MSG_AUDIO_DATA,
            struct.pack("<IfI", 2, 1.0, 1) + b"\xaa\xbb\xcc\xdd",
        )

        got_cp_video = got_cp_audio = False
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not (got_cp_video and got_cp_audio):
            ch, _f, mt, body = hu_recv(timeout=2.0)
            if (
                ch == 1
                and mt == aap.MSG_AV_MEDIA_WITH_TS
                and b"CARPLAY_PASSTHROUGH_ZERO_REENCODE" in body
            ):
                got_cp_video = True
            elif (
                ch == 3
                and mt == aap.MSG_AV_MEDIA_WITH_TS
                and body[8:] == b"\xaa\xbb\xcc\xdd"
            ):
                got_cp_audio = True
        assert got_cp_video and got_cp_audio
        print(
            "OK: Zero-reencode CarPlay H.264 + audio PCM delivered straight to Car HU"
        )

        # 5. Multi-touch (pinch-to-zoom) + steering-wheel Siri + car night-mode -> CarPlay dongle!
        pts = [aap.TouchPointer(200, 120, 0), aap.TouchPointer(600, 360, 1)]
        hu_send(
            2,
            aap.MSG_INPUT_REPORT,
            aap.build_input_touch_report(pts, aap.TOUCH_ACTION_DOWN, 5000),
        )
        mt, payload = dongle_recv()
        assert mt == cp.MSG_MULTI_TOUCH and len(payload) == 32

        hu_send(
            2,
            aap.MSG_INPUT_REPORT,
            aap.build_input_key_report(aap.KEYCODE_SEARCH, True, 5100),
        )
        mt, payload = dongle_recv()
        assert mt == cp.MSG_COMMAND and struct.unpack("<I", payload)[0] == cp.CMD_SIRI

        hu_send(
            6,
            aap.MSG_SENSOR_EVENT_IND,
            aap.pb_field_bytes(aap.SENSOR_NIGHT_MODE, aap.pb_field_varint(1, 1)),
        )
        mt, payload = dongle_recv()
        assert (
            mt == cp.MSG_COMMAND
            and struct.unpack("<I", payload)[0] == cp.CMD_NIGHT_MODE_ON
        )
        print(
            "OK: CarPlay multi-touch (0x17), Siri key, and headlight night-mode sync verified"
        )

        # 6. Unplugging CarPlay while in Passthrough auto-falls back to Sway!
        dongle_send(cp.MSG_UNPLUGGED)
        for _ in range(40):
            if session.display_mode == "sway":
                break
            time.sleep(0.05)
        assert session.display_mode == "sway"
        print("OK: CarPlay unplug auto-fell back from Passthrough -> Sway")

        viewer_sock.close()
        cpbridge.stop()
        pbridge.stop()
        close_session(session, hu_sock, dev_sock)
        dongle_sock.close()


def main() -> int:
    test_starlink_margins_and_touch()
    test_audio_mic_sensor_and_keys()
    test_starlink_full_sdr_channels()
    test_aap_17_features()
    test_wpp_rfcomm_handshake()
    test_phone_bridge_dual_mode_e2e()
    test_carplay_bridge_dual_mode_e2e()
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

        close_session(session, hu_sock, dev_sock)
    return 0


def test_uinput_multitouch_type_b() -> None:
    """Verify Linux Type-B multi-touch state machine (2-finger pinch/gesture lifecycle)."""
    mt = aa.UInputTouch(open_device=False)
    vp = aa.WaylandVirtualPointer("/tmp/nonexistent")
    vp.set_extent(800, 450)
    vp.set_margins(1920, 1080, 926, 0)  # Subaru Starlink 994x1080 active space

    # 1. Finger 0 DOWN at center (497, 540)
    evs = mt.build_multitouch_events(
        [aap.TouchPointer(x=497, y=540, pointer_id=10)],
        aap.TOUCH_ACTION_DOWN,
        action_index=0,
        map_fn=vp.map_point,
    )
    assert (mt.EV_ABS, mt.ABS_MT_SLOT, 0) in evs, evs
    assert (mt.EV_ABS, mt.ABS_MT_TRACKING_ID, 1) in evs, evs
    assert (mt.EV_KEY, mt.BTN_TOUCH, 1) in evs, evs
    assert evs[-1] == (mt.EV_SYN, mt.SYN_REPORT, 0)
    pos_x = next(v for t, c, v in evs if (t, c) == (mt.EV_ABS, mt.ABS_MT_POSITION_X))
    pos_y = next(v for t, c, v in evs if (t, c) == (mt.EV_ABS, mt.ABS_MT_POSITION_Y))
    assert abs(pos_x - 16384) <= 20, pos_x
    assert abs(pos_y - 16384) <= 20, pos_y

    # 2. Finger 1 POINTER_DOWN at bottom-right (994, 1080)
    evs = mt.build_multitouch_events(
        [
            aap.TouchPointer(x=497, y=540, pointer_id=10),
            aap.TouchPointer(x=994, y=1080, pointer_id=20),
        ],
        aap.TOUCH_ACTION_POINTER_DOWN,
        action_index=1,
        map_fn=vp.map_point,
    )
    assert (mt.EV_ABS, mt.ABS_MT_SLOT, 1) in evs, evs
    assert (mt.EV_ABS, mt.ABS_MT_TRACKING_ID, 2) in evs, evs
    assert (mt.EV_ABS, mt.ABS_MT_POSITION_X, mt.ABS_MAX) in evs, evs
    assert (mt.EV_ABS, mt.ABS_MT_POSITION_Y, mt.ABS_MAX) in evs, evs
    # BTN_TOUCH must NOT re-emit 1 since finger 0 is already down
    assert (mt.EV_KEY, mt.BTN_TOUCH, 1) not in evs, evs

    # 3. Both fingers MOVED
    evs = mt.build_multitouch_events(
        [
            aap.TouchPointer(x=200, y=300, pointer_id=10),
            aap.TouchPointer(x=800, y=900, pointer_id=20),
        ],
        aap.TOUCH_ACTION_MOVED,
        action_index=0,
        map_fn=vp.map_point,
    )
    assert not any(c == mt.ABS_MT_TRACKING_ID for _, c, _ in evs), evs
    assert sum(1 for _, c, _ in evs if c == mt.ABS_MT_SLOT) == 2

    # 4. Finger 1 POINTER_UP (finger 0 remains down)
    evs = mt.build_multitouch_events(
        [
            aap.TouchPointer(x=200, y=300, pointer_id=10),
            aap.TouchPointer(x=800, y=900, pointer_id=20),
        ],
        aap.TOUCH_ACTION_POINTER_UP,
        action_index=1,
        map_fn=vp.map_point,
    )
    assert (mt.EV_ABS, mt.ABS_MT_SLOT, 1) in evs, evs
    assert (mt.EV_ABS, mt.ABS_MT_TRACKING_ID, -1) in evs, evs
    assert (mt.EV_KEY, mt.BTN_TOUCH, 0) not in evs, evs

    # 5. Last finger UP
    evs = mt.build_multitouch_events(
        [aap.TouchPointer(x=200, y=300, pointer_id=10)],
        aap.TOUCH_ACTION_UP,
        action_index=0,
        map_fn=vp.map_point,
    )
    assert (mt.EV_ABS, mt.ABS_MT_SLOT, 0) in evs, evs
    assert (mt.EV_ABS, mt.ABS_MT_TRACKING_ID, -1) in evs, evs
    assert (mt.EV_KEY, mt.BTN_TOUCH, 0) in evs, evs
    assert evs[-1] == (mt.EV_SYN, mt.SYN_REPORT, 0)
    print("OK: Linux Type-B /dev/uinput multi-touch state machine verified")


if __name__ == "__main__":
    test_uinput_multitouch_type_b()
    raise SystemExit(main())
