"""Command line: `python -m lab run`, `python -m lab gold` and `python -m lab report`."""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from .config import SMALL, Settings
from .gold import build_gold, silver_counts
from .pipeline import RunResult, minute_label, run
from .report import build_report, save_run


def mb(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} МБ"


def table(headers: list[str], rows: list[tuple]) -> str:
    cells = [[str(h) for h in headers]] + [[str(v) for v in row] for row in rows]
    widths = [max(len(r[i]) for r in cells) for i in range(len(headers))]
    lines = ["  ".join(c.ljust(w) for c, w in zip(row, widths)) for row in cells]
    lines.insert(1, "  ".join("-" * w for w in widths))
    return "\n".join(lines)


def print_run(result: RunResult) -> None:
    print("\n== Хронология (время симуляции) ==")
    for e in result.events:
        print(f"  {minute_label(e.minute):>6}  {e.text}")

    print("\n== Часы bronze ==")
    print(table(
        ["час", "в silver", "строк", "потеряно тел", "bronze удалён", "объектов"],
        [(f"{h.hour:%H}:00",
          minute_label(h.exported_minute) if h.exported_minute is not None else "—",
          h.rows, h.lost,
          minute_label(h.cleaned_minute) if h.cleaned_minute is not None else "—",
          h.deleted_objects) for h in result.hours],
    ))

    ratio_db = result.baseline_db_bytes / max(result.facts_db_bytes, 1)
    ratio_zstd = result.raw_body_bytes / max(result.stored_body_bytes, 1)
    print("\n== Объёмы ==")
    print(f"  генераций:                         {result.generations}")
    print(f"  база «всё в одной таблице»:        {mb(result.baseline_db_bytes)}")
    print(f"  база фактов (bronze):              {mb(result.facts_db_bytes)}  → меньше в {ratio_db:.0f} раз")
    print(f"  тела как есть:                     {mb(result.raw_body_bytes)}")
    print(f"  тела в объектном хранилище (zstd): {mb(result.stored_body_bytes)}  → сжатие в {ratio_zstd:.1f} раза")
    print(f"  срабатываний предохранителя:       {result.breaker_trips}")


def print_gold(data_dir: Path) -> dict[str, tuple[list[str], list[tuple]]]:
    gold = build_gold(data_dir)
    for name, (headers, rows) in gold.items():
        print(f"\n== gold/{name}.csv ==")
        print(table(headers, rows))
    return gold


def checks(settings: Settings, result: RunResult) -> list[tuple[str, bool]]:
    total, lost_by_pod = silver_counts(settings.data_dir)
    return [
        ("все часы попали в silver", all(h.exported_minute is not None for h in result.hours)),
        ("в silver столько же строк, сколько фактов", total == result.generations),
        ("тела потеряны только у умершего пода", set(lost_by_pod) <= {settings.dead_pod}),
        ("каждое потерянное тело названо в content_lost",
         lost_by_pod.get(settings.dead_pod, 0) == result.lost_on_death),
        ("bronze удаляется: хотя бы один час очищен", any(h.cleaned_minute is not None for h in result.hours)),
        ("очистка ждала самого медленного потребителя",
         any(h.cleaned_minute is not None and h.cleaned_minute >= settings.traces_pause[1] for h in result.hours)),
        ("база фактов хотя бы в 5 раз меньше базы «всё в одной таблице»",
         result.baseline_db_bytes >= 5 * result.facts_db_bytes),
    ]


def main(argv: list[str] | None = None) -> int:
    # Windows consoles default to a legacy code page and fail on Cyrillic output.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m lab", description="Медальонная архитектура для логов LLM: практикум")
    sub = parser.add_subparsers(dest="command", required=True)
    run_cmd = sub.add_parser("run", help="прогнать симуляцию, собрать silver и gold, проверить результат")
    run_cmd.add_argument("--small", action="store_true", help="короткий прогон: 2 часа нагрузки вместо 4")
    run_cmd.add_argument("--data-dir", type=Path, default=Path("data"))
    gold_cmd = sub.add_parser("gold", help="пересобрать gold из готового silver")
    gold_cmd.add_argument("--data-dir", type=Path, default=Path("data"))
    report_cmd = sub.add_parser("report", help="пересобрать data/report.html из metrics.csv и run.json")
    report_cmd.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args(argv)

    if args.command == "gold":
        print_gold(args.data_dir)
        return 0
    if args.command == "report":
        missing = [name for name in ("metrics.csv", "run.json") if not (args.data_dir / name).is_file()]
        if missing:
            print(f"Нет {', '.join(missing)} в {args.data_dir.as_posix()}: сначала выполните python -m lab run")
            return 1
        print(f"Отчёт: {build_report(args.data_dir).as_posix()}")
        return 0

    settings = replace(SMALL if args.small else Settings(), data_dir=args.data_dir)
    result = run(settings)
    print_run(result)
    gold = print_gold(settings.data_dir)

    print("\n== Проверки ==")
    results = checks(settings, result)
    for name, ok in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")

    save_run(settings, "run --small" if args.small else "run", result, results, gold)
    print(f"\nОтчёт: {build_report(settings.data_dir).as_posix()}")
    return 0 if all(ok for _, ok in results) else 1


if __name__ == "__main__":
    sys.exit(main())
