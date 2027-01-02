#!/usr/bin/env python3
import argparse
import html
import json
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from scripts.lifecycle import html_pages, html_service
from scripts.lifecycle.html_spec import TYPES as TYPES
from scripts.lifecycle.html_spec import number as number
from scripts.lifecycle.html_spec import validate as validate

CHART_SCRIPT = (
    '<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.8/dist/chart.umd.js"'
    ' integrity="sha384-sitkSLEO56SJYRloHWybrHos3JVvByQSlOZYJ1HiExytjxUlVOernDbpQcOgwtW8"'
    ' crossorigin="anonymous"></script>'
)
FINANCIAL_SCRIPT = (
    '<script src="https://cdn.jsdelivr.net/npm/chartjs-chart-financial@0.2.1/dist/chartjs-chart-financial.min.js"'
    ' integrity="sha384-OSSr3vjWsgL3ackkKviJxtoGYpsPeXSwIL4w5W3Ou3TXdA5pdIotbHwQEpFv7x/D"'
    ' crossorigin="anonymous"></script>'
)


def render(spec: dict[str, Any], output: str | Path, repository: Path | None = None, update: str = "") -> Path:
    validate(spec)
    assets = Path(__file__).resolve().parent.parent / "assets"
    payload = (
        json.dumps(spec, ensure_ascii=False, allow_nan=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    page = assets.joinpath("page.html").read_text()
    page = page.replace("__TITLE__", html.escape(spec["title"]))
    page = page.replace("/*__PALETTE__*/", assets.joinpath("palette.css").read_text())
    page = page.replace("__SPEC__", payload)
    if all(panel["type"] in {"table", "stat", "heatmap"} for panel in spec["panels"]):
        page = page.replace(CHART_SCRIPT, "").replace(FINANCIAL_SCRIPT, "")
    elif not any(panel["type"] == "candlestick" for panel in spec["panels"]):
        page = page.replace(FINANCIAL_SCRIPT, "")
    if len(page.encode("utf-8")) > 16 * 1024 * 1024:
        raise ValueError("Rendered HTML exceeds the 16 MiB artifact limit; reduce the dataset")
    output = Path(output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(page)
    saved = html_pages.save(output, repository or Path.cwd(), title=spec["title"], update=update)
    return Path(saved["file"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render and retain ten HTML primitives at a permanent local address")
    parser.add_argument("--spec", required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    parser.add_argument("--save-only", action="store_true")
    parser.add_argument("--update", metavar="SLUG", default="", help="Keep the existing private artifact bookmark")
    args = parser.parse_args(argv)
    try:
        spec = json.loads(Path(args.spec).expanduser().read_text())
        html_pages.root().mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".render-", dir=html_pages.root()) as staging:
            output = render(spec, args.output or Path(staging) / "index.html", args.repository, args.update)
        saved = next(page for page in html_pages.list_pages(args.repository) if page["file"] == str(output))
        served = shutil.which("systemctl") is not None
        scope = "opens only on this machine" if served else "saved on this machine, which runs no page service"
        if saved.get("artifact_url"):
            scope = "private artifact library, Zero Trust required"
        print(json.dumps(saved | {"panels": len(spec["panels"]), "scope": scope}, ensure_ascii=False))
        if served and not args.save_only:
            html_service.ensure_running()
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Render failed: {exc}. Saved pages remain in the permanent catalog.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
