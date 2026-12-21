"""Host tests for tools/sim-viewer (data loaders, HIL log parsers, HTTP API, GIF renderers)."""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from PIL import Image

VIEWER_DIR = Path(
    os.environ.get(
        "NIXPILOT_SIM_VIEWER_DIR",
        Path(__file__).resolve().parents[2] / "tools" / "sim-viewer",
    )
)
if str(VIEWER_DIR) not in sys.path:
    sys.path.insert(0, str(VIEWER_DIR))

import data
import viewer


def _write_sample_trajectory(path: Path) -> Path:
    payload = {
        "name": "scenario_4_eps_cap_340",
        "title": "Scenario 4: Tight -340 deg Urban Right Turn",
        "subtitle": "0x124 capped at +/-198 deg, MADS pause & resume",
        "yaw_deg": -92.4,
        "max_abs_lkas_active": 198.0,
        "max_abs_wheel_deg": 340.0,
        "first_turn_dist_m": 14.0,
        "mads_pause_count": 1,
        "eps_fault": False,
        "eps_fault_reason": "",
        "saturated_frames": 85,
        "eps_cap_deg": 198.0,
        "eps_hard_stop_deg": 200.0,
        "eps_fault_deg": 223.0,
        "path": [
            {
                "t_s": round(i * 0.1, 2),
                "x_m": float(i) * 0.5,
                "y_m": -0.05 * (i**1.6),
                "yaw_deg": -4.0 * i,
                "v_mph": 12.0 if i < 12 else 10.0,
                "nav_dist_m": 14.0 - i * 0.8 if i < 15 else None,
                "desire": "turnRight" if i < 14 else "none",
                "plan_weight": 0.65 if i < 14 else 0.0,
                "desired_steer_deg": -240.0 if 4 <= i < 12 else -40.0,
                "output_steer_deg": -198.0 if 4 <= i < 12 else -40.0,
                "lkas_ang_deg": -198.0 if 4 <= i < 12 else (-40.0 if i < 12 else 0.0),
                "wheel_deg": -196.5
                if 4 <= i < 12
                else (-340.0 if 12 <= i < 16 else -25.0),
                "lkas_req": i < 12 or i >= 18,
                "mads_paused": 12 <= i < 18,
                "saturated": 4 <= i < 12,
                "driver_override": 12 <= i < 16,
                "left_blinker": False,
                "right_blinker": i < 16,
            }
            for i in range(22)
        ],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _write_sample_hil_logs(tmp_path: Path) -> tuple[Path, Path, Path]:
    vm_log = tmp_path / "console.log"
    vm_log.write_text(
        """\
NOTICE:  Booting Trusted Firmware
NOTICE:  BL1: v2.12(release):nixpilot
NOTICE:  BL2: Booting BL31
[    0.000000] Booting Linux on physical CPU 0x0000000000
[    0.000000] Linux version 7.3.7-mici (nixbld@localhost)
[    2.140000] EXT4-fs (vda): mounted filesystem
<<< NixOS Stage 2 >>>
Welcome to NixOS 27.05 (Axolotl)!
[  OK  ] Created slice openpilot app group.
[  OK  ] Started comma.service.
[   18.120000] nixpilot-vm: kernel 7.3.7-mici
[   18.130000] nixpilot-vm: systemd 258 (258.1)
[   18.140000] nixpilot-vm: cgroup cgroup2fs unified-dir no
[   18.150000] nixpilot-vm: pid1-cpus 0-1
[   18.160000] nixpilot-vm: version 27.05-mici
[   18.170000] nixpilot-vm: jobs-running 0
[   18.180000] nixpilot-vm: done
""",
        encoding="utf-8",
    )

    renode_log = tmp_path / "renode.log"
    renode_log.write_text(
        """\
Renode, version 1.15.3.0
Loading panda_h7.bin.signed at 0x08020000
USB/IP server ready on 127.0.0.1
""",
        encoding="utf-8",
    )

    panda_log = tmp_path / "test.log"
    panda_log.write_text(
        """\
ok   hardware type cuatro 10
ok   firmware version DEV-2ac5253d-ascent-2023
ok   firmware signature 
health {'voltage': 11990, 'current': 198, 'fault_status': 0, 'faults': 0}
ok   no permanent fault 0
ok   faults only from the emulation 0x0
ok   heartbeat disabled 
ok   CAN frames sent and received missing [], got [(256, b'\\x00', 128)]
can_health 0 {'bus_off': False, 'tx_error_cnt': 0, 'rx_error_cnt': 0}
ok   CAN 0 not bus-off 
can_health 1 {'bus_off': False, 'tx_error_cnt': 0, 'rx_error_cnt': 0}
ok   CAN 1 not bus-off 
can_health 2 {'bus_off': False, 'tx_error_cnt': 0, 'rx_error_cnt': 0}
ok   CAN 2 not bus-off 
""",
        encoding="utf-8",
    )
    return vm_log, panda_log, renode_log


def test_load_trajectory_and_phases(tmp_path: Path) -> None:
    jf = _write_sample_trajectory(tmp_path / "scenario_4_eps_cap_340.json")
    traj = data.load_trajectory(jf)
    assert traj["name"] == "scenario_4_eps_cap_340"
    assert len(traj["path"]) == 22
    phases = {p["phase_kind"] for p in traj["path"]}
    assert "clamp" in phases
    assert "override" in phases
    assert "turn" in phases

    loaded = data.load_sim_dir(tmp_path)
    assert len(loaded) == 1
    assert loaded[0]["name"] == "scenario_4_eps_cap_340"


def test_parse_hil_logs(tmp_path: Path) -> None:
    vm_log, panda_log, renode_log = _write_sample_hil_logs(tmp_path)
    vm = data.parse_vm_log(vm_log)
    assert vm["done"] is True
    assert vm["meta"]["kernel"] == "7.3.7-mici"
    assert vm["meta"]["pid1_cpus"] == "0-1"
    assert all(st["reached"] for st in vm["stages"])
    assert len(vm["events"]) >= 8

    panda = data.parse_panda_logs(panda_log, renode_log)
    assert panda["meta"]["all_ok"] is True
    assert panda["meta"]["checks_passed"] == 10
    assert panda["meta"]["voltage_mv"] == 11990
    assert panda["meta"]["fw_version"] == "DEV-2ac5253d-ascent-2023"
    assert all(panda["meta"]["buses"][b]["ok"] for b in (0, 1, 2))


def test_http_server_and_api(tmp_path: Path) -> None:
    _write_sample_trajectory(tmp_path / "scenario_4_eps_cap_340.json")
    vm_log, panda_log, renode_log = _write_sample_hil_logs(tmp_path)
    payload = viewer.build_api_payload(
        sim_dir=tmp_path,
        vm_log=vm_log,
        panda_log=panda_log,
        renode_log=renode_log,
    )
    index_html = (VIEWER_DIR / "index.html").read_bytes()
    srv = ThreadingHTTPServer(
        ("127.0.0.1", 0), viewer.make_handler(payload, index_html)
    )
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
            assert r.status == 200
            html = r.read().decode("utf-8")
            assert "nixpilot" in html
            assert "/api/data" in html

        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/data", timeout=5
        ) as r:
            assert r.status == 200
            body = json.loads(r.read().decode("utf-8"))
            assert len(body["scenarios"]) == 1
            assert body["vm"]["done"] is True
            assert body["panda"]["meta"]["all_ok"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_render_gifs_from_real_data(tmp_path: Path) -> None:
    jf = _write_sample_trajectory(tmp_path / "scenario_4_eps_cap_340.json")
    vm_log, panda_log, renode_log = _write_sample_hil_logs(tmp_path)

    turn_gif = tmp_path / "turn.gif"
    rc = viewer.main(["render-turn-gif", "--json", str(jf), "--out", str(turn_gif)])
    assert rc == 0
    assert turn_gif.exists() and turn_gif.stat().st_size > 10_000
    with Image.open(turn_gif) as im:
        assert im.size == (960, 540)
        assert getattr(im, "n_frames", 1) >= 20

    hil_gif = tmp_path / "hil.gif"
    rc = viewer.main(
        [
            "render-hil-gif",
            "--vm-log",
            str(vm_log),
            "--panda-log",
            str(panda_log),
            "--renode-log",
            str(renode_log),
            "--out",
            str(hil_gif),
        ]
    )
    assert rc == 0
    assert hil_gif.exists() and hil_gif.stat().st_size > 10_000
    with Image.open(hil_gif) as im:
        assert im.size == (960, 540)
        assert getattr(im, "n_frames", 1) >= 20
