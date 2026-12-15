"""Slide images: screenshot every block of data/report.html into docs/media/.

    pip install -r requirements-media.txt
    python -m playwright install chromium
    python -m lab run
    python scripts/make_media.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BLOCKS = ("summary", "chart-spool", "chart-watermark", "chart-bronze", "checks")


def main() -> int:
    parser = argparse.ArgumentParser(description="Снимки блоков отчёта для слайдов")
    parser.add_argument("--report", type=Path, default=ROOT / "data" / "report.html")
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "media")
    args = parser.parse_args()
    if not args.report.is_file():
        print(f"Нет {args.report}: сначала выполните python -m lab run")
        return 1
    args.out.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 900}, device_scale_factor=2)
        page.goto(args.report.resolve().as_uri())
        for block in BLOCKS:
            path = args.out / f"{block}.png"
            page.locator(f"#{block}").screenshot(path=path)
            print(path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path)
        path = args.out / "report.png"
        page.screenshot(path=path, full_page=True)
        print(path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path)
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
