"""One simulated run: produce, spool, upload, watermark, export to silver, clean bronze."""

from __future__ import annotations

import csv
import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import zstandard

from .config import START, Settings
from .silver import export_hour
from .storage import (
    BaselineDB, FactsDB, ObjectStore, Pod, body_key, fact_row, disk_size, hour_prefix, ts,
)
from .synth import Synth

CONSUMERS = ("silver", "traces")


def bronze_hour_removable(hour_end: datetime, read_until: dict[str, datetime],
                          now: datetime, retention: timedelta) -> bool:
    read_by_all = all(until >= hour_end for until in read_until.values())
    retention_passed = now - hour_end >= retention
    return read_by_all and retention_passed


@dataclass
class Event:
    minute: int
    kind: str
    text: str


@dataclass
class HourLog:
    hour: datetime
    exported_minute: int | None = None
    rows: int = 0
    lost: int = 0
    cleaned_minute: int | None = None
    deleted_objects: int = 0


@dataclass
class RunResult:
    generations: int = 0
    raw_body_bytes: int = 0
    stored_body_bytes: int = 0
    baseline_db_bytes: int = 0
    facts_db_bytes: int = 0
    lost_on_death: int = 0
    breaker_trips: int = 0
    events: list[Event] = field(default_factory=list)
    hours: list[HourLog] = field(default_factory=list)
    metrics: list[dict] = field(default_factory=list)


def minute_label(minute: int) -> str:
    return f"{minute // 60}:{minute % 60:02d}"


def run(settings: Settings) -> RunResult:
    data = settings.data_dir
    # Empty the folder instead of removing it: in Docker it is a mounted volume and cannot be removed.
    data.mkdir(parents=True, exist_ok=True)
    for child in data.iterdir():
        if child.name.startswith("."):
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()

    synth = Synth(settings.seed)
    compressor = zstandard.ZstdCompressor(level=3)
    store = ObjectStore(data / "object-store")
    facts = FactsDB(data / "bronze-facts.sqlite", CONSUMERS, START)
    baseline = BaselineDB(data / "baseline-all-in-one.sqlite")
    pods = {name: Pod(name, data / "spool" / name) for name in settings.pods}

    result = RunResult()
    hours = [HourLog(START + timedelta(hours=h)) for h in range(settings.minutes // 60)]
    result.hours = hours

    def event(minute: int, kind: str, text: str) -> None:
        result.events.append(Event(minute, kind, text))

    outage_start, outage_end = settings.store_outage
    pause_start, pause_end = settings.traces_pause

    for t in range(settings.minutes + settings.drain_minutes):
        now = START + timedelta(minutes=t + 1)

        store.available = not (outage_start <= t < outage_end)
        if t == outage_start:
            event(t, "store_down", "объектное хранилище недоступно: тела копятся в спулах подов")
        if t == outage_end:
            event(t, "store_up", "объектное хранилище вернулось: поды выгружают спулы")
        if t == pause_start:
            event(t, "traces_paused", "потребитель traces встал на паузу")
        if t == pause_end:
            event(t, "traces_resumed", "потребитель traces продолжил чтение")
        if t == settings.minutes:
            event(t, "load_end", "нагрузка закончилась, конвейер дочищает хвосты")

        # 1. Requests: facts go to the database in one batch, bodies to the pod's local spool.
        if t < settings.minutes:
            facts_batch, baseline_batch = [], []
            for pod in pods.values():
                if not pod.alive:
                    continue
                for second in synth.seconds(settings.per_pod_per_minute):
                    gen = synth.make(START + timedelta(minutes=t, seconds=second), pod.name)
                    raw = json.dumps(gen.body(), ensure_ascii=False).encode()
                    packed = compressor.compress(raw)
                    key = body_key(gen)
                    pod.spool(gen.created_at, key, packed)
                    facts_batch.append((gen, key))
                    baseline_batch.append(fact_row(gen) + tuple(
                        json.dumps(form, ensure_ascii=False)
                        for form in (gen.request, gen.response, gen.provider_request, gen.provider_response)
                    ))
                    result.generations += 1
                    result.raw_body_bytes += len(raw)
                    result.stored_body_bytes += len(packed)
            facts.insert(facts_batch)
            baseline.insert(baseline_batch)

        # 2. A node dies together with its disk.
        if t == settings.dead_at and pods[settings.dead_pod].alive:
            lost = pods[settings.dead_pod].die()
            result.lost_on_death = lost
            event(t, "pod_died", f"{settings.dead_pod} умер вместе с диском: в спуле было {lost} тел")

        # 3. Background upload, then every live pod reports its mark.
        for pod in pods.values():
            if not pod.alive:
                continue
            batch = settings.slow_pod_batch if pod.name == settings.slow_pod else settings.upload_batch
            pod.upload(store, batch)
            facts.report_mark(pod.name, pod.mark(now), now)

        # 4. A silent pod gets a verdict and stops holding the watermark.
        for dead in facts.declare_dead(now, settings.verdict_minutes):
            event(t, "pod_declared_dead", f"{dead} молчит {settings.verdict_minutes} мин: признан мёртвым, водяной знак идёт дальше")

        watermark = facts.watermark()

        # 5. Silver takes every hour that bronze has completed, in order.
        for log in hours:
            if log.exported_minute is not None:
                continue
            end = log.hour + timedelta(hours=1)
            if watermark is None or watermark < end:
                break
            log.rows, log.lost = export_hour(facts, store, data / "silver", log.hour, end)
            log.exported_minute = t
            facts.set_hour(log.hour, "exported_at", now)
            facts.advance("silver", end)
            lost_note = f", тел потеряно: {log.lost} (названы в content_lost)" if log.lost else ""
            event(t, "hour_exported", f"час {log.hour:%H}:00 полон по водяному знаку → silver, строк {log.rows}{lost_note}")

        # 6. The trace viewer reads bronze up to the watermark unless it is paused.
        if watermark is not None and not (pause_start <= t < pause_end):
            facts.advance("traces", watermark)

        # 7. Bronze is a buffer: an hour goes once every consumer has read it and retention has passed.
        read_until = facts.read_until()
        for log in hours:
            if log.exported_minute is None or log.cleaned_minute is not None:
                continue
            end = log.hour + timedelta(hours=1)
            if bronze_hour_removable(end, read_until, now, timedelta(minutes=settings.retention_minutes)):
                log.deleted_objects = store.delete_prefix(hour_prefix(log.hour))
                log.cleaned_minute = t
                facts.set_hour(log.hour, "cleaned_at", now)
                event(t, "hour_cleaned", f"час {log.hour:%H}:00 прочитан всеми потребителями → bronze удалён, объектов {log.deleted_objects}")

        result.metrics.append(minute_metrics(t, now, store, pods, watermark, read_until, hours))
        facts.commit()

    write_metrics(data / "metrics.csv", result.metrics)
    result.breaker_trips = sum(p.breaker_trips for p in pods.values())
    facts.close()
    baseline.close()
    result.facts_db_bytes = disk_size(data / "bronze-facts.sqlite")
    result.baseline_db_bytes = disk_size(data / "baseline-all-in-one.sqlite")
    return result


def minute_metrics(t: int, now: datetime, store: ObjectStore, pods: dict[str, Pod],
                   watermark: datetime | None, read_until: dict[str, datetime], hours: list[HourLog]) -> dict:
    """One row of metrics.csv. Reads state only: collecting metrics must not change the run."""
    row: dict = {"minute": t, "store_available": int(store.available)}
    for pod in pods.values():
        row[f"spool_{pod.name}"] = len(pod.pending) if pod.alive else ""
    row["watermark"] = ts(watermark) if watermark else ""
    row["watermark_lag_min"] = int((now - watermark).total_seconds() // 60) if watermark else ""
    for consumer in CONSUMERS:
        row[f"read_until_{consumer}"] = ts(read_until[consumer])
    row["bronze_objects"] = store.objects
    row["bronze_bytes"] = store.bytes
    row["hours_in_silver"] = sum(h.exported_minute is not None for h in hours)
    row["hours_cleaned"] = sum(h.cleaned_minute is not None for h in hours)
    return row


def write_metrics(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
