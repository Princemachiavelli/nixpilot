"""Local unit tests for panda-enum-control using an in-memory FakePanda (no hardware)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).with_name("panda-enum-control")
_loader = importlib.machinery.SourceFileLoader("panda_enum_control", str(SCRIPT_PATH))
_spec = importlib.util.spec_from_loader("panda_enum_control", _loader)
assert _spec is not None
mod = importlib.util.module_from_spec(_spec)
sys.modules["panda_enum_control"] = mod
_loader.exec_module(mod)


class FakePanda:
    """In-memory mock of panda.Panda enforcing elm327 8-byte rules and UDS responses."""

    def __init__(
        self, handlers: dict[tuple[int, int, int], object] | None = None
    ) -> None:
        # handlers keyed by (param, bus, tx_addr) -> callable(payload_frame) -> list[(rx_addr, frame)]
        self.handlers = handlers or {}
        self.safety_calls: list[tuple[int, int]] = []
        self.heartbeats: int = 0
        self.sent: list[tuple[int, int, bytes, int]] = []  # (param, bus, data, addr)
        self.rx_queue: list[tuple[int, bytes, int]] = []
        self.mode = mod.SAFETY_SILENT
        self.param = 0
        self.reject_addrs: set[int] = set()
        self.passive_frames: dict[tuple[int, int], list[tuple[int, bytes, int]]] = {}

    def set_safety_mode(self, mode: int = mod.SAFETY_SILENT, param: int = 0) -> None:
        self.mode = mode
        self.param = param
        self.safety_calls.append((mode, param))

    def send_heartbeat(self, engaged: bool = True) -> None:
        self.heartbeats += 1

    def can_clear(self, bus: int) -> None:
        if bus == 0xFFFF:
            self.rx_queue.clear()

    def can_send(
        self, addr: int, dat: bytes, bus: int, *, fd: bool = False, timeout: int = 10
    ) -> None:
        assert len(dat) == 8, (
            f"SAFETY_ELM327 requires 8-byte CAN frames, got {len(dat)}"
        )
        self.sent.append((self.param, bus, bytes(dat), addr))
        if addr in self.reject_addrs:
            self.rx_queue.append((addr, bytes(dat), bus + 192))
            return
        fn = self.handlers.get((self.param, bus, addr))
        if fn is not None:
            for rx_addr, rx_data in fn(bytes(dat)):
                self.rx_queue.append((rx_addr, rx_data, bus))

    def can_recv(self) -> list[tuple[int, bytes, int]]:
        out = list(self.rx_queue)
        self.rx_queue.clear()
        out.extend(self.passive_frames.get((self.param, 1), []))
        return out


def make_ecu_handler(
    rx_addr: int,
    *,
    ident: dict[int, bytes] | None = None,
    services_def: set[int] | None = None,
    services_ext: set[int] | None = None,
    io_dids: dict[int, tuple[str, bytes]] | None = None,
    pending_once: bool = False,
) -> object:
    """Build a fake ISO-TP UDS ECU supporting single-frame, multi-frame RX, and NRC 0x78."""
    ident = ident or {}
    services_def = services_def or {0x22}
    services_ext = services_ext or services_def
    io_dids = io_dids or {}
    state = {"session": 1, "mf_tail": [], "pending_left": 1 if pending_once else 0}

    def encode_reply(body: bytes) -> list[tuple[int, bytes]]:
        if len(body) <= 7:
            return [(rx_addr, mod.pad8(bytes([len(body)]) + body))]
        # Multi-frame: return First Frame now, queue Consecutive Frames until Flow Control
        total = len(body)
        ff = bytes([0x10 | ((total >> 8) & 0x0F), total & 0xFF]) + body[:6]
        tail = []
        offset = 6
        sn = 1
        while offset < total:
            chunk = body[offset : offset + 7]
            tail.append((rx_addr, mod.pad8(bytes([0x20 | (sn & 0x0F)]) + chunk)))
            offset += len(chunk)
            sn = (sn + 1) & 0x0F
        state["mf_tail"] = tail
        return [(rx_addr, mod.pad8(ff))]

    def handle(frame: bytes) -> list[tuple[int, bytes]]:
        pci = frame[0] >> 4
        if pci == 0x3:
            # Flow control -> emit queued consecutive frames
            tail = list(state["mf_tail"])
            state["mf_tail"] = []
            return tail
        if pci != 0x0:
            return []
        length = frame[0] & 0x0F
        req = frame[1 : 1 + length]
        if not req:
            return []
        sid = req[0]

        if sid == 0x3E:
            if len(req) >= 2 and (req[1] & 0x80):
                return []
            return encode_reply(b"\x7e\x00")

        if sid == 0x10 and len(req) >= 2:
            state["session"] = req[1]
            return encode_reply(bytes([0x50, req[1], 0x00, 0x32, 0x01, 0xF4]))

        active_svcs = services_ext if state["session"] == 3 else services_def

        # 1-byte service probe
        if len(req) == 1:
            if sid in active_svcs:
                return encode_reply(bytes([0x7F, sid, 0x13]))
            if sid in services_ext and state["session"] == 1:
                return encode_reply(bytes([0x7F, sid, 0x7F]))
            return encode_reply(bytes([0x7F, sid, 0x11]))

        if sid == 0x22 and len(req) == 3:
            did = (req[1] << 8) | req[2]
            if did in ident:
                out = []
                if state["pending_left"] > 0:
                    state["pending_left"] -= 1
                    out.append((rx_addr, mod.pad8(b"\x03\x7f\x22\x78")))
                out.extend(encode_reply(bytes([0x62, req[1], req[2]]) + ident[did]))
                return out
            return encode_reply(b"\x7f\x22\x31")

        if sid == 0x2F and len(req) >= 4:
            did = (req[1] << 8) | req[2]
            ctrl = req[3]
            if did not in io_dids:
                return encode_reply(b"\x7f\x2f\x31")
            kind, val = io_dids[did]
            if kind == "locked":
                return encode_reply(b"\x7f\x2f\x33")
            if kind == "cond":
                return encode_reply(b"\x7f\x2f\x22")
            return encode_reply(bytes([0x6F, req[1], req[2], ctrl]) + val)

        return encode_reply(bytes([0x7F, sid, 0x11]))

    return handle


class PandaEnumControlTest(unittest.TestCase):
    def test_isotp_multiframe_and_response_pending(self) -> None:
        vin = b"4S4WMAPD7P3400001"
        panda = FakePanda(
            {
                # OBD bus: param=0, bus=1, BIU at 0x752 replying on non-standard 0x75A
                (0, 1, 0x752): make_ecu_handler(
                    0x75A, ident={0xF190: vin}, pending_once=True
                ),
            }
        )
        sess = mod.PandaBusSession(panda)
        sess.select_bus("obd", settle_s=0.0)
        rep = sess.uds_request(0x752, b"\x22\xf1\x90", rx_addr=0x75A, timeout=0.2)
        self.assertIsNotNone(rep)
        assert rep is not None
        self.assertTrue(rep.ok)
        self.assertEqual(rep.payload, b"\x62\xf1\x90" + vin)
        sess.close()
        self.assertEqual(panda.safety_calls[-1], (mod.SAFETY_SILENT, 0))

    def test_safety_rejected_frame_raises(self) -> None:
        panda = FakePanda()
        panda.reject_addrs.add(0x752)
        sess = mod.PandaBusSession(panda)
        sess.select_bus("obd", settle_s=0.0)
        with self.assertRaises(mod.SafetyRejectedError):
            sess.uds_request(0x752, b"\x3e\x00", timeout=0.05)

    def test_scan_ecus_discovers_bus_reachability_and_services(self) -> None:
        # BIU on OBD only (with 0x2F only in Extended Session) + EyeSight on main
        panda = FakePanda(
            {
                (0, 1, 0x752): make_ecu_handler(
                    0x75A,
                    ident={0xF187: b"88281XC00A"},
                    services_def={0x22},
                    services_ext={0x22, 0x2F, 0x31, 0x27},
                ),
                (1, 0, 0x787): make_ecu_handler(
                    0x78F,
                    ident={0xF182: b"\x05!\x08\x1e"},
                    services_def={0x22},
                    services_ext={0x22},
                ),
            }
        )
        sess = mod.PandaBusSession(panda)
        report = mod.scan_ecus_on_session(
            sess,
            ["obd", "main"],
            [(0x750, 0x755), (0x785, 0x789)],
            timeout=0.02,
            detail_timeout=0.05,
        )
        by_tx = {r["tx_addr"]: r for r in report["summary"]}
        self.assertIn("0x752", by_tx)
        self.assertEqual(by_tx["0x752"]["buses"], ["obd"])
        self.assertTrue(by_tx["0x752"]["supports_io_2f"])
        self.assertTrue(by_tx["0x752"]["supports_routine_31"])
        self.assertTrue(by_tx["0x752"]["supports_security_27"])
        self.assertFalse(by_tx["0x752"]["supports_write_2e"])

        self.assertIn("0x787", by_tx)
        self.assertEqual(by_tx["0x787"]["buses"], ["main"])
        self.assertFalse(by_tx["0x787"]["supports_io_2f"])

        md = mod.format_scan_ecus_markdown(report)
        self.assertIn("obd-only", md)
        self.assertIn("**YES**", md)

    def test_scan_io_classifies_dids_without_actuating(self) -> None:
        panda = FakePanda(
            {
                (0, 1, 0x752): make_ecu_handler(
                    0x75A,
                    services_ext={0x22, 0x2F},
                    io_dids={
                        0x0101: ("ok", b"\x00"),
                        0x0102: ("locked", b""),
                        0x0103: ("cond", b""),
                    },
                ),
            }
        )
        sess = mod.PandaBusSession(panda)
        res = mod.scan_io_on_session(
            sess,
            bus="obd",
            tx_addr=0x752,
            rx_addr=0x75A,
            mode="io",
            ranges=[(0x0100, 0x0105)],
            timeout=0.02,
        )
        statuses = {h["id"]: h["status"] for h in res["hits"]}
        self.assertEqual(
            statuses,
            {
                "0x0101": "SUPPORTED",
                "0x0102": "LOCKED_SECURITY",
                "0x0103": "CONDITIONS_NOT_CORRECT",
            },
        )
        # Confirm every 0x2F probe used 0x00 (returnControlToECU), never 0x03 (shortTermAdjustment)
        io_frames = [
            dat for _p, _b, dat, addr in panda.sent if addr == 0x752 and dat[1] == 0x2F
        ]
        self.assertTrue(io_frames)
        self.assertTrue(all(dat[4] == 0x00 for dat in io_frames))

    def test_actuate_checks_speed_and_always_returns_control(self) -> None:
        panda = FakePanda(
            {
                (0, 1, 0x752): make_ecu_handler(
                    0x75A,
                    services_ext={0x2F},
                    io_dids={0x0101: ("ok", b"\x01")},
                ),
            }
        )
        # Stationary Wheel_Speeds (0x13A) all zeros on alt bus (param=1, bus=1)
        panda.passive_frames[(1, 1)] = [(0x13A, b"\x00" * 8, 1)]
        sess = mod.PandaBusSession(panda)
        res = mod.actuate_on_session(
            sess,
            bus="obd",
            tx_addr=0x752,
            rx_addr=0x75A,
            item_id=0x0101,
            state_bytes=b"\x01",
            hold_s=0.01,
        )
        self.assertTrue(res["adjust_reply"]["ok"])
        self.assertTrue(res["return_reply"]["ok"])
        # Verify sequence: 0x03 (shortTermAdjustment) followed by 0x00 (returnControlToECU)
        io_ctrls = [
            dat[4]
            for _p, _b, dat, addr in panda.sent
            if addr == 0x752 and dat[1] == 0x2F
        ]
        self.assertEqual(io_ctrls, [0x03, 0x00])

    def test_actuate_refuses_when_moving(self) -> None:
        panda = FakePanda()
        # Non-zero wheel speed on alt bus
        panda.passive_frames[(1, 1)] = [(0x13A, b"\x00\xff\xff\xff\xff\xff\xff\xff", 1)]
        sess = mod.PandaBusSession(panda)
        with self.assertRaises(RuntimeError):
            mod.actuate_on_session(
                sess,
                bus="obd",
                tx_addr=0x752,
                rx_addr=0x75A,
                item_id=0x0101,
                state_bytes=b"\x01",
            )

    def test_safety_ecu_guard(self) -> None:
        with self.assertRaises(SystemExit):
            mod.guard_safety_ecu(0x780, allow_safety_ecu=False)  # SRS/Airbag
        with self.assertRaises(SystemExit):
            mod.guard_safety_ecu(0x7B0, allow_safety_ecu=False)  # ABS
        # Non-safety BIU passes
        mod.guard_safety_ecu(0x752, allow_safety_ecu=False)


if __name__ == "__main__":
    unittest.main()
