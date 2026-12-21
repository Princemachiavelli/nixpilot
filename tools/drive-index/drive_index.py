#!/usr/bin/env python3
"""nixpilot reusable drive segment classifier & catalog CLI (`nix run .#drive-index`).

Builds and queries an annotated repository of openpilot drive segments with:
  - deterministic drive-type tags (freeway, right_turn, left_turn, off_ramp, lane_change,
    stop_and_go, tight_turn_eps_limit, manual_override_in_turn, parking_or_uturn, ...)
  - GPS start/end coordinates, street names, and nav maneuvers
  - software git commit, branch, car fingerprint, and openpilot params snapshot

Subcommands:
  scan      Index local realdata/ segments into a JSON catalog (incremental).
  scan-ssh  Index segments directly on a comma device over SSH and merge locally.
  query     Search an existing catalog by tag, street, steering angle, route, or commit.
  stats     Show catalog breakdown by drive type, route, and software commit.
"""

from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from classifier import summarize_segment_dir


def _load_catalog(path: Path) -> dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"schema_version": 1, "segments": {}}


def _save_catalog(path: Path, catalog: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Sort segments cleanly by route_id, segment number
    ordered = dict(
        sorted(
            catalog.get("segments", {}).items(),
            key=lambda kv: (kv[1].get("route_id", ""), int(kv[1].get("segment", 0))),
        )
    )
    out = {"schema_version": 1, "segments": ordered}
    path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


def _discover_segment_dirs(root: Path, route_prefix: str = "") -> list[Path]:
    segs: list[Path] = []
    if not root.exists():
        return segs
    for p in root.iterdir():
        if not p.is_dir() or "--" not in p.name:
            continue
        if route_prefix and not p.name.startswith(route_prefix):
            continue
        segs.append(p)
    segs.sort(
        key=lambda p: (
            p.name.rsplit("--", 1)[0],
            int(p.name.rsplit("--", 1)[1])
            if p.name.rsplit("--", 1)[1].isdigit()
            else 0,
        )
    )
    return segs


def cmd_scan(args: argparse.Namespace) -> int:
    out_path = Path(args.out)
    catalog = _load_catalog(out_path)
    segs = _discover_segment_dirs(Path(args.dir), args.route or "")
    if args.limit:
        segs = segs[-args.limit :]

    added = 0
    skipped = 0
    for seg_dir in segs:
        if not args.force and seg_dir.name in catalog["segments"]:
            skipped += 1
            continue
        rec = summarize_segment_dir(seg_dir, prefer_rlog=args.prefer_rlog)
        if rec is None:
            continue
        rec["source"] = str(seg_dir)
        catalog["segments"][seg_dir.name] = rec
        added += 1
        print(
            f"indexed {seg_dir.name}: tags={','.join(rec['tags'])} "
            f"v_max={rec['metrics']['max_v_mph']}mph steer=[{rec['metrics']['min_steer_deg']:+.0f},{rec['metrics']['max_steer_deg']:+.0f}]",
            flush=True,
        )

    _save_catalog(out_path, catalog)
    print(
        f"Saved {out_path} ({len(catalog['segments'])} total, +{added} new, {skipped} cached)"
    )
    return 0


def cmd_scan_ssh(args: argparse.Namespace) -> int:
    out_path = Path(args.out)
    catalog = _load_catalog(out_path)
    already = [] if args.force else sorted(catalog["segments"].keys())

    # Stream classifier.py to remote device and run using nixpilot-python
    clf_b64 = base64.b64encode((HERE / "classifier.py").read_bytes()).decode("ascii")
    remote_script = f"""
import base64, json, sys, types
from pathlib import Path

mod = types.ModuleType("classifier")
exec(base64.b64decode("{clf_b64}").decode("utf-8"), mod.__dict__)

root = Path({args.remote_dir!r})
prefix = {args.route or ""!r}
already = set({already!r})
limit = {int(args.limit or 0)}
prefer_rlog = {bool(args.prefer_rlog)!r}

segs = []
for p in root.iterdir():
    if not p.is_dir() or "--" not in p.name:
        continue
    if prefix and not p.name.startswith(prefix):
        continue
    tail = p.name.rsplit("--", 1)[1]
    if tail.isdigit():
        segs.append((p.name.rsplit("--", 1)[0], int(tail), p))
segs.sort(key=lambda x: (x[0], x[1]))
if limit > 0:
    segs = segs[-limit:]

for _, _, seg_dir in segs:
    if seg_dir.name in already:
        continue
    try:
        rec = mod.summarize_segment_dir(seg_dir, prefer_rlog=prefer_rlog)
    except Exception as e:
        print(json.dumps({{"error": str(e), "segment_id": seg_dir.name}}), file=sys.stderr, flush=True)
        continue
    if rec is not None:
        rec["source"] = f"{args.host}:{{seg_dir}}"
        print(json.dumps(rec), flush=True)
"""

    ssh_cmd = ["ssh", "-o", "ConnectTimeout=10"]
    if args.ssh_key:
        ssh_cmd.extend(["-i", args.ssh_key])
    ssh_cmd.extend([args.host, "/run/current-system/sw/bin/nixpilot-python", "-"])

    proc = subprocess.run(
        ssh_cmd, input=remote_script, text=True, capture_output=True, check=False
    )
    if proc.returncode != 0:
        print(
            f"SSH scan failed (rc={proc.returncode}):\n{proc.stderr}", file=sys.stderr
        )
        return proc.returncode

    added = 0
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        rec = json.loads(line)
        sid = rec["segment_id"]
        catalog["segments"][sid] = rec
        added += 1
        print(
            f"indexed {sid}: tags={','.join(rec['tags'])} "
            f"v_max={rec['metrics']['max_v_mph']}mph steer=[{rec['metrics']['min_steer_deg']:+.0f},{rec['metrics']['max_steer_deg']:+.0f}]",
            flush=True,
        )

    _save_catalog(out_path, catalog)
    print(
        f"Saved {out_path} ({len(catalog['segments'])} total, +{added} new from {args.host})"
    )
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    catalog = _load_catalog(Path(args.index))
    matches: list[dict[str, Any]] = []
    for rec in catalog.get("segments", {}).values():
        if args.tag and not all(t in rec.get("tags", []) for t in args.tag):
            continue
        if args.route and not rec.get("route_id", "").startswith(args.route):
            continue
        if args.commit and not rec.get("software", {}).get("git_commit", "").startswith(
            args.commit
        ):
            continue
        if args.street:
            joined = " ".join(rec.get("metrics", {}).get("streets") or []).lower()
            if args.street.lower() not in joined:
                continue
        if args.min_steer is not None:
            m = rec.get("metrics", {})
            peak = max(
                abs(float(m.get("min_steer_deg", 0.0))),
                abs(float(m.get("max_steer_deg", 0.0))),
            )
            if peak < args.min_steer:
                continue
        matches.append(rec)

    if args.json:
        print(json.dumps(matches, indent=2))
        return 0

    print(f"Matched {len(matches)} segments:")
    for rec in matches:
        m = rec["metrics"]
        sw = rec["software"]
        loc = rec["location"]
        streets = ", ".join(m.get("streets") or [])[:44]
        gps = (
            f"{loc['start_lat']:.4f},{loc['start_lon']:.4f}"
            if loc.get("start_lat") is not None
            else "no-gps"
        )
        print(
            f"  {rec['segment_id']:26s}  sw={sw.get('git_commit') or '?':8s}  "
            f"v={m['max_v_mph']:4.1f}mph  steer=[{m['min_steer_deg']:+6.1f},{m['max_steer_deg']:+6.1f}]  "
            f"gps={gps:17s}  tags={','.join(rec['tags'])}  {streets}"
        )
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    catalog = _load_catalog(Path(args.index))
    segs = list(catalog.get("segments", {}).values())
    tag_counts: Counter[str] = Counter()
    commit_counts: Counter[str] = Counter()
    route_counts: Counter[str] = Counter()
    for rec in segs:
        for t in rec.get("tags", []):
            tag_counts[t] += 1
        commit_counts[rec.get("software", {}).get("git_commit") or "unknown"] += 1
        route_counts[rec.get("route_id") or "unknown"] += 1

    print(
        f"Catalog: {args.index} ({len(segs)} segments across {len(route_counts)} routes)"
    )
    print("\nDrive-type tags:")
    for tag, cnt in tag_counts.most_common():
        print(f"  {tag:26s} {cnt:4d}")
    print("\nSoftware commits:")
    for c, cnt in commit_counts.most_common():
        print(f"  {c:26s} {cnt:4d}")
    print("\nRoutes:")
    for r, cnt in route_counts.most_common():
        print(f"  {r:26s} {cnt:4d} segs")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="drive-index",
        description="Deterministic telemetry segment classifier & drive catalog for openpilot/nixpilot.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_scan = sub.add_parser(
        "scan", help="Scan local realdata/ segments into a JSON catalog."
    )
    sp_scan.add_argument("--dir", required=True, help="Local realdata directory.")
    sp_scan.add_argument("--out", required=True, help="Output catalog JSON path.")
    sp_scan.add_argument("--route", help="Optional route prefix filter.")
    sp_scan.add_argument("--limit", type=int, help="Only scan last N segments.")
    sp_scan.add_argument(
        "--prefer-rlog", action="store_true", help="Prefer rlog.zst over qlog.zst."
    )
    sp_scan.add_argument(
        "--force", action="store_true", help="Re-scan already-indexed segments."
    )
    sp_scan.set_defaults(func=cmd_scan)

    sp_ssh = sub.add_parser(
        "scan-ssh", help="Classify segments directly on a comma device over SSH."
    )
    sp_ssh.add_argument(
        "--host", required=True, help="SSH destination (e.g. comma@100.102.238.81)."
    )
    sp_ssh.add_argument("--ssh-key", help="Optional SSH private key path.")
    sp_ssh.add_argument(
        "--remote-dir", default="/data/media/0/realdata", help="Remote realdata path."
    )
    sp_ssh.add_argument("--out", required=True, help="Local output catalog JSON path.")
    sp_ssh.add_argument("--route", help="Optional route prefix filter.")
    sp_ssh.add_argument("--limit", type=int, help="Only scan last N segments.")
    sp_ssh.add_argument(
        "--prefer-rlog", action="store_true", help="Prefer rlog.zst over qlog.zst."
    )
    sp_ssh.add_argument(
        "--force", action="store_true", help="Re-scan already-indexed segments."
    )
    sp_ssh.set_defaults(func=cmd_scan_ssh)

    sp_q = sub.add_parser(
        "query",
        help="Search a drive catalog by tag, street, steer angle, route, or commit.",
    )
    sp_q.add_argument("--index", required=True, help="Catalog JSON path.")
    sp_q.add_argument(
        "--tag", action="append", help="Require drive-type tag (repeatable)."
    )
    sp_q.add_argument(
        "--street", help="Case-insensitive substring match on nav street names."
    )
    sp_q.add_argument("--route", help="Route ID prefix.")
    sp_q.add_argument("--commit", help="Software git commit prefix.")
    sp_q.add_argument(
        "--min-steer", type=float, help="Minimum peak |steeringAngleDeg|."
    )
    sp_q.add_argument(
        "--json", action="store_true", help="Output matching records as JSON."
    )
    sp_q.set_defaults(func=cmd_query)

    sp_s = sub.add_parser("stats", help="Print summary statistics for a drive catalog.")
    sp_s.add_argument("--index", required=True, help="Catalog JSON path.")
    sp_s.set_defaults(func=cmd_stats)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
