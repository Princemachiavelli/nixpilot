"""Host tests for tools/drive-index (classifier, DuckDB Parquet, R2 config, SQL CLI, Drive Explorer web UI)."""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

DRIVE_INDEX_DIR = Path(
    os.environ.get(
        "NIXPILOT_DRIVE_INDEX_DIR",
        Path(__file__).resolve().parents[2] / "tools" / "drive-index",
    )
)
if str(DRIVE_INDEX_DIR) not in sys.path:
    sys.path.insert(0, str(DRIVE_INDEX_DIR))

import classifier
import drive_index
import storage


def _sample_catalog() -> dict:
    return {
        "schema_version": 1,
        "segments": {
            "00000056--de8ca1a696--20": {
                "segment_id": "00000056--de8ca1a696--20",
                "route_id": "00000056--de8ca1a696",
                "segment": 20,
                "log_file": "qlog.zst",
                "files": ["qlog.zst", "qcamera.ts"],
                "mtime": 1766335000,
                "r2_bucket": "nixpilot-drives",
                "r2_prefix": "raw/comma4/00000056--de8ca1a696/20",
                "software": {
                    "git_commit": "0b1762b",
                    "git_branch": "main",
                    "version": "1.0.0",
                    "device_type": "mici",
                    "car_fingerprint": "SUBARU_ASCENT_2023",
                    "openpilot_longitudinal": False,
                    "params": {"EarlyE2ENavEnabled": "1"},
                },
                "location": {
                    "start_lat": 33.65,
                    "start_lon": -117.85,
                    "end_lat": 33.66,
                    "end_lon": -117.86,
                },
                "metrics": {
                    "duration_s": 60.0,
                    "distance_m": 1750.0,
                    "max_v_mph": 68.0,
                    "mean_v_mph": 65.0,
                    "high_speed_s": 58.0,
                    "min_steer_deg": -3.2,
                    "max_steer_deg": 4.1,
                    "lat_active_pct": 99.5,
                    "had_standstill": False,
                    "had_reverse": False,
                    "has_lane_change": False,
                    "turn_override_events": 0,
                    "turn_limit_alerts": 0,
                    "streets": ["I 405 North"],
                    "maneuvers": [],
                },
                "tags": ["freeway"],
            },
            "00000056--de8ca1a696--29": {
                "segment_id": "00000056--de8ca1a696--29",
                "route_id": "00000056--de8ca1a696",
                "segment": 29,
                "log_file": "rlog.zst",
                "files": ["qlog.zst", "rlog.zst", "qcamera.ts"],
                "mtime": 1766335540,
                "r2_bucket": "nixpilot-drives",
                "r2_prefix": "raw/comma4/00000056--de8ca1a696/29",
                "software": {
                    "git_commit": "0b1762b",
                    "git_branch": "main",
                    "version": "1.0.0",
                    "device_type": "mici",
                    "car_fingerprint": "SUBARU_ASCENT_2023",
                    "openpilot_longitudinal": False,
                    "params": {"EarlyE2ENavEnabled": "1", "EarlyE2EConfirmTurns": "1"},
                },
                "location": {
                    "start_lat": 33.6914,
                    "start_lon": -117.9192,
                    "end_lat": 33.6918,
                    "end_lon": -117.9175,
                },
                "metrics": {
                    "duration_s": 60.0,
                    "distance_m": 420.0,
                    "max_v_mph": 29.4,
                    "mean_v_mph": 14.2,
                    "high_speed_s": 0.0,
                    "min_steer_deg": -341.9,
                    "max_steer_deg": 39.2,
                    "lat_active_pct": 62.0,
                    "had_standstill": False,
                    "had_reverse": False,
                    "has_lane_change": False,
                    "turn_override_events": 1,
                    "turn_limit_alerts": 1,
                    "streets": ["Harbor Boulevard", "South Coast Drive"],
                    "maneuvers": [
                        {
                            "type": "turn",
                            "modifier": "right",
                            "street": "South Coast Drive",
                            "min_dist_m": 3.0,
                            "t_s": 28.0,
                        }
                    ],
                },
                "tags": [
                    "manual_override_in_turn",
                    "right_turn",
                    "tight_turn_eps_limit",
                    "urban_arterial",
                ],
            },
        },
    }


def test_classify_freeway_and_offramp() -> None:
    tags = classifier.classify_segment_metrics(
        {
            "max_v_mph": 66.2,
            "high_speed_s": 42.0,
            "min_steer_deg": -14.0,
            "max_steer_deg": 9.5,
            "streets": ["Exit 11 Harbor Boulevard", "I 405 North"],
            "maneuvers": [
                {
                    "type": "off ramp",
                    "modifier": "right",
                    "street": "Exit 11 Harbor Boulevard",
                    "min_dist_m": 15.0,
                    "t_s": 50.0,
                }
            ],
            "has_lane_change": True,
        }
    )
    assert "freeway" in tags
    assert "off_ramp" in tags
    assert "lane_change" in tags
    assert "right_turn" not in tags


def test_classify_parked_wheel_not_tagged_as_turn() -> None:
    tags = classifier.classify_segment_metrics(
        {
            "max_v_mph": 0.0,
            "high_speed_s": 0.0,
            "min_steer_deg": -95.0,
            "max_steer_deg": 0.0,
            "streets": [],
            "maneuvers": [],
        }
    )
    assert tags == ["parked"]


def test_duckdb_parquet_roundtrip_and_sql_cli(tmp_path: Path, capsys) -> None:
    pq_path = tmp_path / "segments.parquet"
    storage.write_parquet(_sample_catalog(), pq_path)
    assert pq_path.exists() and pq_path.stat().st_size > 1000

    reloaded = storage.read_parquet_catalog(pq_path)
    assert len(reloaded["segments"]) == 2
    assert (
        reloaded["segments"]["00000056--de8ca1a696--29"]["r2_prefix"]
        == "raw/comma4/00000056--de8ca1a696/29"
    )

    # CLI query with DuckDB WHERE clause
    rc = drive_index.main(
        [
            "query",
            "--index",
            str(pq_path),
            "--tag",
            "right_turn",
            "--where",
            "min_steer_deg < -200 AND turn_override_events >= 1",
            "--json",
        ]
    )
    assert rc == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1
    assert rows[0]["segment_id"] == "00000056--de8ca1a696--29"

    # Arbitrary DuckDB SQL aggregation
    rc = drive_index.main(
        [
            "sql",
            "--index",
            str(pq_path),
            "--json",
            "SELECT count(*) AS n, round(max(max_v_mph), 1) AS top_mph FROM segments",
        ]
    )
    assert rc == 0
    agg = json.loads(capsys.readouterr().out)
    assert agg[0]["n"] == 2
    assert agg[0]["top_mph"] == 68.0

    rc = drive_index.main(["stats", "--index", str(pq_path)])
    assert rc == 0
    txt = capsys.readouterr().out
    assert "2 segments across 1 routes" in txt
    assert "0b1762b" in txt


def test_r2_config_from_env(monkeypatch) -> None:
    monkeypatch.setenv("R2_BUCKET", "my-drives")
    monkeypatch.setenv("R2_ACCOUNT_ID", "abc123")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "sk")
    monkeypatch.delenv("R2_ENDPOINT_URL", raising=False)
    cfg = storage.R2Config.from_env()
    assert cfg.bucket == "my-drives"
    assert cfg.endpoint_url == "https://abc123.r2.cloudflarestorage.com"

    monkeypatch.delenv("R2_BUCKET")
    with pytest.raises(ValueError, match="R2_BUCKET"):
        storage.R2Config.from_env()


def test_drive_explorer_http_server(tmp_path: Path) -> None:
    pq_path = tmp_path / "segments.parquet"
    storage.write_parquet(_sample_catalog(), pq_path)
    index_html = (DRIVE_INDEX_DIR / "index.html").read_bytes()
    handler = drive_index.make_explorer_handler(
        index_path=pq_path,
        r2_store=None,
        media_dir=tmp_path,
        index_html=index_html,
    )
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
            assert r.status == 200
            assert "Drive Explorer" in r.read().decode("utf-8")

        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/meta", timeout=5
        ) as r:
            meta = json.loads(r.read().decode("utf-8"))
            assert meta["total_segments"] == 2
            assert meta["tag_counts"]["right_turn"] == 1

        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/query?tag=right_turn&min_steer=200", timeout=5
        ) as r:
            body = json.loads(r.read().decode("utf-8"))
            assert len(body["rows"]) == 1
            assert body["rows"][0]["segment_id"] == "00000056--de8ca1a696--29"
    finally:
        srv.shutdown()
        srv.server_close()
        handler.close_state()


def test_drive_explorer_security_and_reload(tmp_path: Path) -> None:
    """Regression tests: DuckDB external file access blocked, video path traversal blocked, POST /api/reload works."""
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    # Place a file outside media_dir that path traversal would attempt to read
    outside_dir = tmp_path / "secret"
    outside_dir.mkdir()
    (outside_dir / "qcamera.ts").write_bytes(b"SECRET_OUTSIDE_MEDIA")

    catalog = _sample_catalog()
    # Also include a malicious catalog segment_id attempting '../secret' traversal
    traversal_rec = dict(catalog["segments"]["00000056--de8ca1a696--20"])
    traversal_rec["segment_id"] = "../secret"
    catalog["segments"]["../secret"] = traversal_rec

    pq_path = tmp_path / "segments.parquet"
    storage.write_parquet(catalog, pq_path)
    index_html = (DRIVE_INDEX_DIR / "index.html").read_bytes()
    handler = drive_index.make_explorer_handler(
        index_path=pq_path,
        r2_store=None,
        media_dir=media_dir,
        index_html=index_html,
    )
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # 1. DuckDB external file access via /api/query?where=... must be blocked with HTTP 400
        for bad_where in (
            "read_text('/etc/passwd') IS NOT NULL",
            "1=1; SELECT 1",
        ):
            qs = urllib.parse.urlencode({"where": bad_where})
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/query?{qs}", timeout=5
                )
            assert exc_info.value.code == 400
            err_body = json.loads(exc_info.value.read().decode("utf-8"))
            assert err_body.get("error")

        # 2. /api/video/..%2F... must never escape media_dir (neither unknown IDs nor poisoned segment_id)
        for bad_video in (
            "..%2Fsecret",
            "..%2F..%2Fetc%2Fpasswd",
        ):
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/video/{bad_video}", timeout=5
                )
            assert exc_info.value.code == 404

        # 3. POST /api/reload safely reloads updated Parquet catalog without leaking old state
        clean_catalog = _sample_catalog()
        new_seg = dict(clean_catalog["segments"]["00000056--de8ca1a696--20"])
        new_seg["segment_id"] = "00000056--de8ca1a696--30"
        new_seg["segment"] = 30
        clean_catalog["segments"]["00000056--de8ca1a696--30"] = new_seg
        storage.write_parquet(clean_catalog, pq_path)

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/reload", data=b"", method="POST"
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            assert r.status == 200
            reloaded = json.loads(r.read().decode("utf-8"))
            assert reloaded["ok"] is True
            assert reloaded["meta"]["total_segments"] == 3

        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/meta", timeout=5
        ) as r:
            meta = json.loads(r.read().decode("utf-8"))
            assert meta["total_segments"] == 3
    finally:
        srv.shutdown()
        srv.server_close()
        handler.close_state()
