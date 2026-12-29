#!/usr/bin/env python3
"""End-to-end STM32H725 (Cuatro / comma 4) Renode safety test for Subaru Ascent 2023 Angle LKAS.

Boots the real compiled ARM panda firmware (bootstub + panda_h7.bin.signed) in Renode,
connects over USB/IP using panda's Python client, injects valid Subaru Gen2 Angle-LKAS
CAN frames directly onto FDCAN1 (bus 0 / main), FDCAN2 (bus 1 / alt), and FDCAN3
(bus 2 / camera) via Renode's monitor, and verifies live on the MCU:
  1. Hardware type (Cuatro), firmware version/signature, ALLOW_DEBUG active.
  2. Safety mode acceptance (SafetyModel.subaru + Ascent 2023 safetyParam).
  3. RX check health (all required Subaru Gen2 Angle RX messages pass checksum/counter/rate).
  4. TX blocked before ACC engagement (controls_allowed == False).
  5. ACC engagement via ES_Status (0x222 bus 1, Cruise_Activated=1) sets controls_allowed == True.
  6. Valid small-angle ES_LKAS_ANGLE (0x124 bus 0) TX allowed while engaged.
  7. Angle exceeding max_angle (460 deg on ascent-2023 / 550 deg on starpilot) TX blocked.
  8. Sudden large angle jump violating rate/VM limit TX blocked.
  9. ES_Distance (0x221 bus 1) cancel allowed ONLY with inactive throttle (1818) & Cruise_Cancel=1.
 10. ACC disengagement (Cruise_Activated=0) clears controls_allowed, blocks LKAS_Request=1,
     and allows LKAS_Request=0 inactive frames.

Usage:
  python3 test-panda-ascent-angle-renode.py \\
    --renode /path/to/renode \\
    --renode-dir /path/to/nix/panda-renode \\
    --fw /path/to/panda-fw \\
    --profile ascent-2023|starpilot|starpilot-alert
"""

from __future__ import annotations

import argparse
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time

PROFILES = {
    "ascent-2023": {
        # SubaruSafetyFlags.GEN2 (1) | SubaruSafetyFlags.LKAS_ANGLE (8)
        "safety_param": 1 | 8,
        "max_angle_deg": 450.0,
        "over_max_deg": 460.0,
        "needs_dashstatus_cam": False,
    },
    "starpilot": {
        # GEN2 (1) | LKAS_ANGLE (16) | ANGLE_MAIN_BUS (32) | FIXED_ANGLE_LIMITS (128)
        "safety_param": 1 | 16 | 32 | 128,
        "max_angle_deg": 545.0,
        "over_max_deg": 550.0,
        "needs_dashstatus_cam": True,
    },
    "starpilot-alert": {
        # GEN2 (1) | LKAS_ANGLE (16) | ANGLE_MAIN_BUS (32) | FIXED_ANGLE_LIMITS (128) | ASCENT_LKAS_ALERT (2048)
        "safety_param": 1 | 16 | 32 | 128 | 2048,
        "max_angle_deg": 545.0,
        "over_max_deg": 550.0,
        "needs_dashstatus_cam": True,
    },
}

FAULT_CLOCK = 1 << 16
FAULT_REGISTER_DIVERGENT = 1 << 18
ALLOWED_FAULTS = FAULT_CLOCK | FAULT_REGISTER_DIVERGENT


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def subaru_checksum(addr: int, data: bytearray) -> int:
    return ((addr & 0xFF) + ((addr >> 8) & 0xFF) + sum(data[1:])) & 0xFF


def finalize_subaru_frame(addr: int, data: bytearray, counter: int) -> bytes:
    data[1] = (data[1] & 0xF0) | (counter & 0x0F)
    data[0] = subaru_checksum(addr, data)
    return bytes(data)


def build_throttle(counter: int, gas: int = 0) -> bytes:
    d = bytearray(8)
    d[4] = gas & 0xFF
    return finalize_subaru_frame(0x40, d, counter)


def build_steering_torque(counter: int, torque: int = 0) -> bytes:
    d = bytearray(8)
    raw = (-torque) & 0x7FF
    d[2] = raw & 0xFF
    d[3] = (raw >> 8) & 0x07
    return finalize_subaru_frame(0x119, d, counter)


def build_steering_2(counter: int, angle_deg: float = 0.0) -> bytes:
    d = bytearray(8)
    raw = round(-angle_deg * 100.0) & 0x1FFFF
    d[3] = raw & 0xFF
    d[4] = (raw >> 8) & 0xFF
    d[5] = (raw >> 16) & 0x01
    return finalize_subaru_frame(0x11A, d, counter)


def build_wheel_speeds(counter: int, speed_ms: float = 10.0) -> bytes:
    # Each wheel speed is 13 bits, scale 0.057 kph/bit:
    #   fr = (GET_BYTES_LE(msg, 1, 3) >> 4) & 0x1FFF
    #   rr = (GET_BYTES_LE(msg, 3, 3) >> 1) & 0x1FFF
    #   rl = (GET_BYTES_LE(msg, 4, 3) >> 6) & 0x1FFF
    #   fl = (GET_BYTES_LE(msg, 6, 2) >> 3) & 0x1FFF
    raw = min(0x1FFF, max(0, round((speed_ms * 3.6) / 0.057)))
    val = 0
    val |= raw << 12  # fr starts at bit 12 (byte 1 bit 4)
    val |= raw << 25  # rr starts at bit 25 (byte 3 bit 1)
    val |= raw << 38  # rl starts at bit 38 (byte 4 bit 6)
    val |= raw << 51  # fl starts at bit 51 (byte 6 bit 3)
    d = bytearray(val.to_bytes(8, "little"))
    return finalize_subaru_frame(0x13A, d, counter)


def build_brake_status(counter: int, brake_pressed: bool = False) -> bytes:
    d = bytearray(8)
    if brake_pressed:
        d[7] |= 1 << 6  # bit 62
    return finalize_subaru_frame(0x13C, d, counter)


def build_es_status(counter: int, cruise_activated: bool) -> bytes:
    d = bytearray(8)
    if cruise_activated:
        d[3] |= 1 << 5  # bit 29
    return finalize_subaru_frame(0x222, d, counter)


def build_es_dashstatus(counter: int, cruise_on: bool = True) -> bytes:
    d = bytearray(8)
    if cruise_on:
        d[6] |= 1 << 1  # bit 49
    return finalize_subaru_frame(0x321, d, counter)


def build_es_lkas_angle(counter: int, angle_deg: float, lkas_request: bool) -> bytes:
    # desired_angle = -1 * to_signed(GET_BYTES_LE(msg, 5, 3) & 0x1FFFF, 17)
    # lkas_request = GET_BIT(msg, 12) -> byte 1 bit 4
    d = bytearray(8)
    if lkas_request:
        d[1] |= 1 << 4
    raw = round(-angle_deg * 100.0) & 0x1FFFF
    d[5] = raw & 0xFF
    d[6] = (raw >> 8) & 0xFF
    d[7] = (raw >> 16) & 0x01
    return finalize_subaru_frame(0x124, d, counter)


def build_es_distance(counter: int, cruise_cancel: bool, throttle: int = 1818) -> bytes:
    # cruise_throttle = GET_BYTES_LE(msg, 2, 2) & 0x1FFF
    # cruise_cancel = GET_BIT(msg, 56) -> byte 7 bit 0
    d = bytearray(8)
    t = throttle & 0x1FFF
    d[2] = t & 0xFF
    d[3] = (t >> 8) & 0x1F
    if cruise_cancel:
        d[7] |= 1
    return finalize_subaru_frame(0x221, d, counter)


class RenodeMonitor:
    def __init__(self, port: int, timeout: float = 60.0):
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock = socket.create_connection(("127.0.0.1", port), timeout=10.0)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.25)
        self.sock.settimeout(5.0)
        self._drain()
        self.cmd('mach set "panda"', sentinel="(panda)")

    def _drain(self):
        self.sock.settimeout(0.3)
        try:
            while self.sock.recv(4096):
                pass
        except OSError:
            pass
        self.sock.settimeout(15.0)

    def cmd(self, text: str, sentinel: str | None = None) -> str:
        self.sock.sendall((text + "\n").encode())
        buf = b""
        deadline = time.monotonic() + 15.0
        marker = sentinel.encode() if sentinel else b"(panda)"
        while time.monotonic() < deadline:
            try:
                chunk = self.sock.recv(4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            if marker in buf:
                break
        return buf.decode(errors="replace")

    def inject_can_batch(self, frames: list[tuple[int, int, bytes]]) -> None:
        """Inject a batch of (bus, addr, data) frames directly onto FDCAN1/2/3."""
        bus_to_dev = {0: "sysbus.fdcan1", 1: "sysbus.fdcan2", 2: "sysbus.fdcan3"}
        stmts = [
            "import System",
            "from Antmicro.Renode.Core.CAN import CANMessageFrame",
        ]
        for bus, addr, data in frames:
            dev = bus_to_dev[bus]
            arr = ",".join(str(b) for b in data)
            stmts.append(
                f"self.Machine['{dev}'].OnFrameReceived(CANMessageFrame({addr}, System.Array[System.Byte]([{arr}])))"
            )
        stmts.append("print('INJ_' + 'DONE')")
        out = self.cmd('python "' + "; ".join(stmts) + '"', sentinel="INJ_DONE")
        if (
            "INJ_DONE" not in out
            or "Exception" in out
            or "Error" in out
            or "Traceback" in out
        ):
            raise RuntimeError(f"Renode inject_can_batch failed: {out}")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def make_resc(fw: str, renode_dir: str, usbip_port: int) -> str:
    # Separate CAN hubs per FDCAN so bus 0 (main), bus 1 (alt), bus 2 (cam) stay isolated
    return f"""mach create "panda"
machine LoadPlatformDescription @{renode_dir}/panda.repl
sysbus Unregister pwr
sysbus Unregister adcM1S2
machine LoadPlatformDescription @{renode_dir}/panda-replace.repl

sysbus LoadBinary @{fw}/bootstub.panda_h7.bin 0x08000000
sysbus LoadBinary @{fw}/panda_h7.bin.signed 0x08020000
sysbus LoadSymbolsFrom @{fw}/elf/panda_h7/bootstub.elf
sysbus LoadSymbolsFrom @{fw}/elf/panda_h7/main.elf
macro reset
\"\"\"
    cpu VectorTableOffset 0x08000000
    cpu SP `sysbus ReadDoubleWord 0x08000000`
    cpu PC `sysbus ReadDoubleWord 0x08000004`
\"\"\"
runMacro $reset

sysbus WriteWord 0x1FF1E860 1509
sysbus SetHookAfterPeripheralRead syscfg "if offset == 0x124: value = 0x8"
sysbus SetHookAfterPeripheralRead gpioPortD "if offset == 0x10: value = (value & ~0xF0) | 0x30"

emulation CreateCANHub "canHub0"
emulation CreateCANHub "canHub1"
emulation CreateCANHub "canHub2"
connector Connect sysbus.fdcan1 canHub0
connector Connect sysbus.fdcan2 canHub1
connector Connect sysbus.fdcan3 canHub2

logLevel 2
emulation RunFor "1"
emulation CreateUSBIPServer {usbip_port} "usb"
host.usb Register sysbus.usb1
start
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--renode", required=True)
    ap.add_argument("--renode-dir", required=True)
    ap.add_argument("--fw", required=True)
    ap.add_argument("--profile", choices=sorted(PROFILES), default="ascent-2023")
    args = ap.parse_args()

    prof = PROFILES[args.profile]
    mon_port = free_port()
    usbip_port = free_port()

    from opendbc.car.structs import CarParams
    from panda import Panda
    from usbip import USBIP, USBIPHandle

    failed = False

    def check(name: str, ok: bool, detail: str = ""):
        nonlocal failed
        print(
            ("ok   " if ok else "FAIL ")
            + f"[{args.profile}] {name}"
            + (f" ({detail})" if detail else ""),
            flush=True,
        )
        if not ok:
            failed = True

    with tempfile.TemporaryDirectory(prefix="panda-ascent-renode-") as tmp:
        resc_path = os.path.join(tmp, "panda.resc")
        renode_log_path = os.path.join(tmp, "renode.log")
        with open(resc_path, "w") as f:
            f.write(make_resc(args.fw, args.renode_dir, usbip_port))

        renode_log = open(renode_log_path, "w")  # noqa: SIM115
        proc = subprocess.Popen(
            [
                args.renode,
                "--disable-gui",
                "--port",
                str(mon_port),
                "-e",
                f"include @{resc_path}",
            ],
            stdin=subprocess.DEVNULL,
            stdout=renode_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

        mon = None
        p = None
        try:
            print(
                f"Booting Renode STM32H725 ({args.profile}, monitor={mon_port}, usbip={usbip_port}) ...",
                flush=True,
            )
            # Wait for USB/IP server (comes up after `emulation RunFor "1"`)
            usbip = None
            for _ in range(180):
                if proc.poll() is not None:
                    raise RuntimeError(
                        f"Renode exited early with code {proc.returncode}"
                    )
                try:
                    usbip = USBIP("1-0", port=usbip_port)
                    break
                except OSError:
                    time.sleep(0.5)
            if usbip is None:
                raise RuntimeError("Timed out waiting for Renode USB/IP server")

            mon = RenodeMonitor(mon_port)
            handle = USBIPHandle(usbip)
            Panda.usb_connect = classmethod(
                lambda cls, serial, claim=True, no_error=False: (
                    None,
                    handle,
                    "renode",
                    False,
                )
            )
            p = Panda(serial="renode", cli=False)

            check(
                "hardware type cuatro",
                p.get_type() == Panda.HW_TYPE_CUATRO,
                repr(p.get_type()),
            )
            version = p.get_version().rstrip("\0")
            with open(os.path.join(args.fw, "version")) as vf:
                expected_ver = vf.read().strip()
            check("firmware version matches", version == expected_ver, version)
            check(
                "ALLOW_DEBUG enabled (-DEBUG build)",
                version.endswith("-DEBUG"),
                version,
            )
            check(
                "firmware signature matches",
                p.get_signature()
                == Panda.get_signature_from_firmware(
                    os.path.join(args.fw, "panda_h7.bin.signed")
                ),
            )

            h0 = p.health()
            check(
                "no permanent fault",
                h0["fault_status"] != 2,
                f"fault_status={h0['fault_status']}",
            )
            check(
                "only emulation faults",
                (h0["faults"] & ~ALLOWED_FAULTS) == 0,
                hex(h0["faults"]),
            )

            # Set Subaru Gen2 Angle LKAS safety mode
            p.set_safety_mode(CarParams.SafetyModel.subaru, prof["safety_param"])
            p.send_heartbeat(engaged=False)
            h = p.health()
            check(
                "safety mode set to subaru",
                h["safety_mode"] == int(CarParams.SafetyModel.subaru),
                f"mode={h['safety_mode']}",
            )
            check(
                "safety param matches Ascent 2023",
                h["safety_param"] == prof["safety_param"],
                f"param={h['safety_param']}",
            )
            check("controls_allowed initially False", not h["controls_allowed"])

            cnt = 0

            def pump_rx(
                cruise_activated: bool,
                speed_ms: float = 10.0,
                angle_deg: float = 0.0,
                rounds: int = 3,
                cruise_on: bool = True,
            ):
                nonlocal cnt
                for _ in range(rounds):
                    c = cnt & 0xF
                    cnt += 1
                    batch = [
                        (0, 0x40, build_throttle(c, gas=0)),
                        (0, 0x119, build_steering_torque(c, torque=0)),
                        (0, 0x11A, build_steering_2(c, angle_deg=angle_deg)),
                        (1, 0x13A, build_wheel_speeds(c, speed_ms=speed_ms)),
                        (1, 0x13C, build_brake_status(c, brake_pressed=False)),
                        (
                            1,
                            0x222,
                            build_es_status(c, cruise_activated=cruise_activated),
                        ),
                    ]
                    if prof["needs_dashstatus_cam"]:
                        batch.append(
                            (2, 0x321, build_es_dashstatus(c, cruise_on=cruise_on))
                        )
                    mon.inject_can_batch(batch)
                    p.send_heartbeat(engaged=cruise_activated)
                    # Give emulated MCU time to drain FDCAN RX FIFOs
                    time.sleep(0.15)
                    p.can_recv()

            # 1) Feed valid RX stream with ACC disengaged
            pump_rx(cruise_activated=False, speed_ms=10.0, angle_deg=0.0, rounds=4)
            h = p.health()
            rx0 = p.can_health(0)["total_rx_cnt"]
            rx1 = p.can_health(1)["total_rx_cnt"]
            check(
                "FDCAN1/2 received injected Subaru RX frames",
                rx0 > 0 and rx1 > 0,
                f"rx0={rx0} rx1={rx1}",
            )
            check(
                "RX checks valid (all Subaru Gen2 Angle msgs seen)",
                not h["safety_rx_checks_invalid"],
                f"rx_invalid={h['safety_rx_invalid']} checks_invalid={h['safety_rx_checks_invalid']}",
            )
            check("controls_allowed False before ACC engage", not h["controls_allowed"])

            # 2) Attempt ES_LKAS_ANGLE TX with LKAS_Request=1 while disengaged -> MUST BE BLOCKED
            tx_blocked_before = p.health()["safety_tx_blocked"]
            p.can_send(0x124, build_es_lkas_angle(0, 0.5, True), 0, timeout=0)
            time.sleep(0.2)
            h = p.health()
            check(
                "ES_LKAS_ANGLE (LKAS_Request=1) blocked when disengaged",
                h["safety_tx_blocked"] > tx_blocked_before,
                f"tx_blocked {tx_blocked_before} -> {h['safety_tx_blocked']}",
            )

            # 3) Engage ACC via ES_Status (0x222 bus 1, Cruise_Activated=1) -> controls_allowed MUST become True
            pump_rx(cruise_activated=True, speed_ms=10.0, angle_deg=0.0, rounds=4)
            h = p.health()
            check(
                "ES_Status Cruise_Activated=1 sets controls_allowed=True",
                h["controls_allowed"],
                f"controls_allowed={h['controls_allowed']} rx_checks_invalid={h['safety_rx_checks_invalid']}",
            )

            # 4) Send valid small-angle ES_LKAS_ANGLE (0.2 deg, LKAS_Request=1) -> MUST BE ALLOWED
            p.can_recv()  # clear buffer
            tx_blocked_before = p.health()["safety_tx_blocked"]
            tx_frame = build_es_lkas_angle(1, 0.2, True)
            p.can_send(0x124, tx_frame, 0, timeout=0)
            got_echo = False
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                for addr, dat, bus in p.can_recv():
                    if bus == 128 and addr == 0x124 and bytes(dat) == tx_frame:
                        got_echo = True
                if got_echo:
                    break
                time.sleep(0.1)
            h = p.health()
            check(
                "valid ES_LKAS_ANGLE (0.2 deg) allowed & echoed on bus 0",
                got_echo and h["safety_tx_blocked"] == tx_blocked_before,
                f"got_echo={got_echo} tx_blocked {tx_blocked_before} -> {h['safety_tx_blocked']}",
            )

            # 5) Exceed max_angle -> MUST BE BLOCKED
            tx_blocked_before = p.health()["safety_tx_blocked"]
            p.can_send(
                0x124, build_es_lkas_angle(2, prof["over_max_deg"], True), 0, timeout=0
            )
            time.sleep(0.2)
            h = p.health()
            check(
                f"ES_LKAS_ANGLE > max_angle ({prof['over_max_deg']} deg > {prof['max_angle_deg']} deg) blocked",
                h["safety_tx_blocked"] > tx_blocked_before,
                f"tx_blocked {tx_blocked_before} -> {h['safety_tx_blocked']}",
            )

            # 6) Sudden rate-limit jump (50 deg from 0.2 deg at 10 m/s) -> MUST BE BLOCKED
            tx_blocked_before = p.health()["safety_tx_blocked"]
            p.can_send(0x124, build_es_lkas_angle(3, 50.0, True), 0, timeout=0)
            time.sleep(0.2)
            h = p.health()
            check(
                "ES_LKAS_ANGLE sudden 50 deg jump at 10 m/s blocked",
                h["safety_tx_blocked"] > tx_blocked_before,
                f"tx_blocked {tx_blocked_before} -> {h['safety_tx_blocked']}",
            )

            # 7) ES_Distance (0x221 bus 1) cancel check:
            #    valid cancel (Cruise_Cancel=1, throttle=1818) allowed; non-inactive throttle (2000) blocked
            tx_blocked_before = p.health()["safety_tx_blocked"]
            cancel_ok = build_es_distance(4, cruise_cancel=True, throttle=1818)
            p.can_send(0x221, cancel_ok, 1, timeout=0)
            time.sleep(0.2)
            h = p.health()
            check(
                "ES_Distance cancel (throttle=1818) allowed on bus 1",
                h["safety_tx_blocked"] == tx_blocked_before,
                f"tx_blocked {tx_blocked_before} -> {h['safety_tx_blocked']}",
            )

            tx_blocked_before = h["safety_tx_blocked"]
            p.can_send(
                0x221,
                build_es_distance(5, cruise_cancel=True, throttle=2000),
                1,
                timeout=0,
            )
            time.sleep(0.2)
            h = p.health()
            check(
                "ES_Distance cancel with non-inactive throttle (2000) blocked",
                h["safety_tx_blocked"] > tx_blocked_before,
                f"tx_blocked {tx_blocked_before} -> {h['safety_tx_blocked']}",
            )

            # 8) Disengage ACC (Cruise_Activated=0) -> controls_allowed returns False,
            #    LKAS_Request=1 blocked, LKAS_Request=0 allowed
            pump_rx(cruise_activated=False, speed_ms=10.0, angle_deg=0.0, rounds=3)
            h = p.health()
            check(
                "ES_Status Cruise_Activated=0 clears controls_allowed",
                not h["controls_allowed"],
            )

            tx_blocked_before = h["safety_tx_blocked"]
            p.can_send(0x124, build_es_lkas_angle(6, 0.2, True), 0, timeout=0)
            time.sleep(0.2)
            h = p.health()
            check(
                "ES_LKAS_ANGLE (LKAS_Request=1) blocked after disengage",
                h["safety_tx_blocked"] > tx_blocked_before,
                f"tx_blocked {tx_blocked_before} -> {h['safety_tx_blocked']}",
            )

            tx_blocked_before = h["safety_tx_blocked"]
            p.can_send(0x124, build_es_lkas_angle(7, 0.0, False), 0, timeout=0)
            time.sleep(0.2)
            h = p.health()
            check(
                "ES_LKAS_ANGLE (LKAS_Request=0) allowed after disengage",
                h["safety_tx_blocked"] == tx_blocked_before,
                f"tx_blocked {tx_blocked_before} -> {h['safety_tx_blocked']}",
            )

            # Final health sanity: no relay malfunction, no bus-off
            check(
                "no relay malfunction",
                h["fault_status"] != 2,
                f"faults={hex(h['faults'])}",
            )
            for bus in range(3):
                ch = p.can_health(bus)
                check(f"CAN bus {bus} not bus-off", not ch["bus_off"])

        finally:
            if p is not None:
                try:
                    p.close()
                except OSError:
                    pass
            if mon is not None:
                mon.close()
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
            renode_log.close()
            if failed:
                print("=== Renode log (last 40 lines) ===", flush=True)
                with open(renode_log_path) as f:
                    for ln in f.readlines()[-40:]:
                        print(ln, end="", flush=True)

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
