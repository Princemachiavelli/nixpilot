"""Host tests for tools/drive-analyze and health check scripts."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
import zstandard as zstd

ANALYZE_DIR = Path(
    os.environ.get(
        "NIXPILOT_DRIVE_ANALYZE_DIR",
        Path(__file__).resolve().parents[2] / "tools" / "drive-analyze",
    )
)
SCRIPTS_DIR = Path(
    os.environ.get(
        "NIXPILOT_SCRIPTS_DIR",
        Path(__file__).resolve().parents[2] / "scripts",
    )
)
if str(ANALYZE_DIR) not in sys.path:
    sys.path.insert(0, str(ANALYZE_DIR))

import analyze_drive


def _build_synthetic_rlog(
    out_path: Path,
    *,
    commit: str = "abc123456789",
    model_ms: float = 15.0,
    tx_blocked: int = 0,
    can_timeout: bool = False,
    camera_drop: bool = False,
) -> Path:
    """Create a genuine Cap'n Proto + Zstd openpilot rlog.zst using the repo's schema."""
    log_capnp = analyze_drive._load_log_capnp()
    chunks: list[bytes] = []

    def add_ev(ev) -> None:
        chunks.append(ev.to_bytes())

    t0_ns = 100_000_000_000

    # initData
    ev = log_capnp.Event.new_message(logMonoTime=t0_ns)
    id_msg = ev.init("initData")
    id_msg.gitCommit = commit
    id_msg.gitBranch = "main"
    id_msg.version = "1.0.0-test"
    id_msg.dirty = False
    id_msg.deviceType = "mici"
    params = id_msg.init("params")
    entries = params.init("entries", 1)
    entries[0].key = "EarlyE2ENavEnabled"
    entries[0].value = b"1"
    add_ev(ev)

    # carParams
    ev = log_capnp.Event.new_message(logMonoTime=t0_ns + 1_000_000)
    cp = ev.init("carParams")
    cp.carFingerprint = "SUBARU_ASCENT_2023"
    cp.openpilotLongitudinalControl = False
    cp.pcmCruise = True
    cp.steerRatio = 13.5
    add_ev(ev)

    # 2 seconds of synthetic multi-topic telemetry
    for i in range(20):
        ts = t0_ns + (i + 1) * 100_000_000  # 10 Hz steps

        # carState
        ev = log_capnp.Event.new_message(logMonoTime=ts)
        cs = ev.init("carState")
        cs.vEgo = 20.0 + i * 0.2
        cs.steeringAngleDeg = -5.0 + i * 1.5
        cs.canValid = not can_timeout
        cs.canTimeout = can_timeout and (i == 10)
        cs.cruiseState.available = True
        cs.cruiseState.enabled = i >= 2
        add_ev(ev)

        # carControl
        ev = log_capnp.Event.new_message(logMonoTime=ts + 1_000_000)
        cc = ev.init("carControl")
        cc.enabled = i >= 2
        cc.latActive = i >= 2
        cc.longActive = False
        cc.actuators.steeringAngleDeg = -4.5 + i * 1.4
        add_ev(ev)

        # wideRoadCameraState
        ev = log_capnp.Event.new_message(logMonoTime=ts + 2_000_000)
        cam = ev.init("wideRoadCameraState")
        cam.frameId = i + (2 if (camera_drop and i >= 10) else 0)
        add_ev(ev)

        # modelV2
        ev = log_capnp.Event.new_message(logMonoTime=ts + 3_000_000)
        m2 = ev.init("modelV2")
        m2.frameId = i
        m2.modelExecutionTime = (model_ms + (i % 3)) / 1000.0
        add_ev(ev)

        # deviceState
        ev = log_capnp.Event.new_message(logMonoTime=ts + 4_000_000)
        ds = ev.init("deviceState")
        ds.started = True
        ds.gpuUsagePercent = 42
        ds.memoryUsagePercent = 55
        ds.powerDrawW = 6.5
        ds.freeSpacePercent = 72.0
        ds.cpuTempC = [58.0, 61.5]
        add_ev(ev)

        # pandaStates
        ev = log_capnp.Event.new_message(logMonoTime=ts + 5_000_000)
        pss = ev.init("pandaStates", 1)
        pss[0].pandaType = "cuatro"
        pss[0].safetyModel = "subaru"
        pss[0].safetyParam = 0x10
        pss[0].controlsAllowed = i >= 2
        pss[0].safetyTxBlocked = tx_blocked if i >= 10 else 0
        pss[0].voltage = 14200
        add_ev(ev)

        # selfdriveState
        ev = log_capnp.Event.new_message(logMonoTime=ts + 6_000_000)
        ss = ev.init("selfdriveState")
        ss.state = "enabled" if i >= 2 else "disabled"
        if i == 12:
            ss.alertText1 = "Take Control"
            ss.alertText2 = "Turn Exceeds Limit"
        add_ev(ev)

        # raw can frames (bus 0 & bus 2)
        ev = log_capnp.Event.new_message(logMonoTime=ts + 7_000_000)
        can_list = ev.init("can", 2)
        can_list[0].address = 0x124
        can_list[0].src = 2
        can_list[0].dat = bytes([i, 0x10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])
        can_list[1].address = 0x119
        can_list[1].src = 0
        can_list[1].dat = bytes([0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, i])
        add_ev(ev)

    raw = b"".join(chunks)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cctx = zstd.ZstdCompressor(level=3)
    out_path.write_bytes(cctx.compress(raw))
    return out_path


def test_summary_events_topics_timeseries_can(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seg_dir = tmp_path / "00000078--deadbeef--0"
    _build_synthetic_rlog(
        seg_dir / "rlog.zst",
        model_ms=16.0,
        tx_blocked=2,
        can_timeout=True,
        camera_drop=True,
    )

    # summary --json
    rc = analyze_drive.main(["summary", str(seg_dir), "--json"])
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["software"]["git_commit"] == "abc123456789"
    assert summary["software"]["params"]["EarlyE2ENavEnabled"] == "1"
    assert summary["car"]["car_fingerprint"] == "SUBARU_ASCENT_2023"
    assert summary["timing"]["cameras"]["wideRoadCameraState"]["drops"] == 2
    assert summary["timing"]["modelV2"]["exec_ms"]["min"] == pytest.approx(
        16.0, abs=0.1
    )
    assert summary["panda"]["tx_blocked_max"] == 2
    assert summary["driving"]["can_timeout_ticks"] == 1
    assert any("camera drops" in a for a in summary["anomalies"])
    assert any("safetyTxBlocked" in a for a in summary["anomalies"])
    assert any("canTimeout" in a for a in summary["anomalies"])

    # events --json
    rc = analyze_drive.main(["events", str(seg_dir), "--json"])
    assert rc == 0
    events = json.loads(capsys.readouterr().out)
    kinds = {e["kind"] for e in events}
    assert {"state", "alert", "can_timeout", "panda_tx_blocked"}.issubset(kinds)

    # topics --json
    rc = analyze_drive.main(["topics", str(seg_dir), "--json"])
    assert rc == 0
    topics = json.loads(capsys.readouterr().out)
    assert topics["carState"]["count"] == 20
    assert topics["modelV2"]["count"] == 20

    # timeseries --format jsonl
    rc = analyze_drive.main(
        [
            "timeseries",
            str(seg_dir),
            "--fields",
            "carState.vEgo,carControl.actuators.steeringAngleDeg",
            "--step",
            "0.2",
            "--format",
            "jsonl",
        ]
    )
    assert rc == 0
    rows = [json.loads(ln) for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    assert len(rows) >= 5
    assert "carState.vEgo" in rows[0]
    assert "carControl.actuators.steeringAngleDeg" in rows[0]

    # can --addr 0x124 --dump 3 --json
    rc = analyze_drive.main(
        ["can", str(seg_dir), "--addr", "0x124", "--bus", "2", "--dump", "3", "--json"]
    )
    assert rc == 0
    can_res = json.loads(capsys.readouterr().out)
    assert len(can_res["messages"]) == 1
    assert can_res["messages"][0]["addr"] == "0x124"
    assert can_res["messages"][0]["count"] == 20
    assert len(can_res["samples"]) == 3


def test_compare_two_routes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    seg_a = tmp_path / "routeA--0"
    seg_b = tmp_path / "routeB--0"
    _build_synthetic_rlog(seg_a / "rlog.zst", commit="11111111", model_ms=22.0)
    _build_synthetic_rlog(seg_b / "rlog.zst", commit="22222222", model_ms=14.0)

    rc = analyze_drive.main(["compare", str(seg_a), str(seg_b), "--json"])
    assert rc == 0
    cmp_out = json.loads(capsys.readouterr().out)
    assert cmp_out["baseline_commit"] == "11111111"
    assert cmp_out["candidate_commit"] == "22222222"
    by_metric = {m["metric"]: m for m in cmp_out["metrics"]}
    assert by_metric["modelV2 avg ms"]["delta"] == pytest.approx(-8.0, abs=0.1)


def test_pull_copies_files_and_leaves_no_partial_file(tmp_path: Path) -> None:
    remote = tmp_path / "realdata"
    seg = remote / "000000a1--abc--9"
    seg.mkdir(parents=True)
    (seg / "rlog.zst").write_bytes(b"r" * 700_000)
    # the "device" is a local shell; the segment has no qlog.zst
    with mock.patch.object(
        analyze_drive, "_ssh_base_cmd", return_value=["bash", "-c", 'eval "$0"']
    ):
        assert analyze_drive._pull_file(
            "h", None, str(seg / "rlog.zst"), tmp_path / "rlog.zst"
        )
        assert not analyze_drive._pull_file(
            "h", None, str(seg / "qlog.zst"), tmp_path / "qlog.zst"
        )
    assert (tmp_path / "rlog.zst").read_bytes() == b"r" * 700_000
    assert not (tmp_path / "qlog.zst").exists()
    assert not list(tmp_path.glob("*.part"))


def test_health_and_wrapper_scripts_syntax_and_help() -> None:
    for name in ("device-health-check", "system-health-check", "analyze-drive"):
        script = SCRIPTS_DIR / name
        assert script.is_file(), f"missing script: {script}"
        res = subprocess.run(
            ["bash", "-n", str(script)], check=False, capture_output=True, text=True
        )
        assert res.returncode == 0, f"bash -n failed for {name}: {res.stderr}"

    for name in ("device-health-check", "system-health-check"):
        res = subprocess.run(
            ["bash", str(SCRIPTS_DIR / name), "--help"],
            check=False,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, f"--help failed for {name}: {res.stderr}"
        assert "Usage:" in res.stdout
