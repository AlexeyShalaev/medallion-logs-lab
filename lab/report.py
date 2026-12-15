"""Run report: data/report.html with inline SVG charts, built from data/metrics.csv and data/run.json.

Standard library only, so the report opens offline and adds nothing to the lab's dependencies.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from pathlib import Path

from .config import START, Settings
from .pipeline import RunResult, minute_label
from .storage import parse_ts, ts

BG = "#0E1116"
TEXT = "#F2EEE6"
MUTED = "#A9B1BC"
BRONZE = "#CD8A5A"
SILVER = "#C3CCD6"
GOLD = "#E9B949"
ALARM = "#E8705A"
GRID = "#262C35"

SANS = ('-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, '
        '"Noto Sans", "DejaVu Sans", sans-serif')
MONO = 'ui-monospace, SFMono-Regular, Menlo, Consolas, "DejaVu Sans Mono", "Liberation Mono", monospace'

# The charts become 1920x1080 slides: text sizes are chosen to read from the back row.
CHART_W = 1488
TICK_FONT = 24
LABEL_FONT = 26
ROW_H = 40


# ---------- run.json and metrics.csv ----------

def save_run(settings: Settings, command: str, result: RunResult,
             checks: list[tuple[str, bool]], gold: dict[str, tuple[list[str], list[tuple]]]) -> Path:
    doc = {
        "command": f"python -m lab {command}",
        "start": ts(START),
        "settings": {
            "seed": settings.seed,
            "pods": list(settings.pods),
            "minutes": settings.minutes,
            "drain_minutes": settings.drain_minutes,
            "per_pod_per_minute": settings.per_pod_per_minute,
            "slow_pod": settings.slow_pod,
            "store_outage": list(settings.store_outage),
            "dead_pod": settings.dead_pod,
            "dead_at": settings.dead_at,
            "verdict_minutes": settings.verdict_minutes,
            "traces_pause": list(settings.traces_pause),
            "retention_minutes": settings.retention_minutes,
        },
        "events": [{"minute": e.minute, "kind": e.kind, "text": e.text} for e in result.events],
        "hours": [{
            "hour": f"{h.hour:%H}:00",
            "exported_minute": h.exported_minute,
            "rows": h.rows,
            "lost": h.lost,
            "cleaned_minute": h.cleaned_minute,
            "deleted_objects": h.deleted_objects,
        } for h in result.hours],
        "volumes": {
            "generations": result.generations,
            "baseline_db_bytes": result.baseline_db_bytes,
            "facts_db_bytes": result.facts_db_bytes,
            "raw_body_bytes": result.raw_body_bytes,
            "stored_body_bytes": result.stored_body_bytes,
            "lost_on_death": result.lost_on_death,
            "breaker_trips": result.breaker_trips,
        },
        "checks": [{"name": name, "ok": ok} for name, ok in checks],
        "gold": {name: {"headers": headers, "rows": [list(r) for r in rows]}
                 for name, (headers, rows) in gold.items()},
    }
    path = settings.data_dir / "run.json"
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path


def load_metrics(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def minutes_since(start: datetime, value: str) -> float | None:
    return (parse_ts(value) - start).total_seconds() / 60 if value else None


# ---------- number formatting (Russian typography) ----------

NNBSP = "\u202f"
NBSP = "\u00a0"


def num(n: int) -> str:
    # Russian style: four-digit numbers stay whole, longer ones are split by thin spaces.
    return str(n) if abs(n) < 10_000 else f"{n:,}".replace(",", NNBSP)


def dec(x: float, digits: int = 1) -> str:
    return f"{x:.{digits}f}".replace(".", ",")


def mb(n: int) -> str:
    return f"{dec(n / 1024 / 1024)}{NBSP}МБ"


def hhmm(minute: float) -> str:
    return minute_label(int(round(minute)))


# ---------- SVG charts ----------

def text_width(text: str, size: int) -> float:
    # No font metrics in the standard library: an average glyph width, with room for wider system fonts.
    return len(text) * size * 0.55


def nice_step(span: float, target: int = 5) -> float:
    raw = span / target
    power = 10 ** len(str(int(raw))) / 10 if raw >= 1 else 1
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * power:
            return m * power
    return 10 * power


@dataclass
class Label:
    """A marker or band label above the plot, joined to its minute by a vertical guide."""
    x0: float
    text: str
    color: str
    x1: float | None = None  # bands only
    dashed: bool = True
    row: int = 0
    anchor: str = "start"

    def span(self, anchor: str) -> tuple[float, float]:
        w = text_width(self.text, LABEL_FONT)
        return (self.x0 + 8, self.x0 + 8 + w) if anchor == "start" else (self.x0 - 8 - w, self.x0 - 8)


def place_labels(labels: list[Label], left: float, right: float, max_rows: int = 4) -> int:
    """Stack labels in rows above the plot. Text never overlaps text.

    A guide runs from the plot up to its own row; when it has to pass behind a label of a lower row
    that counts as a crossing. Few labels per chart, so a branch-and-bound search finds the layout
    with the fewest crossings, then the fewest rows.
    """
    order = sorted(range(len(labels)), key=lambda i: labels[i].x0)
    gap = 16
    spans = {(i, a): labels[i].span(a) for i in order for a in ("start", "end")}

    def cost_with(i: int, row: int, anchor: str, placed: dict[int, tuple[int, str]]) -> int | None:
        a0, a1 = spans[i, anchor]
        if a0 < left or a1 > right:
            return None
        crossings = 0
        for j, (row_j, anchor_j) in placed.items():
            b0, b1 = spans[j, anchor_j]
            if row_j == row and a0 < b1 + gap and b0 < a1 + gap:
                return None
            if row_j > row and a0 - gap < labels[j].x0 < a1 + gap:
                crossings += 1
            if row > row_j and b0 - gap < labels[i].x0 < b1 + gap:
                crossings += 1
        return crossings

    best: dict = {"score": None, "placed": None}

    def search(k: int, placed: dict[int, tuple[int, str]], crossings: int, rows: int) -> None:
        score = (crossings, rows)
        if best["score"] is not None and score >= best["score"]:
            return
        if k == len(order):
            best["score"], best["placed"] = score, placed
            return
        i = order[k]
        for row in range(max_rows):
            for anchor in ("start", "end"):
                extra = cost_with(i, row, anchor, placed)
                if extra is not None:
                    search(k + 1, {**placed, i: (row, anchor)}, crossings + extra, max(rows, row + 1))

    search(0, {}, 0, 0)
    if best["placed"] is None:  # Too crowded: one label per row still reads.
        for row, i in enumerate(order):
            labels[i].row, labels[i].anchor = row, "start"
        return len(labels)
    for i, (row, anchor) in best["placed"].items():
        labels[i].row, labels[i].anchor = row, anchor
    return best["score"][1]


@dataclass
class Chart:
    x_max: float
    y_max: float
    plot_h: int
    y_ticks: list[float]
    y_fmt: Callable[[float], str]
    x_caption: str = "время симуляции"
    left: int = 104
    right: int = 36
    bottom: int = 72
    width: int = CHART_W
    labels: list[Label] = field(default_factory=list)
    body: list[tuple] = field(default_factory=list)  # drawn under the series
    series: list[tuple] = field(default_factory=list)
    notes: list[tuple] = field(default_factory=list)  # drawn on top of everything
    top: int = 0

    @property
    def plot_w(self) -> float:
        return self.width - self.left - self.right

    def x(self, minute: float) -> float:
        return self.left + minute / self.x_max * self.plot_w

    def y(self, value: float) -> float:
        return self.top + self.plot_h - value / self.y_max * self.plot_h

    def marker(self, minute: float, text: str, color: str) -> None:
        self.labels.append(Label(self.x(minute), text, color))

    def band(self, start: float, end: float, text: str, color: str) -> None:
        self.labels.append(Label(self.x(start), text, color, x1=self.x(end), dashed=False))

    def line(self, points: list[tuple[float, float | None]], color: str, width: float,
             dash: str = "", opacity: float = 1.0) -> None:
        self.series.append(("line", points, color, width, dash, opacity))

    def area(self, points: list[tuple[float, float]], color: str, opacity: float) -> None:
        self.series.append(("area", points, color, opacity))

    def note(self, minute: float, value: float, text: str, color: str, anchor: str = "start",
             dx: float = 0, dy: float = 0, size: int = LABEL_FONT, weight: int = 600) -> None:
        self.notes.append(("text", minute, value, text, color, anchor, dx, dy, size, weight))

    def dot(self, minute: float, value: float, color: str, cross: bool = False) -> None:
        self.notes.append(("dot", minute, value, color, cross))

    def hline(self, value: float, color: str = MUTED, dash: str = "6 8") -> None:
        self.body.append(("hline", value, color, dash))

    def svg(self, title: str) -> str:
        rows = place_labels(self.labels, 8, self.width - 8) if self.labels else 0
        self.top = 16 + rows * ROW_H + (12 if rows else 0)
        height = self.top + self.plot_h + self.bottom
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}" height="{height}" '
               f'viewBox="0 0 {self.width} {height}" role="img" aria-label="{escape(title)}">']
        p_top, p_bot = self.top, self.top + self.plot_h
        p_left, p_right = self.left, self.width - self.right

        # Bands first: everything else is drawn over them.
        for lab in self.labels:
            if lab.x1 is not None:
                out.append(f'<rect x="{lab.x0:.1f}" y="{p_top}" width="{lab.x1 - lab.x0:.1f}" '
                           f'height="{self.plot_h}" fill="{lab.color}" fill-opacity="0.16"/>')

        for value in self.y_ticks:
            y = self.y(value)
            out.append(f'<line x1="{p_left}" y1="{y:.1f}" x2="{p_right}" y2="{y:.1f}" stroke="{GRID}" stroke-width="1"/>')
            out.append(f'<text x="{p_left - 14}" y="{y + 8:.1f}" text-anchor="end" class="mono" '
                       f'font-size="{TICK_FONT}" fill="{MUTED}">{escape(self.y_fmt(value))}</text>')
        for _, value, color, dash in self.body:
            y = self.y(value)
            out.append(f'<line x1="{p_left}" y1="{y:.1f}" x2="{p_right}" y2="{y:.1f}" stroke="{color}" '
                       f'stroke-width="2" stroke-dasharray="{dash}" stroke-opacity="0.7"/>')
        for hour in range(0, int(self.x_max) // 60 + 1):
            x = self.x(hour * 60)
            out.append(f'<line x1="{x:.1f}" y1="{p_bot}" x2="{x:.1f}" y2="{p_bot + 10}" stroke="{MUTED}" stroke-width="2"/>')
            out.append(f'<text x="{x:.1f}" y="{p_bot + 40}" text-anchor="middle" class="mono" '
                       f'font-size="{TICK_FONT}" fill="{MUTED}">{hour}:00</text>')
        out.append(f'<line x1="{p_left}" y1="{p_bot}" x2="{p_right}" y2="{p_bot}" stroke="{MUTED}" stroke-width="2"/>')
        out.append(f'<text x="{p_right}" y="{p_bot + 68}" text-anchor="end" font-size="{TICK_FONT - 2}" '
                   f'fill="{MUTED}">{escape(self.x_caption)} →</text>')

        # Guides and labels above the plot; all guides first, so none is drawn over a label.
        def label_y(lab: Label) -> int:
            return 16 + (rows - 1 - lab.row) * ROW_H + LABEL_FONT

        for lab in self.labels:
            bottom = p_bot if lab.x1 is None else p_top
            dash = ' stroke-dasharray="8 6"' if lab.dashed else ""
            out.append(f'<line x1="{lab.x0:.1f}" y1="{label_y(lab) + 8}" x2="{lab.x0:.1f}" y2="{bottom}" '
                       f'stroke="{lab.color}" stroke-width="2.5"{dash}/>')
        for lab in self.labels:
            ly = label_y(lab)
            tx = lab.x0 + 8 if lab.anchor == "start" else lab.x0 - 8
            out.append(f'<text x="{tx:.1f}" y="{ly}" text-anchor="{lab.anchor}" font-size="{LABEL_FONT}" '
                       f'font-weight="600" fill="{lab.color}" class="halo">{escape(lab.text)}</text>')

        for item in self.series:
            if item[0] == "area":
                _, points, color, opacity = item
                path = " ".join(f"{self.x(m):.1f},{self.y(v):.1f}" for m, v in points)
                first, last = points[0][0], points[-1][0]
                out.append(f'<polygon points="{self.x(first):.1f},{p_bot} {path} {self.x(last):.1f},{p_bot}" '
                           f'fill="{color}" fill-opacity="{opacity}"/>')
                continue
            _, points, color, width, dash, opacity = item
            for segment in split_gaps(points):
                path = " ".join(f"{self.x(m):.1f},{self.y(v):.1f}" for m, v in segment)
                dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
                out.append(f'<polyline points="{path}" fill="none" stroke="{color}" stroke-width="{width}" '
                           f'stroke-linejoin="round" stroke-linecap="round" stroke-opacity="{opacity}"{dash_attr}/>')

        for item in self.notes:
            if item[0] == "dot":
                _, m, v, color, cross = item
                cx, cy = self.x(m), self.y(v)
                if cross:
                    out.append(f'<path d="M{cx - 11:.1f},{cy - 11:.1f} L{cx + 11:.1f},{cy + 11:.1f} '
                               f'M{cx - 11:.1f},{cy + 11:.1f} L{cx + 11:.1f},{cy - 11:.1f}" '
                               f'stroke="{BG}" stroke-width="10" stroke-linecap="round"/>')
                    out.append(f'<path d="M{cx - 11:.1f},{cy - 11:.1f} L{cx + 11:.1f},{cy + 11:.1f} '
                               f'M{cx - 11:.1f},{cy + 11:.1f} L{cx + 11:.1f},{cy - 11:.1f}" '
                               f'stroke="{color}" stroke-width="5" stroke-linecap="round"/>')
                else:
                    out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="8" fill="{color}" stroke="{BG}" stroke-width="3"/>')
                continue
            _, m, v, text, color, anchor, dx, dy, size, weight = item
            tx = self.x(m) + dx
            spans = "".join(f'<tspan x="{tx:.1f}" dy="{0 if k == 0 else size * 1.15:.1f}">{escape(line)}</tspan>'
                            for k, line in enumerate(text.split("\n")))
            out.append(f'<text x="{tx:.1f}" y="{self.y(v) + dy:.1f}" text-anchor="{anchor}" '
                       f'font-size="{size}" font-weight="{weight}" fill="{color}" class="halo">{spans}</text>')
        out.append("</svg>")
        return "\n".join(out)


def split_gaps(points: list[tuple[float, float | None]]) -> list[list[tuple[float, float]]]:
    segments, current = [], []
    for m, v in points:
        if v is None:
            if current:
                segments.append(current)
            current = []
        else:
            current.append((m, v))
    if current:
        segments.append(current)
    return segments


def count_ticks(top: float) -> tuple[float, list[float]]:
    step = nice_step(top, 4)
    y_max = step * (int(top / step) + 1)
    ticks = [step * i for i in range(int(y_max / step) + 1)]
    return y_max, ticks


def fmt_count(value: float) -> str:
    return num(int(value))


# ---------- the three charts ----------

@dataclass
class Run:
    doc: dict
    metrics: list[dict]
    start: datetime

    @property
    def s(self) -> dict:
        return self.doc["settings"]

    @property
    def total(self) -> int:
        return len(self.metrics)

    def col(self, name: str) -> list[tuple[float, float | None]]:
        return [(int(r["minute"]), float(r[name]) if r[name] != "" else None) for r in self.metrics]

    def time_col(self, name: str) -> list[tuple[float, float | None]]:
        return [(int(r["minute"]), minutes_since(self.start, r[name])) for r in self.metrics]

    def event(self, kind: str) -> dict | None:
        return next((e for e in self.doc["events"] if e["kind"] == kind), None)


def chart_spool(run: Run) -> str:
    pods = run.s["pods"]
    cols = {pod: run.col(f"spool_{pod}") for pod in pods}
    peak = max(v for c in cols.values() for _, v in c if v is not None)
    y_max, ticks = count_ticks(max(peak, 1))
    chart = Chart(x_max=run.total, y_max=y_max, plot_h=470, y_ticks=ticks, y_fmt=fmt_count)

    out_start, out_end = run.s["store_outage"]
    chart.band(out_start, out_end, "хранилище недоступно", ALARM)
    died, declared = run.event("pod_died"), run.event("pod_declared_dead")
    dead, slow = run.s["dead_pod"], run.s["slow_pod"]
    if died:
        chart.marker(died["minute"], f"{dead} умер", ALARM)
    if declared:
        chart.marker(declared["minute"], f"{dead} признан мёртвым", ALARM)
    for h in run.doc["hours"]:
        if h["exported_minute"] is not None:
            chart.marker(h["exported_minute"], f"час {h['hour']} → silver", SILVER)

    # Pods that behaved identically share one line and one label.
    groups: list[list[str]] = []
    for pod in pods:
        if pod in (dead, slow):
            continue
        same = next((g for g in groups if cols[g[0]] == cols[pod]), None)
        (same.append(pod) if same else groups.append([pod]))
    # Deviations are drawn under the common lines, so only the part that differs gets its own colour.
    chart.line(cols[slow], GOLD, 6)
    for g in groups:
        chart.line(cols[g[0]], MUTED, 5)

    for g in groups:
        top_m, top_v = max(cols[g[0]], key=lambda p: (p[1] or 0, -p[0]))
        chart.note(top_m, top_v, f"{', '.join(g)}:\nвыгрузили сразу", MUTED, anchor="end", dx=-34, dy=-6)

    slow_col = cols[slow]
    slow_peak_m, slow_peak = max(slow_col, key=lambda p: (p[1] or 0, p[0]))
    half = next(((m, v) for m, v in slow_col if m > slow_peak_m and v is not None and v <= slow_peak * 0.55), None)
    if half:
        chart.note(half[0], half[1], f"{slow}: медленно разгребает хвост", GOLD, dx=22, dy=-22)

    if died:
        last = [(m, v) for m, v in cols[dead] if v is not None and m <= died["minute"]]
        if last:
            m, v = last[-1]
            chart.dot(m, v, ALARM, cross=True)
            chart.note(m, v, f"{dead}: {num(run.doc['volumes']['lost_on_death'])} тел\nпропали с диском",
                       ALARM, anchor="end", dx=-26, dy=-6)
    return chart.svg("Длина спула каждого пода по минутам")


def chart_watermark(run: Run) -> str:
    now = [(m, m + 1.0) for m, _ in run.time_col("watermark")]
    wm = run.time_col("watermark")
    traces = run.time_col("read_until_traces")
    y_top = run.total + 1
    chart = Chart(x_max=run.total, y_max=y_top, plot_h=560,
                  y_ticks=[], y_fmt=hhmm)
    for hour in range(1, int(y_top) // 60 + 1):
        chart.hline(hour * 60)
    chart.y_ticks = [h * 60 for h in range(0, int(y_top) // 60 + 1)]

    out_start, _ = run.s["store_outage"]
    plateau = next((v for m, v in wm if m == out_start), None)
    if plateau is not None:
        # Seconds-level steps while pods flush do not end the plateau, a minute does.
        end = next((m for m, v in wm if m > out_start and v - plateau >= 1), run.total)
        chart.band(out_start, end, "сбой: водяной знак стоит", ALARM)
    p_start, p_end = run.s["traces_pause"]
    chart.band(p_start, p_end, "traces на паузе", MUTED)
    declared = run.event("pod_declared_dead")
    if declared:
        chart.marker(declared["minute"], f"{run.s['dead_pod']} признан мёртвым", ALARM)

    chart.line(traces, BRONZE, 10, opacity=0.9)
    chart.line(wm, GOLD, 5)
    chart.line(now, TEXT, 2.5, dash="10 9", opacity=0.85)

    near_end = int(run.total * 0.86)
    chart.note(near_end, near_end + 1, "текущее время", TEXT, anchor="end", dx=-18, dy=-14)
    if plateau is not None:
        chart.note(out_start, plateau, "водяной знак", GOLD, dx=10, dy=44)
    held = next((v for m, v in traces if m == p_start), None)
    if held is not None:
        chart.note((p_start + p_end) / 2, held, "traces: прочитано до", BRONZE, anchor="middle", dy=46)
    return chart.svg("Текущее время, водяной знак и прогресс traces")


def chart_bronze(run: Run) -> str:
    objects = run.col("bronze_objects")
    peak_m, peak = max(objects, key=lambda p: (p[1], -p[0]))
    y_max, ticks = count_ticks(max(peak, 1))
    chart = Chart(x_max=run.total, y_max=y_max, plot_h=430, y_ticks=ticks, y_fmt=fmt_count)

    out_start, out_end = run.s["store_outage"]
    chart.band(out_start, out_end, "хранилище недоступно", ALARM)
    p_start, p_end = run.s["traces_pause"]
    chart.band(p_start, p_end, "traces на паузе", MUTED)
    for h in run.doc["hours"]:
        if h["cleaned_minute"] is not None:
            chart.marker(h["cleaned_minute"], f"час {h['hour']} удалён", BRONZE)

    chart.area(objects, BRONZE, 0.18)
    chart.line(objects, BRONZE, 5)
    peak_bytes = next(int(r["bronze_bytes"]) for r in run.metrics if int(r["minute"]) == peak_m)
    chart.dot(peak_m, peak, BRONZE)
    chart.note(peak_m, peak, f"пик {num(int(peak))} объектов, {mb(peak_bytes)}", TEXT,
               anchor="end", dx=-18, dy=-14, weight=500)
    return chart.svg("Объектов в bronze по минутам")


# ---------- HTML ----------

CSS = f"""
* {{ box-sizing: border-box; }}
html, body {{ margin: 0; background: {BG}; color: {TEXT}; }}
body {{ font-family: {SANS}; width: 1600px; margin: 0 auto; -webkit-font-smoothing: antialiased; }}
.mono, td.num, .big {{ font-family: {MONO}; font-variant-numeric: tabular-nums; }}
header, section, footer {{ padding: 40px 56px; background: {BG}; }}
header {{ padding-top: 56px; padding-bottom: 8px; }}
h1 {{ font-size: 46px; line-height: 1.15; margin: 0 0 14px; font-weight: 700; letter-spacing: -0.01em; }}
h1 .layer-b {{ color: {BRONZE}; }} h1 .layer-s {{ color: {SILVER}; }} h1 .layer-g {{ color: {GOLD}; }}
h2 {{ font-size: 38px; line-height: 1.2; margin: 0 0 10px; font-weight: 700; }}
.lead {{ font-size: 24px; line-height: 1.4; color: {MUTED}; margin: 0 0 22px; max-width: 1400px; }}
.meta {{ font-size: 22px; color: {MUTED}; }}
.meta code {{ color: {TEXT}; font-family: {MONO}; }}
.cards {{ display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 20px; }}
.card {{ border: 1px solid {GRID}; border-top: 6px solid var(--accent); border-radius: 14px;
        padding: 24px 26px 26px; background: #131820; }}
.card .what {{ font-size: 21px; color: {MUTED}; margin-bottom: 16px; line-height: 1.3; min-height: 56px; }}
.card .big {{ font-size: 64px; line-height: 1; font-weight: 700; color: var(--accent); }}
.card .big small {{ font-family: {SANS}; font-size: 28px; font-weight: 600; margin-left: 10px; }}
.card .how {{ font-size: 21px; color: {TEXT}; margin-top: 16px; line-height: 1.35; }}
.card .how .mono {{ color: {TEXT}; }}
svg {{ display: block; }}
svg text {{ font-family: {SANS}; }}
svg text.mono {{ font-family: {MONO}; }}
svg text.halo {{ paint-order: stroke; stroke: {BG}; stroke-width: 9px; stroke-linejoin: round; }}
table {{ border-collapse: collapse; font-size: 24px; white-space: nowrap; }}
th {{ text-align: left; color: {MUTED}; font-weight: 600; font-size: 20px; padding: 10px 28px 12px 0;
      border-bottom: 2px solid {GRID}; }}
td {{ padding: 12px 28px 12px 0; border-bottom: 1px solid {GRID}; }}
td.num, th.num {{ text-align: right; }}
td.lost {{ color: {ALARM}; font-weight: 700; }}
td.dim {{ color: {MUTED}; }}
.checks {{ list-style: none; padding: 0; margin: 0; display: grid; gap: 14px; }}
.checks li {{ font-size: 28px; display: flex; align-items: center; gap: 22px; }}
.badge {{ font-family: {MONO}; font-weight: 700; font-size: 22px; padding: 6px 14px; border-radius: 8px;
          min-width: 86px; text-align: center; }}
.pass {{ color: {BG}; background: {GOLD}; }}
.fail {{ color: {BG}; background: {ALARM}; }}
.gold-grid {{ display: grid; grid-template-columns: 1.15fr 1fr; gap: 28px 64px; }}
.gold-grid .wide {{ grid-column: 1 / -1; }}
h3 {{ font-size: 24px; margin: 0 0 12px; color: {GOLD}; font-family: {MONO}; font-weight: 600; }}
.gold-grid table {{ font-size: 21px; }}
footer {{ font-size: 20px; color: {MUTED}; padding-bottom: 56px; }}
footer code {{ font-family: {MONO}; color: {TEXT}; }}
"""


def card(accent: str, what: str, big: str, how: str) -> str:
    return (f'<div class="card" style="--accent:{accent}"><div class="what">{what}</div>'
            f'<div class="big">{big}</div><div class="how">{how}</div></div>')


def html_table(headers: list[str], rows: list[list], numeric: set[int], classes=None) -> str:
    head = "".join(f'<th class="num">{escape(h)}</th>' if i in numeric else f"<th>{escape(h)}</th>"
                   for i, h in enumerate(headers))
    body = []
    for r_i, row in enumerate(rows):
        cells = []
        for i, value in enumerate(row):
            cls = ["num"] if i in numeric else []
            if classes:
                cls += classes(r_i, i, value)
            text = num(value) if isinstance(value, int) and not isinstance(value, bool) else str(value)
            if isinstance(value, float):
                text = dec(value, 4)
            cells.append(f'<td class="{" ".join(cls)}">{escape(text)}</td>')
        body.append("<tr>" + "".join(cells) + "</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def render(run: Run) -> str:
    doc, s, vol = run.doc, run.s, run.doc["volumes"]
    checks = doc["checks"]
    passed = sum(c["ok"] for c in checks)
    lost = vol["lost_on_death"]
    named = sum(h["lost"] for h in doc["hours"])
    ratio_db = vol["baseline_db_bytes"] / max(vol["facts_db_bytes"], 1)
    ratio_zstd = vol["raw_body_bytes"] / max(vol["stored_body_bytes"], 1)
    hours_load = s["minutes"] // 60

    summary = "".join([
        card(BRONZE, "генераций записано", num(vol["generations"]),
             f"{len(s['pods'])} пода, {hours_load} ч нагрузки"),
        card(GOLD, "база фактов меньше «всё в одной таблице»",
             f"{dec(ratio_db, 0)}<small>раз</small>",
             f'<span class="mono">{mb(vol["baseline_db_bytes"])} → {mb(vol["facts_db_bytes"])}</span>'),
        card(SILVER, "тела в хранилище сжаты zstd", f"{dec(ratio_zstd)}<small>раза</small>",
             f'<span class="mono">{mb(vol["raw_body_bytes"])} → {mb(vol["stored_body_bytes"])}</span>'),
        card(ALARM, f"потеряно тел, все у{NBSP}{escape(s['dead_pod'])}", num(lost),
             f"все названы в{NBSP}<span class=\"mono\">content_lost</span>" if named == lost
             else f"в <span class=\"mono\">content_lost</span> названо {num(named)}"),
        card(GOLD if passed == len(checks) else ALARM, "проверки",
             f"{passed}/{len(checks)}<small>PASS</small>",
             "ничего не потерялось незаметно" if passed == len(checks) else "есть FAIL, см. ниже"),
    ])

    def hour_class(r: int, i: int, value) -> list[str]:
        if i == 3 and value:
            return ["lost"]
        return ["dim"] if value == "—" else []

    hours = html_table(
        ["час", "в silver", "строк", "потеряно тел", "bronze удалён", "объектов удалено"],
        [[h["hour"],
          minute_label(h["exported_minute"]) if h["exported_minute"] is not None else "—",
          h["rows"], h["lost"],
          minute_label(h["cleaned_minute"]) if h["cleaned_minute"] is not None else "—",
          h["deleted_objects"]] for h in doc["hours"]],
        numeric={1, 2, 3, 4, 5}, classes=hour_class,
    )
    check_items = "".join(
        f'<li><span class="badge {"pass" if c["ok"] else "fail"}">{"PASS" if c["ok"] else "FAIL"}</span>'
        f'{escape(c["name"])}</li>' for c in checks)

    gold_blocks = []
    for i, (name, t) in enumerate(doc["gold"].items()):
        numeric = {j for j, v in enumerate(t["rows"][0]) if isinstance(v, (int, float))} if t["rows"] else set()

        def gold_class(r: int, j: int, value, headers=t["headers"]) -> list[str]:
            return ["lost"] if headers[j] == "content_lost" and value else []

        gold_blocks.append(f'<div class="{"wide" if i == 0 else ""}"><h3>gold/{escape(name)}.csv</h3>'
                           f'{html_table(t["headers"], t["rows"], numeric, gold_class)}</div>')

    out_start, out_end = s["store_outage"]
    p_start, p_end = s["traces_pause"]
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=1600">
<title>Отчёт прогона: медальонная архитектура под потоком</title>
<style>{CSS}</style>
</head>
<body>
<header id="title">
<h1>Медальонная архитектура под потоком: <span class="layer-b">bronze</span> → <span class="layer-s">silver</span> → <span class="layer-g">gold</span></h1>
<div class="meta">Отчёт прогона <code>{escape(doc["command"])}</code> · синтетические данные, seed {s["seed"]} · время симуляции {minute_label(run.total)}</div>
</header>

<section id="summary">
<div class="cards">{summary}</div>
</section>

<section id="chart-spool">
<h2>Спул пода копит тела, пока хранилище недоступно</h2>
<p class="lead">Сколько тел лежит в локальном спуле каждого пода. Сбой хранилища {minute_label(out_start)}–{minute_label(out_end)}:
спулы растут, запросы не ждут. {escape(s["dead_pod"])} умирает вместе с диском, {escape(s["slow_pod"])} выгружает медленнее, чем пишет новые тела.</p>
{chart_spool(run)}
</section>

<section id="chart-watermark">
<h2>Водяной знак: докуда bronze полон</h2>
<p class="lead">Знак — минимум меток живых подов. Пунктир — границы часов: час уходит в silver, когда знак пересёк его конец.
Потребитель traces на паузе {minute_label(p_start)}–{minute_label(p_end)} и держит очистку bronze.</p>
{chart_watermark(run)}
</section>

<section id="chart-bronze">
<h2>Bronze — буфер, а не архив</h2>
<p class="lead">Объектов в объектном хранилище. Час удаляется, только когда его прочитали все потребители
и прошёл срок хранения ({s["retention_minutes"]}{NBSP}мин).</p>
{chart_bronze(run)}
</section>

<section id="hours">
<h2>Часы bronze</h2>
{hours}
</section>

<section id="checks">
<h2>Проверки</h2>
<ul class="checks">{check_items}</ul>
</section>

<section id="gold">
<h2>Gold</h2>
<div class="gold-grid">{"".join(gold_blocks)}</div>
</section>

<footer>Пересобрать отчёт из <code>data/metrics.csv</code> и <code>data/run.json</code>: <code>python -m lab report</code></footer>
</body>
</html>
"""


def build_report(data_dir: Path) -> Path:
    doc = json.loads((data_dir / "run.json").read_text(encoding="utf-8"))
    metrics = load_metrics(data_dir / "metrics.csv")
    run = Run(doc, metrics, parse_ts(doc["start"]))
    path = data_dir / "report.html"
    path.write_text(render(run), encoding="utf-8")
    return path
