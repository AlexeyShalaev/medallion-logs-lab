"""Bronze storage: a folder that plays object storage, pod spools and the facts database.

In production these would be S3 (or MinIO), a local disk of every pod and Postgres.
The lab keeps the same contracts with zero setup: a folder, a folder and SQLite.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path

from .synth import Generation


def ts(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def parse_ts(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")


def body_key(gen: Generation) -> str:
    # Time goes first, so any hour is one prefix: export reads it and cleanup deletes it as a whole.
    return f"bodies/{gen.created_at:%Y/%m/%d/%H}/{gen.id}.json.zst"


def hour_prefix(hour: datetime) -> str:
    return f"bodies/{hour:%Y/%m/%d/%H}/"


def disk_size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    if not path.exists():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


class StoreUnavailable(Exception):
    pass


class ObjectStore:
    """Object storage as a folder. `available` lets the simulation switch it off."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.available = True
        # Kept up to date on put and delete, so the run can chart bronze every minute without walking the folder.
        self.objects = 0
        self.bytes = 0

    def put(self, key: str, data: bytes) -> None:
        if not self.available:
            raise StoreUnavailable(key)
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        if path.exists():
            self.bytes -= path.stat().st_size
        else:
            self.objects += 1
        os.replace(tmp, path)
        self.bytes += len(data)

    def get(self, key: str) -> bytes | None:
        path = self.root / key
        return path.read_bytes() if path.exists() else None

    def delete_prefix(self, prefix: str) -> int:
        path = self.root / prefix
        if not path.exists():
            return 0
        files = [f for f in path.rglob("*") if f.is_file()]
        self.objects -= len(files)
        self.bytes -= sum(f.stat().st_size for f in files)
        shutil.rmtree(path)
        return len(files)


class Pod:
    """One gateway replica: writes bodies to its local spool and uploads them in the background."""

    def __init__(self, name: str, spool_dir: Path) -> None:
        self.name = name
        self.spool_dir = spool_dir
        self.spool_dir.mkdir(parents=True, exist_ok=True)
        self.pending: deque[tuple[datetime, str, Path]] = deque()
        self.alive = True
        self.lost_on_death = 0
        self.breaker_trips = 0

    def spool(self, created_at: datetime, key: str, data: bytes) -> None:
        path = self.spool_dir / key.replace("/", "_")
        path.write_bytes(data)
        self.pending.append((created_at, key, path))

    def upload(self, store: ObjectStore, batch: int) -> int:
        """Upload up to `batch` oldest files. On the first failure the breaker opens until the next minute."""
        done = 0
        while self.pending and done < batch:
            _, key, path = self.pending[0]
            try:
                store.put(key, path.read_bytes())
            except StoreUnavailable:
                self.breaker_trips += 1
                break
            path.unlink()
            self.pending.popleft()
            done += 1
        return done

    def mark(self, now: datetime) -> datetime:
        """Everything this pod created before the mark is already in object storage."""
        return self.pending[0][0] if self.pending else now

    def die(self) -> int:
        """The node is gone together with its disk: the spool is lost."""
        self.alive = False
        self.lost_on_death = len(self.pending)
        self.pending.clear()
        shutil.rmtree(self.spool_dir, ignore_errors=True)
        return self.lost_on_death


FACTS_SCHEMA = """
CREATE TABLE generations (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    pod TEXT NOT NULL,
    service TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL,
    in_tokens INTEGER NOT NULL,
    out_tokens INTEGER NOT NULL,
    cost REAL NOT NULL,
    body_key TEXT NOT NULL
);
CREATE INDEX generations_created_at ON generations (created_at);

-- every pod reports: "all I created before `mark` is in object storage"
CREATE TABLE pod_marks (
    pod TEXT PRIMARY KEY,
    mark TEXT NOT NULL,
    heartbeat TEXT NOT NULL,
    dead INTEGER NOT NULL DEFAULT 0
);

-- every consumer reports how far it has read bronze
CREATE TABLE consumers (
    name TEXT PRIMARY KEY,
    read_until TEXT NOT NULL
);

CREATE TABLE bronze_hours (
    hour TEXT PRIMARY KEY,
    exported_at TEXT,
    cleaned_at TEXT
);
"""

FACT_COLUMNS = "id, created_at, pod, service, model, status, in_tokens, out_tokens, cost"


def fact_row(gen: Generation) -> tuple:
    return (gen.id, ts(gen.created_at), gen.pod, gen.service, gen.model, gen.status,
            gen.in_tokens, gen.out_tokens, gen.cost)


class FactsDB:
    def __init__(self, path: Path, consumers: tuple[str, ...], start: datetime) -> None:
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.executescript(FACTS_SCHEMA)
        self.conn.executemany(
            "INSERT INTO consumers (name, read_until) VALUES (?, ?)", [(c, ts(start)) for c in consumers]
        )
        self.conn.commit()

    def insert(self, gens: list[tuple[Generation, str]]) -> None:
        self.conn.executemany(
            f"INSERT INTO generations ({FACT_COLUMNS}, body_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [fact_row(g) + (key,) for g, key in gens],
        )

    def report_mark(self, pod: str, mark: datetime, now: datetime) -> None:
        self.conn.execute(
            """
            INSERT INTO pod_marks (pod, mark, heartbeat) VALUES (?, ?, ?)
            ON CONFLICT (pod) DO UPDATE SET mark = excluded.mark, heartbeat = excluded.heartbeat
            WHERE pod_marks.dead = 0
            """,
            (pod, ts(mark), ts(now)),
        )

    def declare_dead(self, now: datetime, verdict_minutes: int) -> list[str]:
        """Pods silent for longer than the verdict stop holding the watermark."""
        threshold = ts(now - timedelta(minutes=verdict_minutes))
        silent = [r[0] for r in self.conn.execute(
            "SELECT pod FROM pod_marks WHERE dead = 0 AND heartbeat < ? ORDER BY pod", (threshold,)
        )]
        self.conn.executemany("UPDATE pod_marks SET dead = 1 WHERE pod = ?", [(p,) for p in silent])
        return silent

    def watermark(self) -> datetime | None:
        """Bronze is complete up to the minimum mark of live pods."""
        (value,) = self.conn.execute("SELECT MIN(mark) FROM pod_marks WHERE dead = 0").fetchone()
        return parse_ts(value) if value else None

    def advance(self, consumer: str, until: datetime) -> None:
        self.conn.execute(
            "UPDATE consumers SET read_until = ? WHERE name = ? AND read_until < ?",
            (ts(until), consumer, ts(until)),
        )

    def read_until(self) -> dict[str, datetime]:
        return {name: parse_ts(value) for name, value in self.conn.execute(
            "SELECT name, read_until FROM consumers ORDER BY name"
        )}

    def rows_between(self, start: datetime, end: datetime) -> list[tuple]:
        return self.conn.execute(
            f"SELECT {FACT_COLUMNS}, body_key FROM generations "
            "WHERE created_at >= ? AND created_at < ? ORDER BY created_at, id",
            (ts(start), ts(end)),
        ).fetchall()

    def count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM generations").fetchone()[0]

    def set_hour(self, hour: datetime, column: str, now: datetime) -> None:
        self.conn.execute(
            f"INSERT INTO bronze_hours (hour, {column}) VALUES (?, ?) "
            f"ON CONFLICT (hour) DO UPDATE SET {column} = excluded.{column}",
            (ts(hour), ts(now)),
        )

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


class BaselineDB:
    """The starting point: facts and all four body forms in one table of the transactional database."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.execute(
            """
            CREATE TABLE generation_logs (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL, pod TEXT NOT NULL, service TEXT NOT NULL,
                model TEXT NOT NULL, status TEXT NOT NULL, in_tokens INTEGER NOT NULL,
                out_tokens INTEGER NOT NULL, cost REAL NOT NULL,
                request TEXT, response TEXT, provider_request TEXT, provider_response TEXT
            )
            """
        )

    def insert(self, rows: list[tuple]) -> None:
        self.conn.executemany(
            "INSERT INTO generation_logs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

