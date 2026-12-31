"""Join open Wi-Fi networks while offroad, and accept simple captive portals (os/modules/open-wifi.nix).

One loop looks at wpa_supplicant and keeps three things correct:

  firewall  wlan0 is locked (only replies and Tailscale come in) unless wpa_supplicant reports an encrypted
            network. That includes open networks which the user saved.
  route     an open network has a route metric above that of cellular until the internet check is good
  network   offroad, and no saved network in range for GRACE_S: add the best open network to wpa_supplicant.
            It is temporary: it goes away onroad, when a saved network comes back, or when it does not work.

Forms: only buttons, hidden fields and checkboxes. A form with any other field is never sent.
"""

import http.client
import ipaddress
import json
import os
import re
import secrets
import select
import signal
import socket
import ssl
import struct
import subprocess
import sys
import time
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path

IFACE = os.environ.get("OPEN_WIFI_IFACE", "wlan0")
CTRL = Path(os.environ.get("OPEN_WIFI_CTRL_DIR", "/run/wpa_supplicant")) / IFACE
RUN_DIR = Path(os.environ.get("RUNTIME_DIRECTORY", "/run/nixpilot-open-wifi"))
STATE_FILE = (
    Path(os.environ.get("STATE_DIRECTORY", "/var/lib/nixpilot-open-wifi"))
    / "state.json"
)
OFFROAD = Path(os.environ.get("OPEN_WIFI_OFFROAD_FILE", "/data/params/d/IsOffroad"))
NETWORK_UNIT = os.environ.get("OPEN_WIFI_NETWORK_UNIT", "20-wlan0")
DROPIN = Path(
    f"/run/systemd/network/{NETWORK_UNIT}.network.d/50-nixpilot-open-wifi.conf"
)
LOCK_RULES = os.environ.get("OPEN_WIFI_LOCK_RULES", "")
UNLOCK_RULES = os.environ.get("OPEN_WIFI_UNLOCK_RULES", "")
HOTSPOT = Path(
    "/run/openpilot-tethering/hostapd.conf"
)  # the hotspot of openpilot has the interface
PROBE_URLS = os.environ.get(
    "OPEN_WIFI_PROBE_URLS", "http://connectivitycheck.gstatic.com/generate_204"
).split()
MIN_SIGNAL = int(os.environ.get("OPEN_WIFI_MIN_SIGNAL", "-80"))
GRACE_S = float(os.environ.get("OPEN_WIFI_GRACE_S", "60"))
RETRY_S = float(os.environ.get("OPEN_WIFI_RETRY_S", "86400"))

TICK_S = 5.0
CONNECT_S = 25.0  # association and DHCP, each
RECHECK_S = 300.0
SCAN_S = 120.0
RETURN_SIGNAL = (
    -75
)  # a saved network must be this strong before we leave a working open network
HTTP_S = 10.0
PORTAL_S = 60.0
MAX_BODY = 512 * 1024
MAX_REDIRECTS = 8
MAX_STEPS = 4

PROBE_DROPIN = """# Written by nixpilot-open-wifi: no traffic here before the internet check is good
[Network]
DNSDefaultRoute=no

[DHCPv4]
RouteMetric=2000

[IPv6AcceptRA]
RouteMetric=2000
"""

ACCEPT = re.compile(
    r"\b(accept|agree|connect|continue|free|get online|go online|log ?in|sign ?in|start|submit|ok|enter|proceed)\b",
    re.IGNORECASE,
)
DENY = re.compile(
    r"\b(pay|payment|buy|purchase|subscribe|upgrade|premium|register|sign ?up|decline|cancel|disagree|log ?out"
    r"|sign ?out|disconnect|download|facebook|google|apple|twitter|linkedin|instagram)\b",
    re.IGNORECASE,
)
USER_AGENT = "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"


def log(msg: str) -> None:
    print(msg, flush=True)


def run(*cmd: str, timeout: float = 15.0) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "timeout")


# --- wpa_supplicant ---------------------------------------------------------


def decode_ssid(text: str) -> bytes:
    """The printf escapes of wpa_supplicant, to bytes."""
    out = bytearray()
    i = 0
    simple = {"\\": b"\\", '"': b'"', "e": b"\x1b", "n": b"\n", "r": b"\r", "t": b"\t"}
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            n = text[i + 1]
            if n == "x" and re.fullmatch(r"[0-9a-fA-F]{2}", text[i + 2 : i + 4]):
                out.append(int(text[i + 2 : i + 4], 16))
                i += 4
                continue
            if n in simple:
                out += simple[n]
                i += 2
                continue
        out += c.encode()
        i += 1
    return bytes(out)


def is_open(flags: str) -> bool:
    """True for an infrastructure network without encryption. OWE-TRANS-OPEN is the open half of an OWE pair."""
    tags = set(re.findall(r"\[([^\]]*)\]", flags)) - {"OWE-TRANS-OPEN"}
    return "ESS" in tags and tags <= {"ESS", "UTF-8", "WPS", "BLE"}


def is_secure(key_mgmt: str) -> bool:
    """OWE has encryption but anybody can run such a network, so it is not secure here."""
    return bool(re.search(r"WPA|SAE|FT", key_mgmt)) and not re.search(
        r"NONE|OWE|no WPA", key_mgmt
    )


def parse_scan(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) == 5 and parts[4] and "\\x00" not in parts[4]:
            rows.append({"signal": int(parts[2]), "flags": parts[3], "ssid": parts[4]})
    return rows


def parse_networks(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) >= 3:
            rows.append(
                {
                    "id": parts[0],
                    "ssid": parts[1],
                    "flags": parts[3] if len(parts) > 3 else "",
                }
            )
    return rows


class Wpa:
    """Control socket of wpa_supplicant. All methods return None or an empty result when it does not run."""

    def __init__(self) -> None:
        self.events: socket.socket | None = None

    def _open(self, name: str) -> socket.socket:
        path = RUN_DIR / name
        path.unlink(missing_ok=True)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            s.bind(str(path))
            s.settimeout(3)
            s.connect(str(CTRL))
        except OSError:
            s.close()
            raise
        return s

    def request(self, cmd: str) -> str | None:
        try:
            with self._open("ctrl") as s:
                s.send(cmd.encode())
                return s.recv(65536).decode(errors="replace").strip()
        except OSError:
            return None

    def wait(self, timeout: float) -> None:
        """Sleep until a connection event, or the timeout."""
        if self.events is None:
            try:
                self.events = self._open("events")
                self.events.send(b"ATTACH")
                self.events.recv(4096)
            except OSError:
                self.events = None
                time.sleep(min(timeout, 1.0))
                return
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            if not select.select([self.events], [], [], left)[0]:
                break
            try:
                msg = self.events.recv(65536)
            except OSError:
                self.close()
                return
            if b"CTRL-EVENT-CONNECTED" in msg or b"CTRL-EVENT-DISCONNECTED" in msg:
                return
            if b"CTRL-EVENT-TERMINATING" in msg:
                self.close()
                return
        # A restart of wpa_supplicant does not close a datagram socket
        if self.request("PING") != "PONG":
            self.close()

    def close(self) -> None:
        if self.events is not None:
            self.events.close()
            self.events = None

    def status(self) -> dict | None:
        text = self.request("STATUS")
        if text is None:
            return None
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

    def scan_results(self) -> list[dict]:
        return parse_scan(self.request("SCAN_RESULTS") or "")

    def networks(self) -> list[dict]:
        return parse_networks(self.request("LIST_NETWORKS") or "")


# --- HTTP, only over IFACE --------------------------------------------------


class PortalError(Exception):
    pass


def link_info() -> dict:
    try:
        info = json.loads(run("networkctl", "status", "--json=short", IFACE).stdout)
        return info if isinstance(info, dict) else {}
    except ValueError:
        return {}


def dns_servers(info: dict) -> list[str]:
    out = []
    for d in info.get("DNS") or []:
        addr = d.get("Address")
        if isinstance(addr, list) and len(addr) == 4:
            out.append(".".join(map(str, addr)))
    return out


def dns_question(host: str, ident: int) -> bytes:
    name = b"".join(
        bytes([len(p)]) + p for p in host.rstrip(".").encode("idna").split(b".")
    )
    return (
        struct.pack(">6H", ident, 0x0100, 1, 0, 0, 0)
        + name
        + b"\0"
        + struct.pack(">2H", 1, 1)
    )


def dns_answers(msg: bytes, ident: int) -> list[str]:
    """The A records of a DNS answer."""

    def skip_name(i: int) -> int:
        while msg[i]:
            if msg[i] >= 0xC0:
                return i + 2
            i += msg[i] + 1
        return i + 1

    try:
        got, flags, questions, answers = struct.unpack_from(">4H", msg)
        if got != ident or not flags & 0x8000:
            return []
        i, out = 12, []
        for _ in range(questions):
            i = skip_name(i) + 4
        for _ in range(answers):
            i = skip_name(i)
            kind, _, _, size = struct.unpack_from(">2HIH", msg, i)
            i += 10
            if kind == 1 and size == 4:
                out.append(".".join(map(str, msg[i : i + 4])))
            i += size
        return out
    except (IndexError, struct.error):
        return []


def lookup(host: str) -> list[str]:
    """A records from the DNS server of IFACE. Not with systemd-resolved: it does not ask a link that has
    DNSDefaultRoute=no, and without that setting the DNS server of the portal gets the names of all programs."""
    for _ in range(3):
        for server in dns_servers(link_info()):
            ident = secrets.randbits(16)
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.setsockopt(
                        socket.SOL_SOCKET, socket.SO_BINDTODEVICE, IFACE.encode()
                    )
                    s.settimeout(2)
                    s.connect((server, 53))
                    s.send(dns_question(host, ident))
                    if found := dns_answers(s.recv(4096), ident):
                        return found
            except (OSError, UnicodeError):
                continue
        time.sleep(1)
    return []


def resolve(host: str) -> str:
    try:
        addrs = [str(ipaddress.ip_address(host))]
    except ValueError:
        addrs = lookup(host)
    for a in addrs:
        ip = ipaddress.ip_address(a)
        # A portal must not send us to a service on this device
        if ip.version == 4 and not (
            ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified
        ):
            return a
    raise PortalError(f"cannot resolve {host} {addrs}")


def connect(host: str, port: int) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(HTTP_S)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, IFACE.encode())
        s.connect((resolve(host), port))
    except BaseException:
        s.close()
        raise
    return s


class Browser:
    """The small part of a browser that a click-through portal needs: cookies and redirects."""

    def __init__(self, deadline: float, connector=connect) -> None:
        self.cookies: dict[str, dict[str, str]] = {}
        self.deadline = deadline
        self.connector = connector

    def fetch(
        self, url: str, data: str | None = None, accept: str = "text/html,*/*"
    ) -> tuple[int, dict, str]:
        """One request, without redirects."""
        if time.monotonic() > self.deadline:
            raise PortalError("time limit")
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise PortalError(f"unsupported URL {url[:80]!r}")
        port = u.port or (443 if u.scheme == "https" else 80)
        conn = http.client.HTTPConnection(u.hostname, port, timeout=HTTP_S)
        try:
            sock = self.connector(u.hostname, port)
            if u.scheme == "https":
                sock = ssl.create_default_context().wrap_socket(
                    sock, server_hostname=u.hostname
                )
            conn.sock = sock
            headers = {
                "User-Agent": USER_AGENT,
                "Accept": accept,
                "Accept-Encoding": "identity",
                "Connection": "close",
            }
            jar = self.cookies.get(u.hostname)
            if jar:
                headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
            if data is not None:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            path = urllib.parse.quote(u.path or "/", safe="/%:@!$&'()*+,;=~-._")
            query = urllib.parse.quote(u.query, safe="/%:@!$&'()*+,;=~-._?")
            conn.request(
                "GET" if data is None else "POST",
                path + (f"?{query}" if query else ""),
                data,
                headers,
            )
            res = conn.getresponse()
            body = res.read(MAX_BODY).decode("utf-8", errors="replace")
            for c in res.headers.get_all("Set-Cookie") or []:
                k, _, v = c.split(";", 1)[0].partition("=")
                self.cookies.setdefault(u.hostname, {})[k.strip()] = v.strip()
            return res.status, {k.lower(): v for k, v in res.headers.items()}, body
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise PortalError(f"{u.hostname}: {e}") from e
        finally:
            conn.close()

    def open(self, url: str, data: str | None = None) -> tuple[str, int, str]:
        """Follow redirects. Returns the last URL, the status and the page."""
        for _ in range(MAX_REDIRECTS):
            status, headers, body = self.fetch(url, data)
            target = (
                headers.get("location") if status in (301, 302, 303, 307, 308) else None
            )
            if target is None and status == 200:
                target = page_redirect(body)
            if target is None:
                return url, status, body
            if status not in (307, 308):
                data = None
            url = urllib.parse.urldefrag(urllib.parse.urljoin(url, target)).url
        raise PortalError("too many redirects")


# --- HTML -------------------------------------------------------------------


class Page(HTMLParser):
    def __init__(self, body: str) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[dict] = []
        self.links: list[dict] = []
        self.refresh: str | None = None
        self._form: dict | None = None
        self._text: list[dict] = []  # open <button> or <a>
        self.feed(body)
        self.close()

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag == "meta" and a.get("http-equiv", "").lower() == "refresh":
            m = re.search(
                r"url\s*=\s*['\"]?([^'\"]+)", a.get("content", ""), re.IGNORECASE
            )
            if m:
                self.refresh = m.group(1).strip()
        elif tag == "form":
            self._form = {
                "action": a.get("action", ""),
                "method": a.get("method", "get").lower(),
                "fields": [],
                "buttons": [],
                "blocked": None,
            }
            self.forms.append(self._form)
        elif tag == "a" and a.get("href"):
            link = {
                "href": a["href"],
                "text": a.get("title", "") + " " + a.get("id", ""),
            }
            self.links.append(link)
            self._text.append(link)
        elif self._form is not None and tag in (
            "input",
            "button",
            "select",
            "textarea",
        ):
            self._field(tag, a)

    def _field(self, tag: str, a: dict) -> None:
        kind = (
            a.get("type", "submit" if tag == "button" else "text").lower()
            if tag in ("input", "button")
            else tag
        )
        name = a.get("name", "")
        label = (
            " ".join((a.get("value", ""), a.get("id", ""), a.get("alt", ""), name))
            .replace("_", " ")
            .replace("-", " ")
        )
        if kind == "hidden":
            if name:
                self._form["fields"].append((name, a.get("value", "")))
        elif kind == "checkbox":
            if name:
                self._form["fields"].append((name, a.get("value", "on")))
        elif kind in ("submit", "image", "button"):
            b = {"name": name, "value": a.get("value", ""), "text": label}
            self._form["buttons"].append(b)
            if tag == "button":
                self._text.append(b)
        elif kind != "reset":
            self._form["blocked"] = name or kind

    handle_startendtag = handle_starttag

    def handle_data(self, data):
        for item in self._text:
            item["text"] += " " + data.strip()

    def handle_endtag(self, tag):
        if tag == "form":
            self._form = None
        elif tag in ("a", "button") and self._text:
            self._text.pop()


def page_redirect(body: str) -> str | None:
    """A redirect in the page: <meta refresh>, or a script on a page with nothing to click."""
    page = Page(body)
    if page.refresh:
        return page.refresh
    if page.forms or page.links:
        return None
    m = re.search(
        r"location(?:\.href)?\s*=\s*['\"]([^'\"]+)['\"]|location\.(?:replace|assign)\(\s*['\"]([^'\"]+)['\"]",
        body,
    )
    return (m.group(1) or m.group(2)) if m else None


def choose_click(url: str, body: str) -> tuple[str, str | None] | None:
    """The request (URL, POST data) of the one thing to click on this page. None: a person must do it."""
    page = Page(body)
    options = []
    for form in page.forms:
        if form["blocked"]:
            continue
        # A form that a script sends has no button
        for b in form["buttons"] or [{"name": "", "value": "", "text": ""}]:
            if DENY.search(b["text"]):
                continue
            fields = form["fields"] + ([(b["name"], b["value"])] if b["name"] else [])
            options.append((bool(ACCEPT.search(b["text"])), form, fields))
    options.sort(key=lambda o: not o[0])
    if options and (options[0][0] or len(options) == 1):
        _, form, fields = options[0]
        target = urllib.parse.urljoin(url, form["action"]) if form["action"] else url
        data = urllib.parse.urlencode(fields)
        if form["method"] == "post":
            return target, data
        return urllib.parse.urlsplit(target)._replace(
            query=data, fragment=""
        ).geturl(), None
    for link in page.links:
        if ACCEPT.search(link["text"]) and not DENY.search(link["text"]):
            target = urllib.parse.urljoin(url, link["href"])
            if (
                target.startswith(("http://", "https://"))
                and target.split("#")[0] != url.split("#")[0]
            ):
                return target, None
    return None


def online(browser: Browser) -> bool:
    try:
        return all(browser.fetch(u)[0] == 204 for u in PROBE_URLS)
    except PortalError as e:
        log(f"internet check: {e}")
        return False


def advertised_portal(browser: Browser) -> str | None:
    """RFC 8910 (DHCP option 114) and RFC 8908 (the API behind it)."""
    try:
        api = link_info().get("CaptivePortal")
        if not api:
            return None
        _, headers, body = browser.fetch(api, accept="application/captive+json")
        if "json" in headers.get("content-type", ""):
            return json.loads(body).get("user-portal-url")
        return api
    except (ValueError, AttributeError, PortalError):
        return None


def pass_portal(allowed=lambda: True) -> bool:
    """True when the internet works over IFACE, after the clicks that it needs."""
    browser = Browser(time.monotonic() + PORTAL_S)
    if online(browser):
        return True
    try:
        url, status, body = browser.open(advertised_portal(browser) or PROBE_URLS[0])
        for _ in range(MAX_STEPS):
            if not allowed():
                return False
            click = choose_click(url, body)
            if click is None:
                log(
                    f"portal {urllib.parse.urlsplit(url).hostname}: no simple button (status {status}), not accepted"
                )
                return False
            log(f"portal {urllib.parse.urlsplit(url).hostname}: accept")
            url, status, body = browser.open(*click)
            for _ in range(3):  # some gateways need a moment
                if online(browser):
                    return True
                time.sleep(1)
    except PortalError as e:
        log(f"portal: {e}")
    return False


# --- Service ----------------------------------------------------------------


class Service:
    def __init__(self) -> None:
        self.wpa = Wpa()
        self.locked: bool | None = None
        self.temp_id: str | None = None
        self.temp_ssid: str | None = None
        self.temp_since = 0.0
        self.checked: tuple | None = (
            None  # (ssid, bssid, good) of the last internet check
        )
        self.checked_at = 0.0
        self.down_since = time.monotonic()
        self.scanned_at = 0.0
        try:
            self.state = json.loads(STATE_FILE.read_text())
            self.state["networks"], self.state["temp"]
        except (OSError, ValueError, KeyError, TypeError):
            self.state = {"networks": {}, "temp": []}

    def save(self) -> None:
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state))
        tmp.replace(STATE_FILE)

    def offroad(self) -> bool:
        try:
            return OFFROAD.read_text().strip() == "1"
        except OSError:
            return False

    def lock(self, locked: bool) -> None:
        if locked == self.locked:
            return
        r = run("nft", "-f", LOCK_RULES if locked else UNLOCK_RULES)
        if r.returncode != 0:
            log(f"nft: {r.stderr.strip()}")
            if locked:
                # Better no Wi-Fi than an open port on a public network
                self.wpa.request("DISCONNECT")
            return
        self.locked = locked
        log(f"{IFACE}: incoming connections {'blocked' if locked else 'allowed'}")

    def low_priority(self, low: bool) -> None:
        if low == DROPIN.exists():
            return
        if low:
            DROPIN.parent.mkdir(parents=True, exist_ok=True)
            DROPIN.write_text(PROBE_DROPIN)
            DROPIN.chmod(0o644)
        else:
            DROPIN.unlink()
        run("networkctl", "reload")
        run("networkctl", "reconfigure", IFACE)
        run("resolvectl", "flush-caches")

    def forget_leftovers(self) -> None:
        """Remove our networks of an earlier run. The UI can save them with SAVE_CONFIG."""
        if not self.state["temp"]:
            return
        if self.wpa.request("PING") != "PONG":
            return
        for n in self.wpa.networks():
            if (
                n["ssid"] in self.state["temp"]
                and self.wpa.request(f"GET_NETWORK {n['id']} key_mgmt") == "NONE"
            ):
                self.wpa.request(f"REMOVE_NETWORK {n['id']}")
        self.state["temp"] = []
        self.save()

    def leave(self, why: str, failed: bool = False, reconnect: bool = True) -> None:
        if self.temp_id is None:
            return
        log(f"leave {self.temp_ssid}: {why}")
        if failed:
            self.state["networks"][self.temp_ssid] = {"failed": time.time()}
        self.wpa.request(f"REMOVE_NETWORK {self.temp_id}")
        if reconnect:
            self.wpa.request("REASSOCIATE")
        self.temp_id = self.temp_ssid = self.checked = None
        self.state["temp"] = []
        self.save()

    def saved_in_range(self, scan: list[dict], min_signal: int = -100) -> bool:
        saved = {
            n["ssid"]
            for n in self.wpa.networks()
            if n["id"] != self.temp_id and "DISABLED" not in n["flags"]
        }  # also skips TEMP-DISABLED: a saved network that does not accept us
        return any(r["ssid"] in saved and r["signal"] >= min_signal for r in scan)

    def candidates(self, scan: list[dict]) -> list[str]:
        known = self.state["networks"]
        now = time.time()
        saved = {
            n["ssid"] for n in self.wpa.networks()
        }  # also those that the user turned off
        best: dict[str, int] = {}
        secure = {r["ssid"] for r in scan if not is_open(r["flags"])}
        for r in scan:
            ssid = r["ssid"]
            if r["signal"] < MIN_SIGNAL or ssid in saved or ssid in secure:
                continue
            if 0 <= now - known.get(ssid, {}).get("failed", -1e12) < RETRY_S:
                continue
            best[ssid] = max(best.get(ssid, -999), r["signal"])
        return sorted(best, key=lambda s: ("ok" not in known.get(s, {}), -best[s]))

    def join(self, ssid: str) -> None:
        log(f"join open network {ssid}")
        self.lock(True)
        self.low_priority(True)
        self.state["temp"] = [ssid]
        self.save()
        net = self.wpa.request("ADD_NETWORK")
        if net is None or not net.isdigit():
            return
        self.temp_id, self.temp_ssid, self.temp_since = net, ssid, time.monotonic()
        for cmd in (f"ssid {decode_ssid(ssid).hex()}", "key_mgmt NONE", "priority -10"):
            if self.wpa.request(f"SET_NETWORK {net} {cmd}") != "OK":
                self.leave(f"SET_NETWORK {cmd.split()[0]} failed", failed=True)
                return
        # Not SELECT_NETWORK: that turns the saved networks off
        self.wpa.request(f"ENABLE_NETWORK {net}")
        self.wpa.request("REASSOCIATE")

    def wait_dhcp(self) -> bool:
        end = time.monotonic() + CONNECT_S
        while time.monotonic() < end:
            if run(
                "ip", "-4", "route", "show", "default", "dev", IFACE, "metric", "2000"
            ).stdout.strip():
                return True
            time.sleep(0.5)
        return False

    def on_open(self, status: dict) -> None:
        """Connected to an open network: ours, or one that the user saved."""
        ssid, now = status.get("ssid", ""), time.monotonic()
        key = (ssid, status.get("bssid"))
        ours = self.temp_id is not None and status.get("id") == self.temp_id
        if ours and not self.offroad():
            self.leave("onroad")
            return
        if (
            self.checked
            and self.checked[:2] == key
            and now - self.checked_at < RECHECK_S
        ):
            return
        if not (self.checked and self.checked[:2] == key and self.checked[2]):
            self.low_priority(True)
            if not self.wait_dhcp():
                log(f"{ssid}: no address")
                self.leave("no DHCP", failed=True)
                self.checked, self.checked_at = (*key, False), time.monotonic()
                return
        good = pass_portal(lambda: self.offroad() or not ours)
        self.checked, self.checked_at = (*key, good), time.monotonic()
        # Stay locked, but give it the normal route priority
        self.low_priority(not good)
        log(f"{ssid}: internet {'works' if good else 'does not work'}")
        if ours:
            if good:
                self.state["networks"][ssid] = {"ok": time.time()}
                self.save()
            else:
                self.leave("no internet", failed=self.offroad())

    def tick(self) -> None:
        status = self.wpa.status()
        now = time.monotonic()
        if status is None:
            # wpa_supplicant does not run (yet), or the hotspot needs incoming connections
            self.lock(not HOTSPOT.exists())
            self.low_priority(False)
            self.temp_id = self.temp_ssid = self.checked = None
            self.down_since = now
            return
        if self.temp_id is None:
            self.forget_leftovers()
        connected = status.get("wpa_state") == "COMPLETED"
        if connected and is_secure(status.get("key_mgmt", "")):
            self.leave("a saved network is back", reconnect=False)
            self.low_priority(False)
            self.lock(False)
            self.checked, self.down_since = None, now
            return
        self.lock(True)
        if connected:
            self.down_since = now
            self.on_open(status)
            if self.temp_id is not None and now - self.scanned_at > SCAN_S:
                self.scanned_at = now
                if self.saved_in_range(self.wpa.scan_results(), RETURN_SIGNAL):
                    self.leave("a saved network is in range")
                else:
                    self.wpa.request("SCAN")
            return
        self.checked = None
        if self.temp_id is not None:
            if not self.offroad():
                self.leave("onroad")
            elif now - self.temp_since > CONNECT_S:
                self.leave("no connection", failed=True)
            return
        if not self.offroad() or now - self.down_since < GRACE_S:
            self.low_priority(False)
            return
        scan = self.wpa.scan_results()
        if self.saved_in_range(scan):
            self.low_priority(False)
            return
        found = self.candidates(scan)
        if found:
            self.join(found[0])
        else:
            self.low_priority(False)

    def loop(self) -> None:
        while True:
            self.tick()
            self.wpa.wait(TICK_S)

    def stop(self) -> None:
        self.leave("service stops")
        self.low_priority(False)


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    service = Service()
    try:
        service.loop()
    finally:
        service.stop()


if __name__ == "__main__":
    main()
