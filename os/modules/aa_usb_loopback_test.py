#!/usr/bin/env python3
"""Real USB-cable loopback test for the Orin NX Android Auto FunctionFS gadget.

Finds the live 18d1:2d00 (or 18d1:2d01) gadget on the local USB host bus,
verifies AOA EP0 control (GET_PROTOCOL=51), and runs a full AAP 1.6 Head Unit
session over real USB bulk IN/OUT transfers using Linux usbdevfs ioctls:
  Version 1.6 -> TLS 1.2 -> AuthComplete -> ServiceDiscovery ->
  ChannelOpen (Video + Input) -> live cage H.264 frames -> TouchEvent -> Ping/Pong.
"""

from __future__ import annotations

import ctypes
import fcntl
import glob
import os
import ssl
import struct
import sys
import time
from pathlib import Path

# Add sibling module directory so we reuse aa_sender protocol constants & helpers.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import aa_sender as aa

# Linux usbdevfs ioctls (64-bit ABI: aarch64 / x86_64)
USBDEVFS_CONTROL = 0xC0185500  # _IOWR('U', 0, 24)
USBDEVFS_BULK = 0xC0185502  # _IOWR('U', 2, 24)
USBDEVFS_CLAIMINTERFACE = 0x8004550F  # _IOR('U', 15, 4)
USBDEVFS_RELEASEINTERFACE = 0x80045510  # _IOR('U', 16, 4)


class UsbCtrlTransfer(ctypes.Structure):
    _fields_ = [
        ("bRequestType", ctypes.c_uint8),
        ("bRequest", ctypes.c_uint8),
        ("wValue", ctypes.c_uint16),
        ("wIndex", ctypes.c_uint16),
        ("wLength", ctypes.c_uint16),
        ("timeout", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    ]


class UsbBulkTransfer(ctypes.Structure):
    _fields_ = [
        ("ep", ctypes.c_uint32),
        ("len", ctypes.c_uint32),
        ("timeout", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    ]


assert ctypes.sizeof(UsbCtrlTransfer) == 24
assert ctypes.sizeof(UsbBulkTransfer) == 24


def find_aa_usb_device() -> tuple[str, int, int, int, int, str, str]:
    """Locate 18d1:2d00/2d01 in sysfs and return (devnode, iface, ep_in, ep_out, speed, mfg, prod)."""
    for devdir in sorted(glob.glob("/sys/bus/usb/devices/*")):
        vid_p = Path(devdir) / "idVendor"
        pid_p = Path(devdir) / "idProduct"
        if not (vid_p.exists() and pid_p.exists()):
            continue
        vid = vid_p.read_text().strip().lower()
        pid = pid_p.read_text().strip().lower()
        if vid != "18d1" or pid not in ("2d00", "2d01"):
            continue
        busnum = int((Path(devdir) / "busnum").read_text().strip())
        devnum = int((Path(devdir) / "devnum").read_text().strip())
        speed = int((Path(devdir) / "speed").read_text().strip())
        mfg = (
            (Path(devdir) / "manufacturer").read_text().strip()
            if (Path(devdir) / "manufacturer").exists()
            else ""
        )
        prod = (
            (Path(devdir) / "product").read_text().strip()
            if (Path(devdir) / "product").exists()
            else ""
        )
        devnode = f"/dev/bus/usb/{busnum:03d}/{devnum:03d}"

        ep_in = ep_out = iface_num = -1
        for ifdir in sorted(glob.glob(f"{devdir}/{Path(devdir).name}:*")):
            ep_in_cand = ep_out_cand = -1
            for epdir in sorted(glob.glob(f"{ifdir}/ep_*")):
                ep_type = (Path(epdir) / "type").read_text().strip().lower()
                if ep_type != "bulk":
                    continue
                addr = int((Path(epdir) / "bEndpointAddress").read_text().strip(), 16)
                if addr & 0x80:
                    ep_in_cand = addr
                else:
                    ep_out_cand = addr
            if ep_in_cand >= 0 and ep_out_cand >= 0:
                ep_in, ep_out = ep_in_cand, ep_out_cand
                iface_num = int(
                    (Path(ifdir) / "bInterfaceNumber").read_text().strip(), 16
                )
                break
        if ep_in < 0 or ep_out < 0:
            raise RuntimeError(
                f"Found {vid}:{pid} at {devnode} but no bulk IN/OUT endpoints"
            )
        return devnode, iface_num, ep_in, ep_out, speed, mfg, prod
    raise RuntimeError("No 18d1:2d00 or 18d1:2d01 USB device found on host bus")


def main() -> int:
    dump_path = (
        Path(sys.argv[2])
        if len(sys.argv) >= 3 and sys.argv[1] == "--dump-h264"
        else None
    )
    dump_file = dump_path.open("wb") if dump_path else None
    devnode, iface, ep_in, ep_out, speed, mfg, prod = find_aa_usb_device()
    print(
        f"Found AA gadget: {devnode} ({mfg} / {prod}, {speed} Mbps, iface={iface}, ep_in=0x{ep_in:02x}, ep_out=0x{ep_out:02x})"
    )

    fd = os.open(devnode, os.O_RDWR)
    claimed = False
    try:
        # 1. Test AOA GET_PROTOCOL (bRequest=51, vendor device-to-host) on EP0
        aoa_buf = ctypes.create_string_buffer(2)
        ctrl = UsbCtrlTransfer(
            bRequestType=0xC0,
            bRequest=51,
            wValue=0,
            wIndex=0,
            wLength=2,
            timeout=2000,
            data=ctypes.addressof(aoa_buf),
        )
        n = fcntl.ioctl(fd, USBDEVFS_CONTROL, ctrl)
        assert n == 2, f"AOA GET_PROTOCOL returned {n}"
        aoa_ver = struct.unpack("<H", aoa_buf.raw)[0]
        assert aoa_ver >= 1, f"Unexpected AOA version: {aoa_ver}"
        print(f"OK: USB EP0 AOA GET_PROTOCOL -> version {aoa_ver}")

        # 2. Claim bulk interface
        iface_c = ctypes.c_uint32(iface)
        fcntl.ioctl(fd, USBDEVFS_CLAIMINTERFACE, iface_c)
        claimed = True

        def usb_write(payload: bytes, timeout_ms: int = 5000) -> None:
            buf = ctypes.create_string_buffer(payload, len(payload))
            bulk = UsbBulkTransfer(
                ep=ep_out,
                len=len(payload),
                timeout=timeout_ms,
                data=ctypes.addressof(buf),
            )
            sent = fcntl.ioctl(fd, USBDEVFS_BULK, bulk)
            assert sent == len(payload), f"Short bulk OUT write: {sent}/{len(payload)}"

        def usb_read(max_len: int = 65536, timeout_ms: int = 5000) -> bytes:
            buf = ctypes.create_string_buffer(max_len)
            bulk = UsbBulkTransfer(
                ep=ep_in,
                len=max_len,
                timeout=timeout_ms,
                data=ctypes.addressof(buf),
            )
            got = fcntl.ioctl(fd, USBDEVFS_BULK, bulk)
            return buf.raw[:got]

        # --- Head Unit (TLS Client, matching openauto / car head units) ---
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
            usb_write(struct.pack(">BBH", ch, flags, len(wire)) + wire)

        rx_bufs: dict[int, bytearray] = {}

        def hu_recv(timeout_ms: int = 5000) -> tuple[int, int, int, bytes]:
            while True:
                pkt = usb_read(65536, timeout_ms=timeout_ms)
                assert len(pkt) >= 4, f"Short AAP frame: {len(pkt)}"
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

        # 3. AAP Version 1.6
        hu_send(0, aa.MSG_VERSION_REQ, struct.pack(">HH", 1, 6), encrypt=False)
        ch, flags, mtype, body = hu_recv()
        assert (ch, mtype) == (0, aa.MSG_VERSION_RESP), (ch, hex(mtype))
        assert struct.unpack(">HHH", body) == (1, 6, 0)
        print("OK: AAP Version 1.6 over real USB bulk")

        # 4. TLS 1.2 Handshake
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
        print(f"OK: {hu_ssl.version()} handshake over real USB bulk")

        # 5. AuthComplete -> ServiceDiscoveryRequest
        hu_send(0, aa.MSG_AUTH_COMPLETE, aa.pb_field_varint(1, 0), encrypt=False)
        ch, flags, mtype, body = hu_recv()
        assert (ch, mtype) == (0, aa.MSG_SERVICE_DISCOVERY_REQ) and (
            flags & aa.FLAG_ENCRYPTED
        )
        print("OK: Encrypted ServiceDiscoveryRequest received")

        # 6. ServiceDiscoveryResponse (Video ch=3 480p, Input ch=4 800x480)
        video_cfg = aa.pb_field_varint(1, 1)
        av_ch = aa.pb_field_bytes(4, video_cfg)
        desc_video = aa.pb_field_varint(1, 3) + aa.pb_field_bytes(3, av_ch)
        touch_cfg = aa.pb_field_varint(1, 800) + aa.pb_field_varint(2, 480)
        in_ch = aa.pb_field_bytes(2, touch_cfg)
        desc_input = aa.pb_field_varint(1, 4) + aa.pb_field_bytes(4, in_ch)
        hu_send(
            0,
            aa.MSG_SERVICE_DISCOVERY_RESP,
            aa.pb_field_bytes(1, desc_video) + aa.pb_field_bytes(1, desc_input),
        )

        # 7. ChannelOpenRequest (Video ch=3 + Input ch=4)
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
        print("OK: Video (ch=3) and Input (ch=4) opened")

        # 8. AVSetupRequest + InputBindingRequest
        got_setup = got_bind = False
        for _ in range(2):
            ch, flags, mtype, body = hu_recv()
            if ch == 3 and mtype == aa.MSG_AV_SETUP_REQ:
                got_setup = True
                hu_send(
                    3,
                    aa.MSG_AV_SETUP_RESP,
                    aa.pb_field_varint(1, 2) + aa.pb_field_varint(2, 4),
                )
            elif ch == 4 and mtype == aa.MSG_INPUT_BINDING_REQ:
                got_bind = True
                hu_send(4, aa.MSG_INPUT_BINDING_RESP, aa.pb_field_varint(1, 0))
        assert got_setup and got_bind
        print("OK: Video setup + Input binding")

        # 9. VideoFocusRequest -> grant focus -> receive live cage H.264 stream
        ch, flags, mtype, body = hu_recv()
        assert (ch, mtype) == (3, aa.MSG_VIDEO_FOCUS_REQ), (ch, hex(mtype))
        hu_send(3, aa.MSG_VIDEO_FOCUS_IND, aa.pb_field_varint(1, 1))

        got_start = False
        got_config = False
        h264_frames = 0
        total_h264_bytes = 0
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and h264_frames < 10:
            ch, flags, mtype, body = hu_recv(timeout_ms=5000)
            if ch == 3 and mtype == aa.MSG_AV_START_IND:
                got_start = True
            elif ch == 3 and mtype == aa.MSG_AV_MEDIA:
                assert body.startswith(b"\x00\x00\x00\x01")
                got_config = True
                if dump_file:
                    dump_file.write(body)
                print(
                    f"OK: Received H.264 SPS/PPS config ({len(body)} bytes, first NAL=0x{body[4]:02x})"
                )
            elif ch == 3 and mtype == aa.MSG_AV_MEDIA_WITH_TS:
                nal = body[8:]
                assert nal.startswith(b"\x00\x00\x00\x01")
                if dump_file:
                    dump_file.write(nal)
                h264_frames += 1
                total_h264_bytes += len(nal)
                hu_send(
                    3,
                    aa.MSG_AV_ACK,
                    aa.pb_field_varint(1, 0) + aa.pb_field_varint(2, 1),
                )
        assert got_start and h264_frames >= 10, (got_start, got_config, h264_frames)
        print(
            f"OK: Received AVStart + {h264_frames} live cage H.264 frames ({total_h264_bytes} bytes total) over real USB!"
        )

        # 10. Send TouchEvent PRESS + RELEASE at (400, 240)
        for action in (0, 1):
            tloc = (
                aa.pb_field_varint(1, 400)
                + aa.pb_field_varint(2, 240)
                + aa.pb_field_varint(3, 0)
            )
            tev = aa.pb_field_bytes(1, tloc) + aa.pb_field_varint(3, action)
            hu_send(4, aa.MSG_INPUT_REPORT, aa.pb_field_bytes(3, tev))
            time.sleep(0.05)
        print("OK: Sent TouchEvent PRESS+RELEASE (400, 240) over real USB")

        # 11. PingRequest -> PingResponse (drain any queued video frames in between)
        hu_send(0, aa.MSG_PING_REQ, aa.pb_field_varint(1, 987654), encrypt=False)
        for _ in range(30):
            ch, flags, mtype, body = hu_recv(timeout_ms=3000)
            if ch == 0 and mtype == aa.MSG_PING_RESP:
                assert not (flags & aa.FLAG_ENCRYPTED)
                print("OK: Plain Ping/Pong verified over real USB")
                break
        else:
            raise AssertionError("Did not receive PingResponse")

        # 12. Send graceful ShutdownRequest so sender stops video and resets cleanly for next connection
        hu_send(0, aa.MSG_SHUTDOWN_REQ, aa.pb_field_varint(1, 1), encrypt=True)
        for _ in range(20):
            ch, flags, mtype, body = hu_recv(timeout_ms=2000)
            if ch == 0 and mtype == aa.MSG_SHUTDOWN_RESP:
                print("OK: ShutdownResponse received cleanly")
                break
        print("PASS: Full real-USB Android Auto loopback test succeeded!")
        return 0
    finally:
        if dump_file:
            dump_file.close()
        if claimed:
            try:
                fcntl.ioctl(fd, USBDEVFS_RELEASEINTERFACE, ctypes.c_uint32(iface))
            except OSError:
                pass
        os.close(fd)


if __name__ == "__main__":
    raise SystemExit(main())
