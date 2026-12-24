"""Unit tests for nixpilot's local navigation destination HTTP bridge."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

_nav_bridge_path = (
    Path(sys.argv[1])
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-")
    else Path(__file__).with_name("nav_bridge.py")
)
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
    sys.argv = [sys.argv[0], *sys.argv[2:]]
_spec = importlib.util.spec_from_file_location("nav_bridge", _nav_bridge_path)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

ParamStore = _mod.ParamStore
TelemetryReader = _mod.TelemetryReader
compute_e2e_badge = _mod.compute_e2e_badge
make_handler = _mod.make_handler
parse_coords_from_url = _mod.parse_coords_from_url
parse_destination_payload = _mod.parse_destination_payload


class TestNavBridgeParsing(unittest.TestCase):
    def test_json_lat_lon(self) -> None:
        d = parse_destination_payload(
            b'{"latitude": 33.6846, "longitude": -117.8265, "name": "Irvine"}'
        )
        self.assertEqual(
            d, {"latitude": 33.6846, "longitude": -117.8265, "place_name": "Irvine"}
        )

    def test_json_short_keys(self) -> None:
        d = parse_destination_payload(b'{"lat": "33.6", "lng": "-117.7"}')
        self.assertEqual(d, {"latitude": 33.6, "longitude": -117.7})

    def test_apple_maps_url(self) -> None:
        url = "https://maps.apple.com/?ll=33.6846,-117.8265&q=Trader%20Joe%27s"
        lat, lon, name = parse_coords_from_url(url) or (0.0, 0.0, "")
        self.assertAlmostEqual(lat, 33.6846)
        self.assertAlmostEqual(lon, -117.8265)
        self.assertEqual(name, "Trader Joe's")

        d = parse_destination_payload(json.dumps({"url": url}).encode())
        self.assertEqual(
            d,
            {"latitude": 33.6846, "longitude": -117.8265, "place_name": "Trader Joe's"},
        )

    def test_google_maps_at_url(self) -> None:
        url = "https://www.google.com/maps/place/Test/@33.6913,-117.9241,17z"
        d = parse_destination_payload(url.encode())
        self.assertEqual(d, {"latitude": 33.6913, "longitude": -117.9241})

    def test_raw_coord_pair(self) -> None:
        d = parse_destination_payload(b"33.6001, -117.7262")
        self.assertEqual(d, {"latitude": 33.6001, "longitude": -117.7262})

    def test_out_of_range_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_destination_payload(b'{"latitude": 95.0, "longitude": -117.0}')
        with self.assertRaises(ValueError):
            parse_destination_payload(b'{"url": "not a coordinate"}')


class TestNavBridgeHttp(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.params_dir = Path(self.tmp.name)
        self.store = ParamStore(params_dir=self.params_dir)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.store, TelemetryReader(enabled=False))
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        ctype: str = "application/json",
    ) -> tuple[int, bytes]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=body, method=method
        )
        if body is not None:
            req.add_header("Content-Type", ctype)
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, err.read()

    def test_post_status_delete_roundtrip(self) -> None:
        code, body = self._req(
            "POST", "/nav", b'{"latitude": 33.68, "longitude": -117.82, "name": "Home"}'
        )
        self.assertEqual(code, 200)
        self.assertEqual(
            json.loads(body)["destination"],
            {"latitude": 33.68, "longitude": -117.82, "place_name": "Home"},
        )

        code, body = self._req("GET", "/status")
        self.assertEqual(code, 200)
        status = json.loads(body)
        self.assertEqual(
            status["destination"],
            {"latitude": 33.68, "longitude": -117.82, "place_name": "Home"},
        )

        code, _ = self._req("DELETE", "/nav")
        self.assertEqual(code, 200)
        self.assertIsNone(self.store.get_json("NavDestination"))

    def test_bad_request_returns_400(self) -> None:
        code, body = self._req("POST", "/nav", b'{"latitude": 999, "longitude": 0}')
        self.assertEqual(code, 400)
        self.assertFalse(json.loads(body)["ok"])

    def test_invalid_content_length_returns_400(self) -> None:
        import http.client

        for cl in ("-5", "not-a-number"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
            conn.putrequest("POST", "/nav")
            conn.putheader("Content-Length", cl)
            conn.endheaders()
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            self.assertEqual(resp.status, 400, f"expected 400 for Content-Length={cl}")
            self.assertFalse(json.loads(body)["ok"])

    def test_hud_manifest_and_sse_events(self) -> None:
        code, body = self._req("GET", "/hud")
        self.assertEqual(code, 200)
        self.assertIn(b"nixpilot E2E HUD", body)
        self.assertIn(b"EventSource('/events')", body)

        code, body = self._req("GET", "/manifest.webmanifest")
        self.assertEqual(code, 200)
        manifest = json.loads(body)
        self.assertEqual(manifest["start_url"], "/hud")
        self.assertEqual(manifest["display"], "standalone")

        code, body = self._req("GET", "/events?once=1")
        self.assertEqual(code, 200)
        self.assertTrue(body.startswith(b"data: "))
        frame = json.loads(body[len(b"data: ") :].strip())
        self.assertIn("e2e_badge", frame)
        self.assertEqual(frame["e2e_badge"]["label"], "MADS OFF")

        code, body = self._req("GET", "/status?full=1")
        self.assertEqual(code, 200)
        full = json.loads(body)
        self.assertIn("e2e_badge", full)
        self.assertIn("lane_prep", full)

    def test_compute_e2e_badge_states(self) -> None:
        car_on = {
            "lat_active": True,
            "v_ms": 6.0,
            "left_blinker": False,
            "right_blinker": False,
        }
        self.assertEqual(
            compute_e2e_badge(car_on, None, {"turnL": 0.9})["label"], "TURN L"
        )
        self.assertEqual(
            compute_e2e_badge(
                {**car_on, "v_ms": 26.0},
                {
                    "maneuver_type": "off ramp",
                    "maneuver_modifier": "right",
                    "maneuver_distance_m": 600.0,
                },
                {},
                lane_prep=("R", 600.0),
            )["label"],
            "MOVE R 0.4mi",
        )
        self.assertEqual(
            compute_e2e_badge(
                {**car_on, "left_blinker": True},
                {
                    "maneuver_type": "turn",
                    "maneuver_modifier": "left",
                    "maneuver_distance_m": 120.0,
                },
                {},
            )["label"],
            "WAIT L 390ft",
        )
        self.assertEqual(
            compute_e2e_badge(
                car_on,
                {
                    "maneuver_type": "turn",
                    "maneuver_modifier": "left",
                    "maneuver_distance_m": 24.0,
                },
                {},
                confirm_turns=True,
            )["label"],
            "SIG L 80ft",
        )


if __name__ == "__main__":
    unittest.main()
