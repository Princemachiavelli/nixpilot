"""Zero-dependency systemd sd_notify(3) helper for AGNOS userspace daemons."""

import os
import socket


def sd_notify(msg: bytes | str) -> bool:
    """Send a status/watchdog datagram to systemd's $NOTIFY_SOCKET.

    Returns True if a datagram was sent, False if $NOTIFY_SOCKET is unset or send failed.
    """
    sock_path = os.getenv("NOTIFY_SOCKET")
    if not sock_path:
        return False
    payload = msg.encode("utf-8") if isinstance(msg, str) else msg
    addr = ("\0" + sock_path[1:]) if sock_path.startswith("@") else sock_path
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(payload, addr)
        return True
    except OSError:
        return False
