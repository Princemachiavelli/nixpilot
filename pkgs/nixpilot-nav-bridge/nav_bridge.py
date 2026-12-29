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

# BLE GATT peripheral UUIDs & framing (fits iOS ATT_MTU=185 -> 182B max notification)
BLE_SERVICE_UUID = "7a6e0001-4e69-7850-696c-6f744e617600"
BLE_TELEMETRY_CHAR_UUID = "7a6e0002-4e69-7850-696c-6f744e617600"
BLE_COMMAND_CHAR_UUID = "7a6e0003-4e69-7850-696c-6f744e617600"
BLE_HISTORY_CHAR_UUID = "7a6e0004-4e69-7850-696c-6f744e617600"
# 3 (Flags) + 18 (128-bit UUID) + 2 + 8 ("nixpilot") = 31 bytes exact for legacy BLE ADV
BLE_LOCAL_NAME = "nixpilot"
BLE_CHUNK_PAYLOAD_MAX = 175
BLE_APP_PATH = "/com/nixpilot/nav"
BLE_SERVICE_PATH = "/com/nixpilot/nav/service0"
BLE_TELEMETRY_PATH = "/com/nixpilot/nav/service0/char0"
BLE_COMMAND_PATH = "/com/nixpilot/nav/service0/char1"
BLE_HISTORY_PATH = "/com/nixpilot/nav/service0/char2"
BLE_ADV_PATH = "/com/nixpilot/nav/adv0"
BLE_BUS_NAME = "com.nixpilot.NavBridge"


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
            keep_win = max(60.0, min(300.0, v_ms * 8.0))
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


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _interp_y_at_x(xs: Any, ys: Any, target_x: float) -> float | None:
    try:
        n = min(len(xs), len(ys))
    except TypeError:
        return None
    if n < 2:
        return None
    prev_x: float | None = None
    prev_y: float = 0.0
    for i in range(n):
        x = _safe_float(xs[i], float("nan"))
        y = _safe_float(ys[i], float("nan"))
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        if prev_x is None:
            if target_x <= x:
                return y
            prev_x, prev_y = x, y
            continue
        if x >= target_x:
            dx = x - prev_x
            if abs(dx) < 1e-6:
                return y
            frac = (target_x - prev_x) / dx
            return prev_y + frac * (y - prev_y)
        prev_x, prev_y = x, y
    return prev_y if prev_x is not None else None


# Exact Early E2E desire_helper.py / modeld.py thresholds (mirrored for live turn-gate diagnostics)
_NAV_TURN_TYPES = frozenset({"turn", "end of road", "continue"})
_NAV_TURN_MODS = frozenset({"left", "sharp left", "right", "sharp right"})
_NAV_KEEP_TYPES = frozenset({"off ramp", "fork", "on ramp", "merge"})
_NAV_KEEP_MODS = frozenset({"slight left", "slight right"})
_NAV_TURN_MAX_SPEED_MS = 25.0 * 0.44704
_NAV_KEEP_MAX_SPEED_MS = 75.0 * 0.44704
_BLINKER_TURN_MAX_SPEED_MS = 15.0 * 0.44704
_NAV_LEFT_TURN_DIST_MIN = 18.0
_NAV_LEFT_TURN_DIST_TIME = 2.0
_NAV_RIGHT_TURN_DIST_MIN = 15.0
_NAV_RIGHT_TURN_DIST_TIME = 1.6
_NAV_RIGHT_TURN_BLINKER_DIST_MIN = 20.0
_NAV_RIGHT_TURN_BLINKER_DIST_TIME = 2.0
_NAV_RIGHT_TURN_BLINKER_MIN_SPEED = 1.5
_NAV_TURN_DIST_MAX = 32.0
_NAV_KEEP_DIST_MIN = 60.0
_NAV_KEEP_DIST_MAX = 300.0
_NAV_KEEP_DIST_TIME = 8.0
_NAV_PAST_MANEUVER_MIN = -15.0
_OPPOSING_STEER_TORQUE_MIN = 80.0


def _mads_pause_hint(
    car: dict[str, Any] | None, controls_plan: dict[str, Any] | None
) -> str:
    if not car:
        return "OFFROAD"
    if car.get("lat_active"):
        return ""
    if controls_plan and controls_plan.get("panda_allowed") is False:
        return "PANDA NO CTRL"
    if car.get("standstill") or _safe_float(car.get("v_ms")) < 0.35:
        return "STANDSTILL"
    if abs(_safe_float(car.get("steer_act_deg"))) > 180.0:
        return "STEER > 180°"
    if car.get("steering_pressed"):
        return "DRIVER STEER"
    if car.get("enabled") is False:
        return "DISENGAGED"
    return "OVERRIDE / RESUME WAIT"


def compute_e2e_debug(
    car: dict[str, Any] | None,
    instruction: dict[str, Any] | None,
    model_plan: dict[str, Any] | None,
    controls_plan: dict[str, Any] | None,
    *,
    early_e2e_enabled: bool = False,
    confirm_turns: bool = False,
    experimental_mode: bool = False,
) -> dict[str, Any]:
    """Compute live Early E2E turn-gate diagnostics mirroring desire_helper.py & modeld.py."""
    mads_hint = _mads_pause_hint(car, controls_plan)
    mp = model_plan or {}
    ds = mp.get("desire_state") or {}
    dp = mp.get("desire_pred") or {}
    lc_state = str(mp.get("lane_change_state") or "off")
    act_k = _safe_float(mp.get("action_curv"))
    pln_k = _safe_float(mp.get("plan_curv_peak"))

    base_gate: dict[str, Any] = {
        "status": "IDLE",
        "tone": "slate",
        "blocker": "NONE",
        "summary": "Idle",
        "target_desire": "none",
        "nav_type": "",
        "nav_mod": "",
        "nav_dist_m": None,
        "gate_win_m": None,
        "max_speed_mph": None,
        "dist_ok": False,
        "speed_ok": False,
        "signal_ok": False,
        "lat_ok": bool(car and car.get("lat_active")),
        "model_desire_prob": 0.0,
        "model_pred_prob": 0.0,
        "mads_pause_hint": mads_hint,
    }

    if not early_e2e_enabled:
        base_gate.update(
            {
                "status": "BLOCKED",
                "tone": "muted",
                "blocker": "E2E_OFF",
                "summary": "EarlyE2ENavEnabled=0",
            }
        )
        return {
            "early_e2e_enabled": early_e2e_enabled,
            "confirm_nav_turns": confirm_turns,
            "experimental_mode": experimental_mode,
            "turn_gate": base_gate,
        }

    if not car:
        base_gate.update(
            {
                "status": "IDLE",
                "tone": "muted",
                "blocker": "OFFROAD",
                "summary": "Offroad / waiting for carState",
            }
        )
        return {
            "early_e2e_enabled": early_e2e_enabled,
            "confirm_nav_turns": confirm_turns,
            "experimental_mode": experimental_mode,
            "turn_gate": base_gate,
        }

    v_ms = _safe_float(car.get("v_ms"))
    v_mph = _safe_float(car.get("v_mph"), v_ms * 2.23694)
    lblk = bool(car.get("left_blinker"))
    rblk = bool(car.get("right_blinker"))
    one_blk = lblk != rblk
    lat_active = bool(car.get("lat_active"))
    steer_pressed = bool(car.get("steering_pressed"))
    steer_tq = _safe_float(car.get("steer_torque"))

    has_nav = bool(instruction and str(instruction.get("maneuver_type") or "").strip())
    if has_nav and instruction is not None:
        mtype = str(instruction.get("maneuver_type") or "").strip().lower()
        mmod = str(instruction.get("maneuver_modifier") or "").strip().lower()
        dist = _safe_float(instruction.get("maneuver_distance_m"), float("nan"))
        base_gate["nav_type"] = mtype
        base_gate["nav_mod"] = mmod
        base_gate["nav_dist_m"] = round(dist, 1) if math.isfinite(dist) else None

        is_left = "left" in mmod and "right" not in mmod and "uturn" not in mmod
        is_right = "right" in mmod and "left" not in mmod and "uturn" not in mmod
        is_turn_step = (is_left or is_right) and (
            mtype in _NAV_TURN_TYPES and mmod in _NAV_TURN_MODS
        )
        is_keep_step = (is_left or is_right) and (
            not is_turn_step and (mtype in _NAV_KEEP_TYPES or mmod in _NAV_KEEP_MODS)
        )

        if not is_turn_step and not is_keep_step:
            base_gate.update(
                {
                    "status": "IDLE",
                    "tone": "slate",
                    "blocker": "NON_TURN_MOD",
                    "summary": f"Nav {mtype}/{mmod or 'straight'} (no E2E turn)",
                }
            )
            return {
                "early_e2e_enabled": early_e2e_enabled,
                "confirm_nav_turns": confirm_turns,
                "experimental_mode": experimental_mode,
                "turn_gate": base_gate,
            }

        target = (
            ("turnL" if is_left else "turnR")
            if is_turn_step
            else ("keepL" if is_left else "keepR")
        )
        if is_turn_step:
            if is_left:
                d_min, d_time = _NAV_LEFT_TURN_DIST_MIN, _NAV_LEFT_TURN_DIST_TIME
            elif rblk and v_ms >= _NAV_RIGHT_TURN_BLINKER_MIN_SPEED:
                d_min, d_time = (
                    _NAV_RIGHT_TURN_BLINKER_DIST_MIN,
                    _NAV_RIGHT_TURN_BLINKER_DIST_TIME,
                )
            else:
                d_min, d_time = _NAV_RIGHT_TURN_DIST_MIN, _NAV_RIGHT_TURN_DIST_TIME
            win = max(d_min, min(_NAV_TURN_DIST_MAX, v_ms * d_time))
            max_v_ms = _NAV_TURN_MAX_SPEED_MS
            max_v_mph = 25.0
        else:
            win = max(
                _NAV_KEEP_DIST_MIN,
                min(_NAV_KEEP_DIST_MAX, v_ms * _NAV_KEEP_DIST_TIME),
            )
            max_v_ms = _NAV_KEEP_MAX_SPEED_MS
            max_v_mph = 75.0

        dist_ok = math.isfinite(dist) and _NAV_PAST_MANEUVER_MIN <= dist <= win
        speed_ok = v_ms <= max_v_ms
        matching_blk = (is_left and lblk and not rblk) or (
            is_right and rblk and not lblk
        )
        opposite_blk = (is_left and rblk and not lblk) or (
            is_right and lblk and not rblk
        )
        signal_ok = (not is_turn_step) or (not confirm_turns) or matching_blk
        opposing_steer = steer_pressed and (
            (is_left and steer_tq <= -_OPPOSING_STEER_TORQUE_MIN)
            or (is_right and steer_tq >= _OPPOSING_STEER_TORQUE_MIN)
        )
        m_prob = _safe_float(ds.get(target))
        p_prob = _safe_float(dp.get(target))
        base_gate.update(
            {
                "target_desire": target,
                "gate_win_m": round(win, 1),
                "max_speed_mph": max_v_mph,
                "dist_ok": dist_ok,
                "speed_ok": speed_ok,
                "signal_ok": signal_ok,
                "lat_ok": lat_active,
                "model_desire_prob": round(m_prob, 2),
                "model_pred_prob": round(p_prob, 2),
            }
        )

        # Far away from maneuver: stay calm/idle unless lane change or close approach (<120m)
        if math.isfinite(dist) and dist > max(win * 3.0, 120.0):
            base_gate.update(
                {
                    "status": "IDLE",
                    "tone": "slate",
                    "blocker": "NONE",
                    "summary": f"Next {target} in {dist:.0f}m (gate <= {win:.0f}m)",
                }
            )
        elif lc_state == "laneChangeStarting":
            base_gate.update(
                {
                    "status": "BLOCKED",
                    "tone": "amber",
                    "blocker": "LANE_CHANGE",
                    "summary": f"LANE CHANGE active (holding {target}, d={dist:.0f}m)",
                }
            )
        elif not lat_active:
            base_gate.update(
                {
                    "status": "BLOCKED",
                    "tone": "red" if dist <= win + 15.0 else "amber",
                    "blocker": "MADS_PAUSED",
                    "summary": f"MADS PAUSED ({mads_hint}) · {target} d={dist:.1f}m",
                }
            )
        elif not dist_ok:
            pred_note = f" · model pred {int(p_prob * 100)}%!" if p_prob >= 0.4 else ""
            base_gate.update(
                {
                    "status": "APPROACH" if dist > win else "BLOCKED",
                    "tone": "amber"
                    if (dist <= win + 18.0 and p_prob >= 0.4)
                    else "blue",
                    "blocker": "DIST_OUTSIDE_WIN",
                    "summary": f"DIST {dist:.1f}m > gate {win:.1f}m{pred_note}",
                }
            )
        elif not speed_ok:
            base_gate.update(
                {
                    "status": "BLOCKED",
                    "tone": "red",
                    "blocker": "SPEED_TOO_HIGH",
                    "summary": f"SPEED {v_mph:.0f} > {max_v_mph:.0f} mph for {target}",
                }
            )
        elif opposite_blk:
            base_gate.update(
                {
                    "status": "BLOCKED",
                    "tone": "red",
                    "blocker": "OPPOSITE_BLINKER",
                    "summary": f"OPPOSITE BLINKER suppresses {target}",
                }
            )
        elif opposing_steer:
            base_gate.update(
                {
                    "status": "BLOCKED",
                    "tone": "red",
                    "blocker": "OPPOSING_STEER",
                    "summary": f"OPPOSING STEER (tq {steer_tq:+.0f}) blocks {target}",
                }
            )
        elif not signal_ok:
            base_gate.update(
                {
                    "status": "BLOCKED",
                    "tone": "amber",
                    "blocker": "NEED_SIGNAL",
                    "summary": f"NEED SIGNAL {'L' if is_left else 'R'} (confirm=1, d={dist:.1f}m)",
                }
            )
        else:
            # All desire_helper gates pass! Check whether model is actually responding with curvature.
            weak_response = (
                is_turn_step
                and m_prob >= 0.5
                and v_mph >= 2.5
                and dist <= win
                and abs(act_k) < 0.004
                and abs(pln_k) < 0.008
            )
            if weak_response:
                base_gate.update(
                    {
                        "status": "FIRING",
                        "tone": "amber",
                        "blocker": "MODEL_NO_CURV",
                        "summary": f"{target} FIRED ({int(m_prob * 100)}%) but model straight (actK {act_k:+.4f}, plnK {pln_k:+.4f})",
                    }
                )
            else:
                base_gate.update(
                    {
                        "status": "FIRING",
                        "tone": "green" if is_turn_step else "teal",
                        "blocker": "NONE",
                        "summary": f"FIRING {target} (d={dist:.1f}m <= {win:.1f}m · model {int(m_prob * 100)}%)",
                    }
                )
    else:
        # No active nav route -> low-speed blinker turn mode (< 15 mph)
        if one_blk:
            target = "turnL" if lblk else "turnR"
            speed_ok = v_ms < _BLINKER_TURN_MAX_SPEED_MS
            m_prob = _safe_float(ds.get(target))
            p_prob = _safe_float(dp.get(target))
            base_gate.update(
                {
                    "target_desire": target,
                    "max_speed_mph": 15.0,
                    "dist_ok": True,
                    "speed_ok": speed_ok,
                    "signal_ok": True,
                    "lat_ok": lat_active,
                    "model_desire_prob": round(m_prob, 2),
                    "model_pred_prob": round(p_prob, 2),
                }
            )
            if not lat_active:
                base_gate.update(
                    {
                        "status": "BLOCKED",
                        "tone": "red",
                        "blocker": "MADS_PAUSED",
                        "summary": f"MADS PAUSED ({mads_hint}) · blinker {target}",
                    }
                )
            elif not speed_ok:
                base_gate.update(
                    {
                        "status": "BLOCKED",
                        "tone": "blue",
                        "blocker": "SPEED_TOO_HIGH",
                        "summary": f"No nav · {v_mph:.0f} >= 15 mph (lane-change band)",
                    }
                )
            else:
                base_gate.update(
                    {
                        "status": "FIRING",
                        "tone": "green",
                        "blocker": "NONE",
                        "summary": f"BLINKER {target} (no nav · model {int(m_prob * 100)}%)",
                    }
                )
        else:
            base_gate.update(
                {
                    "status": "IDLE",
                    "tone": "slate",
                    "blocker": "NO_NAV_TURN",
                    "summary": "No nav route · blinker <15 mph arms turn",
                }
            )

    return {
        "early_e2e_enabled": early_e2e_enabled,
        "confirm_nav_turns": confirm_turns,
        "experimental_mode": experimental_mode,
        "turn_gate": base_gate,
    }


def _extract_model_plan(m_raw: Any, v_ms: float) -> dict[str, Any]:
    """Extract live model plan, curvature, desire predictions, and diagnostics from modelV2."""
    ds_raw = list(getattr(m_raw.meta, "desireState", ()))
    desire_state = {
        _DESIRE_NAMES[i]: round(_safe_float(ds_raw[i]), 2)
        for i in range(min(len(ds_raw), len(_DESIRE_NAMES)))
    }
    dp_raw = list(getattr(m_raw.meta, "desirePrediction", ()))
    desire_pred: dict[str, float] = {}
    if len(dp_raw) >= 8:
        steps = len(dp_raw) // 8
        for i in range(1, min(7, len(_DESIRE_NAMES))):
            peak = max(_safe_float(dp_raw[s * 8 + i]) for s in range(steps))
            desire_pred[_DESIRE_NAMES[i]] = round(peak, 2)

    action = getattr(m_raw, "action", None)
    act_k = _safe_float(getattr(action, "desiredCurvature", 0.0))
    act_a = _safe_float(getattr(action, "desiredAcceleration", 0.0))
    act_stop = bool(getattr(action, "shouldStop", False))

    # Compute near (t~0.5s, idx 4) and peak-ahead (t~0.5..3.0s, idx 4..18) plan curvature
    vel_x = getattr(getattr(m_raw, "velocity", None), "x", ())
    or_z = getattr(getattr(m_raw, "orientationRate", None), "z", ())
    n_k = min(len(vel_x), len(or_z))
    plan_k_near = 0.0
    plan_k_peak = 0.0
    if n_k > 4:
        vx4 = _safe_float(vel_x[4])
        wz4 = _safe_float(or_z[4])
        if abs(vx4) > 0.5:
            plan_k_near = max(-0.5, min(0.5, wz4 / vx4))
        for idx in range(4, min(19, n_k)):
            vxi = _safe_float(vel_x[idx])
            wzi = _safe_float(or_z[idx])
            if abs(vxi) > 0.5:
                ki = max(-0.5, min(0.5, wzi / vxi))
                if abs(ki) > abs(plan_k_peak):
                    plan_k_peak = ki

    pos = getattr(m_raw, "position", None)
    pos_x = getattr(pos, "x", ())
    pos_y = getattr(pos, "y", ())
    path_y_15 = _interp_y_at_x(pos_x, pos_y, 15.0)
    path_y_30 = _interp_y_at_x(pos_x, pos_y, 30.0)

    re_list = getattr(m_raw, "roadEdges", ())
    left_edge_5 = None
    right_edge_5 = None
    right_edge_9 = None
    if len(re_list) >= 2:
        left_edge_5 = _interp_y_at_x(
            getattr(re_list[0], "x", ()), getattr(re_list[0], "y", ()), 5.0
        )
        right_edge_5 = _interp_y_at_x(
            getattr(re_list[1], "x", ()), getattr(re_list[1], "y", ()), 5.0
        )
        right_edge_9 = _interp_y_at_x(
            getattr(re_list[1], "x", ()), getattr(re_list[1], "y", ()), 9.0
        )

    # Mirror modeld.py compute_turn_plan_weight for live blend visibility
    t_l = desire_state.get("turnL", 0.0)
    t_r = desire_state.get("turnR", 0.0)
    speed_scale = max(0.0, min(1.0, (v_ms - 1.2) / (3.0 - 1.2)))
    curb_scale = 1.0
    turn_plan_w = 0.0
    if v_ms <= _NAV_TURN_MAX_SPEED_MS and max(t_l, t_r) > 0.15:
        is_r = t_r > t_l
        dir_prob = t_r if is_r else t_l
        prob_w = max(0.0, min(1.0, (dir_prob - 0.15) / 0.35))
        turn_plan_w = prob_w * speed_scale
        if is_r:
            turn_plan_w *= 0.65
            if right_edge_5 is not None and right_edge_9 is not None:
                re_eff = max(right_edge_5, 0.90 * right_edge_9)
                curb_scale = max(0.15, min(1.0, (re_eff - 3.2) / (4.5 - 3.2)))
                turn_plan_w *= curb_scale

    dis = getattr(m_raw.meta, "disengagePredictions", None)
    dis_gas = max(
        (_safe_float(v) for v in getattr(dis, "gasDisengageProbs", ())), default=0.0
    )
    dis_brk = max(
        (_safe_float(v) for v in getattr(dis, "brakeDisengageProbs", ())), default=0.0
    )
    dis_str = max(
        (_safe_float(v) for v in getattr(dis, "steerOverrideProbs", ())), default=0.0
    )

    lead_info = None
    leads = getattr(m_raw, "leadsV3", ())
    if leads:
        l0 = leads[0]
        lprob = _safe_float(getattr(l0, "prob", 0.0))
        if lprob >= 0.25:
            lx = getattr(l0, "x", ())
            lv = getattr(l0, "v", ())
            lead_info = {
                "prob": round(lprob, 2),
                "d_rel": round(_safe_float(lx[0]), 1) if len(lx) > 0 else None,
                "v_rel": round(_safe_float(lv[0]), 1) if len(lv) > 0 else None,
            }

    return {
        "action_curv": round(act_k, 5),
        "action_accel": round(act_a, 2),
        "should_stop": act_stop,
        "plan_curv_near": round(plan_k_near, 5),
        "plan_curv_peak": round(plan_k_peak, 5),
        "path_y_15m": round(path_y_15, 2) if path_y_15 is not None else None,
        "path_y_30m": round(path_y_30, 2) if path_y_30 is not None else None,
        "left_edge_5m": round(left_edge_5, 2) if left_edge_5 is not None else None,
        "right_edge_5m": round(right_edge_5, 2) if right_edge_5 is not None else None,
        "turn_plan_weight": round(turn_plan_w, 2),
        "turn_speed_scale": round(speed_scale, 2),
        "turn_curb_scale": round(curb_scale, 2),
        "exec_ms": round(
            _safe_float(getattr(m_raw, "modelExecutionTime", 0.0)) * 1000.0, 1
        ),
        "frame_drop_pct": round(_safe_float(getattr(m_raw, "frameDropPerc", 0.0)), 1),
        "confidence": str(getattr(m_raw, "confidence", "")),
        "engaged_prob": round(_safe_float(getattr(m_raw.meta, "engagedProb", 0.0)), 2),
        "hard_brake_pred": bool(getattr(m_raw.meta, "hardBrakePredicted", False)),
        "lane_change_state": str(getattr(m_raw.meta, "laneChangeState", "off")),
        "lane_change_dir": str(getattr(m_raw.meta, "laneChangeDirection", "none")),
        "desire_state": desire_state,
        "desire_pred": desire_pred,
        "disengage": {
            "gas": round(dis_gas, 2),
            "brake": round(dis_brk, 2),
            "steer": round(dis_str, 2),
        },
        "lead": lead_info,
    }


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
            try:
                return self._params.get(key)
            except Exception:  # noqa: BLE001 - an unknown or bad param must not stop the bridge
                return None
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
            try:
                return bool(self._params.get_bool(key))
            except Exception:  # noqa: BLE001 - an unknown or bad param must not stop the bridge
                return False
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
                    "carOutput",
                    "controlsState",
                    "selfdriveState",
                    "longitudinalPlan",
                    "modelV2",
                    "pandaStates",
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
                            "model_plan": None,
                            "controls_plan": None,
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
            v_ms = 0.0
            if self._sm.alive["carState"]:
                cs_raw = self._sm["carState"]
                v_ms = _safe_float(cs_raw.vEgo)
                cc = self._sm["carControl"] if self._sm.alive["carControl"] else None
                co = self._sm["carOutput"] if self._sm.alive["carOutput"] else None
                act_deg = _safe_float(cs_raw.steeringAngleDeg)
                cmd_deg = (
                    _safe_float(cc.actuators.steeringAngleDeg)
                    if cc is not None
                    else 0.0
                )
                out_deg = (
                    _safe_float(co.actuatorsOutput.steeringAngleDeg)
                    if co is not None
                    else cmd_deg
                )
                car = {
                    "v_ms": round(v_ms, 2),
                    "v_mph": round(v_ms * 2.23694, 1),
                    "steer_act_deg": round(act_deg, 1),
                    "steer_cmd_deg": round(cmd_deg, 1),
                    "steer_out_deg": round(out_deg, 1),
                    "steer_err_deg": round(cmd_deg - act_deg, 1),
                    "steer_rate_deg": round(_safe_float(cs_raw.steeringRateDeg), 1),
                    "steer_torque": round(_safe_float(cs_raw.steeringTorque), 0),
                    "enabled": bool(cc.enabled) if cc is not None else False,
                    "lat_active": bool(cc.latActive) if cc is not None else False,
                    "long_active": bool(cc.longActive) if cc is not None else False,
                    "left_blinker": bool(cs_raw.leftBlinker),
                    "right_blinker": bool(cs_raw.rightBlinker),
                    "left_blindspot": bool(cs_raw.leftBlindspot),
                    "right_blindspot": bool(cs_raw.rightBlindspot),
                    "steering_pressed": bool(cs_raw.steeringPressed),
                    "standstill": bool(cs_raw.standstill),
                    "gas_pressed": bool(cs_raw.gasPressed),
                    "brake_pressed": bool(cs_raw.brakePressed),
                    "cruise_enabled": bool(cs_raw.cruiseState.enabled),
                    "steer_fault": bool(
                        cs_raw.steerFaultTemporary or cs_raw.steerFaultPermanent
                    ),
                }

            desires = None
            model = None
            model_plan = None
            m_raw = None
            if self._sm.alive["modelV2"]:
                m_raw = self._sm["modelV2"]
                ds = list(m_raw.meta.desireState)
                desires = {
                    _DESIRE_NAMES[i]: round(_safe_float(ds[i]), 2)
                    for i in range(1, min(len(ds), len(_DESIRE_NAMES)))
                    if _safe_float(ds[i]) >= 0.05
                }
                model = {
                    "path": _sample_xy(m_raw.position),
                    "lane_lines": [_sample_xy(ll) for ll in m_raw.laneLines],
                    "lane_probs": [
                        round(_safe_float(p), 2) for p in m_raw.laneLineProbs
                    ],
                    "road_edges": [_sample_xy(re) for re in m_raw.roadEdges],
                }
                model_plan = _extract_model_plan(m_raw, v_ms)

            controls_plan: dict[str, Any] = {
                "topics_alive": {
                    "model": bool(self._sm.alive["modelV2"]),
                    "car": bool(self._sm.alive["carState"]),
                    "ctrl": bool(self._sm.alive["controlsState"]),
                    "long": bool(self._sm.alive["longitudinalPlan"]),
                    "sd": bool(self._sm.alive["selfdriveState"]),
                    "nav": bool(
                        self._sm.valid["navInstruction"]
                        and self._sm.alive["navInstruction"]
                    ),
                    "panda": bool(self._sm.alive["pandaStates"]),
                }
            }
            if self._sm.alive["controlsState"]:
                ct = self._sm["controlsState"]
                controls_plan.update(
                    {
                        "curv_actual": round(_safe_float(ct.curvature), 5),
                        "curv_desired": round(_safe_float(ct.desiredCurvature), 5),
                        "force_decel": bool(ct.forceDecel),
                        "long_state": str(ct.longControlState),
                    }
                )
                try:
                    if ct.lateralControlState.which() == "angleState":
                        ang = ct.lateralControlState.angleState
                        controls_plan.update(
                            {
                                "angle_des_deg": round(
                                    _safe_float(ang.steeringAngleDesiredDeg), 1
                                ),
                                "angle_saturated": bool(ang.saturated),
                                "angle_active": bool(ang.active),
                            }
                        )
                except (AttributeError, RuntimeError):
                    pass

            if self._sm.alive["longitudinalPlan"]:
                lp = self._sm["longitudinalPlan"]
                speeds = list(getattr(lp, "speeds", ()))
                controls_plan.update(
                    {
                        "long_source": str(lp.longitudinalPlanSource),
                        "a_target": round(_safe_float(lp.aTarget), 2),
                        "long_should_stop": bool(lp.shouldStop),
                        "has_lead": bool(lp.hasLead),
                        "v_now_plan_mph": round(_safe_float(speeds[0]) * 2.23694, 1)
                        if speeds
                        else None,
                        "v_target_mph": round(_safe_float(speeds[-1]) * 2.23694, 1)
                        if speeds
                        else None,
                    }
                )

            if self._sm.alive["selfdriveState"]:
                sd = self._sm["selfdriveState"]
                controls_plan.update(
                    {
                        "sd_state": str(sd.state),
                        "sd_enabled": bool(sd.enabled),
                        "sd_engageable": bool(sd.engageable),
                        "personality": str(sd.personality),
                        "alert1": str(sd.alertText1),
                        "alert2": str(sd.alertText2),
                    }
                )

            if self._sm.alive["pandaStates"]:
                pstates = list(self._sm["pandaStates"])
                controls_plan.update(
                    {
                        "panda_allowed": any(
                            bool(ps.controlsAllowed) for ps in pstates
                        ),
                        "safety_tx_blocked": sum(
                            int(getattr(ps, "safetyTxBlocked", 0)) for ps in pstates
                        ),
                    }
                )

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
                    "model_plan": model_plan,
                    "controls_plan": controls_plan,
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
            "scope": "/",
            "display": "standalone",
            "background_color": "#0b0f14",
            "theme_color": "#0b0f14",
        }
    ).encode("utf-8")


def render_service_worker() -> bytes:
    return b"""const CACHE = 'nixpilot-hud-v2';
const ASSETS = ['/hud', '/manifest.webmanifest'];
self.addEventListener('install', ev => {
  ev.waitUntil(caches.open(CACHE).then(c => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', ev => {
  ev.waitUntil(
    caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});
self.addEventListener('fetch', ev => {
  const url = new URL(ev.request.url);
  if (ev.request.method !== 'GET' || !ASSETS.includes(url.pathname)) return;
  ev.respondWith(
    fetch(ev.request).then(resp => {
      if (resp && resp.ok) {
        const copy = resp.clone();
        caches.open(CACHE).then(c => c.put(ev.request, copy));
      }
      return resp;
    }).catch(() => caches.match(ev.request))
  );
});
"""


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
<a class="btn" style="background:#0f766e" href="/hud/offline.html">Download Offline BLE HUD (Bluefy)</a>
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
.tone-red{background:#dc2626;color:#fff}
.tone-slate{background:#1e3a5f;color:#e2e8f0}
.tone-muted{background:#334155;color:#cbd5e1}
.speed-box{text-align:right;background:rgba(15,23,42,.78);padding:6px 12px;border-radius:12px;border:1px solid #243040}
.speed-val{font-size:32px;font-weight:800;line-height:1}
.speed-sub{font-size:12px;color:var(--muted)}
.stage-foot{position:absolute;left:8px;right:8px;bottom:8px;background:rgba(11,15,20,.86);border:1px solid #243040;border-radius:10px;padding:6px 10px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11.5px;display:none;align-items:center;justify-content:space-between;gap:8px;backdrop-filter:blur(6px);pointer-events:none}
.stage-foot.show{display:flex}
.sf-tag{font-weight:800;padding:2px 6px;border-radius:6px;flex-shrink:0;font-size:10.5px}
.sf-msg{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#e2e8f0}
.sf-k{flex-shrink:0;color:#94a3b8;font-variant-numeric:tabular-nums}
.debug-panel{display:none;background:var(--card);border:1px solid var(--border);border-radius:14px;padding:10px 11px;overflow-y:auto;-webkit-overflow-scrolling:touch;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11.5px;font-variant-numeric:tabular-nums;gap:8px;flex-direction:column}
.app.debug-open .debug-panel{display:flex;flex:1.15;min-height:190px}
.app.debug-open .stage{flex:0.85;min-height:130px}
.dbg-head{display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap}
.dbg-title{font-weight:800;font-size:11px;letter-spacing:.05em;color:#94a3b8}
.dbg-dots{display:flex;gap:4px;align-items:center}
.dot{padding:1px 5px;border-radius:4px;font-size:10px;font-weight:800;background:#1e293b;color:#64748b;border:1px solid #334155}
.dot.on{background:#064e3b;color:#6ee7b7;border-color:#059669}
.dbg-actions{display:flex;gap:5px}
.dbg-btn{padding:3px 7px;border-radius:6px;border:1px solid #334155;background:#1e293b;color:#e2e8f0;font-size:10.5px;font-weight:700;cursor:pointer}
.gate-box{background:#0b0f14;border:1px solid #243040;border-radius:10px;padding:7px 9px;display:flex;flex-direction:column;gap:5px}
.gate-top{display:flex;align-items:center;gap:7px}
.gate-pill{padding:2px 7px;border-radius:6px;font-size:10.5px;font-weight:800;flex-shrink:0}
.gate-sum{color:#f1f5f9;font-weight:600;font-size:11.5px;line-height:1.25;min-width:0;overflow:hidden;text-overflow:ellipsis}
.gate-chips{display:flex;gap:5px;flex-wrap:wrap;align-items:center}
.chip{padding:2px 6px;border-radius:5px;font-size:10px;font-weight:700;background:#1e293b;color:#94a3b8;border:1px solid #334155}
.chip.ok{background:#052e16;color:#86efac;border-color:#15803d}
.chip.bad{background:#450a0a;color:#fca5a5;border-color:#b91c1c}
.chip.warn{background:#451a03;color:#fcd34d;border-color:#b45309}
.dbg-sec{background:#0b0f14;border:1px solid #243040;border-radius:10px;padding:7px 9px;display:flex;flex-direction:column;gap:4px}
.dbg-sec-h{display:flex;justify-content:space-between;color:#64748b;font-size:10px;font-weight:800;letter-spacing:.04em}
.desire-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:4px 10px}
.d-row{display:flex;align-items:center;gap:5px}
.d-lbl{width:38px;color:#94a3b8;font-size:10.5px;flex-shrink:0}
.d-bar{flex:1;height:9px;background:#1e293b;border-radius:4px;position:relative;overflow:hidden}
.d-fill{position:absolute;left:0;top:0;bottom:0;background:#22c55e;border-radius:4px;width:0%}
.d-pred{position:absolute;left:0;bottom:0;height:3px;background:#38bdf8;width:0%}
.d-val{width:46px;text-align:right;font-size:10px;color:#cbd5e1;flex-shrink:0}
.kv-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:3px 10px}
.kv{display:flex;justify-content:space-between;gap:4px;white-space:nowrap;overflow:hidden}
.kv span:first-child{color:#64748b}
.kv span:last-child{color:#e2e8f0;font-weight:700;overflow:hidden;text-overflow:ellipsis}
.kv.hi span:last-child{color:#fbbf24}
.kv.err span:last-child{color:#f87171}
.kv.ok span:last-child{color:#4ade80}
.alert-bar{background:#451a03;border:1px solid #b45309;color:#fde68a;border-radius:7px;padding:4px 7px;font-size:11px;font-weight:700;display:none}
.alert-bar.show{display:block}
.ev-log{display:flex;flex-direction:column;gap:2px;max-height:110px;overflow-y:auto;font-size:10.5px;color:#cbd5e1}
.ev-row{display:flex;gap:6px;line-height:1.25}
.ev-ts{color:#64748b;flex-shrink:0}
.ev-txt{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bar{display:flex;gap:6px}
.bar button{flex:1;padding:12px 6px;border-radius:12px;border:1px solid var(--border);background:var(--card);color:var(--text);font-size:13.5px;font-weight:700;cursor:pointer;white-space:nowrap}
.bar button.primary{background:#1d4ed8;border-color:#2563eb}
.bar button.ble-on{background:#15803d;border-color:#22c55e;color:#fff}
.bar button.ble-wait{background:#b45309;border-color:#f59e0b;color:#fff}
.bar button.debug-on{background:#0f766e;border-color:#14b8a6;color:#f0fdfa}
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
  .app{display:grid;grid-template-columns:330px 1fr;grid-template-rows:1fr auto}
  .nav-card{grid-column:1;grid-row:1;flex-direction:column;align-items:flex-start}
  .stage{grid-column:2;grid-row:1/3}
  .bar{grid-column:1;grid-row:2}
  .app.debug-open{grid-template-columns:300px 1fr 340px}
  .app.debug-open .stage{grid-column:2;grid-row:1/3;min-height:0}
  .app.debug-open .debug-panel{grid-column:3;grid-row:1/3;min-height:0}
}
</style>
</head>
<body>
<div class="app" id="app">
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
        <div class="pill tone-blue" id="blePill" style="display:none">BLE</div>
      </div>
      <div class="speed-box">
        <div class="speed-val" id="speed">--</div>
        <div class="speed-sub" id="steer">mph · steer --°</div>
      </div>
    </div>
    <div class="stage-foot" id="stageFoot">
      <span class="sf-tag tone-slate" id="sfTag">IDLE</span>
      <span class="sf-msg" id="sfMsg">Waiting for telemetry</span>
      <span class="sf-k" id="sfCurv"></span>
    </div>
  </div>

  <div class="debug-panel" id="debugPanel">
    <div class="dbg-head">
      <span class="dbg-title">MODEL / PLAN / E2E DEBUG</span>
      <div class="dbg-dots" id="dbgDots">
        <span class="dot" id="dotM" title="modelV2">M</span>
        <span class="dot" id="dotC" title="controlsState">C</span>
        <span class="dot" id="dotL" title="longitudinalPlan">L</span>
        <span class="dot" id="dotS" title="selfdriveState">S</span>
        <span class="dot" id="dotN" title="navInstruction">N</span>
        <span class="dot" id="dotP" title="pandaStates">P</span>
      </div>
      <div class="dbg-actions">
        <button type="button" class="dbg-btn" id="btnCopyDbg">Copy JSON</button>
        <button type="button" class="dbg-btn" id="btnClearLog">Clear</button>
      </div>
    </div>

    <div class="gate-box">
      <div class="gate-top">
        <span class="gate-pill tone-slate" id="gatePill">IDLE</span>
        <span class="gate-sum" id="gateSum">Waiting for openpilot…</span>
      </div>
      <div class="gate-chips" id="gateChips">
        <span class="chip" id="chLat">LAT</span>
        <span class="chip" id="chDist">DIST</span>
        <span class="chip" id="chSpd">SPD</span>
        <span class="chip" id="chSig">SIG</span>
        <span class="chip" id="chFlags">E2E:?</span>
      </div>
    </div>

    <div class="alert-bar" id="dbgAlert"></div>

    <div class="dbg-sec">
      <div class="dbg-sec-h"><span>DESIRE STATE (green) / PRED 4s (blue)</span><span id="dbgLc">LC: off</span></div>
      <div class="desire-grid" id="desireGrid"></div>
    </div>

    <div class="dbg-sec">
      <div class="dbg-sec-h"><span>MODEL PLAN vs CONTROLS</span><span id="dbgModelMeta">-- ms</span></div>
      <div class="kv-grid">
        <div class="kv" id="kvActK"><span>actK</span><span>--</span></div>
        <div class="kv" id="kvPlnK"><span>plnK near/pk</span><span>--</span></div>
        <div class="kv" id="kvCtrlK"><span>ctrlK act/des</span><span>--</span></div>
        <div class="kv" id="kvPathY"><span>pathY 15/30m</span><span>--</span></div>
        <div class="kv" id="kvSteer"><span>ang act/cmd/out</span><span>--</span></div>
        <div class="kv" id="kvTq"><span>err / tq / sat</span><span>--</span></div>
        <div class="kv" id="kvBlend"><span>planW / curb</span><span>--</span></div>
        <div class="kv" id="kvEdge"><span>edges L/R@5m</span><span>--</span></div>
        <div class="kv" id="kvLong"><span>long src/aTgt</span><span>--</span></div>
        <div class="kv" id="kvVPlan"><span>vPlan / stop</span><span>--</span></div>
        <div class="kv" id="kvDis"><span>diseng G/B/S</span><span>--</span></div>
        <div class="kv" id="kvSd"><span>sd / panda</span><span>--</span></div>
      </div>
    </div>

    <div class="dbg-sec">
      <div class="dbg-sec-h"><span>E2E EVENT LOG (latest 20)</span><span id="evCount">0</span></div>
      <div class="ev-log" id="evLog"><div class="ev-row"><span class="ev-ts">--:--:--</span><span class="ev-txt">Listening for E2E &amp; MADS transitions…</span></div></div>
    </div>
  </div>

  <div class="bar">
    <button class="primary" id="btnSet">Set Dest</button>
    <button id="btnBle">BT</button>
    <button id="btnDebug">Debug</button>
    <button class="danger" id="btnClear">Clear</button>
  </div>
</div>

<div class="modal" id="modal">
  <div class="sheet">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
      <div style="font-size:17px;font-weight:700">Set NavDestination</div>
      <a id="offlineDl" href="/hud/offline.html" style="font-size:12px;color:#38bdf8;text-decoration:none;font-weight:700">Offline BLE HTML ↓</a>
    </div>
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
const DESIRE_KEYS = ['turnL', 'turnR', 'lcL', 'lcR', 'keepL', 'keepR'];
let debugOpen = false;
try { debugOpen = localStorage.getItem('nixpilot_hud_debug') === '1'; } catch(e) {}
let lastFrame = null;
const e2eEvents = [];
const prevTrack = {gate:'', lat:null, step:'', activeDes:''};

function setDebugOpen(open){
  debugOpen = !!open;
  $('app').classList.toggle('debug-open', debugOpen);
  $('btnDebug').classList.toggle('debug-on', debugOpen);
  $('btnDebug').textContent = debugOpen ? 'Hide Dbg' : 'Debug';
  try { localStorage.setItem('nixpilot_hud_debug', debugOpen ? '1' : '0'); } catch(e) {}
  if(lastFrame) renderDebug(lastFrame);
}
$('btnDebug').onclick = () => setDebugOpen(!debugOpen);
setDebugOpen(debugOpen);

// Build desire bar rows once
(function initDesireBars(){
  const g = $('desireGrid');
  DESIRE_KEYS.forEach(k => {
    const row = document.createElement('div');
    row.className = 'd-row';
    row.innerHTML = `<span class="d-lbl">${k}</span><div class="d-bar"><div class="d-fill" id="df_${k}"></div><div class="d-pred" id="dp_${k}"></div></div><span class="d-val" id="dv_${k}">0/0</span>`;
    g.appendChild(row);
  });
})();

function fmtCurv(k){
  if(k == null || !isFinite(k)) return '--';
  if(Math.abs(k) < 0.0005) return '0.000';
  return (k < 0 ? 'L' : 'R') + Math.abs(k).toFixed(3);
}
function fmtY(y){
  if(y == null || !isFinite(y)) return '--';
  if(Math.abs(y) < 0.05) return '0.0';
  return (y < 0 ? 'L' : 'R') + Math.abs(y).toFixed(1);
}
function setKv(id, val, cls){
  const el = $(id);
  if(!el) return;
  el.className = 'kv' + (cls ? ' ' + cls : '');
  el.lastElementChild.textContent = val;
}
function pushEvent(txt){
  const now = new Date();
  const ts = now.toTimeString().slice(0, 8);
  e2eEvents.unshift({ts, txt});
  if(e2eEvents.length > 20) e2eEvents.length = 20;
  $('evCount').textContent = String(e2eEvents.length);
  const logEl = $('evLog');
  logEl.innerHTML = '';
  for(const ev of e2eEvents){
    const r = document.createElement('div');
    r.className = 'ev-row';
    const t = document.createElement('span'); t.className = 'ev-ts'; t.textContent = ev.ts;
    const m = document.createElement('span'); m.className = 'ev-txt'; m.textContent = ev.txt;
    r.append(t, m);
    logEl.appendChild(r);
  }
}
$('btnClearLog').onclick = () => { e2eEvents.length = 0; $('evCount').textContent = '0'; $('evLog').innerHTML = ''; };
$('btnCopyDbg').onclick = async () => {
  const txt = JSON.stringify({ts: new Date().toISOString(), frame: lastFrame, events: e2eEvents}, null, 2);
  try {
    await navigator.clipboard.writeText(txt);
    $('btnCopyDbg').textContent = 'Copied!';
    setTimeout(() => { $('btnCopyDbg').textContent = 'Copy JSON'; }, 1200);
  } catch(e) {
    prompt('Copy telemetry JSON:', txt);
  }
};

function trackEvents(d){
  const dbg = d.e2e_debug || {};
  const g = dbg.turn_gate || {};
  const car = d.car;
  const ni = d.instruction;
  const mp = d.model_plan || {};
  const ds = mp.desire_state || {};

  const stepKey = ni && ni.maneuver_type ? `${ni.maneuver_type}/${ni.maneuver_modifier || ''} ${ni.primary_text || ''}`.trim() : '';
  if(stepKey && stepKey !== prevTrack.step){
    prevTrack.step = stepKey;
    const dm = ni.maneuver_distance_m != null ? ` (${Math.round(ni.maneuver_distance_m)}m)` : '';
    pushEvent(`NAV -> ${stepKey}${dm}`);
  } else if(!stepKey && prevTrack.step){
    prevTrack.step = '';
    pushEvent('NAV cleared');
  }

  const lat = car ? !!car.lat_active : null;
  if(lat !== null && prevTrack.lat !== null && lat !== prevTrack.lat){
    const hint = !lat && g.mads_pause_hint ? ` [${g.mads_pause_hint}]` : '';
    pushEvent(`MADS ${lat ? 'RESUMED' : 'PAUSED'}${hint} @ ${Math.round(car.v_mph)}mph ang ${car.steer_act_deg}°`);
  }
  prevTrack.lat = lat;

  const gateKey = `${g.status || ''}:${g.blocker || ''}:${g.target_desire || ''}`;
  if(gateKey !== prevTrack.gate && (g.status && g.status !== 'IDLE' || prevTrack.gate)){
    prevTrack.gate = gateKey;
    pushEvent(`GATE ${g.status}: ${g.summary || g.blocker}`);
  }

  const activeDes = DESIRE_KEYS.filter(k => (ds[k] || 0) >= 0.25).map(k => `${k}:${Math.round(ds[k]*100)}%`).join(' ');
  if(activeDes !== prevTrack.activeDes){
    prevTrack.activeDes = activeDes;
    if(activeDes) pushEvent(`DESIRE ${activeDes} (actK ${fmtCurv(mp.action_curv)} plnK ${fmtCurv(mp.plan_curv_peak)})`);
    else pushEvent('DESIRE cleared');
  }
}

function renderDebug(d){
  const dbg = d.e2e_debug || {};
  const g = dbg.turn_gate || {};
  const mp = d.model_plan || null;
  const cp = d.controls_plan || null;
  const car = d.car || null;

  // Compact bottom banner on road stage (shown when debug open OR near turn OR firing)
  const nearTurn = g.nav_dist_m != null && g.nav_dist_m <= 80;
  const showFoot = debugOpen || g.status === 'FIRING' || (g.status === 'BLOCKED' && nearTurn) || (g.status === 'APPROACH' && nearTurn);
  const foot = $('stageFoot');
  foot.classList.toggle('show', !!showFoot);
  if(showFoot){
    $('sfTag').textContent = g.status || 'IDLE';
    $('sfTag').className = 'sf-tag tone-' + (g.tone || 'slate');
    $('sfMsg').textContent = g.summary || 'Idle';
    $('sfCurv').textContent = mp ? `a:${fmtCurv(mp.action_curv)} p:${fmtCurv(mp.plan_curv_peak)}` : '';
  }

  if(!debugOpen) return;

  // Topic alive dots
  const ta = (cp && cp.topics_alive) || {};
  [['dotM','model'],['dotC','ctrl'],['dotL','long'],['dotS','sd'],['dotN','nav'],['dotP','panda']].forEach(([id,k]) => {
    $(id).classList.toggle('on', !!ta[k]);
  });

  // Turn gate box
  $('gatePill').textContent = g.status || 'IDLE';
  $('gatePill').className = 'gate-pill tone-' + (g.tone || 'slate');
  $('gateSum').textContent = g.summary || 'Idle';

  const setChip = (id, label, state) => {
    const el = $(id);
    el.textContent = label;
    el.className = 'chip' + (state ? ' ' + state : '');
  };
  setChip('chLat', g.lat_ok ? 'LAT OK' : `LAT OFF${g.mads_pause_hint ? ' ('+g.mads_pause_hint+')' : ''}`, g.lat_ok ? 'ok' : 'bad');
  if(g.nav_dist_m != null && g.gate_win_m != null){
    setChip('chDist', `DIST ${g.nav_dist_m}m/${g.gate_win_m}m`, g.dist_ok ? 'ok' : 'warn');
  } else {
    setChip('chDist', 'DIST --', '');
  }
  if(g.max_speed_mph != null && car){
    setChip('chSpd', `SPD ${Math.round(car.v_mph)}/${Math.round(g.max_speed_mph)}`, g.speed_ok ? 'ok' : 'bad');
  } else {
    setChip('chSpd', 'SPD --', '');
  }
  if(g.target_desire && g.target_desire !== 'none'){
    setChip('chSig', g.signal_ok ? 'SIG OK' : 'NEED SIG', g.signal_ok ? 'ok' : 'warn');
  } else {
    setChip('chSig', 'SIG --', '');
  }
  setChip('chFlags', `E2E:${dbg.early_e2e_enabled?1:0} CFM:${dbg.confirm_nav_turns?1:0} EXP:${dbg.experimental_mode?1:0}`, dbg.early_e2e_enabled ? 'ok' : 'bad');

  // Alert banner
  const alertTxt = [cp && cp.alert1, cp && cp.alert2].filter(Boolean).join(' · ');
  const ab = $('dbgAlert');
  ab.textContent = alertTxt;
  ab.classList.toggle('show', !!alertTxt);

  // Desire state + 4s prediction bars
  const ds = (mp && mp.desire_state) || {};
  const dp = (mp && mp.desire_pred) || {};
  $('dbgLc').textContent = mp ? `LC: ${mp.lane_change_state}${mp.lane_change_dir && mp.lane_change_dir !== 'none' ? ' ('+mp.lane_change_dir+')' : ''}` : 'LC: --';
  DESIRE_KEYS.forEach(k => {
    const s = Math.max(0, Math.min(1, ds[k] || 0));
    const p = Math.max(0, Math.min(1, dp[k] || 0));
    $(`df_${k}`).style.width = `${Math.round(s * 100)}%`;
    $(`dp_${k}`).style.width = `${Math.round(p * 100)}%`;
    $(`dv_${k}`).textContent = `${Math.round(s*100)}/${Math.round(p*100)}`;
  });

  // Model plan vs controls grid
  if(mp){
    $('dbgModelMeta').textContent = `${mp.exec_ms}ms · drop ${mp.frame_drop_pct}% · ${mp.confidence || '?'}`;
    setKv('kvActK', `${fmtCurv(mp.action_curv)} (${mp.action_accel >= 0 ? '+' : ''}${mp.action_accel}m/s²)`);
    const diverge = Math.abs(mp.plan_curv_peak - mp.action_curv) > 0.015;
    setKv('kvPlnK', `${fmtCurv(mp.plan_curv_near)} / ${fmtCurv(mp.plan_curv_peak)}`, diverge ? 'hi' : '');
    setKv('kvPathY', `${fmtY(mp.path_y_15m)}m / ${fmtY(mp.path_y_30m)}m`);
    setKv('kvBlend', `w=${mp.turn_plan_weight} spd=${mp.turn_speed_scale} cb=${mp.turn_curb_scale}`, mp.turn_plan_weight > 0 ? 'ok' : '');
    setKv('kvEdge', `${mp.left_edge_5m != null ? mp.left_edge_5m.toFixed(1) : '--'} / ${mp.right_edge_5m != null ? mp.right_edge_5m.toFixed(1) : '--'}m`);
    const dis = mp.disengage || {};
    const maxDis = Math.max(dis.gas||0, dis.brake||0, dis.steer||0);
    setKv('kvDis', `${Math.round((dis.gas||0)*100)}/${Math.round((dis.brake||0)*100)}/${Math.round((dis.steer||0)*100)}%${mp.hard_brake_pred?' HB!':''}`, maxDis >= 0.4 || mp.hard_brake_pred ? 'hi' : '');
  } else {
    $('dbgModelMeta').textContent = 'modelV2 off';
    ['kvActK','kvPlnK','kvPathY','kvBlend','kvEdge','kvDis'].forEach(id => setKv(id, '--'));
  }

  if(cp && cp.curv_actual != null){
    setKv('kvCtrlK', `${fmtCurv(cp.curv_actual)} / ${fmtCurv(cp.curv_desired)}`);
  } else {
    setKv('kvCtrlK', '--');
  }

  if(car){
    setKv('kvSteer', `${car.steer_act_deg}° / ${car.steer_cmd_deg}° / ${car.steer_out_deg ?? car.steer_cmd_deg}°`, car.steer_fault ? 'err' : '');
    const sat = cp && cp.angle_saturated ? ' SAT!' : '';
    const prs = car.steering_pressed ? ' PRS' : '';
    setKv('kvTq', `${car.steer_err_deg > 0 ? '+' : ''}${car.steer_err_deg ?? 0}° / ${Math.round(car.steer_torque || 0)}${prs}${sat}`, (cp && cp.angle_saturated) || Math.abs(car.steer_err_deg || 0) > 15 ? 'hi' : '');
  } else {
    setKv('kvSteer', '--');
    setKv('kvTq', '--');
  }

  if(cp && cp.long_source){
    setKv('kvLong', `${cp.long_source} · ${cp.a_target >= 0 ? '+' : ''}${cp.a_target}m/s²`, cp.long_source === 'e2e' ? 'ok' : '');
    const stopStr = cp.long_should_stop || (mp && mp.should_stop) ? ' STOP' : '';
    setKv('kvVPlan', `${cp.v_now_plan_mph ?? '--'}→${cp.v_target_mph ?? '--'}mph${stopStr}`, stopStr ? 'hi' : '');
  } else {
    setKv('kvLong', '--');
    setKv('kvVPlan', '--');
  }

  if(cp){
    const pOk = cp.panda_allowed;
    const txBlk = cp.safety_tx_blocked ? ` blk:${cp.safety_tx_blocked}` : '';
    setKv('kvSd', `${cp.sd_state || '--'} · P:${pOk == null ? '?' : (pOk ? 'OK' : 'NO')}${txBlk}`, pOk === false ? 'err' : (cp.sd_enabled ? 'ok' : ''));
  } else {
    setKv('kvSd', '--');
  }
}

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
  lastFrame = d;
  trackEvents(d);
  renderDebug(d);
}

let es = null;
const BLE_SVC = '7a6e0001-4e69-7850-696c-6f744e617600';
const BLE_TEL = '7a6e0002-4e69-7850-696c-6f744e617600';
const BLE_CMD = '7a6e0003-4e69-7850-696c-6f744e617600';
const BLE_HIST = '7a6e0004-4e69-7850-696c-6f744e617600';
const BLE_CHUNK_MAX = 175;
const isOfflineFile = location.protocol === 'file:' || location.origin === 'null';
const hasWebBluetooth = !!(navigator.bluetooth && navigator.bluetooth.requestDevice);
const textDec = new TextDecoder('utf-8');
const textEnc = new TextEncoder();

if(isOfflineFile && $('offlineDl')) $('offlineDl').style.display = 'none';
if('serviceWorker' in navigator && !isOfflineFile && (location.protocol === 'https:' || location.hostname === 'localhost' || location.hostname === '127.0.0.1')){
  navigator.serviceWorker.register('/sw.js').catch(() => {});
}

const bleState = {
  device: null,
  telChar: null,
  cmdChar: null,
  histChar: null,
  connected: false,
  manualDisconnect: false,
  reconnectTimer: null,
  reconnectTries: 0,
  rxMsgId: -1,
  rxTotal: 0,
  rxParts: [],
  rxCount: 0,
  txMsgId: 0,
};

function updateBleUi(mode){
  const btn = $('btnBle');
  const pill = $('blePill');
  btn.classList.remove('ble-on', 'ble-wait');
  if(mode === 'on'){
    btn.classList.add('ble-on');
    btn.textContent = 'BT ON';
    pill.style.display = '';
    pill.textContent = 'BLE';
    pill.className = 'pill tone-green';
  } else if(mode === 'wait'){
    btn.classList.add('ble-wait');
    btn.textContent = 'BT…';
    pill.style.display = '';
    pill.textContent = 'BLE…';
    pill.className = 'pill tone-amber';
  } else {
    btn.textContent = 'BT';
    pill.style.display = 'none';
  }
}

function bleFeedChunk(dv){
  if(!dv || dv.byteLength < 3) return;
  const bytes = new Uint8Array(dv.buffer, dv.byteOffset, dv.byteLength);
  if(bytes[0] === 0x7b){
    try { renderState(JSON.parse(textDec.decode(bytes))); } catch(e){}
    return;
  }
  const mid = bytes[0], idx = bytes[1], total = bytes[2];
  if(total === 0 || idx >= total) return;
  if(bleState.rxMsgId !== mid || bleState.rxTotal !== total){
    bleState.rxMsgId = mid;
    bleState.rxTotal = total;
    bleState.rxParts = new Array(total);
    bleState.rxCount = 0;
  }
  if(!bleState.rxParts[idx]){
    bleState.rxParts[idx] = bytes.slice(3);
    bleState.rxCount++;
  }
  if(bleState.rxCount === total){
    let len = 0;
    for(let i = 0; i < total; i++) len += bleState.rxParts[i].byteLength;
    const joined = new Uint8Array(len);
    let off = 0;
    for(let i = 0; i < total; i++){ joined.set(bleState.rxParts[i], off); off += bleState.rxParts[i].byteLength; }
    bleState.rxMsgId = -1;
    bleState.rxParts = [];
    bleState.rxCount = 0;
    try { renderState(JSON.parse(textDec.decode(joined))); } catch(e){}
  }
}

async function bleSendCommand(obj){
  if(!bleState.connected || !bleState.cmdChar) throw new Error('BLE not connected');
  const raw = textEnc.encode(JSON.stringify(obj));
  const writeChunk = async chunk => {
    if(bleState.cmdChar.writeValueWithoutResponse) await bleState.cmdChar.writeValueWithoutResponse(chunk);
    else await bleState.cmdChar.writeValue(chunk);
  };
  if(raw.byteLength <= BLE_CHUNK_MAX){
    await writeChunk(raw);
    return;
  }
  const total = Math.ceil(raw.byteLength / BLE_CHUNK_MAX);
  bleState.txMsgId = (bleState.txMsgId + 1) & 0xff;
  for(let idx = 0; idx < total; idx++){
    const slice = raw.slice(idx * BLE_CHUNK_MAX, (idx + 1) * BLE_CHUNK_MAX);
    const pkt = new Uint8Array(3 + slice.byteLength);
    pkt[0] = bleState.txMsgId; pkt[1] = idx; pkt[2] = total;
    pkt.set(slice, 3);
    await writeChunk(pkt);
  }
}

function getLocalHistory(){
  try { return JSON.parse(localStorage.getItem('nixpilot_hud_history') || '[]'); } catch(e) { return []; }
}
function saveLocalHistory(items){
  try { localStorage.setItem('nixpilot_hud_history', JSON.stringify(items || [])); } catch(e) {}
}

async function bleReadHistory(){
  if(!bleState.connected || !bleState.histChar) return null;
  try {
    const dv = await bleState.histChar.readValue();
    const txt = textDec.decode(new Uint8Array(dv.buffer, dv.byteOffset, dv.byteLength));
    const parsed = JSON.parse(txt);
    if(parsed && Array.isArray(parsed.history)){
      saveLocalHistory(parsed.history);
      return parsed.history;
    }
  } catch(e) {}
  return null;
}

async function bleAttachGatt(device){
  updateBleUi('wait');
  const server = await device.gatt.connect();
  const svc = await server.getPrimaryService(BLE_SVC);
  const tel = await svc.getCharacteristic(BLE_TEL);
  const cmd = await svc.getCharacteristic(BLE_CMD);
  let hist = null;
  try { hist = await svc.getCharacteristic(BLE_HIST); } catch(e) {}
  bleState.telChar = tel;
  bleState.cmdChar = cmd;
  bleState.histChar = hist;
  bleState.connected = true;
  bleState.reconnectTries = 0;
  if(es){ es.close(); es = null; }
  tel.addEventListener('characteristicvaluechanged', ev => bleFeedChunk(ev.target.value));
  await tel.startNotifications();
  updateBleUi('on');
  pushEvent('BLE connected to ' + (device.name || 'nixpilot'));
  await bleReadHistory();
  try { await bleSendCommand({cmd:'sync'}); } catch(e) {}
}

function scheduleBleReconnect(){
  if(bleState.manualDisconnect || !bleState.device || bleState.reconnectTries >= 20) return;
  clearTimeout(bleState.reconnectTimer);
  bleState.reconnectTries++;
  updateBleUi('wait');
  $('navEta').textContent = `BLE reconnecting (${bleState.reconnectTries})…`;
  bleState.reconnectTimer = setTimeout(async () => {
    try { await bleAttachGatt(bleState.device); }
    catch(e) { scheduleBleReconnect(); }
  }, 2500);
}

async function connectBle(){
  if(!hasWebBluetooth){
    alert('Web Bluetooth is not available in this browser.\\n\\nOn iPhone, open this page (or the downloaded Offline BLE HTML file) in the free Bluefy browser app.');
    return;
  }
  bleState.manualDisconnect = false;
  clearTimeout(bleState.reconnectTimer);
  try {
    updateBleUi('wait');
    const dev = await navigator.bluetooth.requestDevice({
      filters: [{services: [BLE_SVC]}],
      optionalServices: [BLE_SVC],
    });
    bleState.device = dev;
    dev.addEventListener('gattserverdisconnected', () => {
      bleState.connected = false;
      pushEvent('BLE disconnected');
      if(!bleState.manualDisconnect) scheduleBleReconnect();
      else updateBleUi('off');
    });
    await bleAttachGatt(dev);
  } catch(e) {
    bleState.connected = false;
    updateBleUi('off');
    if(e && e.name !== 'NotFoundError') $('navEta').textContent = 'BLE error: ' + e.message;
  }
}

function disconnectBle(){
  bleState.manualDisconnect = true;
  clearTimeout(bleState.reconnectTimer);
  bleState.connected = false;
  if(bleState.device && bleState.device.gatt && bleState.device.gatt.connected){
    try { bleState.device.gatt.disconnect(); } catch(e) {}
  }
  updateBleUi('off');
  pushEvent('BLE disconnected');
  if(!isOfflineFile) connectSse();
  else $('navEta').textContent = 'Offline BLE mode · tap BT to connect';
}

$('btnBle').onclick = () => {
  if(bleState.connected || bleState.reconnectTimer) disconnectBle();
  else connectBle();
};

function connectSse(){
  if(isOfflineFile){
    $('navEta').textContent = hasWebBluetooth ? 'Offline BLE mode · tap BT to connect' : 'Open in Bluefy for Bluetooth';
    return;
  }
  if(bleState.connected) return;
  if(es) es.close();
  es = new EventSource('/events');
  es.onmessage = ev => { try { renderState(JSON.parse(ev.data)); } catch(e){} };
  es.onerror = () => {
    if(!bleState.connected) $('navEta').textContent = hasWebBluetooth ? 'Offline · tap BT for Bluetooth' : 'Reconnecting…';
  };
}
connectSse();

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
      if(bleState.connected){
        await bleSendCommand({cmd:'hist_del', lat:item.latitude, lon:item.longitude});
        const next = getLocalHistory().filter(e => Math.abs(e.latitude - item.latitude) > 1e-4 || Math.abs(e.longitude - item.longitude) > 1e-4);
        saveLocalHistory(next);
        renderHudHistory(next);
        return;
      }
      const r = await fetch(`/history?lat=${encodeURIComponent(item.latitude)}&lon=${encodeURIComponent(item.longitude)}`, {method:'DELETE'});
      if(r.ok){
        const h = (await r.json()).history;
        saveLocalHistory(h);
        renderHudHistory(h);
      }
    };
    const doGo = async () => {
      const body = {latitude: item.latitude, longitude: item.longitude};
      if(item.place_name) body.place_name = item.place_name;
      if(item.place_details) body.place_details = item.place_details;
      if(bleState.connected){
        await bleSendCommand({cmd:'nav', ...body});
        $('modal').classList.remove('open');
        showGoogleMapsPrompt(body);
        return;
      }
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
  if(bleState.connected){
    const h = await bleReadHistory();
    renderHudHistory(h || getLocalHistory());
    return;
  }
  if(isOfflineFile){
    renderHudHistory(getLocalHistory());
    return;
  }
  try {
    const r = await fetch('/history');
    if(r.ok){
      const h = (await r.json()).history;
      saveLocalHistory(h);
      renderHudHistory(h);
      return;
    }
  } catch(e) {}
  renderHudHistory(getLocalHistory());
}

function parseCoordsLocal(text){
  const m = text.match(/(-?\\d{1,2}\\.\\d+)\\s*,\\s*(-?\\d{1,3}\\.\\d+)/);
  if(!m) return null;
  const lat = parseFloat(m[1]), lon = parseFloat(m[2]);
  if(lat < -90 || lat > 90 || lon < -180 || lon > 180) return null;
  return {latitude: lat, longitude: lon};
}

$('btnSet').onclick = () => { $('modal').classList.add('open'); loadHudHistory(); $('inUrl').focus(); };
$('btnCancel').onclick = () => $('modal').classList.remove('open');
$('btnClear').onclick = async () => {
  $('gmapsPrompt').classList.remove('open');
  if(bleState.connected){
    await bleSendCommand({cmd:'clear'});
    return;
  }
  if(!isOfflineFile) await fetch('/nav/clear', {method:'POST'});
};
$('btnSubmit').onclick = async () => {
  const url = $('inUrl').value.trim(), name = $('inName').value.trim();
  if(!url) return;
  if(bleState.connected){
    const cmd = {cmd:'nav', url};
    if(name) cmd.name = name;
    await bleSendCommand(cmd);
    const c = parseCoordsLocal(url);
    $('inUrl').value=''; $('inName').value=''; $('modal').classList.remove('open');
    if(c){
      const entry = {...c, place_name: name || '', last_used: Math.floor(Date.now()/1000)};
      const hist = [entry, ...getLocalHistory().filter(e => Math.abs(e.latitude - c.latitude) > 5e-4 || Math.abs(e.longitude - c.longitude) > 5e-4)];
      saveLocalHistory(hist);
      showGoogleMapsPrompt(entry);
    }
    return;
  }
  if(isOfflineFile){
    alert('Connect via BT first to send destination offline.');
    return;
  }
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
                early_e2e = store.get_bool("EarlyE2ENavEnabled")
                exp_mode = store.get_bool("ExperimentalMode")
                payload.update(
                    {
                        "car": snap.get("car"),
                        "desires": snap.get("desires"),
                        "model": snap.get("model"),
                        "model_plan": snap.get("model_plan"),
                        "controls_plan": snap.get("controls_plan"),
                        "lane_prep": lp,
                        "e2e_badge": compute_e2e_badge(
                            snap.get("car"),
                            snap.get("instruction"),
                            snap.get("desires"),
                            (str(lp[0]), float(lp[1])),
                            confirm_turns,
                        ),
                        "e2e_debug": compute_e2e_debug(
                            snap.get("car"),
                            snap.get("instruction"),
                            snap.get("model_plan"),
                            snap.get("controls_plan"),
                            early_e2e_enabled=early_e2e,
                            confirm_turns=confirm_turns,
                            experimental_mode=exp_mode,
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
            elif path == "/hud/offline.html":
                body = render_hud_html()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                if qs.get("view", ["0"])[0] not in ("1", "true"):
                    self.send_header(
                        "Content-Disposition",
                        'attachment; filename="nixpilot-hud-ble.html"',
                    )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/sw.js":
                self._send_bytes(
                    HTTPStatus.OK,
                    "application/javascript; charset=utf-8",
                    render_service_worker(),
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


def ble_encode_chunks(
    payload: bytes, msg_id: int, max_payload: int = BLE_CHUNK_PAYLOAD_MAX
) -> list[bytes]:
    """Split a payload into framed BLE chunks [msg_id_u8, idx_u8, total_u8] + slice."""
    if max_payload < 1:
        raise ValueError("max_payload must be >= 1")
    if not payload:
        return [bytes([msg_id & 0xFF, 0, 1])]
    total = (len(payload) + max_payload - 1) // max_payload
    if total > 255:
        raise ValueError(
            f"BLE payload too large ({len(payload)} bytes -> {total} chunks)"
        )
    mid = msg_id & 0xFF
    return [
        bytes([mid, idx, total]) + payload[idx * max_payload : (idx + 1) * max_payload]
        for idx in range(total)
    ]


class BleChunkAssembler:
    """Reassemble either direct JSON writes (starting with '{') or 3-byte framed BLE chunks."""

    def __init__(self) -> None:
        self._msg_id: int | None = None
        self._total: int = 0
        self._parts: dict[int, bytes] = {}

    def feed(self, data: bytes) -> bytes | None:
        if not data:
            return None
        if data[0] == ord("{"):
            self._msg_id = None
            self._parts.clear()
            return data
        if len(data) < 3:
            return None
        mid, idx, total = data[0], data[1], data[2]
        if total == 0 or idx >= total:
            return None
        if self._msg_id != mid or self._total != total:
            self._msg_id = mid
            self._total = total
            self._parts = {}
        self._parts[idx] = data[3:]
        if len(self._parts) == total:
            full = b"".join(self._parts[i] for i in range(total))
            self._msg_id = None
            self._parts.clear()
            return full
        return None


def _decimate_model_for_ble(model: dict[str, Any] | None) -> dict[str, Any] | None:
    """Trim trajectory density slightly so full HUD+debug frame fits in ~5-6 BLE packets."""
    if not model:
        return None
    pick = lambda pts: pts[::2] if len(pts) > 5 else pts
    lines = model.get("lane_lines") or []
    probs = model.get("lane_probs") or []
    return {
        "path": pick(model.get("path") or []),
        "lane_lines": [pick(ll) for ll in lines],
        "lane_probs": probs,
        "road_edges": [pick(re) for re in (model.get("road_edges") or [])],
    }


def build_ble_telemetry_frame(
    store: ParamStore, telemetry: TelemetryReader
) -> dict[str, Any]:
    """Build compact HUD+debug telemetry payload matching /events schema (omitting full history)."""
    snap = telemetry.snapshot(include_hud=True)
    confirm_turns = store.get_bool("EarlyE2EConfirmTurns")
    early_e2e = store.get_bool("EarlyE2ENavEnabled")
    exp_mode = store.get_bool("ExperimentalMode")
    lp = snap.get("lane_prep") or ["", 0.0]
    return {
        "destination": store.get_json("NavDestination"),
        "navigation_enabled": store.get_bool("NavigationEnabled"),
        "early_e2e_enabled": early_e2e,
        "confirm_nav_turns": confirm_turns,
        "gps": snap.get("gps"),
        "instruction": snap.get("instruction"),
        "car": snap.get("car"),
        "desires": snap.get("desires"),
        "model": _decimate_model_for_ble(snap.get("model")),
        "model_plan": snap.get("model_plan"),
        "controls_plan": snap.get("controls_plan"),
        "lane_prep": lp,
        "e2e_badge": compute_e2e_badge(
            snap.get("car"),
            snap.get("instruction"),
            snap.get("desires"),
            (str(lp[0]), float(lp[1])),
            confirm_turns,
        ),
        "e2e_debug": compute_e2e_debug(
            snap.get("car"),
            snap.get("instruction"),
            snap.get("model_plan"),
            snap.get("controls_plan"),
            early_e2e_enabled=early_e2e,
            confirm_turns=confirm_turns,
            experimental_mode=exp_mode,
        ),
    }


def handle_ble_command(
    raw: bytes,
    store: ParamStore,
    history: HistoryStore,
    reverse_geocoder: Callable[[float, float], tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Process a UTF-8 JSON command written to the BLE Command characteristic."""
    try:
        obj = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"invalid json: {exc}"}
    if not isinstance(obj, dict):
        return {"ok": False, "error": "command must be a JSON object"}

    cmd = str(obj.get("cmd") or "").strip().lower()
    if cmd == "clear":
        store.remove("NavDestination")
        return {"ok": True, "cmd": "clear", "destination": None}
    if cmd == "sync":
        return {"ok": True, "cmd": "sync"}
    if cmd == "hist_del":
        try:
            lat = float(obj.get("lat", obj.get("latitude")))
            lon = float(obj.get("lon", obj.get("longitude", obj.get("lng"))))
        except (TypeError, ValueError):
            return {"ok": False, "error": "invalid lat/lon"}
        if not _valid_coords(lat, lon):
            return {"ok": False, "error": "lat/lon out of range"}
        deleted = history.delete(lat, lon)
        return {"ok": True, "cmd": "hist_del", "deleted": deleted}
    if cmd == "nav" or (not cmd and any(k in obj for k in ("lat", "latitude", "url"))):
        try:
            dest = parse_destination_payload(json.dumps(obj).encode("utf-8"))
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if not dest.get("place_name"):
            cached = history.find_nearby(dest["latitude"], dest["longitude"])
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
        history.record(dest)
        return {"ok": True, "cmd": "nav", "destination": dest}
    return {"ok": False, "error": f"unknown cmd: {cmd}"}


class BleGattServer:
    """Pure-Python BlueZ BLE GATT + LEAdvertisement peripheral using jeepney on the system bus.

    Single-threaded non-blocking D-Bus loop so BlueZ callbacks (GetManagedObjects / GetAll)
    during RegisterApplication / RegisterAdvertisement never deadlock.
    """

    def __init__(
        self,
        store: ParamStore,
        telemetry: TelemetryReader,
        history: HistoryStore,
        *,
        adapter: str = "hci0",
        notify_interval_s: float = 0.25,
        reverse_geocoder: Callable[[float, float], tuple[str, str]] | None = None,
    ) -> None:
        self._store = store
        self._telemetry = telemetry
        self._history = history
        self._adapter_path = f"/org/bluez/{adapter}"
        self._notify_interval_s = max(0.1, float(notify_interval_s))
        self._reverse_geocoder = reverse_geocoder
        self._assembler = BleChunkAssembler()
        self.notifying = False
        self._msg_id = 0
        self._last_telemetry_chunk = b"\x00\x00\x01{}"
        self._app_registered = False
        self._adv_registered = False
        self._pending_calls: dict[int, str] = {}
        self._next_serial = 1
        self._last_reg_attempt = 0.0
        self._last_notify = 0.0
        self._force_push = False

    def _alloc_serial(self) -> int:
        s = self._next_serial
        self._next_serial += 1
        return s

    def managed_objects(self) -> dict[str, dict[str, dict[str, tuple[str, Any]]]]:
        return {
            BLE_SERVICE_PATH: {
                "org.bluez.GattService1": {
                    "UUID": ("s", BLE_SERVICE_UUID),
                    "Primary": ("b", True),
                    "Includes": ("ao", []),
                }
            },
            BLE_TELEMETRY_PATH: {
                "org.bluez.GattCharacteristic1": {
                    "UUID": ("s", BLE_TELEMETRY_CHAR_UUID),
                    "Service": ("o", BLE_SERVICE_PATH),
                    "Flags": ("as", ["read", "notify"]),
                    "Notifying": ("b", self.notifying),
                    "Value": ("ay", self._last_telemetry_chunk),
                }
            },
            BLE_COMMAND_PATH: {
                "org.bluez.GattCharacteristic1": {
                    "UUID": ("s", BLE_COMMAND_CHAR_UUID),
                    "Service": ("o", BLE_SERVICE_PATH),
                    "Flags": ("as", ["write", "write-without-response"]),
                    "Value": ("ay", b""),
                }
            },
            BLE_HISTORY_PATH: {
                "org.bluez.GattCharacteristic1": {
                    "UUID": ("s", BLE_HISTORY_CHAR_UUID),
                    "Service": ("o", BLE_SERVICE_PATH),
                    "Flags": ("as", ["read"]),
                    "Value": ("ay", self._history_bytes()),
                }
            },
        }

    def adv_properties(self) -> dict[str, tuple[str, Any]]:
        return {
            "Type": ("s", "peripheral"),
            "ServiceUUIDs": ("as", [BLE_SERVICE_UUID]),
            "LocalName": ("s", BLE_LOCAL_NAME),
        }

    def _props_for(self, path: str, iface: str) -> dict[str, tuple[str, Any]] | None:
        if path == BLE_ADV_PATH and iface == "org.bluez.LEAdvertisement1":
            return self.adv_properties()
        obj = self.managed_objects().get(path)
        if obj is not None:
            return obj.get(iface)
        return None

    def _history_bytes(self) -> bytes:
        items = self._history.list()[:8]
        compact = [
            {
                "latitude": e["latitude"],
                "longitude": e["longitude"],
                "place_name": e.get("place_name", "")[:40],
                "last_used": e.get("last_used", 0),
            }
            for e in items
        ]
        return json.dumps({"history": compact}, separators=(",", ":")).encode("utf-8")

    def _read_offset(self, options: Any) -> int:
        if isinstance(options, dict) and "offset" in options:
            val = options["offset"]
            if isinstance(val, tuple) and len(val) == 2:
                val = val[1]
            try:
                return max(0, int(val))
            except (TypeError, ValueError):
                return 0
        return 0

    def handle_dbus_message(self, msg: Any, conn: Any) -> None:
        from jeepney import HeaderFields, MessageType, new_error, new_method_return

        mtype = msg.header.message_type
        if mtype in (MessageType.method_return, MessageType.error):
            rserial = msg.header.fields.get(HeaderFields.reply_serial)
            tag = self._pending_calls.pop(rserial, None)
            if tag is None:
                return
            is_err = mtype == MessageType.error
            if tag == "power":
                if not is_err:
                    self._send_register_app(conn)
            elif tag == "reg_app":
                if not is_err:
                    self._app_registered = True
                    self._send_register_adv(conn)
            elif tag == "reg_adv" and not is_err:
                self._adv_registered = True
            return

        if mtype == MessageType.signal:
            member = msg.header.fields.get(HeaderFields.member)
            if member == "NameOwnerChanged" and len(msg.body) >= 3:
                name, _old, new_owner = msg.body[0], msg.body[1], msg.body[2]
                if name == "org.bluez":
                    self._app_registered = False
                    self._adv_registered = False
                    self.notifying = False
                    if new_owner:
                        self.start_registration(conn)
            return

        if mtype != MessageType.method_call:
            return

        path = msg.header.fields.get(HeaderFields.path, "")
        iface = msg.header.fields.get(HeaderFields.interface, "")
        member = msg.header.fields.get(HeaderFields.member, "")

        if path == BLE_APP_PATH and member == "GetManagedObjects":
            rep = new_method_return(msg, "a{oa{sa{sv}}}", (self.managed_objects(),))
            conn.send(rep, serial=self._alloc_serial())
            return

        if iface == "org.freedesktop.DBus.Properties" and member == "GetAll":
            req_iface = msg.body[0] if msg.body else ""
            props = self._props_for(path, req_iface)
            if props is None:
                err = new_error(
                    msg,
                    "org.freedesktop.DBus.Error.InvalidArgs",
                    "s",
                    (f"unknown {path} {req_iface}",),
                )
                conn.send(err, serial=self._alloc_serial())
            else:
                rep = new_method_return(msg, "a{sv}", (props,))
                conn.send(rep, serial=self._alloc_serial())
            return

        if iface == "org.freedesktop.DBus.Properties" and member == "Get":
            req_iface = msg.body[0] if len(msg.body) > 0 else ""
            prop_name = msg.body[1] if len(msg.body) > 1 else ""
            props = self._props_for(path, req_iface)
            if props is None or prop_name not in props:
                err = new_error(
                    msg,
                    "org.freedesktop.DBus.Error.InvalidArgs",
                    "s",
                    (f"unknown {prop_name}",),
                )
                conn.send(err, serial=self._alloc_serial())
            else:
                rep = new_method_return(msg, "v", (props[prop_name],))
                conn.send(rep, serial=self._alloc_serial())
            return

        if path == BLE_ADV_PATH and member == "Release":
            self._adv_registered = False
            conn.send(new_method_return(msg), serial=self._alloc_serial())
            return

        if path == BLE_TELEMETRY_PATH:
            if member == "StartNotify":
                self.notifying = True
                self._force_push = True
                conn.send(new_method_return(msg), serial=self._alloc_serial())
                return
            if member == "StopNotify":
                self.notifying = False
                conn.send(new_method_return(msg), serial=self._alloc_serial())
                return
            if member == "ReadValue":
                offset = self._read_offset(msg.body[0] if msg.body else {})
                data = self._last_telemetry_chunk[offset:]
                conn.send(
                    new_method_return(msg, "ay", (data,)), serial=self._alloc_serial()
                )
                return

        if path == BLE_COMMAND_PATH and member == "WriteValue":
            raw = msg.body[0] if msg.body else b""
            if not isinstance(raw, (bytes, bytearray)):
                raw = bytes(raw)
            assembled = self._assembler.feed(bytes(raw))
            if assembled is not None:
                handle_ble_command(
                    assembled,
                    self._store,
                    self._history,
                    reverse_geocoder=self._reverse_geocoder,
                )
                self._force_push = True
            conn.send(new_method_return(msg), serial=self._alloc_serial())
            return

        if path == BLE_HISTORY_PATH and member == "ReadValue":
            offset = self._read_offset(msg.body[0] if msg.body else {})
            data = self._history_bytes()[offset:]
            conn.send(
                new_method_return(msg, "ay", (data,)), serial=self._alloc_serial()
            )
            return

        err = new_error(
            msg,
            "org.freedesktop.DBus.Error.UnknownMethod",
            "s",
            (f"unhandled {path} {iface}.{member}",),
        )
        conn.send(err, serial=self._alloc_serial())

    def _send_call(self, conn: Any, msg: Any, tag: str) -> None:
        serial = self._alloc_serial()
        self._pending_calls[serial] = tag
        conn.send(msg, serial=serial)

    def start_registration(self, conn: Any) -> None:
        from jeepney import DBusAddress, new_method_call

        self._last_reg_attempt = time.monotonic()
        self._app_registered = False
        self._adv_registered = False
        power_call = new_method_call(
            DBusAddress(
                self._adapter_path,
                bus_name="org.bluez",
                interface="org.freedesktop.DBus.Properties",
            ),
            "Set",
            "ssv",
            ("org.bluez.Adapter1", "Powered", ("b", True)),
        )
        self._send_call(conn, power_call, "power")

    def _send_register_app(self, conn: Any) -> None:
        from jeepney import DBusAddress, new_method_call

        reg_app = new_method_call(
            DBusAddress(
                self._adapter_path,
                bus_name="org.bluez",
                interface="org.bluez.GattManager1",
            ),
            "RegisterApplication",
            "oa{sv}",
            (BLE_APP_PATH, {}),
        )
        self._send_call(conn, reg_app, "reg_app")

    def _send_register_adv(self, conn: Any) -> None:
        from jeepney import DBusAddress, new_method_call

        reg_adv = new_method_call(
            DBusAddress(
                self._adapter_path,
                bus_name="org.bluez",
                interface="org.bluez.LEAdvertisingManager1",
            ),
            "RegisterAdvertisement",
            "oa{sv}",
            (BLE_ADV_PATH, {}),
        )
        self._send_call(conn, reg_adv, "reg_adv")

    def push_telemetry(self, conn: Any) -> int:
        from jeepney import DBusAddress, new_signal

        frame = build_ble_telemetry_frame(self._store, self._telemetry)
        payload = json.dumps(frame, separators=(",", ":")).encode("utf-8")
        self._msg_id = (self._msg_id + 1) & 0xFF
        chunks = ble_encode_chunks(payload, self._msg_id)
        emitter = DBusAddress(
            BLE_TELEMETRY_PATH, interface="org.freedesktop.DBus.Properties"
        )
        for chunk in chunks:
            self._last_telemetry_chunk = chunk
            sig = new_signal(
                emitter,
                "PropertiesChanged",
                "sa{sv}as",
                ("org.bluez.GattCharacteristic1", {"Value": ("ay", chunk)}, []),
            )
            conn.send(sig, serial=self._alloc_serial())
        self._last_notify = time.monotonic()
        self._force_push = False
        return len(chunks)

    def serve_forever(self, stop_event: threading.Event) -> None:
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        conn = open_dbus_connection(bus="SYSTEM")
        last_wd = time.monotonic()
        try:
            # Watch org.bluez restarts + request optional bus name
            dbus_addr = DBusAddress(
                "/org/freedesktop/DBus",
                bus_name="org.freedesktop.DBus",
                interface="org.freedesktop.DBus",
            )
            self._send_call(
                conn,
                new_method_call(
                    dbus_addr,
                    "AddMatch",
                    "s",
                    (
                        "type='signal',sender='org.freedesktop.DBus',member='NameOwnerChanged',arg0='org.bluez'",
                    ),
                ),
                "match",
            )
            self._send_call(
                conn,
                new_method_call(dbus_addr, "RequestName", "su", (BLE_BUS_NAME, 4)),
                "req_name",
            )
            self.start_registration(conn)
            _sd_notify(b"READY=1")

            while not stop_event.is_set():
                try:
                    msg = conn.receive(timeout=0.05)
                except TimeoutError:
                    msg = None
                if msg is not None:
                    self.handle_dbus_message(msg, conn)

                now = time.monotonic()
                if now - last_wd >= 10.0:
                    _sd_notify(b"WATCHDOG=1")
                    last_wd = now

                if (
                    not (self._app_registered and self._adv_registered)
                    and not self._pending_calls
                    and (now - self._last_reg_attempt >= 5.0)
                ):
                    self.start_registration(conn)

                if self.notifying and (
                    self._force_push
                    or (now - self._last_notify >= self._notify_interval_s)
                ):
                    try:
                        self.push_telemetry(conn)
                    except Exception as exc:  # noqa: BLE001 - keep the BLE loop alive
                        print(
                            f"[nav-bridge-ble] telemetry push error: {exc}", flush=True
                        )
                        self._last_notify = now
                        self._force_push = False
        finally:
            conn.close()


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
    parser.add_argument(
        "--ble-only",
        action="store_true",
        help="Run only the BlueZ BLE GATT peripheral (for offline Bluefy Web Bluetooth HUD)",
    )
    parser.add_argument(
        "--ble-adapter",
        default="hci0",
        help="BlueZ adapter name for --ble-only (default: hci0)",
    )
    parser.add_argument(
        "--ble-interval",
        type=float,
        default=0.25,
        help="BLE telemetry notification interval in seconds (default: 0.25 = 4 Hz)",
    )
    args = parser.parse_args()

    stop_event = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda _s, _f: stop_event.set())

    store = ParamStore()
    history = HistoryStore(store.default_history_path())
    telemetry = TelemetryReader(enabled=True)
    geocoder = lambda lat, lon: reverse_geocode(lat, lon, token=read_mapbox_token())

    if args.ble_only:
        ble = BleGattServer(
            store,
            telemetry,
            history,
            adapter=args.ble_adapter,
            notify_interval_s=args.ble_interval,
            reverse_geocoder=geocoder,
        )
        try:
            ble.serve_forever(stop_event)
        except KeyboardInterrupt:
            stop_event.set()
        return

    listen_fd = _systemd_listen_fd()
    server = _NavBridgeHTTPServer(
        (args.bind, args.port),
        make_handler(
            store,
            telemetry,
            stop_event=stop_event,
            history=history,
            reverse_geocoder=geocoder,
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
