"""Local HTTP bridge for setting openpilot's NavDestination over Tailscale / LAN.

Designed for iPhone Shortcuts / Apple Maps Share Sheet / Safari so a driver can push
a destination to `navd` + `mapsd` (and launch Apple Maps in CarPlay) in one action.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import threading
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

COORD_PAIR_RE = re.compile(r"(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)")
AT_COORD_RE = re.compile(r"@(-?\d{1,2}\.\d+),(-?\d{1,3}\.\d+)")
BANG_COORD_RE = re.compile(r"!3d(-?\d{1,2}\.\d+)!4d(-?\d{1,3}\.\d+)")


def _valid_coords(lat: float, lon: float) -> bool:
    return (
        math.isfinite(lat)
        and math.isfinite(lon)
        and -90.0 <= lat <= 90.0
        and -180.0 <= lon <= 180.0
    )


def parse_coords_from_url(url: str) -> tuple[float, float, str] | None:
    """Extract (latitude, longitude, optional place name) from Apple Maps / Google Maps URLs."""
    parsed = urllib.parse.urlparse(url.strip())
    qs = urllib.parse.parse_qs(parsed.query)
    name = ""
    for key in ("q", "name", "address"):
        val = qs.get(key, [""])[0].strip()
        if val and not COORD_PAIR_RE.fullmatch(val):
            name = val
            break

    for key in ("ll", "daddr", "destination", "sll", "center", "q", "query"):
        for raw in qs.get(key, ()):
            m = COORD_PAIR_RE.search(raw)
            if m:
                lat, lon = float(m.group(1)), float(m.group(2))
                if _valid_coords(lat, lon):
                    return lat, lon, name

    for pat in (BANG_COORD_RE, AT_COORD_RE, COORD_PAIR_RE):
        m = pat.search(url)
        if m:
            lat, lon = float(m.group(1)), float(m.group(2))
            if _valid_coords(lat, lon):
                return lat, lon, name
    return None


def parse_destination_payload(
    raw_body: bytes, content_type: str = "", query: str = ""
) -> dict[str, Any]:
    """Parse destination coordinates from JSON, form data, query params, URL, or 'lat, lon' text."""
    data: dict[str, Any] = {}
    if query:
        for k, vals in urllib.parse.parse_qs(query).items():
            if vals:
                data[k] = vals[0]

    text = raw_body.decode("utf-8", errors="replace").strip()
    if text:
        if "application/x-www-form-urlencoded" in content_type:
            for k, vals in urllib.parse.parse_qs(text).items():
                if vals:
                    data[k] = vals[0]
        else:
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    data.update(parsed)
                elif isinstance(parsed, str):
                    data["url"] = parsed
            except json.JSONDecodeError:
                data["url"] = text

    name = str(
        data.get("place_name") or data.get("name") or data.get("title") or ""
    ).strip()
    lat_val = data.get("latitude", data.get("lat"))
    lon_val = data.get("longitude", data.get("lon", data.get("lng")))

    if lat_val is not None and lon_val is not None:
        try:
            lat = float(lat_val)
            lon = float(lon_val)
        except (TypeError, ValueError) as exc:
            raise ValueError("latitude and longitude must be numbers") from exc
        if not _valid_coords(lat, lon):
            raise ValueError("latitude/longitude out of range")
        out: dict[str, Any] = {"latitude": lat, "longitude": lon}
        if name:
            out["place_name"] = name[:120]
        return out

    url_or_text = str(
        data.get("url") or data.get("text") or data.get("location") or ""
    ).strip()
    if url_or_text:
        extracted = parse_coords_from_url(url_or_text)
        if extracted is not None:
            lat, lon, url_name = extracted
            out = {"latitude": lat, "longitude": lon}
            final_name = name or url_name
            if final_name:
                out["place_name"] = final_name[:120]
            return out

    raise ValueError("provide latitude/longitude or a Maps URL containing coordinates")


class ParamStore:
    """Thin wrapper around openpilot Params with a file-backed fallback for host tests."""

    def __init__(self, params_dir: Path | None = None):
        self._params_dir = params_dir
        self._params = None
        if params_dir is None:
            try:
                from openpilot.common.params import Params

                self._params = Params()
            except (ImportError, OSError, RuntimeError):
                self._params_dir = (
                    Path(os.environ.get("PARAMS_ROOT", "/data/params")) / "d"
                )

    def get_json(self, key: str) -> Any:
        if self._params is not None:
            return self._params.get(key)
        assert self._params_dir is not None
        p = self._params_dir / key
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def get_bool(self, key: str) -> bool:
        if self._params is not None:
            return bool(self._params.get_bool(key))
        assert self._params_dir is not None
        p = self._params_dir / key
        return p.exists() and p.read_text(encoding="utf-8").strip() == "1"

    def put_json(self, key: str, value: dict[str, Any]) -> None:
        if self._params is not None:
            self._params.put(key, value, block=True)
            return
        assert self._params_dir is not None
        self._params_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._params_dir / f".{key}.tmp.{os.getpid()}"
        tmp.write_text(json.dumps(value), encoding="utf-8")
        os.replace(tmp, self._params_dir / key)

    def remove(self, key: str) -> None:
        if self._params is not None:
            self._params.remove(key)
            return
        assert self._params_dir is not None
        p = self._params_dir / key
        try:
            p.unlink()
        except FileNotFoundError:
            pass


class TelemetryReader:
    """Optional non-blocking cereal SubMaster reader for live GPS and navInstruction status."""

    def __init__(self, enabled: bool = True):
        self._lock = threading.Lock()
        self._sm = None
        if enabled:
            try:
                from openpilot.cereal import messaging

                self._sm = messaging.SubMaster(
                    ["gpsLocation", "gpsLocationExternal", "navInstruction"]
                )
            except (ImportError, OSError, RuntimeError):
                self._sm = None

    def snapshot(self) -> dict[str, Any]:
        if self._sm is None:
            return {"gps": None, "instruction": None}
        with self._lock:
            self._sm.update(0)
            gps = None
            for src in ("gpsLocationExternal", "gpsLocation"):
                if self._sm.valid[src] and self._sm.alive[src]:
                    g = self._sm[src]
                    if g.hasFix:
                        gps = {
                            "source": src,
                            "latitude": float(g.latitude),
                            "longitude": float(g.longitude),
                            "bearing_deg": float(g.bearingDeg),
                        }
                        break
            instruction = None
            if self._sm.valid["navInstruction"] and self._sm.alive["navInstruction"]:
                ni = self._sm["navInstruction"]
                instruction = {
                    "maneuver_type": str(ni.maneuverType),
                    "maneuver_modifier": str(ni.maneuverModifier),
                    "maneuver_distance_m": float(ni.maneuverDistance),
                    "primary_text": str(ni.maneuverPrimaryText),
                    "distance_remaining_m": float(ni.distanceRemaining),
                    "time_remaining_s": float(ni.timeRemaining),
                }
            return {"gps": gps, "instruction": instruction}


def render_html(status: dict[str, Any]) -> bytes:
    dest = status.get("destination")
    dest_str = html.escape(json.dumps(dest)) if dest else "none"
    nav_on = "yes" if status.get("navigation_enabled") else "no"
    e2e_on = "yes" if status.get("early_e2e_enabled") else "no"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>nixpilot nav bridge</title>
<style>body{{font-family:system-ui,sans-serif;max-width:480px;margin:2rem auto;padding:0 1rem;background:#111;color:#eee}}
input,button{{width:100%;box-sizing:border-box;padding:.75rem;margin:.4rem 0;border-radius:8px;border:1px solid #333;font-size:1rem}}
input{{background:#1c1c1c;color:#fff}}button{{background:#1f9d55;color:#fff;border:none;font-weight:600;cursor:pointer}}
button.clear{{background:#444}}pre{{background:#1c1c1c;padding:.75rem;border-radius:8px;overflow:auto;font-size:.85rem}}</style></head>
<body><h2>nixpilot nav bridge</h2>
<p>NavigationEnabled: <b>{nav_on}</b> · EarlyE2E: <b>{e2e_on}</b></p>
<pre>Destination: {dest_str}</pre>
<form method="post" action="/nav">
<input name="url" placeholder="Apple/Google Maps URL or lat, lon" required>
<input name="name" placeholder="Optional place name">
<button type="submit">Set Destination</button>
</form>
<form method="post" action="/nav/clear"><button class="clear" type="submit">Clear Destination</button></form>
</body></html>""".encode()


def make_handler(
    store: ParamStore, telemetry: TelemetryReader
) -> type[BaseHTTPRequestHandler]:
    class NavBridgeHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _status_payload(self) -> dict[str, Any]:
            snap = telemetry.snapshot()
            return {
                "destination": store.get_json("NavDestination"),
                "navigation_enabled": store.get_bool("NavigationEnabled"),
                "early_e2e_enabled": store.get_bool("EarlyE2ENavEnabled"),
                "gps": snap["gps"],
                "instruction": snap["instruction"],
            }

        def do_GET(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            if path == "/status":
                self._send_json(HTTPStatus.OK, self._status_payload())
            elif path == "/":
                body = render_html(self._status_payload())
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"}
                )

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path == "/nav/clear":
                store.remove("NavDestination")
                if "application/x-www-form-urlencoded" in self.headers.get(
                    "Content-Type", ""
                ):
                    self.send_response(HTTPStatus.SEE_OTHER)
                    self.send_header("Location", "/")
                    self.end_headers()
                else:
                    self._send_json(HTTPStatus.OK, {"ok": True, "destination": None})
                return

            if path != "/nav":
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"}
                )
                return

            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 16384:
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    {"ok": False, "error": "payload too large"},
                )
                return
            raw = self.rfile.read(length) if length > 0 else b""
            ctype = self.headers.get("Content-Type", "")
            try:
                dest = parse_destination_payload(raw, ctype, parsed.query)
            except ValueError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)}
                )
                return

            store.put_json("NavDestination", dest)
            if "application/x-www-form-urlencoded" in ctype:
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", "/")
                self.end_headers()
            else:
                self._send_json(HTTPStatus.OK, {"ok": True, "destination": dest})

        def do_DELETE(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            if path != "/nav":
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"}
                )
                return
            store.remove("NavDestination")
            self._send_json(HTTPStatus.OK, {"ok": True, "destination": None})

    return NavBridgeHandler


def main() -> None:
    parser = argparse.ArgumentParser(
        description="nixpilot local navigation destination HTTP bridge"
    )
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8082)
    args = parser.parse_args()

    store = ParamStore()
    telemetry = TelemetryReader(enabled=True)
    server = ThreadingHTTPServer((args.bind, args.port), make_handler(store, telemetry))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
