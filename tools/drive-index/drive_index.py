#!/usr/bin/env python3
"""nixpilot drive segment classifier, Cloudflare R2 + DuckDB Parquet catalog, and web explorer.

Subcommands:
  scan      Index local realdata/ segments into JSON and/or DuckDB Parquet.
  scan-ssh  Index segments directly on a comma device over SSH into JSON and/or Parquet.
  sync-r2   Upload raw segment logs/video + index/segments.parquet to Cloudflare R2 (S3 API).
  query     Search a JSON, Parquet, or R2 catalog by tag, street, steer angle, route, commit, or SQL.
  sql       Run arbitrary DuckDB SQL directly against local Parquet/JSON or R2 index/segments.parquet.
  stats     Show catalog breakdown by drive type, route, and software commit.
  serve     Launch the interactive Drive Explorer web frontend backed by DuckDB + local/R2 media.
"""

from __future__ import annotations

import argparse
import base64
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import webbrowser
from collections import Counter
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from classifier import summarize_segment_dir
from storage import (
    CORE_RAW_FILES,
    HEVC_RAW_FILES,
    R2Config,
    R2Store,
    open_catalog_duckdb,
    query_segments,
    read_parquet_catalog,
    run_raw_sql,
    write_parquet,
)


def _load_catalog(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": 1, "segments": {}}
    if path.suffix.lower() == ".parquet":
        return read_parquet_catalog(path)
    return json.loads(path.read_text(encoding="utf-8"))


def _save_catalog(
    path: Path, catalog: dict[str, Any], parquet_out: Path | None = None
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = dict(
        sorted(
            catalog.get("segments", {}).items(),
            key=lambda kv: (kv[1].get("route_id", ""), int(kv[1].get("segment", 0))),
        )
    )
    out = {"schema_version": 1, "segments": ordered}
    if path.suffix.lower() == ".parquet":
        write_parquet(out, path)
    else:
        path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    if parquet_out is not None and parquet_out != path:
        write_parquet(out, parquet_out)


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


def _scan_ssh_records(
    *,
    host: str,
    ssh_key: str | None,
    remote_dir: str,
    route: str | None,
    limit: int | None,
    prefer_rlog: bool,
    already: list[str],
) -> list[dict[str, Any]]:
    clf_b64 = base64.b64encode((HERE / "classifier.py").read_bytes()).decode("ascii")
    remote_script = f"""
import base64, json, sys, types
from pathlib import Path

mod = types.ModuleType("classifier")
exec(base64.b64decode("{clf_b64}").decode("utf-8"), mod.__dict__)

root = Path({remote_dir!r})
prefix = {route or ""!r}
already = set({already!r})
limit = {int(limit or 0)}
prefer_rlog = {bool(prefer_rlog)!r}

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
        rec["source"] = f"{host!r}:{{seg_dir}}"
        print(json.dumps(rec), flush=True)
"""
    ssh_cmd = ["ssh", "-o", "ConnectTimeout=10"]
    if ssh_key:
        ssh_cmd.extend(["-i", ssh_key])
    ssh_cmd.extend([host, "/run/current-system/sw/bin/nixpilot-python", "-"])

    proc = subprocess.run(
        ssh_cmd, input=remote_script, text=True, capture_output=True, check=False
    )
    if proc.returncode != 0:
        raise RuntimeError(f"SSH scan failed (rc={proc.returncode}):\n{proc.stderr}")

    records: list[dict[str, Any]] = []
    for line in proc.stdout.splitlines():
        s = line.strip()
        if s.startswith("{"):
            records.append(json.loads(s))
    return records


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

    pq = Path(args.parquet) if args.parquet else None
    _save_catalog(out_path, catalog, parquet_out=pq)
    print(
        f"Saved {out_path} ({len(catalog['segments'])} total, +{added} new, {skipped} cached)"
    )
    return 0


def cmd_scan_ssh(args: argparse.Namespace) -> int:
    out_path = Path(args.out)
    catalog = _load_catalog(out_path)
    already = [] if args.force else sorted(catalog["segments"].keys())
    records = _scan_ssh_records(
        host=args.host,
        ssh_key=args.ssh_key,
        remote_dir=args.remote_dir,
        route=args.route,
        limit=args.limit,
        prefer_rlog=args.prefer_rlog,
        already=already,
    )
    for rec in records:
        sid = rec["segment_id"]
        catalog["segments"][sid] = rec
        print(
            f"indexed {sid}: tags={','.join(rec['tags'])} "
            f"v_max={rec['metrics']['max_v_mph']}mph steer=[{rec['metrics']['min_steer_deg']:+.0f},{rec['metrics']['max_steer_deg']:+.0f}]",
            flush=True,
        )
    pq = Path(args.parquet) if args.parquet else None
    _save_catalog(out_path, catalog, parquet_out=pq)
    print(
        f"Saved {out_path} ({len(catalog['segments'])} total, +{len(records)} new from {args.host})"
    )
    return 0


def cmd_sync_r2(args: argparse.Namespace) -> int:
    cfg = R2Config.from_env(
        bucket=args.bucket,
        endpoint_url=args.endpoint_url,
        account_id=args.account_id,
        dongle_id=args.dongle_id,
    )
    store = R2Store(cfg)

    # Load existing R2 catalog if present
    catalog: dict[str, Any] = {"schema_version": 1, "segments": {}}
    existing_keys = store.list_keys()
    if "index/segments.parquet" in existing_keys:
        with tempfile.TemporaryDirectory() as td:
            tmp_pq = Path(td) / "segments.parquet"
            store.download_file("index/segments.parquet", tmp_pq)
            catalog = read_parquet_catalog(tmp_pq)
            print(
                f"Loaded existing R2 catalog ({len(catalog['segments'])} segments)",
                flush=True,
            )

    wanted_files = list(CORE_RAW_FILES) + (
        list(HEVC_RAW_FILES) if args.include_hevc else []
    )
    uploaded = 0

    if args.dir:
        segs = _discover_segment_dirs(Path(args.dir), args.route or "")
        if args.limit:
            segs = segs[-args.limit :]
        for seg_dir in segs:
            rec = catalog["segments"].get(seg_dir.name)
            if rec is None or args.force:
                rec = summarize_segment_dir(seg_dir, prefer_rlog=args.prefer_rlog)
                if rec is None:
                    continue
                rec["source"] = str(seg_dir)
            r2_prefix = f"raw/{cfg.dongle_id}/{rec['route_id']}/{rec['segment']}"
            rec["r2_bucket"] = cfg.bucket
            rec["r2_prefix"] = r2_prefix
            catalog["segments"][seg_dir.name] = rec

            for fname in wanted_files:
                fpath = seg_dir / fname
                key = f"{r2_prefix}/{fname}"
                if fpath.exists() and (args.force or key not in existing_keys):
                    store.upload_file(fpath, key)
                    existing_keys.add(key)
                    uploaded += 1
                    print(
                        f"uploaded {key} ({fpath.stat().st_size:,} bytes)", flush=True
                    )
    elif args.host:
        already = [] if args.force else sorted(catalog["segments"].keys())
        records = _scan_ssh_records(
            host=args.host,
            ssh_key=args.ssh_key,
            remote_dir=args.remote_dir,
            route=args.route,
            limit=args.limit,
            prefer_rlog=args.prefer_rlog,
            already=already,
        )
        for rec in records:
            r2_prefix = f"raw/{cfg.dongle_id}/{rec['route_id']}/{rec['segment']}"
            rec["r2_bucket"] = cfg.bucket
            rec["r2_prefix"] = r2_prefix
            catalog["segments"][rec["segment_id"]] = rec
            if args.index_only:
                continue
            with tempfile.TemporaryDirectory() as td:
                for fname in wanted_files:
                    if fname not in (rec.get("files") or []):
                        continue
                    key = f"{r2_prefix}/{fname}"
                    if not args.force and key in existing_keys:
                        continue
                    remote_file = f"{args.remote_dir}/{rec['segment_id']}/{fname}"
                    local_tmp = Path(td) / fname
                    scp_cmd = ["scp", "-q", "-o", "ConnectTimeout=10"]
                    if args.ssh_key:
                        scp_cmd.extend(["-i", args.ssh_key])
                    scp_cmd.extend([f"{args.host}:{remote_file}", str(local_tmp)])
                    rc = subprocess.run(scp_cmd, check=False).returncode
                    if rc == 0 and local_tmp.exists():
                        store.upload_file(local_tmp, key)
                        existing_keys.add(key)
                        uploaded += 1
                        print(
                            f"uploaded {key} ({local_tmp.stat().st_size:,} bytes)",
                            flush=True,
                        )
    else:
        raise SystemExit(
            "sync-r2 requires either --dir <local-realdata> or --host <comma@ip>"
        )

    with tempfile.TemporaryDirectory() as td:
        pq_path = Path(td) / "segments.parquet"
        js_path = Path(td) / "catalog.json"
        _save_catalog(js_path, catalog, parquet_out=pq_path)
        store.upload_file(pq_path, "index/segments.parquet")
        store.upload_file(js_path, "index/catalog.json")
        if args.out:
            _save_catalog(Path(args.out), catalog)

    print(
        f"R2 sync complete: r2://{cfg.bucket}/index/segments.parquet "
        f"({len(catalog['segments'])} segments indexed, {uploaded} raw files uploaded)",
        flush=True,
    )
    return 0


def _open_for_read(args: argparse.Namespace):
    store = None
    if getattr(args, "r2", False):
        cfg = R2Config.from_env(
            bucket=getattr(args, "bucket", None),
            endpoint_url=getattr(args, "endpoint_url", None),
            account_id=getattr(args, "account_id", None),
            dongle_id=getattr(args, "dongle_id", None),
        )
        store = R2Store(cfg)
    con, label = open_catalog_duckdb(
        index_path=getattr(args, "index", None),
        r2_store=store,
    )
    return con, label, store


def cmd_query(args: argparse.Namespace) -> int:
    con, _, _ = _open_for_read(args)
    try:
        rows = query_segments(
            con,
            tags=args.tag,
            street=args.street,
            route=args.route,
            commit=args.commit,
            min_steer=args.min_steer,
            min_speed=args.min_speed,
            where_sql=args.where,
            limit=args.limit,
        )
    finally:
        con.close()

    if args.json:
        print(json.dumps(rows, indent=2))
        return 0

    print(f"Matched {len(rows)} segments:")
    for r in rows:
        streets = ", ".join(r.get("streets") or [])[:44]
        gps = (
            f"{r['start_lat']:.4f},{r['start_lon']:.4f}"
            if r.get("start_lat") is not None
            else "no-gps"
        )
        print(
            f"  {r['segment_id']:26s}  sw={(r.get('git_commit') or '?')[:8]:8s}  "
            f"v={r['max_v_mph']:4.1f}mph  steer=[{r['min_steer_deg']:+6.1f},{r['max_steer_deg']:+6.1f}]  "
            f"gps={gps:17s}  tags={','.join(r.get('tags') or [])}  {streets}"
        )
    return 0


def cmd_sql(args: argparse.Namespace) -> int:
    con, _, _ = _open_for_read(args)
    try:
        cols, rows = run_raw_sql(con, args.query)
    finally:
        con.close()

    if args.json:
        print(
            json.dumps(
                [dict(zip(cols, r, strict=False)) for r in rows], indent=2, default=str
            )
        )
        return 0

    if not cols:
        return 0
    widths = [
        max(len(str(c)), *(len(str(r[i])) for r in rows)) if rows else len(str(c))
        for i, c in enumerate(cols)
    ]
    widths = [min(w, 48) for w in widths]
    fmt = "  ".join(f"{{:{w}}}" for w in widths)
    print(fmt.format(*[str(c)[: widths[i]] for i, c in enumerate(cols)]))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print(fmt.format(*[str(r[i])[: widths[i]] for i in range(len(cols))]))
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    con, label, _ = _open_for_read(args)
    try:
        rows = query_segments(con, limit=100000)
    finally:
        con.close()

    tag_counts: Counter[str] = Counter()
    commit_counts: Counter[str] = Counter()
    route_counts: Counter[str] = Counter()
    for r in rows:
        for t in r.get("tags") or []:
            tag_counts[t] += 1
        commit_counts[r.get("git_commit") or "unknown"] += 1
        route_counts[r.get("route_id") or "unknown"] += 1

    print(f"Catalog: {label} ({len(rows)} segments across {len(route_counts)} routes)")
    print("\nDrive-type tags:")
    for tag, cnt in tag_counts.most_common():
        print(f"  {tag:26s} {cnt:4d}")
    print("\nSoftware commits:")
    for c, cnt in commit_counts.most_common():
        print(f"  {c:26s} {cnt:4d}")
    print("\nRoutes:")
    for rt, cnt in route_counts.most_common():
        print(f"  {rt:26s} {cnt:4d} segs")
    return 0


def _remux_ts_to_mp4(ts_bytes: bytes) -> bytes | None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    proc = subprocess.run(
        [
            ffmpeg,
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-c",
            "copy",
            "-movflags",
            "frag_keyframe+empty_moov",
            "-f",
            "mp4",
            "pipe:1",
        ],
        input=ts_bytes,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        return None
    return proc.stdout


def make_explorer_handler(
    *,
    index_path: str | Path | None,
    r2_store: R2Store | None,
    media_dir: Path | None,
    index_html: bytes,
):
    import threading

    state_lock = threading.RLock()
    state: dict[str, Any] = {}

    def _load_state() -> None:
        con, label = open_catalog_duckdb(index_path=index_path, r2_store=r2_store)
        all_rows = query_segments(con, limit=100000)
        tag_counts: Counter[str] = Counter()
        by_id: dict[str, dict[str, Any]] = {}
        for r in all_rows:
            by_id[r["segment_id"]] = r
            for t in r.get("tags") or []:
                tag_counts[t] += 1
        with state_lock:
            old_con = state.get("con")
            state["con"] = con
            state["label"] = label
            state["by_id"] = by_id
            state["meta"] = {
                "source_label": label,
                "total_segments": len(all_rows),
                "tag_counts": dict(tag_counts),
                "can_stream_video": bool(media_dir is not None or r2_store is not None),
            }
            if old_con is not None:
                old_con.close()

    _load_state()

    class ExplorerHandler(BaseHTTPRequestHandler):
        @staticmethod
        def close_state() -> None:
            with state_lock:
                con = state.pop("con", None)
                if con is not None:
                    con.close()

        def _send_json(self, obj: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
            raw = json.dumps(obj, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            if self.path.split("?", 1)[0] == "/api/reload":
                _load_state()
                with state_lock:
                    meta = state["meta"]
                self._send_json({"ok": True, "meta": meta})
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path in ("/", "/index.html"):
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(index_html)))
                self.end_headers()
                self.wfile.write(index_html)
                return

            if path == "/api/meta":
                with state_lock:
                    meta = state["meta"]
                self._send_json(meta)
                return

            if path == "/api/query":
                qs = urllib.parse.parse_qs(parsed.query)
                t0 = time.perf_counter()
                try:
                    with state_lock:
                        con = state["con"]
                        rows = query_segments(
                            con,
                            tags=qs.get("tag"),
                            street=(qs.get("street") or [None])[0],
                            route=(qs.get("route") or [None])[0],
                            commit=(qs.get("commit") or [None])[0],
                            min_steer=float(qs["min_steer"][0])
                            if "min_steer" in qs
                            else None,
                            min_speed=float(qs["min_speed"][0])
                            if "min_speed" in qs
                            else None,
                            where_sql=(qs.get("where") or [None])[0],
                            limit=int(qs.get("limit", ["1000"])[0]),
                        )
                except Exception as exc:  # noqa: BLE001
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                    return
                ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self._send_json({"rows": rows, "query_ms": ms})
                return

            if path.startswith("/api/video/"):
                seg_id = urllib.parse.unquote(path[len("/api/video/") :])
                with state_lock:
                    rec = state["by_id"].get(seg_id)
                if not rec:
                    self.send_error(HTTPStatus.NOT_FOUND, "Unknown segment")
                    return
                ts_bytes: bytes | None = None
                if media_dir is not None:
                    media_root = media_dir.resolve()
                    local_ts = (media_root / seg_id / "qcamera.ts").resolve()
                    if local_ts.is_relative_to(media_root) and local_ts.exists():
                        ts_bytes = local_ts.read_bytes()
                if ts_bytes is None and r2_store is not None and rec.get("r2_prefix"):
                    try:
                        ts_bytes = r2_store.get_bytes(f"{rec['r2_prefix']}/qcamera.ts")
                    except Exception:  # noqa: BLE001
                        ts_bytes = None
                if ts_bytes is None:
                    self.send_error(HTTPStatus.NOT_FOUND, "qcamera.ts not available")
                    return
                mp4 = _remux_ts_to_mp4(ts_bytes)
                if mp4 is not None:
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(mp4)))
                    self.end_headers()
                    self.wfile.write(mp4)
                else:
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "video/mp2t")
                    self.send_header("Content-Length", str(len(ts_bytes)))
                    self.end_headers()
                    self.wfile.write(ts_bytes)
                return

            self.send_error(HTTPStatus.NOT_FOUND)

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    return ExplorerHandler


def cmd_serve(args: argparse.Namespace) -> int:
    store = None
    if args.r2:
        cfg = R2Config.from_env(
            bucket=args.bucket,
            endpoint_url=args.endpoint_url,
            account_id=args.account_id,
            dongle_id=args.dongle_id,
        )
        store = R2Store(cfg)

    index_html = (HERE / "index.html").read_bytes()
    handler = make_explorer_handler(
        index_path=args.index,
        r2_store=store,
        media_dir=Path(args.media_dir) if args.media_dir else None,
        index_html=index_html,
    )
    server = ThreadingHTTPServer((args.host, args.port), handler)
    port = server.server_address[1]
    url = f"http://{args.host}:{port}/"
    print(f"nixpilot Drive Explorer serving at {url}", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped Drive Explorer.", flush=True)
    finally:
        server.server_close()
        handler.close_state()
    return 0


def _add_r2_flags(sp: argparse.ArgumentParser) -> None:
    sp.add_argument(
        "--r2",
        action="store_true",
        help="Read catalog & media from Cloudflare R2 (via R2_* env vars).",
    )
    sp.add_argument("--bucket", help="Cloudflare R2 bucket name (default: $R2_BUCKET).")
    sp.add_argument(
        "--account-id", help="Cloudflare account ID (default: $R2_ACCOUNT_ID)."
    )
    sp.add_argument(
        "--endpoint-url", help="Custom S3/R2 endpoint URL (default: $R2_ENDPOINT_URL)."
    )
    sp.add_argument(
        "--dongle-id",
        help="Device/dongle ID prefix in R2 raw/ (default: $R2_DONGLE_ID or comma4).",
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="drive-index",
        description="Deterministic openpilot drive classifier, DuckDB Parquet + Cloudflare R2 catalog, and web explorer.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_scan = sub.add_parser(
        "scan", help="Scan local realdata/ segments into JSON and/or Parquet."
    )
    sp_scan.add_argument("--dir", required=True, help="Local realdata directory.")
    sp_scan.add_argument(
        "--out", required=True, help="Output catalog path (.parquet or .json)."
    )
    sp_scan.add_argument("--parquet", help="Optional additional Parquet export path.")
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
        "--host", required=True, help="SSH destination (e.g. comma@<device-ip>)."
    )
    sp_ssh.add_argument("--ssh-key", help="Optional SSH private key path.")
    sp_ssh.add_argument(
        "--remote-dir", default="/data/media/0/realdata", help="Remote realdata path."
    )
    sp_ssh.add_argument(
        "--out", required=True, help="Local output catalog path (.parquet or .json)."
    )
    sp_ssh.add_argument("--parquet", help="Optional additional Parquet export path.")
    sp_ssh.add_argument("--route", help="Optional route prefix filter.")
    sp_ssh.add_argument("--limit", type=int, help="Only scan last N segments.")
    sp_ssh.add_argument(
        "--prefer-rlog", action="store_true", help="Prefer rlog.zst over qlog.zst."
    )
    sp_ssh.add_argument(
        "--force", action="store_true", help="Re-scan already-indexed segments."
    )
    sp_ssh.set_defaults(func=cmd_scan_ssh)

    sp_sync = sub.add_parser(
        "sync-r2",
        help="Upload raw drive files + DuckDB Parquet catalog to Cloudflare R2.",
    )
    sp_sync.add_argument("--dir", help="Local realdata directory to sync.")
    sp_sync.add_argument(
        "--host", help="Remote comma SSH host (e.g. comma@<device-ip>)."
    )
    sp_sync.add_argument("--ssh-key", help="SSH private key path for --host.")
    sp_sync.add_argument(
        "--remote-dir", default="/data/media/0/realdata", help="Remote realdata path."
    )
    sp_sync.add_argument("--route", help="Optional route prefix filter.")
    sp_sync.add_argument("--limit", type=int, help="Only sync last N segments.")
    sp_sync.add_argument(
        "--include-hevc",
        action="store_true",
        help="Also upload fcamera.hevc & ecamera.hevc.",
    )
    sp_sync.add_argument(
        "--index-only",
        action="store_true",
        help="Only upload updated index/segments.parquet (skip raw blobs).",
    )
    sp_sync.add_argument(
        "--prefer-rlog",
        action="store_true",
        help="Prefer rlog.zst over qlog.zst when classifying.",
    )
    sp_sync.add_argument(
        "--force",
        action="store_true",
        help="Re-upload and re-classify existing entries.",
    )
    sp_sync.add_argument(
        "--out",
        help="Optional local mirror path for updated catalog (.parquet or .json).",
    )
    _add_r2_flags(sp_sync)
    sp_sync.set_defaults(func=cmd_sync_r2)

    sp_q = sub.add_parser(
        "query", help="Search a Parquet, JSON, or R2 drive catalog via DuckDB."
    )
    sp_q.add_argument(
        "--index", help="Local catalog path (.parquet or .json). Omit with --r2."
    )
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
    sp_q.add_argument("--min-speed", type=float, help="Minimum max_v_mph.")
    sp_q.add_argument("--where", help="Optional DuckDB SQL WHERE expression.")
    sp_q.add_argument("--limit", type=int, default=200)
    sp_q.add_argument(
        "--json", action="store_true", help="Output matching records as JSON."
    )
    _add_r2_flags(sp_q)
    sp_q.set_defaults(func=cmd_query)

    sp_sql = sub.add_parser(
        "sql", help="Run arbitrary DuckDB SQL against `segments` table."
    )
    sp_sql.add_argument("query", help="SQL query (table name: segments).")
    sp_sql.add_argument(
        "--index", help="Local catalog path (.parquet or .json). Omit with --r2."
    )
    sp_sql.add_argument(
        "--json", action="store_true", help="Output result rows as JSON."
    )
    _add_r2_flags(sp_sql)
    sp_sql.set_defaults(func=cmd_sql)

    sp_s = sub.add_parser("stats", help="Print summary statistics for a drive catalog.")
    sp_s.add_argument(
        "--index", help="Local catalog path (.parquet or .json). Omit with --r2."
    )
    _add_r2_flags(sp_s)
    sp_s.set_defaults(func=cmd_stats)

    sp_srv = sub.add_parser(
        "serve", help="Launch the interactive Drive Explorer web frontend."
    )
    sp_srv.add_argument(
        "--index", help="Local catalog path (.parquet or .json). Omit with --r2."
    )
    sp_srv.add_argument(
        "--media-dir", help="Optional local realdata/ dir for qcamera.ts streaming."
    )
    sp_srv.add_argument("--host", default="127.0.0.1")
    sp_srv.add_argument("--port", type=int, default=8091)
    sp_srv.add_argument(
        "--open", action="store_true", help="Open browser automatically."
    )
    _add_r2_flags(sp_srv)
    sp_srv.set_defaults(func=cmd_serve)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
