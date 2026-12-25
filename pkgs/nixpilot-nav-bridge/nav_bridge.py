"""Local HTTP bridge + live companion HUD PWA for openpilot over Tailscale / LAN.

Provides:
- REST endpoints (`POST /nav`, `DELETE /nav`, `POST /nav/clear`, `GET /status`) for iPhone
  Shortcuts / Apple Maps Share Sheet / Safari destination pushes to `navd` + `mapsd`.
- Live companion HUD PWA (`GET /hud`, `GET /manifest.webmanifest`, `GET /events` SSE stream)
  designed for an iPhone mount or 11.6" CarPlay AI Box browser.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import signal
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

COORD_PAIR_RE = re.compile(r"(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)")
AT_COORD_RE = re.compile(r"@(-?\d{1,2}\.\d+),(-?\d{1,3}\.\d+)")
BANG_COORD_RE = re.compile(r"!3d(-?\d{1,2}\.\d+)!4d(-?\d{1,3}\.\d+)")

HISTORY_DEDUP_RADIUS_M = 50.0
DEFAULT_MAPBOX_TOKEN_FILE = Path("/data/nixpilot/mapbox-token")
DEFAULT_HISTORY_FILE = Path("/data/nav_bridge_history.json")
REVERSE_GEOCODE_TIMEOUT_S = 2.0

# Sample indices into modelV2 33-point trajectories (roughly 0..70m ahead)
_TRAJ_INDICES = (0, 2, 4, 6, 8, 10, 12, 15, 18, 21, 25)
_DESIRE_NAMES = ("none", "turnL", "turnR", "lcL", "lcR", "keepL", "keepR", "split")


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
    details = str(data.get("place_details") or data.get("details") or "").strip()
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
        if details:
            out["place_details"] = details[:200]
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
            if details:
                out["place_details"] = details[:200]
            return out

    raise ValueError("provide latitude/longitude or a Maps URL containing coordinates")


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in meters between two WGS84 coordinates."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp * 0.5) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl * 0.5) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def read_mapbox_token(token_file: Path | None = None) -> str:
    """Return Mapbox token from MAPBOX_TOKEN env var or persistent token file."""
    env_tok = os.environ.get("MAPBOX_TOKEN", "").strip()
    if env_tok:
        return env_tok
    path = token_file or Path(
        os.environ.get("MAPBOX_TOKEN_FILE", str(DEFAULT_MAPBOX_TOKEN_FILE))
    )
    try:
        if path.is_file():
            first = path.read_text(encoding="utf-8").splitlines()[0].strip()
            if first.startswith("MAPBOX_TOKEN="):
                first = first[len("MAPBOX_TOKEN=") :].strip()
            return first
    except (OSError, IndexError):
        pass
    return ""


def _parse_mapbox_reverse(data: dict[str, Any]) -> tuple[str, str]:
    """Extract (place_name, place_details) from a Mapbox Geocoding v5 reverse response."""
    features = data.get("features")
    if not isinstance(features, list) or not features:
        return "", ""
    feat = features[0]
    if not isinstance(feat, dict):
        return "", ""
    text = str(feat.get("text") or "").strip()
    address_num = str(feat.get("address") or "").strip()
    full_name = str(feat.get("place_name") or "").strip()
    place_types = feat.get("place_type") or []

    if "address" in place_types and address_num and text:
        name = f"{address_num} {text}"
        parts = [p.strip() for p in full_name.split(",") if p.strip()]
        details = ", ".join(parts[1:3]) if len(parts) > 1 else ""
    elif text:
        name = text
        parts = [p.strip() for p in full_name.split(",") if p.strip()]
        if parts and parts[0].lower() == text.lower():
            parts = parts[1:]
        details = ", ".join(parts[:2])
    else:
        parts = [p.strip() for p in full_name.split(",") if p.strip()]
        name = parts[0] if parts else ""
        details = ", ".join(parts[1:3]) if len(parts) > 1 else ""
    return name[:120], details[:200]


def _parse_nominatim_reverse(data: dict[str, Any]) -> tuple[str, str]:
    """Extract (place_name, place_details) from an OSM Nominatim jsonv2 reverse response."""
    if not isinstance(data, dict):
        return "", ""
    addr = data.get("address") if isinstance(data.get("address"), dict) else {}
    poi_name = str(data.get("name") or "").strip()
    house = str(addr.get("house_number") or "").strip()
    road = str(
        addr.get("road") or addr.get("pedestrian") or addr.get("footway") or ""
    ).strip()
    city = str(
        addr.get("city")
        or addr.get("town")
        or addr.get("village")
        or addr.get("municipality")
        or addr.get("suburb")
        or ""
    ).strip()
    state = str(addr.get("state") or "").strip()
    street = f"{house} {road}".strip() if road else ""
    locality = ", ".join(p for p in (city, state) if p)

    if poi_name:
        details = ", ".join(p for p in (street, city) if p and p != poi_name)
        return poi_name[:120], details[:200]
    if street:
        return street[:120], locality[:200]

    display = str(data.get("display_name") or "").strip()
    if display:
        parts = [p.strip() for p in display.split(",") if p.strip()]
        name = parts[0] if parts else ""
        details = ", ".join(parts[1:3]) if len(parts) > 1 else ""
        return name[:120], details[:200]
    return "", ""


def reverse_geocode(
    lat: float,
    lon: float,
    *,
    token: str = "",
    timeout: float = REVERSE_GEOCODE_TIMEOUT_S,
) -> tuple[str, str]:
    """Look up a human-readable (place_name, place_details) for coordinates.

    Tries Mapbox Geocoding v5 when a token is available, then falls back to OSM Nominatim.
    Never raises on network/parse failures; returns ("", "") offline.
    """
    if not _valid_coords(lat, lon):
        return "", ""

    if token:
        mb_url = (
            f"https://api.mapbox.com/geocoding/v5/mapbox.places/"
            f"{lon:.6f},{lat:.6f}.json?"
            + urllib.parse.urlencode(
                {"types": "poi,address", "limit": "1", "access_token": token}
            )
        )
        try:
            req = urllib.request.Request(
                mb_url, headers={"User-Agent": "nixpilot-nav-bridge/1.0"}
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            name, details = _parse_mapbox_reverse(data)
            if name:
                return name, details
        except (OSError, ValueError, urllib.error.URLError):
            pass

    nom_url = "https://nominatim.openstreetmap.org/reverse?" + urllib.parse.urlencode(
        {
            "format": "jsonv2",
            "lat": f"{lat:.6f}",
            "lon": f"{lon:.6f}",
            "zoom": "18",
            "addressdetails": "1",
        }
    )
    try:
        req = urllib.request.Request(
            nom_url,
            headers={
                "User-Agent": "nixpilot-nav-bridge/1.0 (local openpilot nav bridge)",
                "Accept-Language": "en",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        return _parse_nominatim_reverse(data)
    except (OSError, ValueError, urllib.error.URLError):
        return "", ""


class HistoryStore:
    """Thread-safe, atomic JSON-backed destination history (unlimited, sorted by recency)."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()
        self._entries: list[dict[str, Any]] | None = None

    def _load_unlocked(self) -> list[dict[str, Any]]:
        if self._entries is not None:
            return self._entries
        entries: list[dict[str, Any]] = []
        if self._path.exists():
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    for item in raw:
                        if not isinstance(item, dict):
                            continue
                        try:
                            lat = float(item["latitude"])
                            lon = float(item["longitude"])
                        except (KeyError, TypeError, ValueError):
                            continue
                        if not _valid_coords(lat, lon):
                            continue
                        entry: dict[str, Any] = {
                            "latitude": lat,
                            "longitude": lon,
                            "last_used": float(item.get("last_used", 0.0)),
                            "use_count": int(item.get("use_count", 1)),
                        }
                        pname = str(item.get("place_name") or "").strip()
                        pdet = str(item.get("place_details") or "").strip()
                        if pname:
                            entry["place_name"] = pname[:120]
                        if pdet:
                            entry["place_details"] = pdet[:200]
                        entries.append(entry)
            except (OSError, ValueError):
                entries = []
        entries.sort(key=lambda e: e.get("last_used", 0.0), reverse=True)
        self._entries = entries
        return self._entries

    def _save_unlocked(self, entries: list[dict[str, Any]]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.", suffix=".tmp", dir=str(self._path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(entries, fh, indent=2)
            os.chmod(tmp_name, 0o644)
            os.replace(tmp_name, self._path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in self._load_unlocked()]

    def find_nearby(
        self, lat: float, lon: float, radius_m: float = HISTORY_DEDUP_RADIUS_M
    ) -> dict[str, Any] | None:
        with self._lock:
            best: dict[str, Any] | None = None
            best_d = radius_m
            for e in self._load_unlocked():
                d = _haversine_m(lat, lon, e["latitude"], e["longitude"])
                if d <= best_d:
                    best = e
                    best_d = d
            return dict(best) if best is not None else None

    def record(self, dest: dict[str, Any], now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        lat = float(dest["latitude"])
        lon = float(dest["longitude"])
        new_name = str(dest.get("place_name") or "").strip()[:120]
        new_details = str(dest.get("place_details") or "").strip()[:200]
        with self._lock:
            entries = self._load_unlocked()
            match_idx: int | None = None
            best_d = HISTORY_DEDUP_RADIUS_M
            for idx, e in enumerate(entries):
                d = _haversine_m(lat, lon, e["latitude"], e["longitude"])
                if d <= best_d:
                    match_idx = idx
                    best_d = d

            if match_idx is not None:
                prev = entries.pop(match_idx)
                pname = new_name or str(prev.get("place_name") or "")
                pdet = new_details or str(prev.get("place_details") or "")
                entry: dict[str, Any] = {
                    "latitude": lat,
                    "longitude": lon,
                    "last_used": ts,
                    "use_count": int(prev.get("use_count", 1)) + 1,
                }
            else:
                pname = new_name
                pdet = new_details
                entry = {
                    "latitude": lat,
                    "longitude": lon,
                    "last_used": ts,
                    "use_count": 1,
                }

            if pname:
                entry["place_name"] = pname
            if pdet:
                entry["place_details"] = pdet

            entries.append(entry)
            entries.sort(key=lambda e: e.get("last_used", 0.0), reverse=True)
            self._save_unlocked(entries)
            return dict(entry)

    def delete(
        self, lat: float, lon: float, radius_m: float = HISTORY_DEDUP_RADIUS_M
    ) -> bool:
        with self._lock:
            entries = self._load_unlocked()
            match_idx: int | None = None
            best_d = radius_m
            for idx, e in enumerate(entries):
                d = _haversine_m(lat, lon, e["latitude"], e["longitude"])
                if d <= best_d:
                    match_idx = idx
                    best_d = d
            if match_idx is None:
                return False
            entries.pop(match_idx)
            self._save_unlocked(entries)
            return True

    def clear(self) -> None:
        with self._lock:
            self._entries = []
            self._save_unlocked(self._entries)


def _sample_xy(line: Any) -> list[list[float]]:
    xs = getattr(line, "x", ())
    ys = getattr(line, "y", ())
    n = min(len(xs), len(ys))
    pts: list[list[float]] = []
    for idx in _TRAJ_INDICES:
        if idx < n:
            x, y = float(xs[idx]), float(ys[idx])
            if math.isfinite(x) and math.isfinite(y):
                pts.append([round(x, 1), round(y, 2)])
    return pts


def _fmt_dist_imperial(dist_m: float) -> str:
    dist_m = max(0.0, dist_m)
    dist_ft = dist_m * 3.28084
    if dist_ft >= 1000.0:
        return f"{dist_m / 1609.344:.1f}mi"
    return f"{round(dist_ft / 10) * 10}ft"


def compute_e2e_badge(
    car: dict[str, Any] | None,
    instruction: dict[str, Any] | None,
    desires: dict[str, float] | None,
    lane_prep: tuple[str, float] = ("", 0.0),
    confirm_turns: bool = False,
) -> dict[str, str]:
    """Compute a HUD badge {label, tone} mirroring openpilot's mici E2E HUD logic."""
    if not car or not car.get("lat_active"):
        return {"label": "MADS OFF", "tone": "muted"}

    ds = desires or {}
    if ds.get("turnL", 0.0) >= 0.1:
        return {"label": "TURN L", "tone": "green"}
    if ds.get("turnR", 0.0) >= 0.1:
        return {"label": "TURN R", "tone": "green"}
    if ds.get("keepL", 0.0) >= 0.1:
        return {"label": "KEEP L", "tone": "teal"}
    if ds.get("keepR", 0.0) >= 0.1:
        return {"label": "KEEP R", "tone": "teal"}

    v_ms = float(car.get("v_ms", 0.0))
    lblk = bool(car.get("left_blinker", False))
    rblk = bool(car.get("right_blinker", False))
    one_blinker = lblk != rblk

    if instruction and instruction.get("maneuver_type"):
        mtype = str(instruction.get("maneuver_type", "")).strip().lower()
        mmod = str(instruction.get("maneuver_modifier", "")).strip().lower()
        dist = float(instruction.get("maneuver_distance_m", float("inf")))
        is_left = "left" in mmod and "right" not in mmod and "uturn" not in mmod
        is_right = "right" in mmod and "left" not in mmod and "uturn" not in mmod
        side = "L" if is_left else ("R" if is_right else "")
        dstr = _fmt_dist_imperial(dist) if math.isfinite(dist) else ""

        if (
            side
            and mtype in ("turn", "end of road", "continue")
            and mmod in ("left", "sharp left", "right", "sharp right")
        ):
            turn_win = max(28.0, min(55.0, v_ms * 2.8))
            if -5.0 <= dist <= turn_win and v_ms <= 25.0 * 0.44704:
                matching = (side == "L" and lblk and not rblk) or (
                    side == "R" and rblk and not lblk
                )
                prefix = "SIG" if (confirm_turns and not matching) else "NAV"
                return {"label": f"{prefix} {side} {dstr}", "tone": "amber"}
            if (
                one_blinker
                and v_ms < 20.0 * 0.44704
                and 0.0 < dist < 400.0
                and ((side == "L" and lblk) or (side == "R" and rblk))
            ):
                return {"label": f"WAIT {side} {dstr}", "tone": "blue"}

        if side and (
            mtype in ("off ramp", "fork", "on ramp", "merge")
            or mmod in ("slight left", "slight right")
        ):
            keep_win = max(60.0, min(220.0, v_ms * 5.0))
            if -5.0 <= dist <= keep_win and v_ms <= 75.0 * 0.44704:
                return {"label": f"KEEP {side} {dstr}", "tone": "teal"}

        prep_side, prep_dist = lane_prep
        if prep_side:
            return {
                "label": f"MOVE {prep_side} {_fmt_dist_imperial(prep_dist)}",
                "tone": "indigo",
            }
    elif one_blinker and v_ms < 20.0 * 0.44704:
        return {"label": "ARM L" if lblk else "ARM R", "tone": "amber"}

    return {"label": "E2E", "tone": "slate"}


class ParamStore:
    """Thin wrapper around openpilot Params with lazy init and a file-backed fallback."""

    def __init__(self, params_dir: Path | None = None):
        self._params_dir = params_dir
        self._params = None
        self._initialized = params_dir is not None

    def default_history_path(self) -> Path:
        if self._params_dir is not None:
            return self._params_dir / "nav_bridge_history.json"
        return Path(os.environ.get("NAV_HISTORY_FILE", str(DEFAULT_HISTORY_FILE)))

    def _ensure_init(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        try:
            from openpilot.common.params import Params

            self._params = Params()
        except (ImportError, OSError, RuntimeError):
            self._params_dir = Path(os.environ.get("PARAMS_ROOT", "/data/params")) / "d"

    def get_json(self, key: str) -> Any:
        self._ensure_init()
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
        self._ensure_init()
        if self._params is not None:
            return bool(self._params.get_bool(key))
        assert self._params_dir is not None
        p = self._params_dir / key
        return p.exists() and p.read_text(encoding="utf-8").strip() == "1"

    def put_json(self, key: str, value: dict[str, Any]) -> None:
        self._ensure_init()
        if self._params is not None:
            self._params.put(key, value, block=True)
            return
        assert self._params_dir is not None
        self._params_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{key}.", suffix=".tmp", dir=str(self._params_dir)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(value, fh)
            os.chmod(tmp_name, 0o644)
            os.replace(tmp_name, self._params_dir / key)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def remove(self, key: str) -> None:
        self._ensure_init()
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
    """Optional non-blocking cereal SubMaster reader (lazily initialized on first snapshot)."""

    def __init__(self, enabled: bool = True):
        self._lock = threading.Lock()
        self._enabled = enabled
        self._initialized = not enabled
        self._sm = None
        self._advise_lane_prep = None

    def _ensure_init(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        try:
            from openpilot.cereal import messaging

            self._sm = messaging.SubMaster(
                [
                    "gpsLocation",
                    "gpsLocationExternal",
                    "navInstruction",
                    "carState",
                    "carControl",
                    "modelV2",
                ]
            )
        except (ImportError, OSError, RuntimeError):
            self._sm = None
        try:
            from openpilot.selfdrive.controls.lib.desire_helper import (
                advise_lane_prep,
            )

            self._advise_lane_prep = advise_lane_prep
        except (ImportError, OSError, RuntimeError):
            self._advise_lane_prep = None

    def snapshot(self, include_hud: bool = False) -> dict[str, Any]:
        with self._lock:
            self._ensure_init()
            if self._sm is None:
                out: dict[str, Any] = {"gps": None, "instruction": None}
                if include_hud:
                    out.update(
                        {
                            "car": None,
                            "desires": None,
                            "model": None,
                            "lane_prep": ["", 0.0],
                        }
                    )
                return out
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

            ni_raw = None
            instruction = None
            if self._sm.valid["navInstruction"] and self._sm.alive["navInstruction"]:
                ni_raw = self._sm["navInstruction"]
                lanes = []
                for lane in getattr(ni_raw, "lanes", ()):
                    lanes.append(
                        {
                            "active": bool(lane.active),
                            "active_direction": str(lane.activeDirection),
                            "directions": [str(d) for d in lane.directions],
                        }
                    )
                instruction = {
                    "maneuver_type": str(ni_raw.maneuverType),
                    "maneuver_modifier": str(ni_raw.maneuverModifier),
                    "maneuver_distance_m": float(ni_raw.maneuverDistance),
                    "primary_text": str(ni_raw.maneuverPrimaryText),
                    "secondary_text": str(ni_raw.maneuverSecondaryText),
                    "distance_remaining_m": float(ni_raw.distanceRemaining),
                    "time_remaining_s": float(ni_raw.timeRemaining),
                    "lanes": lanes,
                }

            out = {"gps": gps, "instruction": instruction}
            if not include_hud:
                return out

            car = None
            cs_raw = None
            if self._sm.alive["carState"]:
                cs_raw = self._sm["carState"]
                cc_alive = self._sm.alive["carControl"]
                cc = self._sm["carControl"] if cc_alive else None
                car = {
                    "v_ms": round(float(cs_raw.vEgo), 2),
                    "v_mph": round(float(cs_raw.vEgo) * 2.23694, 1),
                    "steer_act_deg": round(float(cs_raw.steeringAngleDeg), 1),
                    "steer_cmd_deg": round(float(cc.actuators.steeringAngleDeg), 1)
                    if cc is not None
                    else 0.0,
                    "lat_active": bool(cc.latActive) if cc is not None else False,
                    "left_blinker": bool(cs_raw.leftBlinker),
                    "right_blinker": bool(cs_raw.rightBlinker),
                    "steering_pressed": bool(cs_raw.steeringPressed),
                    "cruise_enabled": bool(cs_raw.cruiseState.enabled),
                }

            desires = None
            model = None
            m_raw = None
            if self._sm.alive["modelV2"]:
                m_raw = self._sm["modelV2"]
                ds = list(m_raw.meta.desireState)
                desires = {
                    _DESIRE_NAMES[i]: round(float(ds[i]), 2)
                    for i in range(1, min(len(ds), len(_DESIRE_NAMES)))
                    if float(ds[i]) >= 0.05
                }
                model = {
                    "path": _sample_xy(m_raw.position),
                    "lane_lines": [_sample_xy(ll) for ll in m_raw.laneLines],
                    "lane_probs": [round(float(p), 2) for p in m_raw.laneLineProbs],
                    "road_edges": [_sample_xy(re) for re in m_raw.roadEdges],
                }

            lane_prep: tuple[str, float] = ("", 0.0)
            if (
                self._advise_lane_prep is not None
                and ni_raw is not None
                and m_raw is not None
                and cs_raw is not None
            ):
                lane_prep = self._advise_lane_prep(ni_raw, m_raw, cs_raw)

            out.update(
                {
                    "car": car,
                    "desires": desires,
                    "model": model,
                    "lane_prep": [lane_prep[0], round(float(lane_prep[1]), 1)],
                }
            )
            return out


def render_manifest() -> bytes:
    return json.dumps(
        {
            "name": "nixpilot E2E HUD",
            "short_name": "nixpilot HUD",
            "start_url": "/hud",
            "display": "standalone",
            "background_color": "#0b0f14",
            "theme_color": "#0b0f14",
        }
    ).encode("utf-8")


def render_html(status: dict[str, Any]) -> bytes:
    dest = status.get("destination")
    dest_str = html.escape(json.dumps(dest)) if dest else "none"
    nav_on = "yes" if status.get("navigation_enabled") else "no"
    e2e_on = "yes" if status.get("early_e2e_enabled") else "no"
    init_hist = json.dumps(status.get("history") or []).replace("</", "<\\/")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>nixpilot nav bridge</title>
<style>
body{{font-family:-apple-system,system-ui,sans-serif;max-width:480px;margin:1.5rem auto;padding:0 1rem 2rem;background:#0b0f14;color:#f1f5f9}}
input,button,a.btn{{width:100%;box-sizing:border-box;padding:.75rem;margin:.4rem 0;border-radius:10px;border:1px solid #243040;font-size:1rem;display:block;text-align:center;text-decoration:none}}
input{{background:#141b24;color:#fff;text-align:left}}button{{background:#16a34a;color:#fff;border:none;font-weight:600;cursor:pointer}}
a.btn{{background:#2563eb;color:#fff;border:none;font-weight:600}}
button.clear{{background:#334155}}pre{{background:#141b24;border:1px solid #243040;padding:.75rem;border-radius:10px;overflow:auto;font-size:.85rem}}
.hist-head{{display:flex;justify-content:space-between;align-items:baseline;margin:1.4rem 0 .5rem}}
.hist-head h3{{margin:0;font-size:1rem;color:#cbd5e1}}.hist-hint{{font-size:.78rem;color:#64748b}}
.hist-list{{display:flex;flex-direction:column;gap:8px}}
.hist-empty{{color:#64748b;font-size:.9rem;padding:.75rem;background:#141b24;border-radius:10px;text-align:center}}
.hist-row{{position:relative;overflow:hidden;border-radius:10px;background:#dc2626;touch-action:pan-y;user-select:none}}
.hist-del{{position:absolute;top:0;right:0;bottom:0;width:84px;margin:0;border-radius:0;background:#dc2626;color:#fff;font-size:.9rem;font-weight:700;display:flex;align-items:center;justify-content:center;border:none;cursor:pointer}}
.hist-card{{position:relative;z-index:1;background:#141b24;border:1px solid #243040;border-radius:10px;padding:.7rem .85rem;transition:transform .18s ease;cursor:pointer}}
.hist-card.dragging{{transition:none}}
.hist-title{{font-weight:600;font-size:.98rem;color:#f1f5f9;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.hist-sub{{font-size:.8rem;color:#94a3b8;margin-top:2px;display:flex;justify-content:space-between;gap:8px}}
.hist-addr{{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}}
.hist-age{{flex-shrink:0;color:#64748b}}
.gmaps-prompt{{position:fixed;left:12px;right:12px;bottom:max(14px,env(safe-area-inset-bottom));max-width:480px;margin:0 auto;background:#141b24;border:1px solid #2563eb;border-radius:14px;padding:12px 14px;box-shadow:0 10px 30px rgba(0,0,0,.55);display:none;flex-direction:column;gap:8px;z-index:30}}
.gmaps-prompt.open{{display:flex}}
.gmaps-msg{{font-size:.92rem;font-weight:600;color:#f1f5f9;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.gmaps-btns{{display:flex;gap:8px}}
.gmaps-btns a,.gmaps-btns button{{margin:0;padding:.6rem .75rem;border-radius:9px;font-size:.92rem;font-weight:700;flex:1;text-align:center;text-decoration:none}}
.gmaps-btns a{{background:#2563eb;color:#fff;border:none}}
.gmaps-btns button{{background:#334155;color:#e2e8f0;border:none;flex:0 0 auto;width:auto;padding:.6rem 1rem}}
</style></head>
<body><h2>nixpilot nav bridge</h2>
<a class="btn" href="/hud">Open Live Companion HUD →</a>
<p>NavigationEnabled: <b>{nav_on}</b> · EarlyE2E: <b>{e2e_on}</b></p>
<pre id="destPre">Destination: {dest_str}</pre>
<form id="navForm" method="post" action="/nav">
<input id="formUrl" name="url" placeholder="Apple/Google Maps URL or lat, lon" required>
<input id="formName" name="name" placeholder="Optional place name (auto-looked up if blank)">
<button type="submit">Set Destination</button>
</form>
<form method="post" action="/nav/clear"><button class="clear" type="submit">Clear Destination</button></form>
<div class="hist-head"><h3>Recent Destinations</h3><span class="hist-hint">Tap to route · slide left to delete</span></div>
<div class="hist-list" id="histList"></div>
<div class="gmaps-prompt" id="gmapsPrompt">
  <div class="gmaps-msg" id="gmapsMsg">Destination set</div>
  <div class="gmaps-btns">
    <a id="gmapsLink" href="#" target="_blank" rel="noopener">Open in Google Maps →</a>
    <button type="button" id="gmapsDismiss">Dismiss</button>
  </div>
</div>
<script>
let openRow = null;
function googleMapsUrl(lat, lon){{
  return `https://www.google.com/maps/dir/?api=1&destination=${{encodeURIComponent(lat + ',' + lon)}}&travelmode=driving`;
}}
function showGoogleMapsPrompt(dest){{
  if(!dest || dest.latitude == null || dest.longitude == null) return;
  const label = dest.place_name || `${{dest.latitude.toFixed(4)}}, ${{dest.longitude.toFixed(4)}}`;
  document.getElementById('gmapsMsg').textContent = `Open "${{label}}" in Google Maps?`;
  document.getElementById('gmapsLink').href = googleMapsUrl(dest.latitude, dest.longitude);
  document.getElementById('gmapsPrompt').classList.add('open');
}}
document.getElementById('gmapsDismiss').onclick = () => document.getElementById('gmapsPrompt').classList.remove('open');
document.getElementById('gmapsLink').onclick = () => document.getElementById('gmapsPrompt').classList.remove('open');
document.getElementById('navForm').addEventListener('submit', async e => {{
  e.preventDefault();
  const url = document.getElementById('formUrl').value.trim();
  const name = document.getElementById('formName').value.trim();
  if(!url) return;
  const r = await fetch('/nav', {{method:'POST', headers:{{'Content-Type':'application/json'}}, body: JSON.stringify({{url, name}})}});
  if(r.ok){{
    const d = await r.json();
    document.getElementById('formUrl').value = '';
    document.getElementById('formName').value = '';
    document.getElementById('destPre').textContent = 'Destination: ' + JSON.stringify(d.destination);
    showGoogleMapsPrompt(d.destination);
    const hr = await fetch('/history');
    if(hr.ok){{ renderHistory((await hr.json()).history); }}
  }} else {{
    alert('Could not parse coordinates from input');
  }}
}});
function fmtAge(ts){{
  if(!ts) return '';
  const s = Math.max(0, Math.round(Date.now()/1000 - ts));
  if(s < 60) return 'just now';
  if(s < 3600) return Math.floor(s/60) + 'm ago';
  if(s < 86400) return Math.floor(s/3600) + 'h ago';
  return Math.floor(s/86400) + 'd ago';
}}
function attachSwipe(row, card, onTap, onDelete){{
  let sx = 0, sy = 0, base = 0, cur = 0, mode = null, dragged = false;
  const setX = x => {{ cur = x; card.style.transform = `translateX(${{x}}px)`; }};
  const close = () => {{ setX(0); if(openRow === close) openRow = null; }};
  const start = (x, y) => {{ sx = x; sy = y; base = cur; mode = null; dragged = false; }};
  const move = (x, y, ev) => {{
    const dx = x - sx, dy = y - sy;
    if(!mode){{
      if(Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
      mode = Math.abs(dx) > Math.abs(dy) ? 'h' : 'v';
      if(mode === 'h'){{
        if(openRow && openRow !== close) openRow();
        card.classList.add('dragging');
      }}
    }}
    if(mode !== 'h') return;
    if(ev) ev.preventDefault();
    dragged = true;
    setX(Math.min(0, Math.max(-180, base + dx)));
  }};
  const end = () => {{
    if(mode !== 'h') return;
    card.classList.remove('dragging');
    if(cur <= -140){{ onDelete(); return; }}
    if(cur <= -42){{ setX(-84); openRow = close; }}
    else {{ close(); }}
  }};
  card.addEventListener('touchstart', e => {{ if(e.touches.length === 1) start(e.touches[0].clientX, e.touches[0].clientY); }}, {{passive:true}});
  card.addEventListener('touchmove', e => {{ if(e.touches.length === 1) move(e.touches[0].clientX, e.touches[0].clientY, e); }}, {{passive:false}});
  card.addEventListener('touchend', end);
  card.addEventListener('touchcancel', end);
  let mouseDown = false;
  card.addEventListener('mousedown', e => {{ if(e.button !== 0) return; mouseDown = true; start(e.clientX, e.clientY); }});
  window.addEventListener('mousemove', e => {{ if(mouseDown) move(e.clientX, e.clientY, null); }});
  window.addEventListener('mouseup', () => {{ if(mouseDown){{ mouseDown = false; end(); }} }});
  card.addEventListener('click', () => {{
    if(dragged){{ dragged = false; return; }}
    if(cur < 0){{ close(); return; }}
    onTap();
  }});
}}
function renderHistory(items){{
  const list = document.getElementById('histList');
  list.innerHTML = '';
  openRow = null;
  if(!items || !items.length){{
    list.innerHTML = '<div class="hist-empty">No recent destinations yet</div>';
    return;
  }}
  items.forEach(item => {{
    const row = document.createElement('div');
    row.className = 'hist-row';
    const del = document.createElement('button');
    del.type = 'button';
    del.className = 'hist-del';
    del.textContent = 'Delete';
    const card = document.createElement('div');
    card.className = 'hist-card';
    const title = document.createElement('div');
    title.className = 'hist-title';
    const coords = `${{item.latitude.toFixed(4)}}, ${{item.longitude.toFixed(4)}}`;
    title.textContent = item.place_name || coords;
    const sub = document.createElement('div');
    sub.className = 'hist-sub';
    const addr = document.createElement('span');
    addr.className = 'hist-addr';
    addr.textContent = item.place_details || (item.place_name ? coords : '');
    const age = document.createElement('span');
    age.className = 'hist-age';
    age.textContent = fmtAge(item.last_used);
    sub.append(addr, age);
    card.append(title, sub);
    const doDelete = async () => {{
      const r = await fetch(`/history?lat=${{encodeURIComponent(item.latitude)}}&lon=${{encodeURIComponent(item.longitude)}}`, {{method:'DELETE'}});
      if(r.ok){{ const d = await r.json(); renderHistory(d.history); }}
    }};
    const doGo = async () => {{
      const body = {{latitude: item.latitude, longitude: item.longitude}};
      if(item.place_name) body.place_name = item.place_name;
      if(item.place_details) body.place_details = item.place_details;
      const r = await fetch('/nav', {{method:'POST', headers:{{'Content-Type':'application/json'}}, body: JSON.stringify(body)}});
      if(r.ok){{
        const d = await r.json();
        document.getElementById('destPre').textContent = 'Destination: ' + JSON.stringify(d.destination);
        showGoogleMapsPrompt(d.destination);
        const hr = await fetch('/history');
        if(hr.ok){{ renderHistory((await hr.json()).history); }}
      }}
    }};
    del.onclick = doDelete;
    attachSwipe(row, card, doGo, doDelete);
    row.append(del, card);
    list.append(row);
  }});
}}
renderHistory({init_hist});
</script>
</body></html>""".encode()


def render_hud_html() -> bytes:
    return """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="manifest" href="/manifest.webmanifest">
<title>nixpilot E2E HUD</title>
<style>
:root{--bg:#0b0f14;--card:#141b24;--border:#243040;--text:#f1f5f9;--muted:#94a3b8}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;padding:0;height:100%;background:var(--bg);color:var(--text);font-family:-apple-system,system-ui,sans-serif;overflow:hidden}
.app{display:flex;flex-direction:column;height:100dvh;padding:max(10px,env(safe-area-inset-top)) 12px max(10px,env(safe-area-inset-bottom));gap:10px}
.nav-card{background:var(--card);border:1px solid var(--border);border-radius:16px;padding:12px 14px;display:flex;align-items:center;gap:14px}
.arrow{width:54px;height:54px;border-radius:12px;background:#1e293b;display:flex;align-items:center;justify-content:center;font-size:30px;font-weight:800;flex-shrink:0}
.nav-main{flex:1;min-width:0}
.nav-dist{font-size:28px;font-weight:800;line-height:1.05;letter-spacing:-0.02em}
.nav-street{font-size:17px;color:#cbd5e1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}
.nav-eta{font-size:13px;color:var(--muted);margin-top:3px}
.lanes{display:flex;gap:6px;margin-top:6px;flex-wrap:wrap}
.lane{padding:3px 8px;border-radius:6px;font-size:15px;font-weight:700;background:#1e293b;color:#64748b;border:1px solid #334155}
.lane.active{background:#0f766e;color:#f0fdfa;border-color:#14b8a6}
.stage{flex:1;position:relative;background:#0d131c;border:1px solid var(--border);border-radius:16px;overflow:hidden;min-height:160px}
canvas{width:100%;height:100%;display:block}
.hud-overlay{position:absolute;top:10px;left:10px;right:10px;display:flex;justify-content:space-between;align-items:flex-start;pointer-events:none;gap:8px}
.pills{display:flex;gap:8px;flex-wrap:wrap}
.pill{padding:6px 12px;border-radius:10px;font-size:15px;font-weight:800;letter-spacing:.02em;backdrop-filter:blur(6px)}
.tone-green{background:#16a34a;color:#fff}
.tone-teal{background:#0d9488;color:#fff}
.tone-amber{background:#f59e0b;color:#111}
.tone-blue{background:#2563eb;color:#fff}
.tone-indigo{background:#4f46e5;color:#fff}
.tone-slate{background:#1e3a5f;color:#e2e8f0}
.tone-muted{background:#334155;color:#cbd5e1}
.speed-box{text-align:right;background:rgba(15,23,42,.78);padding:6px 12px;border-radius:12px;border:1px solid #243040}
.speed-val{font-size:32px;font-weight:800;line-height:1}
.speed-sub{font-size:12px;color:var(--muted)}
.bar{display:flex;gap:8px}
.bar button{flex:1;padding:12px;border-radius:12px;border:1px solid var(--border);background:var(--card);color:var(--text);font-size:15px;font-weight:700;cursor:pointer}
.bar button.primary{background:#1d4ed8;border-color:#2563eb}
.bar button.danger{background:#7f1d1d;border-color:#991b1b}
.modal{position:fixed;inset:0;background:rgba(0,0,0,.72);display:none;align-items:flex-end;justify-content:center;padding:16px;z-index:20}
.modal.open{display:flex}
.sheet{width:100%;max-width:480px;max-height:82dvh;background:var(--card);border:1px solid var(--border);border-radius:18px;padding:16px;display:flex;flex-direction:column;gap:10px}
.sheet input{width:100%;padding:12px;border-radius:10px;border:1px solid #334155;background:#0b0f14;color:#fff;font-size:16px}
.sheet-btns{display:flex;gap:8px}
.sheet-btns button{flex:1;padding:12px;border-radius:10px;border:none;font-size:16px;font-weight:700;cursor:pointer}
.sheet-btns .ok{background:#16a34a;color:#fff}
.sheet-btns .cancel{background:#334155;color:#fff}
.hist-head{display:flex;justify-content:space-between;align-items:baseline;margin-top:4px}
.hist-head span{font-size:13px;font-weight:700;color:#cbd5e1}
.hist-head small{font-size:11px;color:#64748b}
.hist-list{display:flex;flex-direction:column;gap:7px;overflow-y:auto;-webkit-overflow-scrolling:touch;max-height:42dvh;padding-right:2px}
.hist-empty{font-size:13px;color:#64748b;text-align:center;padding:10px}
.hist-row{position:relative;overflow:hidden;border-radius:10px;background:#dc2626;flex-shrink:0;touch-action:pan-y;user-select:none}
.hist-del{position:absolute;top:0;right:0;bottom:0;width:82px;background:#dc2626;color:#fff;border:none;font-size:14px;font-weight:700;cursor:pointer}
.hist-card{position:relative;z-index:1;background:#0b0f14;border:1px solid #243040;border-radius:10px;padding:10px 12px;transition:transform .18s ease;cursor:pointer}
.hist-card.dragging{transition:none}
.hist-title{font-size:15px;font-weight:600;color:#f1f5f9;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hist-sub{font-size:12px;color:#94a3b8;margin-top:2px;display:flex;justify-content:space-between;gap:8px}
.hist-addr{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.hist-age{flex-shrink:0;color:#64748b}
.gmaps-prompt{position:fixed;left:12px;right:12px;bottom:max(14px,env(safe-area-inset-bottom));max-width:480px;margin:0 auto;background:var(--card);border:1px solid #2563eb;border-radius:16px;padding:12px 14px;box-shadow:0 10px 30px rgba(0,0,0,.6);display:none;flex-direction:column;gap:8px;z-index:30}
.gmaps-prompt.open{display:flex}
.gmaps-msg{font-size:15px;font-weight:700;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.gmaps-btns{display:flex;gap:8px}
.gmaps-btns a,.gmaps-btns button{padding:11px 12px;border-radius:10px;font-size:15px;font-weight:700;text-align:center;text-decoration:none;border:none;cursor:pointer}
.gmaps-btns a{flex:1;background:#2563eb;color:#fff}
.gmaps-btns button{background:#334155;color:#e2e8f0;padding:11px 14px}
.conn{font-size:12px;color:var(--muted);text-align:center}
@media (orientation:landscape){
  .app{display:grid;grid-template-columns:340px 1fr;grid-template-rows:1fr auto}
  .nav-card{grid-column:1;grid-row:1;flex-direction:column;align-items:flex-start}
  .stage{grid-column:2;grid-row:1/3}
  .bar{grid-column:1;grid-row:2}
}
</style>
</head>
<body>
<div class="app">
  <div class="nav-card">
    <div class="arrow" id="arrow">↑</div>
    <div class="nav-main">
      <div class="nav-dist" id="navDist">No active route</div>
      <div class="nav-street" id="navStreet">Tap Set Destination or send via Shortcut</div>
      <div class="nav-eta" id="navEta">Connecting…</div>
      <div class="lanes" id="lanes"></div>
    </div>
  </div>

  <div class="stage">
    <canvas id="road"></canvas>
    <div class="hud-overlay">
      <div class="pills">
        <div class="pill tone-slate" id="e2ePill">E2E</div>
        <div class="pill tone-muted" id="madsPill">MADS</div>
      </div>
      <div class="speed-box">
        <div class="speed-val" id="speed">--</div>
        <div class="speed-sub" id="steer">mph · steer --°</div>
      </div>
    </div>
  </div>

  <div class="bar">
    <button class="primary" id="btnSet">Set Destination</button>
    <button class="danger" id="btnClear">Clear</button>
  </div>
</div>

<div class="modal" id="modal">
  <div class="sheet">
    <div style="font-size:17px;font-weight:700">Set NavDestination</div>
    <input id="inUrl" placeholder="Paste Apple/Google Maps URL or lat, lon" autocomplete="off">
    <input id="inName" placeholder="Optional label (auto-looked up if blank)" autocomplete="off">
    <div class="sheet-btns">
      <button class="cancel" id="btnCancel">Cancel</button>
      <button class="ok" id="btnSubmit">Go</button>
    </div>
    <div class="hist-head"><span>Recent Destinations</span><small>Slide left to delete</small></div>
    <div class="hist-list" id="hudHist"></div>
  </div>
</div>

<div class="gmaps-prompt" id="gmapsPrompt">
  <div class="gmaps-msg" id="gmapsMsg">Destination set</div>
  <div class="gmaps-btns">
    <a id="gmapsLink" href="#" target="_blank" rel="noopener">Open in Google Maps →</a>
    <button type="button" id="gmapsDismiss">Dismiss</button>
  </div>
</div>

<script>
const ARROWS = {left:'↰', 'sharp left':'↲', 'slight left':'↖', right:'↱', 'sharp right':'↳', 'slight right':'↗', straight:'↑', uturn:'↶'};
const DIR_SYM = {left:'↰', slightLeft:'↖', straight:'↑', slightRight:'↗', right:'↱', none:'·'};
const $ = id => document.getElementById(id);
const canvas = $('road');
const ctx = canvas.getContext('2d');

function fmtDist(m){
  if(m == null || !isFinite(m)) return '';
  m = Math.max(0, m);
  const ft = m * 3.28084;
  return ft >= 1000 ? (m / 1609.344).toFixed(1) + ' mi' : (Math.round(ft / 10) * 10) + ' ft';
}
function fmtEta(s){
  if(s == null || !isFinite(s) || s <= 0) return '';
  const mins = Math.max(1, Math.round(s / 60));
  return mins >= 60 ? Math.floor(mins/60) + 'h ' + (mins%60) + 'm' : mins + ' min';
}

function drawRoad(model, car){
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if(canvas.width !== Math.round(w*dpr) || canvas.height !== Math.round(h*dpr)){
    canvas.width = Math.round(w*dpr); canvas.height = Math.round(h*dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = '#0d131c';
  ctx.fillRect(0, 0, w, h);

  // Perspective bird's-eye transform: x in [0..60m] -> bottom..top, y (right+) -> center +/-
  const px = (x, y) => {
    const t = Math.max(0, Math.min(1, x / 60));
    const scale = 1 - 0.58 * t;
    const sx = w * 0.5 + y * (w / 18) * scale;
    const sy = h * (0.92 - 0.80 * Math.pow(t, 0.78));
    return [sx, sy];
  };

  // Subtle distance grid
  ctx.strokeStyle = 'rgba(148,163,184,0.10)';
  ctx.lineWidth = 1;
  for(const xm of [15, 30, 45]){
    const [x1, y1] = px(xm, -12), [x2, y2] = px(xm, 12);
    ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
  }

  if(model){
    // Road edges
    ctx.lineWidth = 3;
    ctx.strokeStyle = 'rgba(249,115,22,0.75)';
    for(const edge of (model.road_edges || [])){
      if(edge.length < 2) continue;
      ctx.beginPath();
      edge.forEach(([x,y], i) => { const [sx, sy] = px(x, y); i ? ctx.lineTo(sx, sy) : ctx.moveTo(sx, sy); });
      ctx.stroke();
    }
    // Lane lines
    const probs = model.lane_probs || [];
    (model.lane_lines || []).forEach((ll, idx) => {
      const p = probs[idx] ?? 0.5;
      if(ll.length < 2 || p < 0.15) return;
      ctx.lineWidth = idx === 1 || idx === 2 ? 2.5 : 1.5;
      ctx.strokeStyle = `rgba(226,232,240,${Math.min(0.9, p)})`;
      ctx.setLineDash(idx === 1 || idx === 2 ? [] : [6, 6]);
      ctx.beginPath();
      ll.forEach(([x,y], i) => { const [sx, sy] = px(x, y); i ? ctx.lineTo(sx, sy) : ctx.moveTo(sx, sy); });
      ctx.stroke();
    });
    ctx.setLineDash([]);

    // Planned driving path
    const path = model.path || [];
    if(path.length >= 2){
      const latOn = car && car.lat_active;
      ctx.lineWidth = 10;
      ctx.lineCap = 'round';
      ctx.strokeStyle = latOn ? 'rgba(34,197,94,0.85)' : 'rgba(148,163,184,0.45)';
      ctx.beginPath();
      path.forEach(([x,y], i) => { const [sx, sy] = px(x, y); i ? ctx.lineTo(sx, sy) : ctx.moveTo(sx, sy); });
      ctx.stroke();
    }
  }

  // Ego car chevron at bottom center
  const [cx, cy] = px(0, 0);
  ctx.fillStyle = (car && car.lat_active) ? '#22c55e' : '#94a3b8';
  ctx.beginPath();
  ctx.moveTo(cx, cy - 14);
  ctx.lineTo(cx - 11, cy + 8);
  ctx.lineTo(cx + 11, cy + 8);
  ctx.closePath();
  ctx.fill();
}

function renderState(d){
  const ni = d.instruction;
  if(ni && ni.maneuver_type){
    const mod = (ni.maneuver_modifier || '').toLowerCase();
    $('arrow').textContent = ARROWS[mod] || (ni.maneuver_type === 'arrive' ? '⚑' : '↑');
    $('navDist').textContent = fmtDist(ni.maneuver_distance_m);
    $('navStreet').textContent = ni.primary_text || ni.maneuver_type;
    const rem = fmtDist(ni.distance_remaining_m);
    const eta = fmtEta(ni.time_remaining_s);
    $('navEta').textContent = [eta, rem].filter(Boolean).join(' · ') || 'Navigating';
    const lanesEl = $('lanes');
    lanesEl.innerHTML = '';
    for(const l of (ni.lanes || [])){
      const div = document.createElement('div');
      div.className = 'lane' + (l.active ? ' active' : '');
      const dirs = (l.directions && l.directions.length) ? l.directions.map(x => DIR_SYM[x] || '·').join('') : (DIR_SYM[l.active_direction] || '·');
      div.textContent = dirs;
      lanesEl.appendChild(div);
    }
  } else {
    $('arrow').textContent = '◎';
    $('navDist').textContent = d.destination ? (d.destination.place_name || 'Routing…') : 'No active route';
    $('navStreet').textContent = d.destination ? `${d.destination.latitude.toFixed(4)}, ${d.destination.longitude.toFixed(4)}` : 'Tap Set Destination or send via Shortcut';
    $('navEta').textContent = d.gps ? 'GPS lock' : 'Waiting for GPS / openpilot';
    $('lanes').innerHTML = '';
  }

  const badge = d.e2e_badge || {label:'E2E', tone:'slate'};
  $('e2ePill').textContent = badge.label;
  $('e2ePill').className = 'pill tone-' + badge.tone;

  const car = d.car;
  if(car){
    $('madsPill').textContent = car.lat_active ? 'MADS ON' : 'MADS PAUSED';
    $('madsPill').className = 'pill ' + (car.lat_active ? 'tone-green' : 'tone-muted');
    $('speed').textContent = Math.round(car.v_mph);
    const blk = (car.left_blinker ? '◀ ' : '') + (car.right_blinker ? '▶ ' : '');
    $('steer').textContent = `${blk}mph · cmd ${car.steer_cmd_deg > 0 ? '+' : ''}${car.steer_cmd_deg}°`;
  } else {
    $('madsPill').textContent = 'OFFROAD';
    $('madsPill').className = 'pill tone-muted';
    $('speed').textContent = '--';
    $('steer').textContent = 'mph · offroad';
  }
  drawRoad(d.model, car);
}

let es = null;
function connect(){
  if(es) es.close();
  es = new EventSource('/events');
  es.onmessage = ev => { try { renderState(JSON.parse(ev.data)); } catch(e){} };
  es.onerror = () => { $('navEta').textContent = 'Reconnecting…'; };
}
connect();

function googleMapsUrl(lat, lon){
  return `https://www.google.com/maps/dir/?api=1&destination=${encodeURIComponent(lat + ',' + lon)}&travelmode=driving`;
}
function showGoogleMapsPrompt(dest){
  if(!dest || dest.latitude == null || dest.longitude == null) return;
  const label = dest.place_name || `${dest.latitude.toFixed(4)}, ${dest.longitude.toFixed(4)}`;
  $('gmapsMsg').textContent = `Open "${label}" in Google Maps?`;
  $('gmapsLink').href = googleMapsUrl(dest.latitude, dest.longitude);
  $('gmapsPrompt').classList.add('open');
}
$('gmapsDismiss').onclick = () => $('gmapsPrompt').classList.remove('open');
$('gmapsLink').onclick = () => $('gmapsPrompt').classList.remove('open');

let openHudRow = null;
function fmtAge(ts){
  if(!ts) return '';
  const s = Math.max(0, Math.round(Date.now()/1000 - ts));
  if(s < 60) return 'just now';
  if(s < 3600) return Math.floor(s/60) + 'm ago';
  if(s < 86400) return Math.floor(s/3600) + 'h ago';
  return Math.floor(s/86400) + 'd ago';
}
function attachSwipe(card, onTap, onDelete){
  let sx = 0, sy = 0, base = 0, cur = 0, mode = null, dragged = false;
  const setX = x => { cur = x; card.style.transform = `translateX(${x}px)`; };
  const close = () => { setX(0); if(openHudRow === close) openHudRow = null; };
  const start = (x, y) => { sx = x; sy = y; base = cur; mode = null; dragged = false; };
  const move = (x, y, ev) => {
    const dx = x - sx, dy = y - sy;
    if(!mode){
      if(Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
      mode = Math.abs(dx) > Math.abs(dy) ? 'h' : 'v';
      if(mode === 'h'){
        if(openHudRow && openHudRow !== close) openHudRow();
        card.classList.add('dragging');
      }
    }
    if(mode !== 'h') return;
    if(ev) ev.preventDefault();
    dragged = true;
    setX(Math.min(0, Math.max(-180, base + dx)));
  };
  const end = () => {
    if(mode !== 'h') return;
    card.classList.remove('dragging');
    if(cur <= -140){ onDelete(); return; }
    if(cur <= -40){ setX(-82); openHudRow = close; }
    else { close(); }
  };
  card.addEventListener('touchstart', e => { if(e.touches.length === 1) start(e.touches[0].clientX, e.touches[0].clientY); }, {passive:true});
  card.addEventListener('touchmove', e => { if(e.touches.length === 1) move(e.touches[0].clientX, e.touches[0].clientY, e); }, {passive:false});
  card.addEventListener('touchend', end);
  card.addEventListener('touchcancel', end);
  let mouseDown = false;
  card.addEventListener('mousedown', e => { if(e.button !== 0) return; mouseDown = true; start(e.clientX, e.clientY); });
  window.addEventListener('mousemove', e => { if(mouseDown) move(e.clientX, e.clientY, null); });
  window.addEventListener('mouseup', () => { if(mouseDown){ mouseDown = false; end(); } });
  card.addEventListener('click', () => {
    if(dragged){ dragged = false; return; }
    if(cur < 0){ close(); return; }
    onTap();
  });
}
function renderHudHistory(items){
  const list = $('hudHist');
  list.innerHTML = '';
  openHudRow = null;
  if(!items || !items.length){
    list.innerHTML = '<div class="hist-empty">No recent destinations yet</div>';
    return;
  }
  items.forEach(item => {
    const row = document.createElement('div');
    row.className = 'hist-row';
    const del = document.createElement('button');
    del.type = 'button';
    del.className = 'hist-del';
    del.textContent = 'Delete';
    const card = document.createElement('div');
    card.className = 'hist-card';
    const title = document.createElement('div');
    title.className = 'hist-title';
    const coords = `${item.latitude.toFixed(4)}, ${item.longitude.toFixed(4)}`;
    title.textContent = item.place_name || coords;
    const sub = document.createElement('div');
    sub.className = 'hist-sub';
    const addr = document.createElement('span');
    addr.className = 'hist-addr';
    addr.textContent = item.place_details || (item.place_name ? coords : '');
    const age = document.createElement('span');
    age.className = 'hist-age';
    age.textContent = fmtAge(item.last_used);
    sub.append(addr, age);
    card.append(title, sub);
    const doDelete = async () => {
      const r = await fetch(`/history?lat=${encodeURIComponent(item.latitude)}&lon=${encodeURIComponent(item.longitude)}`, {method:'DELETE'});
      if(r.ok){ renderHudHistory((await r.json()).history); }
    };
    const doGo = async () => {
      const body = {latitude: item.latitude, longitude: item.longitude};
      if(item.place_name) body.place_name = item.place_name;
      if(item.place_details) body.place_details = item.place_details;
      const r = await fetch('/nav', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
      if(r.ok){
        const d = await r.json();
        $('modal').classList.remove('open');
        showGoogleMapsPrompt(d.destination);
      }
    };
    del.onclick = doDelete;
    attachSwipe(card, doGo, doDelete);
    row.append(del, card);
    list.append(row);
  });
}
async function loadHudHistory(){
  try {
    const r = await fetch('/history');
    if(r.ok) renderHudHistory((await r.json()).history);
  } catch(e) {}
}

$('btnSet').onclick = () => { $('modal').classList.add('open'); loadHudHistory(); $('inUrl').focus(); };
$('btnCancel').onclick = () => $('modal').classList.remove('open');
$('btnClear').onclick = async () => { $('gmapsPrompt').classList.remove('open'); await fetch('/nav/clear', {method:'POST'}); };
$('btnSubmit').onclick = async () => {
  const url = $('inUrl').value.trim(), name = $('inName').value.trim();
  if(!url) return;
  const r = await fetch('/nav', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({url, name})});
  if(r.ok){
    const d = await r.json();
    $('inUrl').value=''; $('inName').value=''; $('modal').classList.remove('open');
    showGoogleMapsPrompt(d.destination);
  }
  else { alert('Could not parse coordinates from input'); }
};
</script>
</body></html>""".encode()


def make_handler(
    store: ParamStore,
    telemetry: TelemetryReader,
    stop_event: threading.Event | None = None,
    history: HistoryStore | None = None,
    reverse_geocoder: Callable[[float, float], tuple[str, str]] | None = None,
) -> type[BaseHTTPRequestHandler]:
    hist = (
        history if history is not None else HistoryStore(store.default_history_path())
    )

    class NavBridgeHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_bytes(self, code: int, ctype: str, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            self._send_bytes(
                code, "application/json", json.dumps(payload).encode("utf-8")
            )

        def _status_payload(self, include_hud: bool = False) -> dict[str, Any]:
            snap = telemetry.snapshot(include_hud=include_hud)
            confirm_turns = store.get_bool("EarlyE2EConfirmTurns")
            payload: dict[str, Any] = {
                "destination": store.get_json("NavDestination"),
                "history": hist.list(),
                "navigation_enabled": store.get_bool("NavigationEnabled"),
                "early_e2e_enabled": store.get_bool("EarlyE2ENavEnabled"),
                "confirm_nav_turns": confirm_turns,
                "gps": snap["gps"],
                "instruction": snap["instruction"],
            }
            if include_hud:
                lp = snap.get("lane_prep") or ["", 0.0]
                payload.update(
                    {
                        "car": snap.get("car"),
                        "desires": snap.get("desires"),
                        "model": snap.get("model"),
                        "lane_prep": lp,
                        "e2e_badge": compute_e2e_badge(
                            snap.get("car"),
                            snap.get("instruction"),
                            snap.get("desires"),
                            (str(lp[0]), float(lp[1])),
                            confirm_turns,
                        ),
                    }
                )
            return payload

        def _stream_events(self, once: bool = False) -> None:
            if once:
                frame = json.dumps(
                    self._status_payload(include_hud=True), separators=(",", ":")
                )
                body = f"data: {frame}\n\n".encode()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                while stop_event is None or not stop_event.is_set():
                    frame = json.dumps(
                        self._status_payload(include_hud=True), separators=(",", ":")
                    )
                    self.wfile.write(f"data: {frame}\n\n".encode())
                    self.wfile.flush()
                    if stop_event is not None:
                        if stop_event.wait(0.1):
                            break
                    else:
                        time.sleep(0.1)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            if path == "/status":
                full = qs.get("full", ["0"])[0] in ("1", "true")
                self._send_json(HTTPStatus.OK, self._status_payload(include_hud=full))
            elif path == "/":
                self._send_bytes(
                    HTTPStatus.OK,
                    "text/html; charset=utf-8",
                    render_html(self._status_payload()),
                )
            elif path == "/hud":
                self._send_bytes(
                    HTTPStatus.OK, "text/html; charset=utf-8", render_hud_html()
                )
            elif path == "/manifest.webmanifest":
                self._send_bytes(
                    HTTPStatus.OK, "application/manifest+json", render_manifest()
                )
            elif path == "/history":
                self._send_json(HTTPStatus.OK, {"ok": True, "history": hist.list()})
            elif path == "/events":
                once = qs.get("once", ["0"])[0] in ("1", "true")
                self._stream_events(once=once)
            else:
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"}
                )

        def _read_body(self) -> bytes | None:
            raw_length = self.headers.get("Content-Length", "0") or "0"
            try:
                length = int(raw_length)
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "invalid Content-Length"},
                )
                return None
            if length < 0:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "invalid Content-Length"},
                )
                return None
            if length > 16384:
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    {"ok": False, "error": "payload too large"},
                )
                return None
            return self.rfile.read(length) if length > 0 else b""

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

            if path == "/history/delete":
                raw = self._read_body()
                if raw is None:
                    return
                ctype = self.headers.get("Content-Type", "")
                try:
                    target = parse_destination_payload(raw, ctype, parsed.query)
                except ValueError as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)}
                    )
                    return
                deleted = hist.delete(target["latitude"], target["longitude"])
                if "application/x-www-form-urlencoded" in ctype:
                    self.send_response(HTTPStatus.SEE_OTHER)
                    self.send_header("Location", "/")
                    self.end_headers()
                else:
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "deleted": deleted, "history": hist.list()},
                    )
                return

            if path != "/nav":
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"}
                )
                return

            raw = self._read_body()
            if raw is None:
                return
            ctype = self.headers.get("Content-Type", "")
            try:
                dest = parse_destination_payload(raw, ctype, parsed.query)
            except ValueError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)}
                )
                return

            if not dest.get("place_name"):
                cached = hist.find_nearby(dest["latitude"], dest["longitude"])
                if cached and cached.get("place_name"):
                    dest["place_name"] = cached["place_name"]
                    if not dest.get("place_details") and cached.get("place_details"):
                        dest["place_details"] = cached["place_details"]
                elif reverse_geocoder is not None:
                    try:
                        pname, pdetails = reverse_geocoder(
                            dest["latitude"], dest["longitude"]
                        )
                    except (OSError, ValueError, urllib.error.URLError):
                        pname, pdetails = "", ""
                    if pname:
                        dest["place_name"] = pname[:120]
                    if pdetails and not dest.get("place_details"):
                        dest["place_details"] = pdetails[:200]

            store.put_json("NavDestination", dest)
            hist.record(dest)
            if "application/x-www-form-urlencoded" in ctype:
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", "/")
                self.end_headers()
            else:
                self._send_json(HTTPStatus.OK, {"ok": True, "destination": dest})

        def do_DELETE(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path == "/history":
                qs = urllib.parse.parse_qs(parsed.query)
                lat_raw = qs.get("lat", qs.get("latitude", [""]))[0]
                lon_raw = qs.get("lon", qs.get("longitude", qs.get("lng", [""])))[0]
                if lat_raw and lon_raw:
                    try:
                        lat, lon = float(lat_raw), float(lon_raw)
                    except ValueError:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"ok": False, "error": "invalid lat/lon"},
                        )
                        return
                    if not _valid_coords(lat, lon):
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"ok": False, "error": "lat/lon out of range"},
                        )
                        return
                    deleted = hist.delete(lat, lon)
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "deleted": deleted, "history": hist.list()},
                    )
                    return
                hist.clear()
                self._send_json(HTTPStatus.OK, {"ok": True, "history": []})
                return

            if path != "/nav":
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"}
                )
                return
            store.remove("NavDestination")
            self._send_json(HTTPStatus.OK, {"ok": True, "destination": None})

    return NavBridgeHandler


def _sd_notify(msg: bytes) -> None:
    ns = os.getenv("NOTIFY_SOCKET")
    if not ns:
        return
    try:
        import socket

        addr = ("\0" + ns[1:]) if ns.startswith("@") else ns
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(msg, addr)
    except OSError:
        pass


class _NavBridgeHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with systemd socket-activation (LISTEN_FDS) and idle tracking."""

    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        listen_fd: int | None = None,
    ) -> None:
        self._activity_lock = threading.Lock()
        self._active_requests = 0
        self._last_activity = time.monotonic()
        if listen_fd is not None:
            import socket

            super().__init__(server_address, handler_cls, bind_and_activate=False)
            self.socket = socket.socket(fileno=listen_fd)
            self.server_address = self.socket.getsockname()
        else:
            super().__init__(server_address, handler_cls)

    def process_request_thread(self, request, client_address) -> None:
        with self._activity_lock:
            self._active_requests += 1
            self._last_activity = time.monotonic()
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._activity_lock:
                self._active_requests -= 1
                self._last_activity = time.monotonic()

    def idle_seconds(self) -> float:
        with self._activity_lock:
            if self._active_requests > 0:
                return 0.0
            return time.monotonic() - self._last_activity


def _systemd_listen_fd() -> int | None:
    try:
        pid = int(os.environ.get("LISTEN_PID", "0"))
        fds = int(os.environ.get("LISTEN_FDS", "0"))
    except ValueError:
        return None
    if pid == os.getpid() and fds >= 1:
        return 3  # SD_LISTEN_FDS_START
    return None


def main() -> None:
    parser = argparse.ArgumentParser(
        description="nixpilot local navigation destination HTTP bridge"
    )
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8082)
    parser.add_argument(
        "--idle-timeout",
        type=float,
        default=0.0,
        help="Exit cleanly after this many idle seconds (used with systemd socket activation)",
    )
    args = parser.parse_args()

    stop_event = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda _s, _f: stop_event.set())

    store = ParamStore()
    history = HistoryStore(store.default_history_path())
    telemetry = TelemetryReader(enabled=True)
    listen_fd = _systemd_listen_fd()
    server = _NavBridgeHTTPServer(
        (args.bind, args.port),
        make_handler(
            store,
            telemetry,
            stop_event=stop_event,
            history=history,
            reverse_geocoder=lambda lat, lon: reverse_geocode(
                lat, lon, token=read_mapbox_token()
            ),
        ),
        listen_fd=listen_fd,
    )
    server.timeout = 1.0
    _sd_notify(b"READY=1")
    last_wd = time.monotonic()
    try:
        while not stop_event.is_set():
            server.handle_request()
            now = time.monotonic()
            if now - last_wd >= 10.0:
                _sd_notify(b"WATCHDOG=1")
                last_wd = now
            if (
                listen_fd is not None
                and args.idle_timeout > 0.0
                and server.idle_seconds() >= args.idle_timeout
            ):
                break
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        stop_event.set()
        server.server_close()


if __name__ == "__main__":
    main()
