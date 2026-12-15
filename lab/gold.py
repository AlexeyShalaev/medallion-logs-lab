"""Gold: products for people, built from silver with plain SQL."""

from __future__ import annotations

from pathlib import Path

import duckdb

QUERIES = {
    "cost_by_service": """
        SELECT service, model, count(*) AS generations,
               sum(in_tokens) AS in_tokens, sum(out_tokens) AS out_tokens,
               round(sum(cost), 4) AS cost_usd
        FROM silver GROUP BY ALL ORDER BY cost_usd DESC, generations DESC
    """,
    "system_prompts": """
        SELECT substr(md5(system_prompt), 1, 8) AS cluster,
               any_value(left(system_prompt, 48)) AS sample,
               count(*) AS generations
        FROM silver WHERE system_prompt IS NOT NULL
        GROUP BY 1 ORDER BY generations DESC
    """,
    "content_lost": """
        SELECT pod, count(*) AS generations,
               count(*) FILTER (WHERE content_lost) AS content_lost
        FROM silver GROUP BY pod ORDER BY pod
    """,
}


def build_gold(data_dir: Path) -> dict[str, tuple[list[str], list[tuple]]]:
    silver_glob = (data_dir / "silver" / "*.parquet").as_posix()
    gold_dir = data_dir / "gold"
    gold_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"CREATE VIEW silver AS SELECT * FROM read_parquet('{silver_glob}')")
    results = {}
    for name, query in QUERIES.items():
        cursor = con.execute(query)
        headers = [d[0] for d in cursor.description]
        results[name] = (headers, cursor.fetchall())
        con.execute(f"COPY ({query}) TO '{(gold_dir / name).as_posix()}.csv' (HEADER, DELIMITER ',')")
    con.close()
    return results


def silver_counts(data_dir: Path) -> tuple[int, dict[str, int]]:
    """Rows in silver and lost bodies per pod: the run's checks read them."""
    silver_glob = (data_dir / "silver" / "*.parquet").as_posix()
    con = duckdb.connect()
    (total,) = con.execute(f"SELECT count(*) FROM read_parquet('{silver_glob}')").fetchone()
    lost = dict(con.execute(
        f"SELECT pod, count(*) FROM read_parquet('{silver_glob}') WHERE content_lost GROUP BY pod"
    ).fetchall())
    con.close()
    return total, lost
