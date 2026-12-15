"""Silver: one Parquet file per complete bronze hour, facts and bodies together, with an explicit schema."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import duckdb
import zstandard

from .storage import FactsDB, ObjectStore, parse_ts

SILVER_SCHEMA = """
CREATE TABLE silver (
    id VARCHAR,
    created_at TIMESTAMP,
    pod VARCHAR,
    service VARCHAR,
    model VARCHAR,
    status VARCHAR,
    in_tokens INTEGER,
    out_tokens INTEGER,
    cost DOUBLE,
    content_lost BOOLEAN,
    system_prompt VARCHAR,
    request VARCHAR,
    response VARCHAR,
    provider_request VARCHAR,
    provider_response VARCHAR,
    schema_version INTEGER
)
"""

SCHEMA_VERSION = 1


def hour_file(silver_dir: Path, hour: datetime) -> Path:
    return silver_dir / f"{hour:%Y-%m-%d_%H}.parquet"


def export_hour(facts: FactsDB, store: ObjectStore, silver_dir: Path, hour: datetime, end: datetime) -> tuple[int, int]:
    """Join the facts of one hour with their bodies. A body that never reached storage is named, not skipped."""
    silver_dir.mkdir(parents=True, exist_ok=True)
    decompressor = zstandard.ZstdDecompressor()
    rows = []
    lost = 0
    for gen_id, created_at, pod, service, model, status, in_tok, out_tok, cost, key in facts.rows_between(hour, end):
        blob = store.get(key)
        if blob is None:
            lost += 1
            forms = (None, None, None, None)
            system_prompt = None
        else:
            body = json.loads(decompressor.decompress(blob))
            forms = tuple(
                json.dumps(body[name], ensure_ascii=False)
                for name in ("request", "response", "provider_request", "provider_response")
            )
            system_prompt = body["request"]["messages"][0]["content"]
        rows.append((gen_id, parse_ts(created_at), pod, service, model, status, in_tok, out_tok, cost,
                     blob is None, system_prompt, *forms, SCHEMA_VERSION))

    con = duckdb.connect()
    con.execute(SILVER_SCHEMA)
    if rows:
        con.executemany("INSERT INTO silver VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    path = hour_file(silver_dir, hour)
    con.execute(f"COPY silver TO '{path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    con.close()
    return len(rows), lost
