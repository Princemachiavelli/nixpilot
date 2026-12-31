"""Use the next network (LTE) while Wi-Fi is connected but has no internet (os/modules/wifi-fallback.nix).

A probe is a TLS handshake with a public DNS server by IP address: a captive portal cannot fake it, and it does
not need DNS. When most probes through Wi-Fi fail and one through the next default route works, a default route
with a better metric goes to that next route. Wi-Fi stays connected, so that the probes can find when it is good.
openpilot reads the network type from the default route, thus it sees LTE.
"""

import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import time
from collections import deque

IFACE = os.environ.get("WIFI_FALLBACK_IFACE", "wlan0")
SERVERS = os.environ.get("WIFI_FALLBACK_SERVERS", "1.1.1.1 8.8.8.8").split()
METRIC = 40  # better than each metric of systemd.network.networks
PROTO = "213"  # marks our routes. It must have no name in rt_protos of iproute2 (186 is "bgp").

GOOD_S = 30.0  # time between probes while Wi-Fi works
BAD_S = 5.0
RETURN_S = 10.0  # while the fallback is active
TIMEOUT_S = 4.0
WINDOW, MAX_BAD = 5, 3
RETURN_GOOD, MAX_RETURN_GOOD = 6, 48  # good probes in a row before Wi-Fi is used again
RELAPSE_S = 600.0


def log(msg: str) -> None:
    print(msg, flush=True)


def ip(*args: str) -> str:
    try:
        return subprocess.run(
            ("ip", *args), capture_output=True, text=True, timeout=10, check=False
        ).stdout
    except subprocess.TimeoutExpired:
        return ""


def probe(iface: str) -> bool:
    """True when the internet answers through iface."""
    context = ssl.create_default_context()
    for server in SERVERS:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(TIMEOUT_S)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, iface.encode())
                s.connect((server, 443))
                with context.wrap_socket(s, server_hostname=server):
                    return True
        except OSError:  # also ssl.SSLError
            continue
    return False


class Routes:
    """The default routes of the main table."""

    def default(self) -> list[dict]:
        try:
            routes = json.loads(ip("-j", "-4", "route", "show", "default") or "[]")
        except ValueError:
            return []
        return sorted(
            (
                r
                for r in routes
                if r.get("dev") and "linkdown" not in r.get("flags", [])
            ),
            key=lambda r: r.get("metric", 0),
        )

    def use(self, route: dict) -> None:
        via = ("via", route["gateway"]) if "gateway" in route else ()
        common = ("metric", str(METRIC), "proto", PROTO)
        ip("-4", "route", "replace", "default", *via, "dev", route["dev"], *common)
        # LTE has only IPv4 here. Programs must not wait for IPv6 through the bad Wi-Fi.
        ip("-6", "route", "replace", "unreachable", "default", *common)

    def clear(self) -> None:
        for family in ("-4", "-6"):
            ip(family, "route", "flush", "proto", PROTO)


def is_ours(route: dict) -> bool:
    return str(route.get("protocol")) == PROTO


def pick(routes: list[dict]) -> tuple[dict | None, dict | None]:
    """(Wi-Fi route, next route), or (None, None) when Wi-Fi is not the preferred network or is the only one."""
    others = [r for r in routes if not is_ours(r)]
    if len(others) < 2 or others[0]["dev"] != IFACE:
        return None, None
    backup = next((r for r in others if r["dev"] != IFACE), None)
    return (others[0], backup) if backup else (None, None)


class Fallback:
    def __init__(self, routes=None, probe=probe, now=time.monotonic) -> None:
        self.routes, self.probe, self.now = routes or Routes(), probe, now
        self.active = False
        self.results: deque[bool] = deque(maxlen=WINDOW)
        self.good = 0
        self.need = RETURN_GOOD
        self.returned_at = -RELAPSE_S
        self.gateway: str | None = None

    def stop(self, why: str) -> None:
        if self.active:
            log(f"{IFACE}: {why}")
        self.routes.clear()
        self.active = False
        self.results.clear()

    def start(self, backup: dict) -> None:
        if not self.probe(backup["dev"]):
            return  # nothing is better: stay on Wi-Fi
        log(f"{IFACE}: no internet, use {backup['dev']}")
        relapse = self.now() - self.returned_at < RELAPSE_S
        self.need = min(self.need * 2, MAX_RETURN_GOOD) if relapse else RETURN_GOOD
        self.routes.use(backup)
        self.active, self.good = True, 0

    def tick(self) -> float:
        """Returns the time until the next tick."""
        routes = self.routes.default()
        wifi, backup = pick(routes)
        if wifi is None or backup is None:
            if self.active:
                self.stop("not the preferred network now, or no other network")
            self.results.clear()
            return RETURN_S
        if wifi.get("gateway") != self.gateway:  # another network
            if self.active:
                self.stop("new network")
            self.results.clear()
            self.gateway = wifi.get("gateway")
        ok = self.probe(IFACE)
        if self.active:
            self.good = self.good + 1 if ok else 0
            if self.good >= self.need:
                self.stop("internet works again")
                self.returned_at = self.now()
                return GOOD_S
            # systemd-networkd removes our route when it configures the interface again
            current = next((r for r in routes if is_ours(r)), {})
            if any(current.get(k) != backup.get(k) for k in ("dev", "gateway")):
                self.routes.use(backup)
            return RETURN_S
        self.results.append(ok)
        if self.results.count(False) >= MAX_BAD:
            self.start(backup)
            return RETURN_S
        return GOOD_S if all(self.results) else BAD_S


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    fallback = Fallback()
    fallback.routes.clear()
    try:
        while True:
            time.sleep(fallback.tick())
    finally:
        fallback.routes.clear()


if __name__ == "__main__":
    main()
