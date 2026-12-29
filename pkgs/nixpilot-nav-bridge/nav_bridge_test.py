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

BleChunkAssembler = _mod.BleChunkAssembler
BleGattServer = _mod.BleGattServer
HistoryStore = _mod.HistoryStore
ParamStore = _mod.ParamStore
TelemetryReader = _mod.TelemetryReader
_extract_model_plan = _mod._extract_model_plan
_parse_mapbox_reverse = _mod._parse_mapbox_reverse
_parse_nominatim_reverse = _mod._parse_nominatim_reverse
ble_encode_chunks = _mod.ble_encode_chunks
build_ble_telemetry_frame = _mod.build_ble_telemetry_frame
compute_e2e_badge = _mod.compute_e2e_badge
compute_e2e_debug = _mod.compute_e2e_debug
handle_ble_command = _mod.handle_ble_command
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
        self.assertIn(b"MODEL / PLAN / E2E DEBUG", body)
        self.assertIn(b'id="debugPanel"', body)
        self.assertIn(b'id="btnDebug"', body)
        self.assertIn(b'id="btnBle"', body)
        self.assertIn(b"7a6e0001-4e69-7850-696c-6f744e617600", body)
        self.assertIn(b'id="btnCopyDbg"', body)

        code, sw_body = self._req("GET", "/sw.js")
        self.assertEqual(code, 200)
        self.assertIn(b"nixpilot-hud-v2", sw_body)

        code, off_body = self._req("GET", "/hud/offline.html")
        self.assertEqual(code, 200)
        self.assertIn(b"nixpilot E2E HUD", off_body)
        self.assertIn(b"bleFeedChunk", off_body)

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
        self.assertIn("e2e_debug", frame)
        self.assertIn("model_plan", frame)
        self.assertIn("controls_plan", frame)
        self.assertEqual(frame["e2e_debug"]["turn_gate"]["blocker"], "E2E_OFF")

        code, body = self._req("GET", "/status?full=1")
        self.assertEqual(code, 200)
        full = json.loads(body)
        self.assertIn("e2e_badge", full)
        self.assertIn("e2e_debug", full)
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

    def test_history_recent_order_dedup_unlimited_and_delete(self) -> None:
        hist_path = self.params_dir / "custom_history.json"
        hs = HistoryStore(hist_path)
        # No entry cap: verify 60 distinct destinations are all kept
        for i in range(60):
            hs.record(
                {
                    "latitude": 33.5 + i * 0.01,
                    "longitude": -118.0,
                    "place_name": f"Place {i}",
                },
                now=1000.0 + i,
            )
        items = hs.list()
        self.assertEqual(len(items), 60)
        self.assertEqual(items[0]["place_name"], "Place 59")
        self.assertEqual(items[-1]["place_name"], "Place 0")

        # Re-using Place 0 (~10m away, unnamed) bumps it to top and keeps its name
        hs.record({"latitude": 33.50005, "longitude": -118.0}, now=2000.0)
        items = hs.list()
        self.assertEqual(len(items), 60)
        self.assertEqual(items[0]["place_name"], "Place 0")
        self.assertEqual(items[0]["use_count"], 2)

        # Persists cleanly across reload
        hs2 = HistoryStore(hist_path)
        self.assertEqual(len(hs2.list()), 60)
        self.assertEqual(hs2.list()[0]["place_name"], "Place 0")

        # Single-item delete works
        self.assertTrue(hs2.delete(33.50005, -118.0))
        self.assertEqual(len(hs2.list()), 59)
        self.assertEqual(hs2.list()[0]["place_name"], "Place 59")

    def test_http_history_and_reverse_geocode_lookup(self) -> None:
        calls: list[tuple[float, float]] = []

        def fake_geocoder(lat: float, lon: float) -> tuple[str, str]:
            calls.append((lat, lon))
            return "Trader Joe's", "2222 N Bellflower Blvd, Long Beach"

        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(
                self.store,
                TelemetryReader(enabled=False),
                history=HistoryStore(self.params_dir / "geo_hist.json"),
                reverse_geocoder=fake_geocoder,
            ),
        )
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:

            def req(method: str, path: str, body: bytes | None = None):
                r = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}", data=body, method=method
                )
                if body is not None:
                    r.add_header("Content-Type", "application/json")
                with urllib.request.urlopen(r, timeout=3) as resp:
                    return resp.status, json.loads(resp.read())

            # Unnamed destination triggers reverse lookup
            code, res = req("POST", "/nav", b'{"lat": 33.7965, "lon": -118.1251}')
            self.assertEqual(code, 200)
            self.assertEqual(res["destination"]["place_name"], "Trader Joe's")
            self.assertEqual(
                res["destination"]["place_details"],
                "2222 N Bellflower Blvd, Long Beach",
            )
            self.assertEqual(len(calls), 1)

            # Re-sending nearby unnamed coords reuses cached history name (no 2nd lookup)
            code, res2 = req("POST", "/nav", b'{"lat": 33.79655, "lon": -118.1251}')
            self.assertEqual(code, 200)
            self.assertEqual(res2["destination"]["place_name"], "Trader Joe's")
            self.assertEqual(len(calls), 1)

            # Explicitly named destination skips reverse lookup
            code, res3 = req(
                "POST",
                "/nav",
                b'{"lat": 33.8045, "lon": -118.1892, "name": "Work"}',
            )
            self.assertEqual(code, 200)
            self.assertEqual(res3["destination"]["place_name"], "Work")
            self.assertEqual(len(calls), 1)

            # GET /history returns most-recent first (Work, then Trader Joe's)
            code, hres = req("GET", "/history")
            self.assertEqual(code, 200)
            self.assertEqual(
                [e["place_name"] for e in hres["history"]],
                ["Work", "Trader Joe's"],
            )

            # DELETE single history entry by lat/lon
            code, dres = req("DELETE", "/history?lat=33.8045&lon=-118.1892")
            self.assertEqual(code, 200)
            self.assertTrue(dres["deleted"])
            self.assertEqual(
                [e["place_name"] for e in dres["history"]], ["Trader Joe's"]
            )

            # UI pages include history & slide-to-delete affordances
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as resp:
                home_html = resp.read()
            self.assertIn(b"Recent Destinations", home_html)
            self.assertIn(b"attachSwipe", home_html)
            self.assertIn(b"Open in Google Maps", home_html)
            self.assertIn(b"google.com/maps/dir/?api=1&destination=", home_html)
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/hud", timeout=3
            ) as resp:
                hud_html = resp.read()
            self.assertIn(b"Recent Destinations", hud_html)
            self.assertIn(b"attachSwipe", hud_html)
            self.assertIn(b"Open in Google Maps", hud_html)
            self.assertIn(b"google.com/maps/dir/?api=1&destination=", hud_html)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_reverse_geocode_parsers(self) -> None:
        mb_poi = {
            "features": [
                {
                    "text": "Target",
                    "place_type": ["poi"],
                    "place_name": "Target, 2270 N Bellflower Blvd, Long Beach, California 90815",
                }
            ]
        }
        self.assertEqual(
            _parse_mapbox_reverse(mb_poi),
            ("Target", "2270 N Bellflower Blvd, Long Beach"),
        )

        mb_addr = {
            "features": [
                {
                    "text": "Willow St",
                    "address": "2550",
                    "place_type": ["address"],
                    "place_name": "2550 Willow St, Signal Hill, California 90755",
                }
            ]
        }
        self.assertEqual(
            _parse_mapbox_reverse(mb_addr),
            ("2550 Willow St", "Signal Hill, California 90755"),
        )

        nom_poi = {
            "name": "In-N-Out Burger",
            "address": {
                "house_number": "6391",
                "road": "E Pacific Coast Hwy",
                "city": "Long Beach",
                "state": "California",
            },
        }
        self.assertEqual(
            _parse_nominatim_reverse(nom_poi),
            ("In-N-Out Burger", "6391 E Pacific Coast Hwy, Long Beach"),
        )

        nom_addr = {
            "name": "",
            "address": {
                "house_number": "1234",
                "road": "Cover St",
                "city": "Long Beach",
                "state": "California",
            },
        }
        self.assertEqual(
            _parse_nominatim_reverse(nom_addr),
            ("1234 Cover St", "Long Beach, California"),
        )

    def test_compute_e2e_debug_turn_gates(self) -> None:
        nav_l = {
            "maneuver_type": "turn",
            "maneuver_modifier": "left",
            "maneuver_distance_m": 26.8,
        }
        car_ok = {
            "v_ms": 3.2,
            "v_mph": 7.2,
            "lat_active": True,
            "enabled": True,
            "left_blinker": True,
            "right_blinker": False,
            "steering_pressed": False,
            "steer_torque": 0.0,
            "steer_act_deg": 5.0,
            "standstill": False,
        }
        mp_pred = {
            "desire_state": {"turnL": 0.05, "turnR": 0.0},
            "desire_pred": {"turnL": 0.94, "turnR": 0.01},
            "lane_change_state": "off",
            "action_curv": -0.006,
            "plan_curv_peak": -0.010,
        }

        # Disabled E2E
        dbg = compute_e2e_debug(
            car_ok, nav_l, mp_pred, None, early_e2e_enabled=False, confirm_turns=True
        )
        self.assertEqual(dbg["turn_gate"]["blocker"], "E2E_OFF")

        # Distance outside 18.0m desire_helper gate while model already predicts turnL=94%
        dbg = compute_e2e_debug(
            car_ok, nav_l, mp_pred, None, early_e2e_enabled=True, confirm_turns=True
        )
        g = dbg["turn_gate"]
        self.assertEqual(g["blocker"], "DIST_OUTSIDE_WIN")
        self.assertEqual(g["gate_win_m"], 18.0)
        self.assertFalse(g["dist_ok"])
        self.assertIn("94%", g["summary"])

        # Inside 18.0m gate, blinker off with confirm_turns=True -> NEED_SIGNAL
        nav_l_near = {**nav_l, "maneuver_distance_m": 14.0}
        dbg = compute_e2e_debug(
            {**car_ok, "left_blinker": False},
            nav_l_near,
            mp_pred,
            None,
            early_e2e_enabled=True,
            confirm_turns=True,
        )
        self.assertEqual(dbg["turn_gate"]["blocker"], "NEED_SIGNAL")
        self.assertFalse(dbg["turn_gate"]["signal_ok"])

        # Inside gate, speed > 25 mph -> SPEED_TOO_HIGH
        dbg = compute_e2e_debug(
            {**car_ok, "v_ms": 13.0, "v_mph": 29.1},
            nav_l_near,
            mp_pred,
            None,
            early_e2e_enabled=True,
            confirm_turns=True,
        )
        self.assertEqual(dbg["turn_gate"]["blocker"], "SPEED_TOO_HIGH")

        # MADS paused at standstill
        dbg = compute_e2e_debug(
            {
                **car_ok,
                "lat_active": False,
                "v_ms": 0.0,
                "v_mph": 0.0,
                "standstill": True,
            },
            nav_l_near,
            mp_pred,
            {"panda_allowed": True},
            early_e2e_enabled=True,
            confirm_turns=True,
        )
        self.assertEqual(dbg["turn_gate"]["blocker"], "MADS_PAUSED")
        self.assertEqual(dbg["turn_gate"]["mads_pause_hint"], "STANDSTILL")

        # Firing with strong curvature -> FIRING / NONE
        mp_firing = {
            **mp_pred,
            "desire_state": {"turnL": 1.0, "turnR": 0.0},
            "action_curv": -0.045,
            "plan_curv_peak": -0.082,
        }
        dbg = compute_e2e_debug(
            car_ok,
            nav_l_near,
            mp_firing,
            {"panda_allowed": True},
            early_e2e_enabled=True,
            confirm_turns=True,
        )
        self.assertEqual(dbg["turn_gate"]["status"], "FIRING")
        self.assertEqual(dbg["turn_gate"]["blocker"], "NONE")

        # Firing but model stays straight -> MODEL_NO_CURV warning
        mp_straight = {
            **mp_pred,
            "desire_state": {"turnL": 1.0, "turnR": 0.0},
            "action_curv": -0.001,
            "plan_curv_peak": 0.001,
        }
        dbg = compute_e2e_debug(
            car_ok,
            nav_l_near,
            mp_straight,
            {"panda_allowed": True},
            early_e2e_enabled=True,
            confirm_turns=True,
        )
        self.assertEqual(dbg["turn_gate"]["status"], "FIRING")
        self.assertEqual(dbg["turn_gate"]["blocker"], "MODEL_NO_CURV")

        # Opposing torque blocks turn
        dbg = compute_e2e_debug(
            {**car_ok, "steering_pressed": True, "steer_torque": -120.0},
            nav_l_near,
            mp_pred,
            None,
            early_e2e_enabled=True,
            confirm_turns=True,
        )
        self.assertEqual(dbg["turn_gate"]["blocker"], "OPPOSING_STEER")

        # No nav route: blinker < 15 mph fires blinker turn; >= 15 mph blocked as lane-change band
        dbg = compute_e2e_debug(
            car_ok, None, mp_firing, None, early_e2e_enabled=True, confirm_turns=True
        )
        self.assertEqual(dbg["turn_gate"]["status"], "FIRING")
        self.assertEqual(dbg["turn_gate"]["target_desire"], "turnL")
        dbg_fast = compute_e2e_debug(
            {**car_ok, "v_ms": 9.0, "v_mph": 20.1},
            None,
            mp_firing,
            None,
            early_e2e_enabled=True,
            confirm_turns=True,
        )
        self.assertEqual(dbg_fast["turn_gate"]["blocker"], "SPEED_TOO_HIGH")

    def test_extract_model_plan(self) -> None:
        from types import SimpleNamespace

        xs = [float(i * 2) for i in range(20)]
        ys = [0.0 if x < 10 else (x - 10) * 0.25 for x in xs]
        vel_x = [4.0] * 20
        or_z = [0.02 if i < 6 else 0.32 for i in range(20)]
        dp = [0.0] * 32
        dp[1 * 8 + 2] = 0.85  # turnR predicted at t=2s
        m = SimpleNamespace(
            meta=SimpleNamespace(
                desireState=[0.0, 0.0, 0.95, 0.0, 0.0, 0.0, 0.0, 0.0],
                desirePrediction=dp,
                engagedProb=0.92,
                hardBrakePredicted=False,
                laneChangeState="off",
                laneChangeDirection="none",
                disengagePredictions=SimpleNamespace(
                    gasDisengageProbs=[0.02, 0.05],
                    brakeDisengageProbs=[0.01, 0.12],
                    steerOverrideProbs=[0.03, 0.28],
                ),
            ),
            action=SimpleNamespace(
                desiredCurvature=0.042, desiredAcceleration=-0.35, shouldStop=False
            ),
            position=SimpleNamespace(x=xs, y=ys),
            velocity=SimpleNamespace(x=vel_x),
            orientationRate=SimpleNamespace(z=or_z),
            roadEdges=[
                SimpleNamespace(x=[0.0, 5.0, 10.0], y=[-3.0, -3.1, -3.2]),
                SimpleNamespace(x=[0.0, 5.0, 10.0], y=[3.8, 3.85, 4.0]),
            ],
            leadsV3=[SimpleNamespace(prob=0.88, x=[24.5], v=[-1.2])],
            modelExecutionTime=0.0294,
            frameDropPerc=0.5,
            confidence="green",
        )
        mp = _extract_model_plan(m, v_ms=4.0)
        self.assertAlmostEqual(mp["action_curv"], 0.042, places=4)
        self.assertAlmostEqual(mp["plan_curv_near"], 0.005, places=4)
        self.assertAlmostEqual(mp["plan_curv_peak"], 0.08, places=4)
        self.assertAlmostEqual(mp["path_y_15m"], 1.25, places=2)
        self.assertAlmostEqual(mp["right_edge_5m"], 3.85, places=2)
        self.assertEqual(mp["desire_state"]["turnR"], 0.95)
        self.assertEqual(mp["desire_pred"]["turnR"], 0.85)
        self.assertGreater(mp["turn_plan_weight"], 0.2)
        self.assertEqual(mp["exec_ms"], 29.4)
        self.assertEqual(mp["lead"]["d_rel"], 24.5)
        self.assertEqual(mp["disengage"]["steer"], 0.28)

    def test_ble_chunking_and_commands(self) -> None:
        # Multi-chunk roundtrip (iOS 185B ATT MTU -> 175B payload chunks)
        payload = json.dumps({"msg": "x" * 520, "n": 42}).encode("utf-8")
        chunks = ble_encode_chunks(payload, msg_id=7)
        self.assertGreaterEqual(len(chunks), 3)
        self.assertTrue(all(len(c) <= 178 for c in chunks))
        asm = BleChunkAssembler()
        got = None
        for idx, ch in enumerate(chunks):
            got = asm.feed(ch)
            if idx < len(chunks) - 1:
                self.assertIsNone(got)
        self.assertEqual(got, payload)

        # Direct small JSON write (no 3-byte frame header) also works
        self.assertEqual(asm.feed(b'{"cmd":"clear"}'), b'{"cmd":"clear"}')

        # Command handler: nav -> history -> clear -> hist_del
        hist = HistoryStore(self.params_dir / "ble_hist.json")
        res = handle_ble_command(
            b'{"cmd":"nav","lat":37.6485,"lon":-118.9721,"name":"Mammoth"}',
            self.store,
            hist,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(
            self.store.get_json("NavDestination"),
            {"latitude": 37.6485, "longitude": -118.9721, "place_name": "Mammoth"},
        )
        self.assertEqual(len(hist.list()), 1)

        res_clear = handle_ble_command(b'{"cmd":"clear"}', self.store, hist)
        self.assertTrue(res_clear["ok"])
        self.assertIsNone(self.store.get_json("NavDestination"))

        res_del = handle_ble_command(
            b'{"cmd":"hist_del","lat":37.6485,"lon":-118.9721}', self.store, hist
        )
        self.assertTrue(res_del["deleted"])
        self.assertEqual(hist.list(), [])

        frame = build_ble_telemetry_frame(self.store, TelemetryReader(enabled=False))
        self.assertIn("e2e_debug", frame)
        self.assertIn("e2e_badge", frame)
        self.assertNotIn("history", frame)

    def test_ble_gatt_dbus_dispatch(self) -> None:
        try:
            from jeepney import DBusAddress, HeaderFields, new_method_call
        except ImportError:
            self.skipTest("jeepney not installed in this python env")

        class FakeConn:
            def __init__(self) -> None:
                self.sent: list[object] = []

            def send(self, msg: object, serial: int | None = None) -> None:
                # Verify every outgoing D-Bus message serializes cleanly!
                msg.serialise(serial=serial or 1)
                self.sent.append(msg)

        hist = HistoryStore(self.params_dir / "ble_dbus_hist.json")
        hist.record({"latitude": 33.68, "longitude": -117.82, "place_name": "Home"})
        srv = BleGattServer(self.store, TelemetryReader(enabled=False), hist)
        conn = FakeConn()

        def mk_call(
            path: str, iface: str, member: str, sig: str | None = None, body: tuple = ()
        ):
            m = new_method_call(
                DBusAddress(path, bus_name=_mod.BLE_BUS_NAME, interface=iface),
                member,
                sig,
                body,
            )
            m.header.serial = 99
            m.header.fields[HeaderFields.sender] = ":1.5"
            return m

        # 1. GetManagedObjects
        srv.handle_dbus_message(
            mk_call(
                _mod.BLE_APP_PATH,
                "org.freedesktop.DBus.ObjectManager",
                "GetManagedObjects",
            ),
            conn,
        )
        self.assertEqual(len(conn.sent), 1)
        objs = conn.sent[-1].body[0]
        self.assertIn(_mod.BLE_SERVICE_PATH, objs)
        self.assertIn(_mod.BLE_TELEMETRY_PATH, objs)
        self.assertIn(_mod.BLE_COMMAND_PATH, objs)
        self.assertIn(_mod.BLE_HISTORY_PATH, objs)

        # 2. LEAdvertisement1 GetAll fits legacy 31B ADV (Flags 3 + UUID128 18 + Name 10 = 31B)
        srv.handle_dbus_message(
            mk_call(
                _mod.BLE_ADV_PATH,
                "org.freedesktop.DBus.Properties",
                "GetAll",
                "s",
                ("org.bluez.LEAdvertisement1",),
            ),
            conn,
        )
        adv = conn.sent[-1].body[0]
        self.assertEqual(adv["LocalName"], ("s", "nixpilot"))
        self.assertLessEqual(3 + 18 + 2 + len(adv["LocalName"][1]), 31)

        # 3. StartNotify + push_telemetry emits PropertiesChanged chunks
        srv.handle_dbus_message(
            mk_call(
                _mod.BLE_TELEMETRY_PATH, "org.bluez.GattCharacteristic1", "StartNotify"
            ),
            conn,
        )
        self.assertTrue(srv.notifying)
        before = len(conn.sent)
        n_chunks = srv.push_telemetry(conn)
        self.assertGreaterEqual(n_chunks, 1)
        self.assertEqual(len(conn.sent) - before, n_chunks)

        # 4. WriteValue on Command characteristic sets NavDestination
        cmd_bytes = b'{"cmd":"nav","lat":33.79,"lon":-118.12,"name":"TJ"}'
        srv.handle_dbus_message(
            mk_call(
                _mod.BLE_COMMAND_PATH,
                "org.bluez.GattCharacteristic1",
                "WriteValue",
                "aya{sv}",
                (cmd_bytes, {}),
            ),
            conn,
        )
        self.assertEqual(self.store.get_json("NavDestination")["place_name"], "TJ")

        # 5. ReadValue on History characteristic with offset support
        srv.handle_dbus_message(
            mk_call(
                _mod.BLE_HISTORY_PATH,
                "org.bluez.GattCharacteristic1",
                "ReadValue",
                "a{sv}",
                ({"offset": ("q", 0)},),
            ),
            conn,
        )
        h_json = json.loads(conn.sent[-1].body[0].decode("utf-8"))
        self.assertEqual(h_json["history"][0]["place_name"], "TJ")

        # 6. StopNotify disables notifying
        srv.handle_dbus_message(
            mk_call(
                _mod.BLE_TELEMETRY_PATH, "org.bluez.GattCharacteristic1", "StopNotify"
            ),
            conn,
        )
        self.assertFalse(srv.notifying)

    def test_param_store_unknown_key_does_not_crash(self):
        """Missing/removed openpilot param keys (e.g. ExperimentalMode) must return False/None, not crash BLE."""

        class _RaisingParams:
            def get_bool(self, key):
                raise KeyError(f"UnknownKeyName: {key}")

            def get(self, key):
                raise KeyError(f"UnknownKeyName: {key}")

        store = _mod.ParamStore()
        store._initialized = True
        store._params = _RaisingParams()
        self.assertFalse(store.get_bool("ExperimentalMode"))
        self.assertIsNone(store.get_json("NavDestination"))
        frame = _mod.build_ble_telemetry_frame(
            store, _mod.TelemetryReader(enabled=False)
        )
        self.assertIn("e2e_debug", frame)
        self.assertFalse(frame["e2e_debug"]["experimental_mode"])


if __name__ == "__main__":
    unittest.main()
