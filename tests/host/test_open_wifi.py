"""Tests for os/modules/scripts/open-wifi.py: which networks and which portal pages it accepts."""

import importlib.util
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

SCRIPT = os.environ.get(
    "NIXPILOT_OPEN_WIFI",
    str(Path(__file__).parents[2] / "os/modules/scripts/open-wifi.py"),
)
spec = importlib.util.spec_from_file_location("open_wifi", SCRIPT)
ow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ow)

URL = "http://portal.test/login?mac=1"


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ("[ESS]", True),
        ("[ESS][UTF-8]", True),
        ("[OWE-TRANS-OPEN][ESS]", True),
        ("[WPA2-PSK-CCMP][ESS]", False),
        ("[WPA2-PSK+SAE-CCMP][SAE-H2E][ESS][UTF-8]", False),
        ("[WPA2-OWE-CCMP][ESS]", False),
        ("[WEP][ESS]", False),
        ("[IBSS]", False),
        ("[ESS][P2P]", False),
        ("[ESS][HS20]", False),
        ("", False),
    ],
)
def test_is_open(flags, expected):
    assert ow.is_open(flags) is expected


@pytest.mark.parametrize(
    ("key_mgmt", "expected"),
    [
        ("WPA2-PSK", True),
        ("SAE", True),
        ("FT-PSK", True),
        ("WPA2/IEEE 802.1X/EAP", True),
        ("NONE", False),
        ("OWE", False),
        ("IEEE 802.1X (no WPA)", False),
        ("", False),
    ],
)
def test_is_secure(key_mgmt, expected):
    # "(no WPA)" is dynamic WEP
    assert ow.is_secure(key_mgmt) is expected


def test_decode_ssid():
    assert (
        ow.decode_ssid(r"Joe\xe2\x80\x99s \"Cafe\" \\ 1")
        == 'Joe’s "Cafe" \\ 1'.encode()
    )


def test_parse_scan_skips_hidden():
    rows = (
        "aa\t2412\t-50\t[ESS]\tCafe Guest",
        "bb\t2412\t-50\t[ESS]\t",
        "cc\t2412\t-50\t[ESS]\t\\x00\\x00",
    )
    text = "\n".join(("bssid / frequency / signal level / flags / ssid", *rows))
    assert [r["ssid"] for r in ow.parse_scan(text)] == ["Cafe Guest"]


def test_click_through_form():
    body = """<form action="/accept" method="POST"><input type="hidden" name="tok" value="a&amp;b">
      <input type="checkbox" name="terms"> I agree <button name="go" value="1">Get online</button></form>"""
    assert ow.choose_click(URL, body) == (
        "http://portal.test/accept",
        "tok=a%26b&terms=on&go=1",
    )


def test_get_form_replaces_query():
    body = '<form action="ok?x=1"><input type=hidden name=a value=2><input type=submit value="Connect"></form>'
    assert ow.choose_click(URL, body) == ("http://portal.test/ok?a=2", None)


@pytest.mark.parametrize(
    "field",
    [
        '<input type="email" name="email">',
        '<input name="room">',
        '<input type="password" name="p">',
        '<input type="tel" name="phone">',
        '<select name="country"></select>',
        '<textarea name="t"></textarea>',
        '<input type="radio" name="plan" value="1">',
    ],
)
def test_never_fills_a_field(field):
    assert (
        ow.choose_click(URL, f"<form method=post>{field}<button>Accept</button></form>")
        is None
    )


@pytest.mark.parametrize(
    "label", ["Buy 1 hour", "Continue with Facebook", "Sign up and connect", "Decline"]
)
def test_denied_buttons(label):
    assert (
        ow.choose_click(URL, f"<form method=post><button>{label}</button></form>")
        is None
    )


def test_prefers_accept_over_other_forms():
    body = """<form action=/lang method=post><button>Español</button></form>
      <form action=/pay method=post><button>Buy premium</button></form>
      <form action=/free method=post><button>Continue</button></form>"""
    assert ow.choose_click(URL, body) == ("http://portal.test/free", "")


def test_several_unknown_buttons_need_a_person():
    body = "<form action=/a method=post><button>A</button></form><form action=/b method=post><button>B</button></form>"
    assert ow.choose_click(URL, body) is None


def test_link():
    body = '<a href="/terms">Terms</a> <a href="javascript:go()">Accept</a> <a href="/go?x=1"><b>Accept and connect</b></a>'
    assert ow.choose_click(URL, body) == ("http://portal.test/go?x=1", None)


def test_page_redirect():
    assert (
        ow.page_redirect('<meta http-equiv="Refresh" content="0; url=http://a.test/x">')
        == "http://a.test/x"
    )
    assert (
        ow.page_redirect("<script>window.location.href = 'http://a.test/y';</script>")
        == "http://a.test/y"
    )
    assert (
        ow.page_redirect(
            "<script>location='x'</script><form><button>Accept</button></form>"
        )
        is None
    )


@pytest.mark.parametrize("host", ["127.0.0.1", "169.254.1.1", "0.0.0.0", "::1"])
def test_no_local_services(host):
    with pytest.raises(ow.PortalError):
        ow.resolve(host)


def test_dns():
    question = ow.dns_question("probe.test", 0x1234)
    assert question[12:] == b"\x05probe\x04test\0\0\x01\0\x01"
    cname = b"\xc0\x0c\0\x05\0\x01\0\0\0\x3c\0\x02\xc0\x0c"
    a = b"\xc0\x0c\0\x01\0\x01\0\0\0\x3c\0\x04\x0a\x01\0\x01"
    answer = b"\x12\x34\x81\x80\0\x01\0\x02\0\0\0\0" + question[12:] + cname + a
    assert ow.dns_answers(answer, 0x1234) == ["10.1.0.1"]
    assert ow.dns_answers(answer, 0x9999) == []
    assert ow.dns_answers(answer[:30], 0x1234) == []
    assert ow.dns_answers(b"", 0x1234) == []


class Portal(BaseHTTPRequestHandler):
    accepted = False
    posts: ClassVar[list[str]] = []

    def answer(self, code, body=b"", **headers):
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/generate_204":
            if Portal.accepted:
                self.answer(204)
            else:
                self.answer(302, Location="/login?a=b c", Set_Cookie="sid=7; Path=/")
        else:
            self.answer(
                200,
                b"<form action='/accept' method='post'><input type=hidden name=t value=9><button>Accept</button></form>",
            )

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        Portal.posts.append(f"{self.path} {body} {self.headers['Cookie']}")
        Portal.accepted = True
        self.answer(303, Location="/done")

    def log_message(self, *_):
        pass


def test_pass_portal(monkeypatch):
    import socket

    server = HTTPServer(("127.0.0.1", 0), Portal)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    browser = ow.Browser(
        time.monotonic() + 20,
        lambda *_: socket.create_connection(server.server_address),
    )
    monkeypatch.setattr(ow, "Browser", lambda _deadline: browser)
    monkeypatch.setattr(ow, "PROBE_URLS", ["http://probe.test/generate_204"])
    monkeypatch.setattr(ow, "advertised_portal", lambda _b: None)
    assert ow.pass_portal() is True
    assert Portal.posts == ["/accept t=9 sid=7"]
    server.shutdown()


def scan_row(ssid, signal, flags="[ESS]"):
    return {"ssid": ssid, "signal": signal, "flags": flags}


@pytest.fixture
def service(monkeypatch, tmp_path):
    monkeypatch.setattr(ow, "STATE_FILE", tmp_path / "state.json")
    s = ow.Service()
    s.wpa.networks = lambda: [
        {"id": "0", "ssid": "home", "flags": ""},
        {"id": "1", "ssid": "off", "flags": "[DISABLED]"},
        {"id": "2", "ssid": "bad", "flags": "[TEMP-DISABLED]"},
    ]
    return s


def test_candidates(service):
    service.state["networks"] = {
        "failed": {"failed": time.time() - 60},
        "retry": {"failed": time.time() - 2 * ow.RETRY_S},
        "known": {"ok": 1},
    }
    scan = [
        scan_row("weak", -85),
        scan_row("strong", -40),
        scan_row("failed", -30),
        scan_row("retry", -60),
        scan_row("known", -70),
        scan_row("off", -30),
        scan_row("locked", -30, "[WPA2-PSK-CCMP][ESS]"),
        scan_row("twin", -30),
        scan_row("twin", -50, "[WPA2-PSK-CCMP][ESS]"),
    ]
    assert service.candidates(scan) == ["known", "strong", "retry"]


def test_saved_in_range(service):
    assert service.saved_in_range([scan_row("home", -70, "[WPA2-PSK-CCMP][ESS]")])
    assert not service.saved_in_range([scan_row("off", -30), scan_row("bad", -30)])
