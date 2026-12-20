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
    """Verify 2023 Subaru Ascent Starlink portrait margin & touch mapping."""
    vp = aa.WaylandVirtualPointer()
    vp.set_extent(800, 450)
    vp.set_margins(1280, 720, 618, 0)
    # Left visible edge (x ~= 193.125), center (x = 400), right visible edge (x ~= 606.875)
    cx_l, cy_t, ex, ey = vp.map_point(193, 0)
    assert (cx_l, cy_t, ex, ey) == (0, 0, 414, 450), (cx_l, cy_t, ex, ey)
    cx_c, cy_c, _, _ = vp.map_point(400, 225)
    assert abs(cx_c - 207) <= 1 and cy_c == 225, (cx_c, cy_c)
    cx_r, cy_b, _, _ = vp.map_point(607, 450)
    assert (cx_r, cy_b) == (414, 450), (cx_r, cy_b)
    print("OK: Subaru Starlink portrait margin touch mapping verified")


def main() -> int:
    test_starlink_margins_and_touch()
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
