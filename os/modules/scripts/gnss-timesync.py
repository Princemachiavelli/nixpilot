"""Early cold-12V GNSS time sync for comma four (u-blox on /dev/ttyHS0).

Triggered ONLY when nixpilot-rtc-offset detects a PM8998 RTC reset (/run/nixpilot-rtc/reset):
powers on u-blox, polls UBX-NAV-TIMEUTC for up to 5 s (~2 s warm), steps CLOCK_REALTIME and
feeds chronyd's refclock SOCK (/run/chrony/gnss.sock), then powers u-blox cleanly back off
before comma.service / pigeond starts (zero offroad battery draw or UART contention).
"""

import calendar
import pathlib
import socket
import struct
import time

RESET_FLAG = pathlib.Path("/run/nixpilot-rtc/reset")
CHRONY_GNSS_SOCK = "/run/chrony/gnss.sock"
TIMEOUT_S = 5.0
MIN_VALID_YEAR = 2026
MAX_UBX_PAYLOAD = 1024


def _feed_chrony(utc_ts: float) -> None:
    try:
        sys_now = time.time()
        tv_sec = int(sys_now)
        tv_usec = int((sys_now - tv_sec) * 1e6)
        sample = struct.pack(
            "=qqdiiii", tv_sec, tv_usec, utc_ts - sys_now, 0, 0, 0, 0x534F434B
        )
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(sample, CHRONY_GNSS_SOCK)
    except OSError:
        pass


def _parse_ubx_frames(buf: bytes) -> tuple[list[tuple[int, int, bytes]], bytes]:
    frames: list[tuple[int, int, bytes]] = []
    i = 0
    while i < len(buf):
        idx = buf.find(b"\xb5\x62", i)
        if idx < 0:
            return frames, (buf[-1:] if buf.endswith(b"\xb5") else b"")
        if idx + 6 > len(buf):
            return frames, buf[idx:]
        cls, mid, length = struct.unpack_from("<BBH", buf, idx + 2)
        if length > MAX_UBX_PAYLOAD:
            i = idx + 2
            continue
        end = idx + 6 + length + 2
        if end > len(buf):
            return frames, buf[idx:]
        ck_a = 0
        ck_b = 0
        for b in buf[idx + 2 : idx + 6 + length]:
            ck_a = (ck_a + b) & 0xFF
            ck_b = (ck_b + ck_a) & 0xFF
        if ck_a != buf[idx + 6 + length] or ck_b != buf[idx + 7 + length]:
            i = idx + 2
            continue
        frames.append((cls, mid, buf[idx + 6 : idx + 6 + length]))
        i = end
    return frames, b""


def main() -> None:
    if not RESET_FLAG.exists():
        return
    try:
        if pathlib.Path("/data/params/d/IsOffroad").read_text().strip() == "0":
            RESET_FLAG.unlink(missing_ok=True)
            return
    except OSError:
        pass
    try:
        from openpilot.system.ubloxd.pigeond import (
            TTYPigeon,
            add_ubx_checksum,
            set_power,
        )
    except (ImportError, OSError, RuntimeError) as e:
        print(f"nixpilot-gnss-timesync: u-blox helper unavailable: {e}")
        return

    poll_timeutc = add_ubx_checksum(b"\xb5\x62\x01\x21\x00\x00")
    t0 = time.monotonic()
    set_power(True)
    try:
        pigeon = TTYPigeon()
        buf = b""
        last_poll = 0.0
        while time.monotonic() - t0 < TIMEOUT_S:
            now = time.monotonic()
            if now - last_poll >= 0.4:
                pigeon.send(poll_timeutc)
                last_poll = now
            chunk = pigeon.receive()
            if chunk:
                buf += chunk
                frames, buf = _parse_ubx_frames(buf)
                for cls, mid, payload in frames:
                    if cls == 0x01 and mid == 0x21 and len(payload) >= 20:
                        (
                            _itow,
                            tacc,
                            nano,
                            year,
                            month,
                            day,
                            hour,
                            minute,
                            sec,
                            valid,
                        ) = struct.unpack_from("<IIiHBBBBBB", payload, 0)
                        if (valid & 0x04) and year >= MIN_VALID_YEAR:
                            utc_ts = (
                                float(
                                    calendar.timegm(
                                        (year, month, day, hour, minute, sec, 0, 0, 0)
                                    )
                                )
                                + nano * 1e-9
                            )
                            _feed_chrony(utc_ts)
                            try:
                                time.clock_settime(time.CLOCK_REALTIME, utc_ts)
                            except OSError:
                                pass
                            print(
                                f"nixpilot-gnss-timesync: locked UTC {year:04d}-{month:02d}-{day:02d} "
                                f"{hour:02d}:{minute:02d}:{sec:02d} in {time.monotonic() - t0:.2f}s (tAcc={tacc}ns)"
                            )
                            return
            time.sleep(0.05)
        print(
            f"nixpilot-gnss-timesync: no GNSS UTC lock within {TIMEOUT_S:.0f}s (falling back to NITZ/NTP)"
        )
    finally:
        set_power(False)
        try:
            RESET_FLAG.unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == "__main__":
    main()
