"""Host tests for tools/drive-index (deterministic segment classifier & query/stats CLI)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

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


def test_classify_tight_right_turn_and_override() -> None:
    tags = classifier.classify_segment_metrics(
        {
            "max_v_mph": 29.0,
            "high_speed_s": 0.0,
            "min_steer_deg": -226.4,
            "max_steer_deg": 39.2,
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
            "had_standstill": False,
            "turn_override_events": 1,
            "turn_limit_alerts": 1,
        }
    )
    assert "urban_arterial" in tags
    assert "right_turn" in tags
    assert "tight_turn_eps_limit" in tags
    assert "manual_override_in_turn" in tags
    assert "turn_exceeds_limit_alert" in tags


def test_classify_parking_reverse_and_stop_and_go() -> None:
    tags = classifier.classify_segment_metrics(
        {
            "max_v_mph": 12.0,
            "high_speed_s": 0.0,
            "min_steer_deg": -489.0,
            "max_steer_deg": 450.0,
            "had_standstill": True,
            "had_reverse": True,
            "streets": [],
            "maneuvers": [],
        }
    )
    assert "low_speed_residential" in tags
    assert "parking_or_uturn" in tags
    assert "stop_and_go" in tags
    assert "right_turn" in tags
    assert "left_turn" in tags


def test_catalog_query_and_stats_cli(tmp_path: Path, capsys) -> None:
    idx_path = tmp_path / "catalog.json"
    sample = {
        "schema_version": 1,
        "segments": {
            "00000056--de8ca1a696--20": {
                "segment_id": "00000056--de8ca1a696--20",
                "route_id": "00000056--de8ca1a696",
                "segment": 20,
                "software": {
                    "git_commit": "0b1762b",
                    "params": {"EarlyE2ENavEnabled": "1"},
                },
                "location": {"start_lat": 33.65, "start_lon": -117.85},
                "metrics": {
                    "max_v_mph": 68.0,
                    "min_steer_deg": -3.2,
                    "max_steer_deg": 4.1,
                    "streets": ["Exit 11 Harbor Boulevard"],
                },
                "tags": ["freeway"],
            },
            "00000056--de8ca1a696--29": {
                "segment_id": "00000056--de8ca1a696--29",
                "route_id": "00000056--de8ca1a696",
                "segment": 29,
                "software": {
                    "git_commit": "0b1762b",
                    "params": {"EarlyE2ENavEnabled": "1"},
                },
                "location": {"start_lat": 33.6914, "start_lon": -117.9192},
                "metrics": {
                    "max_v_mph": 29.4,
                    "min_steer_deg": -341.9,
                    "max_steer_deg": 39.2,
                    "streets": ["Harbor Boulevard", "South Coast Drive"],
                },
                "tags": ["right_turn", "tight_turn_eps_limit", "urban_arterial"],
            },
        },
    }
    idx_path.write_text(json.dumps(sample), encoding="utf-8")

    rc = drive_index.main(
        [
            "query",
            "--index",
            str(idx_path),
            "--tag",
            "right_turn",
            "--street",
            "South Coast",
            "--json",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out) == 1
    assert out[0]["segment_id"] == "00000056--de8ca1a696--29"

    rc = drive_index.main(["stats", "--index", str(idx_path)])
    assert rc == 0
    txt = capsys.readouterr().out
    assert "2 segments across 1 routes" in txt
    assert "0b1762b" in txt
