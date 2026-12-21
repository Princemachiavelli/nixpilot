#!/usr/bin/env python3
"""nixpilot reusable telemetry & HIL verification viewer and GIF exporter.

Subcommands:
  serve            Start interactive local browser dashboard backed by real JSON & HIL logs.
  render-turn-gif  Render a 960x540 GIF directly from a real closed-loop trajectory JSON.
  render-hil-gif   Render a 960x540 GIF directly from real QEMU console.log + Renode test.log.
"""

from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from data import load_sim_dir, load_trajectory, parse_panda_logs, parse_vm_log
from render import render_hil_gif, render_turn_gif


def build_api_payload(
    sim_dir: str | Path | None = None,
    sim_json: str | Path | None = None,
    vm_log: str | Path | None = None,
    panda_log: str | Path | None = None,
    renode_log: str | Path | None = None,
) -> dict[str, Any]:
    """Assemble the real-data JSON payload served by /api/data."""
    scenarios: list[dict[str, Any]] = []
    if sim_dir:
        scenarios.extend(load_sim_dir(sim_dir))
    if sim_json:
        traj = load_trajectory(sim_json)
        if not any(s["source_path"] == traj["source_path"] for s in scenarios):
            scenarios.insert(0, traj)

    vm_data = parse_vm_log(vm_log) if vm_log else None
    panda_data = parse_panda_logs(panda_log, renode_log) if panda_log else None

    return {
        "scenarios": scenarios,
        "vm": vm_data,
        "panda": panda_data,
    }


def make_handler(payload: dict[str, Any], index_html: bytes):
    payload_bytes = json.dumps(payload, allow_nan=False).encode("utf-8")

    class ViewerHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(index_html)))
                self.end_headers()
                self.wfile.write(index_html)
            elif path == "/api/data":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(payload_bytes)))
                self.end_headers()
                self.wfile.write(payload_bytes)
            else:
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")

        def log_message(self, fmt: str, *args: Any) -> None:
            # Keep terminal output quiet unless debugging
            return

    return ViewerHandler


def cmd_serve(args: argparse.Namespace) -> int:
    payload = build_api_payload(
        sim_dir=args.sim_dir,
        sim_json=args.sim_json,
        vm_log=args.vm_log,
        panda_log=args.panda_log,
        renode_log=args.renode_log,
    )
    index_html = (HERE / "index.html").read_bytes()
    server = ThreadingHTTPServer(
        (args.host, args.port), make_handler(payload, index_html)
    )
    actual_port = server.server_address[1]
    url = f"http://{args.host}:{actual_port}/"
    print(
        f"nixpilot sim-viewer serving at {url} "
        f"(scenarios={len(payload['scenarios'])}, vm={'yes' if payload['vm'] else 'no'}, "
        f"panda={'yes' if payload['panda'] else 'no'})",
        flush=True,
    )
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped sim-viewer.", flush=True)
    finally:
        server.server_close()
    return 0


def cmd_render_turn_gif(args: argparse.Namespace) -> int:
    traj = load_trajectory(args.json)
    out = render_turn_gif(
        traj,
        args.out,
        width=args.width,
        height=args.height,
        fps=args.fps,
    )
    print(
        f"Rendered turn GIF: {out} ({out.stat().st_size:,} bytes) from {traj['source_path']} "
        f"({len(traj['path'])} real samples)",
        flush=True,
    )
    return 0


def cmd_render_hil_gif(args: argparse.Namespace) -> int:
    vm_data = parse_vm_log(args.vm_log)
    panda_data = parse_panda_logs(args.panda_log, args.renode_log)
    out = render_hil_gif(
        vm_data,
        panda_data,
        args.out,
        width=args.width,
        height=args.height,
        fps=args.fps,
    )
    print(
        f"Rendered HIL GIF: {out} ({out.stat().st_size:,} bytes) from {vm_data['source_path']} + {panda_data['source_path']}",
        flush=True,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sim-viewer",
        description="Interactive web viewer and deterministic GIF recorder for nixpilot closed-loop sim & HIL logs.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_serve = sub.add_parser(
        "serve", help="Serve the interactive HTML5 Canvas viewer over local HTTP."
    )
    sp_serve.add_argument(
        "--sim-dir",
        help="Directory of trajectory *.json dumps from NIXPILOT_PATH_DUMP_DIR.",
    )
    sp_serve.add_argument("--sim-json", help="Single trajectory *.json file to load.")
    sp_serve.add_argument(
        "--vm-log", help="Real QEMU aarch64 Device VM console.log path."
    )
    sp_serve.add_argument("--panda-log", help="Real Renode STM32H725 test.log path.")
    sp_serve.add_argument("--renode-log", help="Optional real Renode renode.log path.")
    sp_serve.add_argument(
        "--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)."
    )
    sp_serve.add_argument(
        "--port", type=int, default=8090, help="Bind port (default: 8090)."
    )
    sp_serve.add_argument(
        "--open", action="store_true", help="Open browser automatically."
    )
    sp_serve.set_defaults(func=cmd_serve)

    sp_turn = sub.add_parser(
        "render-turn-gif",
        help="Render a 960x540 GIF from a real closed-loop trajectory JSON.",
    )
    sp_turn.add_argument("--json", required=True, help="Input trajectory JSON path.")
    sp_turn.add_argument("--out", required=True, help="Output GIF path.")
    sp_turn.add_argument("--width", type=int, default=960)
    sp_turn.add_argument("--height", type=int, default=540)
    sp_turn.add_argument("--fps", type=int, default=16)
    sp_turn.set_defaults(func=cmd_render_turn_gif)

    sp_hil = sub.add_parser(
        "render-hil-gif",
        help="Render a 960x540 GIF from real QEMU + Renode sandbox logs.",
    )
    sp_hil.add_argument(
        "--vm-log", required=True, help="Input QEMU aarch64 console.log path."
    )
    sp_hil.add_argument(
        "--panda-log", required=True, help="Input Renode test.log path."
    )
    sp_hil.add_argument("--renode-log", help="Optional Renode renode.log path.")
    sp_hil.add_argument("--out", required=True, help="Output GIF path.")
    sp_hil.add_argument("--width", type=int, default=960)
    sp_hil.add_argument("--height", type=int, default=540)
    sp_hil.add_argument("--fps", type=int, default=10)
    sp_hil.set_defaults(func=cmd_render_hil_gif)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
