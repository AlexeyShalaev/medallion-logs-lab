"""Parameters of one simulated run."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

START = datetime(2026, 1, 1, 0, 0, 0)


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path("data")
    seed: int = 7

    # Load: every pod produces this many generations per simulated minute.
    pods: tuple[str, ...] = ("pod-a", "pod-b", "pod-c", "pod-d")
    minutes: int = 240
    per_pod_per_minute: int = 3
    # After production stops the pipeline keeps running, so the last hours can be exported and cleaned.
    drain_minutes: int = 90

    # How many spool files a pod uploads per minute. The slow pod barely keeps up and holds the watermark.
    upload_batch: int = 500
    slow_pod: str = "pod-c"
    slow_pod_batch: int = 4

    # Object storage rejects every write in [start, end) minutes.
    store_outage: tuple[int, int] = (60, 85)

    # This pod dies together with its disk: its spool is gone, its facts stay.
    dead_pod: str = "pod-d"
    dead_at: int = 75
    # A pod silent for this long is declared dead and stops holding the watermark.
    verdict_minutes: int = 16

    # The second consumer (a trace viewer) is paused in [start, end) minutes.
    traces_pause: tuple[int, int] = (100, 200)
    # A bronze hour is deleted only this long after its end, and only once every consumer has read it.
    retention_minutes: int = 60


SMALL = replace(
    Settings(),
    minutes=120,
    per_pod_per_minute=2,
    drain_minutes=60,
    slow_pod_batch=3,
    store_outage=(30, 45),
    dead_at=40,
    traces_pause=(60, 100),
    retention_minutes=30,
)
