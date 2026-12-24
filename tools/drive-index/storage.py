"""DuckDB Parquet catalog + Cloudflare R2 (S3 API) storage backend for drive-index.

Uses the native `duckdb` CLI (or Python `duckdb` if installed) for ZSTD Apache Parquet
read/write and full DuckDB SQL queries, and `boto3` for S3-compatible Cloudflare R2
uploads/downloads.

Stores immutable raw openpilot segment files using comma's native path convention:
    raw/<dongle_id>/<route_id>/<seg>/<filename>
and keeps a fast, queryable DuckDB/Parquet metadata index alongside them:
    index/segments.parquet
    index/catalog.json
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CORE_RAW_FILES = ("qlog.zst", "rlog.zst", "qcamera.ts")
HEVC_RAW_FILES = ("fcamera.hevc", "ecamera.hevc")

CONTENT_TYPES = {
    ".zst": "application/zstd",
    ".ts": "video/mp2t",
    ".hevc": "video/hevc",
    ".mp4": "video/mp4",
    ".json": "application/json",
    ".parquet": "application/vnd.apache.parquet",
}


@dataclass
class R2Config:
    bucket: str
    endpoint_url: str
    access_key_id: str
    secret_access_key: str
    dongle_id: str = "default"

    @classmethod
    def from_env(
        cls,
        bucket: str | None = None,
        endpoint_url: str | None = None,
        account_id: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        dongle_id: str | None = None,
    ) -> R2Config:
        bkt = bucket or os.environ.get("R2_BUCKET", "").strip()
        acc = account_id or os.environ.get("R2_ACCOUNT_ID", "").strip()
        ep = endpoint_url or os.environ.get("R2_ENDPOINT_URL", "").strip()
        if not ep and acc:
            ep = f"https://{acc}.r2.cloudflarestorage.com"
        ak = access_key_id or os.environ.get("R2_ACCESS_KEY_ID", "").strip()
        sk = secret_access_key or os.environ.get("R2_SECRET_ACCESS_KEY", "").strip()
        did = dongle_id or os.environ.get("R2_DONGLE_ID", "comma4").strip() or "comma4"
        missing = [
            name
            for name, val in (
                ("R2_BUCKET", bkt),
                ("R2_ENDPOINT_URL or R2_ACCOUNT_ID", ep),
                ("R2_ACCESS_KEY_ID", ak),
                ("R2_SECRET_ACCESS_KEY", sk),
            )
            if not val
        ]
        if missing:
            raise ValueError(
                f"Missing required Cloudflare R2 config: {', '.join(missing)}"
            )
        return cls(
            bucket=bkt,
            endpoint_url=ep,
            access_key_id=ak,
            secret_access_key=sk,
            dongle_id=did,
        )


class R2Store:
    """Thin S3-compatible Cloudflare R2 client via boto3."""

    def __init__(self, cfg: R2Config) -> None:
        import boto3
        from botocore.config import Config as BotoConfig

        self.cfg = cfg
        self.client = boto3.client(
            "s3",
            endpoint_url=cfg.endpoint_url,
            aws_access_key_id=cfg.access_key_id,
            aws_secret_access_key=cfg.secret_access_key,
            region_name="auto",
            config=BotoConfig(signature_version="s3v4", retries={"max_attempts": 4}),
        )

    def list_keys(self, prefix: str = "") -> set[str]:
        keys: set[str] = set()
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.cfg.bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                keys.add(obj["Key"])
        return keys

    def upload_file(self, local_path: Path, key: str) -> None:
        ct = CONTENT_TYPES.get(local_path.suffix.lower(), "application/octet-stream")
        self.client.upload_file(
            str(local_path),
            self.cfg.bucket,
            key,
            ExtraArgs={"ContentType": ct},
        )

    def download_file(self, key: str, local_path: Path) -> None:
        local_path.parent.mkdir(parents=True, exist_ok=True)
        self.client.download_file(self.cfg.bucket, key, str(local_path))

    def get_bytes(self, key: str) -> bytes:
        resp = self.client.get_object(Bucket=self.cfg.bucket, Key=key)
        return resp["Body"].read()

    def presigned_url(self, key: str, expires_s: int = 3600) -> str:
        return self.client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.cfg.bucket, "Key": key},
            ExpiresIn=expires_s,
        )


def segment_record_to_row(rec: dict[str, Any]) -> dict[str, Any]:
    """Flatten a classifier segment record into a typed DuckDB/Parquet row."""
    m = rec.get("metrics") or {}
    sw = rec.get("software") or {}
    loc = rec.get("location") or {}
    min_s = float(m.get("min_steer_deg", 0.0))
    max_s = float(m.get("max_steer_deg", 0.0))
    return {
        "segment_id": str(rec.get("segment_id", "")),
        "route_id": str(rec.get("route_id", "")),
        "segment": int(rec.get("segment", 0)),
        "mtime": int(rec.get("mtime", 0)),
        "log_file": str(rec.get("log_file", "")),
        "source": str(rec.get("source", "")),
        "r2_bucket": str(rec.get("r2_bucket", "")),
        "r2_prefix": str(rec.get("r2_prefix", "")),
        "tags": [str(t) for t in (rec.get("tags") or [])],
        "streets": [str(s) for s in (m.get("streets") or [])],
        "files": [str(f) for f in (rec.get("files") or [])],
        "duration_s": float(m.get("duration_s", 0.0)),
        "distance_m": float(m.get("distance_m", 0.0)),
        "max_v_mph": float(m.get("max_v_mph", 0.0)),
        "mean_v_mph": float(m.get("mean_v_mph", 0.0)),
        "high_speed_s": float(m.get("high_speed_s", 0.0)),
        "min_steer_deg": min_s,
        "max_steer_deg": max_s,
        "peak_abs_steer_deg": round(max(abs(min_s), abs(max_s)), 1),
        "lat_active_pct": float(m.get("lat_active_pct", 0.0)),
        "had_standstill": bool(m.get("had_standstill", False)),
        "had_reverse": bool(m.get("had_reverse", False)),
        "has_lane_change": bool(m.get("has_lane_change", False)),
        "turn_override_events": int(m.get("turn_override_events", 0)),
        "turn_limit_alerts": int(m.get("turn_limit_alerts", 0)),
        "start_lat": loc.get("start_lat"),
        "start_lon": loc.get("start_lon"),
        "end_lat": loc.get("end_lat"),
        "end_lon": loc.get("end_lon"),
        "git_commit": str(sw.get("git_commit", "")),
        "git_branch": str(sw.get("git_branch", "")),
        "version": str(sw.get("version", "")),
        "device_type": str(sw.get("device_type", "")),
        "car_fingerprint": str(sw.get("car_fingerprint", "")),
        "openpilot_longitudinal": bool(sw.get("openpilot_longitudinal") or False),
        "params_json": json.dumps(sw.get("params") or {}, sort_keys=True),
        "maneuvers_json": json.dumps(m.get("maneuvers") or []),
    }


def row_to_segment_record(row: dict[str, Any]) -> dict[str, Any]:
    """Rehydrate a DuckDB/Parquet row back into the nested segment record structure."""
    params = json.loads(row.get("params_json") or "{}")
    maneuvers = json.loads(row.get("maneuvers_json") or "[]")
    return {
        "segment_id": row["segment_id"],
        "route_id": row["route_id"],
        "segment": int(row["segment"]),
        "mtime": int(row.get("mtime") or 0),
        "log_file": row.get("log_file") or "",
        "source": row.get("source") or "",
        "r2_bucket": row.get("r2_bucket") or "",
        "r2_prefix": row.get("r2_prefix") or "",
        "files": list(row.get("files") or []),
        "tags": list(row.get("tags") or []),
        "software": {
            "git_commit": row.get("git_commit") or "",
            "git_branch": row.get("git_branch") or "",
            "version": row.get("version") or "",
            "device_type": row.get("device_type") or "",
            "car_fingerprint": row.get("car_fingerprint") or "",
            "openpilot_longitudinal": bool(row.get("openpilot_longitudinal")),
            "params": params,
        },
        "location": {
            "start_lat": row.get("start_lat"),
            "start_lon": row.get("start_lon"),
            "end_lat": row.get("end_lat"),
            "end_lon": row.get("end_lon"),
        },
        "metrics": {
            "duration_s": float(row.get("duration_s") or 0.0),
            "distance_m": float(row.get("distance_m") or 0.0),
            "max_v_mph": float(row.get("max_v_mph") or 0.0),
            "mean_v_mph": float(row.get("mean_v_mph") or 0.0),
            "high_speed_s": float(row.get("high_speed_s") or 0.0),
            "min_steer_deg": float(row.get("min_steer_deg") or 0.0),
            "max_steer_deg": float(row.get("max_steer_deg") or 0.0),
            "lat_active_pct": float(row.get("lat_active_pct") or 0.0),
            "had_standstill": bool(row.get("had_standstill")),
            "had_reverse": bool(row.get("had_reverse")),
            "has_lane_change": bool(row.get("has_lane_change")),
            "turn_override_events": int(row.get("turn_override_events") or 0),
            "turn_limit_alerts": int(row.get("turn_limit_alerts") or 0),
            "streets": list(row.get("streets") or []),
            "maneuvers": maneuvers,
        },
    }


SCHEMA_COLUMNS_SQL = """{
    segment_id: 'VARCHAR',
    route_id: 'VARCHAR',
    segment: 'INTEGER',
    mtime: 'BIGINT',
    log_file: 'VARCHAR',
    source: 'VARCHAR',
    r2_bucket: 'VARCHAR',
    r2_prefix: 'VARCHAR',
    tags: 'VARCHAR[]',
    streets: 'VARCHAR[]',
    files: 'VARCHAR[]',
    duration_s: 'DOUBLE',
    distance_m: 'DOUBLE',
    max_v_mph: 'DOUBLE',
    mean_v_mph: 'DOUBLE',
    high_speed_s: 'DOUBLE',
    min_steer_deg: 'DOUBLE',
    max_steer_deg: 'DOUBLE',
    peak_abs_steer_deg: 'DOUBLE',
    lat_active_pct: 'DOUBLE',
    had_standstill: 'BOOLEAN',
    had_reverse: 'BOOLEAN',
    has_lane_change: 'BOOLEAN',
    turn_override_events: 'INTEGER',
    turn_limit_alerts: 'INTEGER',
    start_lat: 'DOUBLE',
    start_lon: 'DOUBLE',
    end_lat: 'DOUBLE',
    end_lon: 'DOUBLE',
    git_commit: 'VARCHAR',
    git_branch: 'VARCHAR',
    version: 'VARCHAR',
    device_type: 'VARCHAR',
    car_fingerprint: 'VARCHAR',
    openpilot_longitudinal: 'BOOLEAN',
    params_json: 'VARCHAR',
    maneuvers_json: 'VARCHAR'
}"""

EMPTY_TABLE_DDL = """
CREATE TABLE segments (
    segment_id VARCHAR, route_id VARCHAR, segment INTEGER, mtime BIGINT,
    log_file VARCHAR, source VARCHAR, r2_bucket VARCHAR, r2_prefix VARCHAR,
    tags VARCHAR[], streets VARCHAR[], files VARCHAR[],
    duration_s DOUBLE, distance_m DOUBLE, max_v_mph DOUBLE, mean_v_mph DOUBLE,
    high_speed_s DOUBLE, min_steer_deg DOUBLE, max_steer_deg DOUBLE,
    peak_abs_steer_deg DOUBLE, lat_active_pct DOUBLE,
    had_standstill BOOLEAN, had_reverse BOOLEAN, has_lane_change BOOLEAN,
    turn_override_events INTEGER, turn_limit_alerts INTEGER,
    start_lat DOUBLE, start_lon DOUBLE, end_lat DOUBLE, end_lon DOUBLE,
    git_commit VARCHAR, git_branch VARCHAR, version VARCHAR, device_type VARCHAR,
    car_fingerprint VARCHAR, openpilot_longitudinal BOOLEAN,
    params_json VARCHAR, maneuvers_json VARCHAR
);
"""


def _duckdb_bin() -> str:
    exe = os.environ.get("NIXPILOT_DUCKDB_BIN") or shutil.which("duckdb")
    if not exe:
        raise RuntimeError("`duckdb` binary not found in PATH")
    return exe


def _sql_str(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _run_duckdb_json(sql: str) -> list[dict[str, Any]]:
    proc = subprocess.run(
        [_duckdb_bin(), "-json", ":memory:"],
        input=sql,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            proc.stderr.strip() or f"duckdb exited with {proc.returncode}"
        )
    out = proc.stdout.strip()
    if not out:
        return []
    return json.loads(out)


def write_parquet(catalog: dict[str, Any], parquet_path: str | Path) -> Path:
    """Write the drive catalog to a ZSTD-compressed Apache Parquet file via DuckDB."""
    out = Path(parquet_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    segs = list((catalog.get("segments") or {}).values())
    with tempfile.TemporaryDirectory() as td:
        if not segs:
            sql = (
                EMPTY_TABLE_DDL
                + f"COPY segments TO {_sql_str(str(out))} (FORMAT PARQUET, COMPRESSION ZSTD);"
            )
        else:
            ndjson = Path(td) / "rows.ndjson"
            lines = [json.dumps(segment_record_to_row(rec)) for rec in segs]
            ndjson.write_text("\n".join(lines) + "\n", encoding="utf-8")
            sql = (
                f"CREATE TABLE segments AS SELECT * FROM read_json({_sql_str(str(ndjson))}, "
                f"format='newline_delimited', columns={SCHEMA_COLUMNS_SQL});\n"
                f"COPY (SELECT * FROM segments ORDER BY route_id, segment) "
                f"TO {_sql_str(str(out))} (FORMAT PARQUET, COMPRESSION ZSTD);"
            )
        proc = subprocess.run(
            [_duckdb_bin(), ":memory:"],
            input=sql,
            text=True,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "duckdb COPY TO PARQUET failed")
    return out


def read_parquet_catalog(parquet_path: str | Path) -> dict[str, Any]:
    """Read a Parquet catalog back into the canonical dict structure via DuckDB."""
    rows = _run_duckdb_json(
        f"SELECT * FROM read_parquet({_sql_str(str(parquet_path))}) ORDER BY route_id, segment;"
    )
    segments: dict[str, Any] = {}
    for row in rows:
        rec = row_to_segment_record(row)
        segments[rec["segment_id"]] = rec
    return {"schema_version": 1, "segments": segments}


class DuckDBCatalog:
    """Handle holding a materialized local Parquet file for fast DuckDB queries."""

    def __init__(
        self,
        parquet_path: Path,
        label: str,
        tempdir: tempfile.TemporaryDirectory[str] | None = None,
    ) -> None:
        self.parquet_path = parquet_path
        self.label = label
        self._tempdir = tempdir

    def _preamble(self) -> str:
        # Materialize the Parquet file into an in-memory table and disable external access
        # before executing user-supplied WHERE/SQL expressions so DuckDB cannot invoke
        # read_text(), read_blob(), glob(), getenv(), or network/filesystem functions.
        return (
            f"CREATE TABLE segments AS SELECT * FROM read_parquet({_sql_str(str(self.parquet_path))});\n"
            f"SET enable_external_access = false;\n"
        )

    def query(
        self,
        *,
        tags: list[str] | None = None,
        street: str | None = None,
        route: str | None = None,
        commit: str | None = None,
        min_steer: float | None = None,
        min_speed: float | None = None,
        where_sql: str | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        for t in tags or []:
            clauses.append(f"list_contains(tags, {_sql_str(t)})")
        if street:
            clauses.append(
                f"lower(array_to_string(streets, ' ')) LIKE {_sql_str('%' + street.lower() + '%')}"
            )
        if route:
            clauses.append(f"route_id LIKE {_sql_str(route + '%')}")
        if commit:
            clauses.append(f"git_commit LIKE {_sql_str(commit + '%')}")
        if min_steer is not None:
            clauses.append(f"peak_abs_steer_deg >= {float(min_steer)}")
        if min_speed is not None:
            clauses.append(f"max_v_mph >= {float(min_speed)}")
        if where_sql and where_sql.strip():
            if ";" in where_sql:
                raise ValueError("Semicolons are not allowed in WHERE clause")
            clauses.append(f"({where_sql.strip()})")

        where_part = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            self._preamble()
            + f"SELECT * FROM segments {where_part} ORDER BY route_id DESC, segment ASC LIMIT {int(limit)};"
        )
        return _run_duckdb_json(sql)

    def raw_sql(self, sql: str) -> list[dict[str, Any]]:
        return _run_duckdb_json(self._preamble() + sql.rstrip(";") + ";")

    def close(self) -> None:
        if self._tempdir is not None:
            self._tempdir.cleanup()
            self._tempdir = None


def open_catalog_duckdb(
    index_path: str | Path | None = None,
    r2_store: R2Store | None = None,
    r2_index_key: str = "index/segments.parquet",
) -> tuple[DuckDBCatalog, str]:
    """Open a DuckDBCatalog backed by a local Parquet, JSON, or R2 Parquet file."""
    if r2_store is not None and index_path is None:
        td = tempfile.TemporaryDirectory()
        tmp_pq = Path(td.name) / "segments.parquet"
        r2_store.download_file(r2_index_key, tmp_pq)
        label = f"r2://{r2_store.cfg.bucket}/{r2_index_key}"
        return DuckDBCatalog(tmp_pq, label, td), label

    if index_path is None or not Path(index_path).exists():
        td = tempfile.TemporaryDirectory()
        tmp_pq = Path(td.name) / "empty.parquet"
        write_parquet({"schema_version": 1, "segments": {}}, tmp_pq)
        label = str(index_path) if index_path else "empty"
        return DuckDBCatalog(tmp_pq, label, td), label

    p = Path(index_path)
    if p.suffix.lower() == ".parquet":
        return DuckDBCatalog(p, str(p)), str(p)

    td = tempfile.TemporaryDirectory()
    tmp_pq = Path(td.name) / "catalog.parquet"
    catalog = json.loads(p.read_text(encoding="utf-8"))
    write_parquet(catalog, tmp_pq)
    return DuckDBCatalog(tmp_pq, str(p), td), str(p)


def query_segments(
    cat: DuckDBCatalog,
    *,
    tags: list[str] | None = None,
    street: str | None = None,
    route: str | None = None,
    commit: str | None = None,
    min_steer: float | None = None,
    min_speed: float | None = None,
    where_sql: str | None = None,
    limit: int = 1000,
) -> list[dict[str, Any]]:
    return cat.query(
        tags=tags,
        street=street,
        route=route,
        commit=commit,
        min_steer=min_steer,
        min_speed=min_speed,
        where_sql=where_sql,
        limit=limit,
    )


def run_raw_sql(
    cat: DuckDBCatalog, sql: str
) -> tuple[list[str], list[tuple[Any, ...]]]:
    rows = cat.raw_sql(sql)
    if not rows:
        return [], []
    cols = list(rows[0].keys())
    return cols, [tuple(r.get(c) for c in cols) for r in rows]
