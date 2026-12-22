#!/usr/bin/env python3
import argparse
import html
import json
import math
import sys
from pathlib import Path

TYPES = {
    "table",
    "bar",
    "line",
    "area",
    "pie",
    "doughnut",
    "scatter",
    "candlestick",
    "heatmap",
    "stat",
}


def number(value: object, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")


def validate(spec: dict) -> dict:
    if not isinstance(spec, dict):
        raise ValueError("Specification must be an object")
    for key in ("title", "conclusion"):
        if not isinstance(spec.get(key), str) or not spec[key].strip():
            raise ValueError(f"Field '{key}' must be nonempty text")
    panels = spec.get("panels")
    if not isinstance(panels, list) or not panels:
        raise ValueError("Field 'panels' must be a nonempty array")
    for i, panel in enumerate(panels):
        if not isinstance(panel, dict):
            raise ValueError(f"Panel {i + 1} must be an object")
        kind = panel.get("type")
        if kind not in TYPES:
            raise ValueError(f"Panel {i + 1}: unknown type {kind!r}; choose {', '.join(sorted(TYPES))}")
        if not isinstance(panel.get("title"), str) or not panel["title"].strip():
            raise ValueError(f"Panel {i + 1}: title is required")
        if kind == "table":
            columns, rows = panel.get("columns"), panel.get("rows")
            if not isinstance(columns, list) or not columns or not isinstance(rows, list):
                raise ValueError(f"Panel {i + 1}: table needs columns and rows arrays")
            keys = set()
            for column in columns:
                if (
                    not isinstance(column, dict)
                    or not isinstance(column.get("key"), str)
                    or not isinstance(column.get("label"), str)
                ):
                    raise ValueError(f"Panel {i + 1}: columns need text key and label")
                if column["key"] in keys:
                    raise ValueError(f"Panel {i + 1}: duplicate column key {column['key']}")
                keys.add(column["key"])
                if column.get("format", "text") not in {
                    "text",
                    "number",
                    "money",
                    "percent",
                }:
                    raise ValueError(f"Panel {i + 1}: unknown column format")
                if not isinstance(column.get("decimals", 2), int) or not 0 <= column.get("decimals", 2) <= 6:
                    raise ValueError(f"Panel {i + 1}: decimals must be an integer from 0 to 6")
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError(f"Panel {i + 1}: each row must be an object")
                for column in columns:
                    value = row.get(column["key"])
                    if column.get("format", "text") != "text" and value is not None:
                        number(value, f"Panel {i + 1} column {column['key']}")
        elif kind == "stat":
            if not isinstance(panel.get("value"), (str, int, float)):
                raise ValueError(f"Panel {i + 1}: stat needs a value")
            if not isinstance(panel["value"], str):
                number(panel["value"], f"Panel {i + 1} stat value")
        elif kind == "heatmap":
            xs, ys, values = panel.get("x"), panel.get("y"), panel.get("values")
            if (
                not isinstance(xs, list)
                or not xs
                or not isinstance(ys, list)
                or not ys
                or not isinstance(values, list)
                or len(values) != len(ys)
            ):
                raise ValueError(f"Panel {i + 1}: heatmap needs x, y and matching values matrix")
            for row in values:
                if not isinstance(row, list) or len(row) != len(xs):
                    raise ValueError(f"Panel {i + 1}: heatmap row width must match x")
                for value in row:
                    number(value, f"Panel {i + 1} heatmap value")
                    if value < 0:
                        raise ValueError(f"Panel {i + 1}: sequential heatmap values must be nonnegative")
        else:
            series = panel.get("series")
            if not isinstance(series, list) or not series or len(series) > 3:
                raise ValueError(f"Panel {i + 1}: chart needs 1 to 3 series; facet additional series")
            names = set()
            if kind in {"pie", "doughnut"} and len(series) != 1:
                raise ValueError(f"Panel {i + 1}: pie and doughnut need one series")
            if kind in {"bar", "line", "area", "pie", "doughnut"} and not isinstance(panel.get("labels"), list):
                raise ValueError(f"Panel {i + 1}: labels array is required")
            if kind in {"pie", "doughnut"} and len(panel["labels"]) > 3:
                raise ValueError(f"Panel {i + 1}: pie supports 3 categories; aggregate the rest into Other")
            for item in series:
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("name"), str)
                    or not isinstance(item.get("values"), list)
                ):
                    raise ValueError(f"Panel {i + 1}: each series needs name and values")
                if item["name"] in names:
                    raise ValueError(f"Panel {i + 1}: series names must be unique")
                names.add(item["name"])
                if kind in {"bar", "line", "area", "pie", "doughnut"} and len(item["values"]) != len(panel["labels"]):
                    raise ValueError(f"Panel {i + 1}: values must match labels length")
                for value in item["values"]:
                    if kind in {"scatter", "candlestick"}:
                        if not isinstance(value, dict):
                            raise ValueError(f"Panel {i + 1}: points must be objects")
                        for key in ("x", "y") if kind == "scatter" else ("x", "o", "h", "l", "c"):
                            number(value.get(key), f"Panel {i + 1} point {key}")
                        if (
                            kind == "candlestick"
                            and not value["l"]
                            <= min(value["o"], value["c"])
                            <= max(value["o"], value["c"])
                            <= value["h"]
                        ):
                            raise ValueError(f"Panel {i + 1}: candle must satisfy low <= open/close <= high")
                    else:
                        number(value, f"Panel {i + 1} series value")
                        if kind in {"pie", "doughnut"} and value < 0:
                            raise ValueError(f"Panel {i + 1}: pie values must be nonnegative")
                if kind in {"pie", "doughnut"} and sum(item["values"]) <= 0:
                    raise ValueError(f"Panel {i + 1}: pie total must be positive")
    if not isinstance(spec.get("sources", []), list) or not isinstance(spec.get("notes", []), list):
        raise ValueError("Sources and notes must be arrays")
    if any(not isinstance(note, str) for note in spec.get("notes", [])):
        raise ValueError("Each note must be text")
    for source in spec.get("sources", []):
        if (
            not isinstance(source, dict)
            or not isinstance(source.get("label"), str)
            or not str(source.get("url", "")).startswith("https://")
        ):
            raise ValueError("Sources need label and https URL")
    return spec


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
