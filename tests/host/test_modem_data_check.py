"""Host tests for the LTE data check of modem.py (os/agnos/nixpilot_data_check.py, patches/modem-data-check.patch)."""

import os
import socket
import sys
import threading
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(
    0,
    os.environ.get("NIXPILOT_MODEM_DIR")
    or str(Path(__file__).parents[2] / "os" / "agnos"),
)
import nixpilot_data_check as dc


class Sim:
    """A clock, a link, and modem.py's loop: one call each second."""

    def __init__(self):
        self.t, self.up, self.probes, self.resets = 1000.0, True, 0, []
        self.check = dc.DataCheck(self.probe, lambda: self.t)

    def probe(self, iface):
        assert iface == "usb0"
        self.probes += 1
        if isinstance(self.up, OSError):
            raise self.up
        return self.up

    def run(self, seconds):
        for _ in range(int(seconds)):
            self.t += 1
            if self.check.needs_reset("usb0"):
                self.resets.append(self.t)
                self.check.reset_sent()


def test_good_link_is_not_reset():
    s = Sim()
    s.run(3600)
    assert s.resets == []
    assert 55 <= s.probes <= 61


def test_stuck_link_is_reset_after_three_minutes():
    s = Sim()
    s.run(120)
    s.up = False
    start = s.t
    s.run(300)
    assert len(s.resets) == 1
    assert dc.FAIL_S <= s.resets[0] - start <= dc.FAIL_S + dc.CHECK_S + dc.RETRY_S


def test_short_loss_is_not_reset():
    s = Sim()
    for _ in range(10):
        s.up = False
        s.run(150)
        s.up = True
        s.run(90)
    assert s.resets == []


def test_resets_become_rare_without_coverage():
    s = Sim()
    s.up = False
    s.run(6 * 3600)
    gaps = [b - a for a, b in zip(s.resets, s.resets[1:], strict=False)]
    assert gaps[0] >= dc.MIN_RESET_GAP_S
    assert gaps == sorted(gaps)
    assert dc.MAX_RESET_GAP_S <= gaps[-1] <= dc.MAX_RESET_GAP_S + 60
    assert len(s.resets) <= 9


def test_gap_starts_again_after_a_good_link():
    s = Sim()
    s.up = False
    s.run(3 * 3600)
    s.up = True
    s.run(3700)
    s.up, s.resets = False, []
    s.run(1000)
    assert len(s.resets) == 2


def test_time_without_connection_does_not_count():
    s = Sim()
    s.up = False
    s.run(100)
    s.t += 1000  # modem.py is in another state: no calls
    s.run(100)
    assert s.resets == []


def test_probe_that_cannot_run_never_resets():
    s = Sim()
    s.up = PermissionError(1, "EPERM")
    s.run(3600)
    assert s.resets == []


def test_no_interface():
    assert Sim().check.needs_reset(None) is False


# --- the real probe, on the loopback interface


@pytest.fixture
def server():
    with socket.create_server(("127.0.0.1", 0)) as s:
        threading.Thread(target=s.listen, daemon=True).start()
        yield s.getsockname()


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()


def test_probe_needs_one_server(server):
    with mock.patch.object(dc, "SERVERS", (closed_port(), server)):
        assert dc.probe("lo") is True


def test_probe_fails_without_a_server():
    with mock.patch.object(dc, "SERVERS", (closed_port(),)):
        assert dc.probe("lo") is False


# --- modem.py with the patch


@pytest.fixture
def modem(monkeypatch):
    if not os.environ.get("NIXPILOT_MODEM_DIR"):
        pytest.skip("needs the patched modem.py")
    monkeypatch.setenv("MODEM_DATA_MODE", "ecm")
    import modem

    m = modem.Modem()
    m.S["connected"] = True
    m._last_connected_poll = float("inf")  # no AT poll
    m._get_data_iface = lambda: "usb0"
    m._data_check = mock.Mock()
    m.sent = []
    m.answers = {"AT+CEREG?": ["+CEREG: 0,5"]}
    m._at = lambda cmd: m.sent.append(cmd) or m.answers.get(cmd, [])
    return m


@pytest.mark.parametrize(
    ("needed", "answer", "reset"),
    [
        (True, ["+CEREG: 0,5"], True),
        (True, ["+CEREG: 0,1"], True),
        (True, ["+CEREG: 0,2"], False),  # searches a network
        (True, [], False),  # the eSIM tool has the port
        (False, ["+CEREG: 0,5"], False),
    ],
)
def test_modem_reset(modem, needed, answer, reset):
    modem._data_check.needs_reset.return_value = needed
    modem.answers["AT+CEREG?"] = answer
    assert modem._do_connected().value == "CONNECTED"
    assert ("AT+CFUN=1,1" in modem.sent) is reset
    assert modem._data_check.reset_sent.called is reset


def test_no_check_while_not_connected(modem):
    modem.S["connected"] = False
    modem._do_connected()
    modem._data_check.needs_reset.assert_not_called()
