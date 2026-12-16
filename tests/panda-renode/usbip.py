"""A USB/IP client in user space (no vhci-hcd): import one device of a USB/IP server and do USB transfers on it, and
panda's handle (python/base.py BaseHandle) on top of it."""

import socket
import struct

VERSION = 0x0111


class USBIP:
    def __init__(self, busid, host="127.0.0.1", port=3240, timeout=120):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        # OP_REQ_IMPORT; Renode's OP_REQ_DEVLIST hangs (it reads the descriptors twice)
        self.sock.sendall(
            struct.pack(">HHI", VERSION, 0x8003, 0) + busid.encode().ljust(32, b"\0")
        )
        _, code, status = struct.unpack(">HHI", self._recv(8))
        if code != 0x0003 or status != 0:
            raise ConnectionError(f"USB/IP import {busid}: status {status}")
        dev = self._recv(312)
        busnum, devnum = struct.unpack(">II", dev[288:296])
        self.devid = (busnum << 16) | devnum
        self.seq = 0
        # as a host after the enumeration: SET_CONFIGURATION 1 (the panda activates its bulk endpoints)
        self.control(0x00, 9, 1, 0, b"")

    def _recv(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("USB/IP server closed the connection")
            buf += chunk
        return buf

    def submit(self, ep, direction_in, length=0, data=b"", setup=b"\0" * 8):
        # USBIP_CMD_SUBMIT, the reply USBIP_RET_SUBMIT
        self.seq += 1
        hdr = struct.pack(
            ">IIIII", 1, self.seq, self.devid, 1 if direction_in else 0, ep
        )
        # transfer_flags URB_DIR_IN as Linux sets it: Renode takes the endpoint direction from it
        hdr += (
            struct.pack(
                ">IIIII",
                0x200 if direction_in else 0,
                length if direction_in else len(data),
                0,
                0,
                0,
            )
            + setup
        )
        self.sock.sendall(hdr + (b"" if direction_in else data))
        cmd, seq, _, _, _, status, actual = struct.unpack(
            ">IIIIIiI", self._recv(48)[:28]
        )
        if cmd != 3 or seq != self.seq:
            raise ConnectionError(f"USB/IP: reply {cmd} {seq} to {self.seq}")
        payload = self._recv(actual) if direction_in else b""
        if status != 0:
            raise OSError(f"USB/IP transfer ep {ep}: status {status}")
        return payload if direction_in else actual

    def control(self, request_type, request, value, index, data_or_length):
        direction_in = bool(request_type & 0x80)
        length = data_or_length if direction_in else len(data_or_length)
        setup = struct.pack("<BBHHH", request_type, request, value, index, length)
        if direction_in:
            return self.submit(0, True, length=length, setup=setup)
        return self.submit(0, False, data=bytes(data_or_length), setup=setup)


class USBIPHandle:
    def __init__(self, usbip):
        self.u = usbip

    def close(self):
        self.u.sock.close()

    def controlWrite(
        self,
        request_type,
        request,
        value,
        index,
        data,
        timeout=0,
        expect_disconnect=False,
    ):
        return self.u.control(request_type, request, value, index, data)

    def controlRead(self, request_type, request, value, index, length, timeout=0):
        return self.u.control(request_type, request, value, index, length)

    def bulkWrite(self, endpoint, data, timeout=0):
        return self.u.submit(endpoint & 0x7F, False, data=bytes(data))

    def bulkRead(self, endpoint, length, timeout=0):
        return self.u.submit(endpoint & 0x7F, True, length=length)
