"""Find an LTE link that is up but moves no data, for modem.py.

The modem can report registration, an IP address and an active data call, but pass no packets. On 2026-12-31 that
lasted 2.5 hours, and only a reset of the modem (AT+CFUN=1,1) helped. So connect to a server through the interface.
"""

import errno
import logging
import select
import socket
import time

log = logging.getLogger("modem")

# Addresses, not names: DNS can use another interface
SERVERS = (("1.1.1.1", 443), ("8.8.8.8", 443))
PROBE_TIMEOUT_S = 5.0
CHECK_S = 60.0
RETRY_S = 15.0
FAIL_S = 180.0
# Doubles while resets do not help: there can be no coverage or no data plan
MIN_RESET_GAP_S = 600.0
MAX_RESET_GAP_S = 3600.0


def probe(iface: str) -> bool:
    """True when one TCP connection through iface opens."""
    pending: list[socket.socket] = []
    try:
        for server in SERVERS:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_NONBLOCK)
            pending.append(s)
            # Else a packet can go through Wi-Fi. No privilege is necessary since Linux 5.7.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, iface.encode())
            if s.connect_ex(server) not in (0, errno.EINPROGRESS):
                pending.remove(s)
                s.close()
        deadline = time.monotonic() + PROBE_TIMEOUT_S
        while pending and (left := deadline - time.monotonic()) > 0:
            for s in select.select([], pending, [], left)[1]:
                if s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) == 0:
                    return True
                pending.remove(s)
                s.close()
        return False
    finally:
        for s in pending:
            s.close()


class DataCheck:
    def __init__(self, probe=probe, now=time.monotonic):
        self._probe, self._now = probe, now
        self._next = 0.0
        self._fail_since: float | None = None
        self._last_fail = 0.0
        self._reset_after = 0.0
        self._gap = MIN_RESET_GAP_S

    def needs_reset(self, iface: str | None) -> bool:
        """Call this often while the modem says that it is connected. It probes only when a probe is due."""
        if not iface or self._now() < self._next:
            return False
        try:
            ok = self._probe(iface)
        except OSError as e:
            # The probe itself does not work (not the link): never reset for that
            log.warning(f"LTE data check failed: {e}")
            ok = True
        now = self._now()
        if ok:
            if self._fail_since is not None:
                log.info("LTE data works again")
            self._fail_since, self._gap = None, MIN_RESET_GAP_S
            self._next = now + CHECK_S
            return False
        # After a time without a connection, count from now
        if self._fail_since is None or now - self._last_fail > CHECK_S:
            log.warning(f"no data through {iface}")
            self._fail_since = now
        self._last_fail = now
        self._next = now + RETRY_S
        return now - self._fail_since >= FAIL_S and now >= self._reset_after

    def reset_sent(self):
        now = self._now()
        self._fail_since = None
        self._next = now + RETRY_S
        self._reset_after = now + self._gap
        self._gap = min(2 * self._gap, MAX_RESET_GAP_S)
