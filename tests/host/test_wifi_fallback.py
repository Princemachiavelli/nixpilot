"""Tests for os/modules/scripts/wifi-fallback.py and the globals in migrate-wifi-to-wpa.py."""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(
    os.environ.get(
        "NIXPILOT_WIFI_SCRIPTS", Path(__file__).parents[2] / "os/modules/scripts"
    )
)


def load(name):
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), SCRIPTS / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(SCRIPTS))
wf = load("wifi-fallback")
migrate = load("migrate-wifi-to-wpa")

WIFI = {"dev": "wlan0", "gateway": "192.168.1.1", "metric": 100, "protocol": "dhcp"}
LTE = {"dev": "usb0", "gateway": "192.168.10.1", "metric": 1000, "protocol": "dhcp"}


class World:
    """Routes, internet and clock."""

    def __init__(self):
        self.base = [WIFI, LTE]
        self.ours = None
        self.net = {"wlan0": True, "usb0": True}
        self.t = 1000.0
        self.probes = []

    def default(self):
        routes = self.base + ([self.ours] if self.ours else [])
        return sorted(routes, key=lambda r: r["metric"])

    def use(self, route):
        self.ours = {**route, "metric": wf.METRIC, "protocol": wf.PROTO}

    def clear(self):
        self.ours = None

    def probe(self, iface):
        self.probes.append(iface)
        return self.net[iface]

    @property
    def dev(self):
        return self.default()[0]["dev"]


@pytest.fixture
def world():
    return World()


@pytest.fixture
def fallback(world):
    return wf.Fallback(world, world.probe, lambda: world.t)


def run(world, fallback, seconds):
    end = world.t + seconds
    while world.t < end:
        world.t += fallback.tick()


def test_good_wifi_never_uses_lte(world, fallback):
    run(world, fallback, 3600)
    assert world.dev == "wlan0"
    assert "usb0" not in world.probes


def test_switches_and_comes_back(world, fallback):
    run(world, fallback, 60)
    world.net["wlan0"] = False
    run(world, fallback, 60)
    assert world.dev == "usb0"
    world.net["wlan0"] = True
    run(world, fallback, 30)
    assert world.dev == "usb0"  # not at the first good probe
    run(world, fallback, 60)
    assert world.dev == "wlan0"
    assert world.ours is None


def test_one_lost_probe_changes_nothing(world, fallback):
    run(world, fallback, 60)
    world.net["wlan0"] = False
    fallback.tick()
    world.net["wlan0"] = True
    run(world, fallback, 600)
    assert "usb0" not in world.probes


def test_mostly_lost_probes_switch(world, fallback):
    results = iter([True, False, True, False, False])
    fallback.probe = lambda iface: True if iface == "usb0" else next(results)
    for _ in range(5):
        assert world.dev == "wlan0"
        fallback.tick()
    assert world.dev == "usb0"


def test_stays_on_wifi_when_lte_is_dead_too(world, fallback):
    world.net = {"wlan0": False, "usb0": False}
    run(world, fallback, 600)
    assert world.dev == "wlan0"
    world.net["usb0"] = True
    run(world, fallback, 30)
    assert world.dev == "usb0"


def test_relapse_waits_longer(world, fallback):
    def cycle():
        world.net["wlan0"] = False
        run(world, fallback, 60)
        assert world.dev == "usb0"
        world.net["wlan0"] = True
        start = world.t
        while world.dev == "usb0":
            world.t += fallback.tick()
        return world.t - start

    first, second, third = cycle(), cycle(), cycle()
    assert first < second < third
    for _ in range(6):
        last = cycle()
    assert last <= wf.MAX_RETURN_GOOD * wf.RETURN_S + 30
    run(world, fallback, wf.RELAPSE_S + 60)
    assert cycle() == pytest.approx(first, abs=wf.RETURN_S)


def test_route_is_put_back(world, fallback):
    world.net["wlan0"] = False
    run(world, fallback, 60)
    world.ours = None  # systemd-networkd configured the interface again
    fallback.tick()
    assert world.dev == "usb0"


@pytest.mark.parametrize(
    "base",
    [
        [LTE],  # Wi-Fi went away
        [WIFI],  # LTE went away
        [{**WIFI, "metric": 2000}, LTE],  # open network before its portal
        [WIFI, {**LTE, "dev": "eth0", "metric": 50}],  # another network is preferred
    ],
)
def test_removes_the_route_when_not_applicable(world, fallback, base):
    world.net["wlan0"] = False
    run(world, fallback, 60)
    assert world.ours
    world.base = base
    fallback.tick()
    assert world.ours is None
    world.probes.clear()
    run(world, fallback, 120)
    assert world.ours is None
    assert not world.probes


def test_new_network_starts_clean(world, fallback):
    world.net["wlan0"] = False
    run(world, fallback, 60)
    world.net["wlan0"] = True
    world.base = [{**WIFI, "gateway": "10.0.0.1"}, LTE]
    fallback.tick()
    assert world.dev == "wlan0"


BGSCAN = 'bgscan="simple:30:-75:300"'


def test_bgscan_global_with_a_network_that_has_its_own():
    text = 'country=US\n\nnetwork={\n\tssid="orin"\n\tbgscan=""\n}\n'
    new, changed = migrate.ensure_globals(text)
    assert changed
    assert BGSCAN in new[: new.index("network={")]
    assert '\tbgscan=""\n' in new
    assert migrate.ensure_globals(new) == (new, False)


def test_bgscan_of_the_user_stays():
    text = migrate.HEADER.replace(BGSCAN, 'bgscan=""')
    assert migrate.ensure_globals(text) == (text, False)
    assert migrate.ensure_globals(migrate.HEADER) == (migrate.HEADER, False)
