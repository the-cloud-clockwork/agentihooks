#!/usr/bin/env python3
import argparse
import html
import json
import sys
from pathlib import Path

from scripts.lifecycle.html_spec import validate


def render(spec: dict, output: str | Path) -> Path:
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
    page = page.replace("__PALETTE__", assets.joinpath("palette.css").read_text())
    page = page.replace("__SPEC__", payload)
    if all(panel["type"] in {"table", "stat", "heatmap"} for panel in spec["panels"]):
        page = page.replace(
            '<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.8/dist/chart.umd.min.js"></script>',
            "",
        )
        page = page.replace(
            '<script src="https://cdn.jsdelivr.net/npm/chartjs-chart-financial@0.2.1/dist/chartjs-chart-financial.min.js"></script>',
            "",
        )
    elif not any(panel["type"] == "candlestick" for panel in spec["panels"]):
        page = page.replace(
            '<script src="https://cdn.jsdelivr.net/npm/chartjs-chart-financial@0.2.1/dist/chartjs-chart-financial.min.js"></script>',
            "",
        )
    if len(page.encode("utf-8")) > 16 * 1024 * 1024:
        raise ValueError("Rendered HTML exceeds the 16 MiB artifact limit; reduce the dataset")
    output = Path(output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(page)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="Render ten HTML primitives from a JSON specification")
    parser.add_argument("--spec", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        spec = json.loads(Path(args.spec).expanduser().read_text())
        output = render(spec, args.output)
    except (OSError, ValueError, TypeError) as exc:
        print(
            f"Render failed: {exc}. Correct the specification or output permissions and rerun.",
            file=sys.stderr,
        )
        return 1
    print(json.dumps({"file": str(output), "panels": len(spec["panels"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
