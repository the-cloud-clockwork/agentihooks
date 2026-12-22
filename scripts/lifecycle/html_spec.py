import math
from typing import Any

TYPES = {"table", "bar", "line", "area", "pie", "doughnut", "scatter", "candlestick", "heatmap", "stat"}
LABELLED = {"bar", "line", "area", "pie", "doughnut"}
PIE = {"pie", "doughnut"}


def number(value: object, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")


def table(panel: dict[str, Any], label: str) -> None:
    columns, rows = panel.get("columns"), panel.get("rows")
    if not isinstance(columns, list) or not columns or not isinstance(rows, list):
        raise ValueError(f"{label}: table needs columns and rows arrays")
    keys: set[str] = set()
    for column in columns:
        if (
            not isinstance(column, dict)
            or not isinstance(column.get("key"), str)
            or not isinstance(column.get("label"), str)
        ):
            raise ValueError(f"{label}: columns need text key and label")
        if column["key"] in keys:
            raise ValueError(f"{label}: duplicate column key {column['key']}")
        keys.add(column["key"])
        if column.get("format", "text") not in {"text", "number", "money", "percent"}:
            raise ValueError(f"{label}: unknown column format")
        if not isinstance(column.get("decimals", 2), int) or not 0 <= column.get("decimals", 2) <= 6:
            raise ValueError(f"{label}: decimals must be an integer from 0 to 6")
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(f"{label}: each row must be an object")
        for column in columns:
            value = row.get(column["key"])
            if column.get("format", "text") != "text" and value is not None:
                number(value, f"{label} column {column['key']}")


def heatmap(panel: dict[str, Any], label: str) -> None:
    xs, ys, values = panel.get("x"), panel.get("y"), panel.get("values")
    if (
        not isinstance(xs, list)
        or not xs
        or not isinstance(ys, list)
        or not ys
        or not isinstance(values, list)
        or len(values) != len(ys)
    ):
        raise ValueError(f"{label}: heatmap needs x, y and matching values matrix")
    for row in values:
        if not isinstance(row, list) or len(row) != len(xs):
            raise ValueError(f"{label}: heatmap row width must match x")
        for value in row:
            number(value, f"{label} heatmap value")
            if value < 0:
                raise ValueError(f"{label}: sequential heatmap values must be nonnegative")


def points(values: list[Any], kind: str, label: str) -> None:
    for value in values:
        if kind in {"scatter", "candlestick"}:
            if not isinstance(value, dict):
                raise ValueError(f"{label}: points must be objects")
            for key in ("x", "y") if kind == "scatter" else ("x", "o", "h", "l", "c"):
                number(value.get(key), f"{label} point {key}")
            if (
                kind == "candlestick"
                and not value["l"] <= min(value["o"], value["c"]) <= max(value["o"], value["c"]) <= value["h"]
            ):
                raise ValueError(f"{label}: candle must satisfy low <= open/close <= high")
        else:
            number(value, f"{label} series value")
            if kind in PIE and value < 0:
                raise ValueError(f"{label}: pie values must be nonnegative")
    if kind in PIE and sum(values) <= 0:
        raise ValueError(f"{label}: pie total must be positive")


def chart(panel: dict[str, Any], label: str) -> None:
    kind, series = panel["type"], panel.get("series")
    if not isinstance(series, list) or not series or len(series) > 3:
        raise ValueError(f"{label}: chart needs 1 to 3 series; facet additional series")
    if kind in PIE and len(series) != 1:
        raise ValueError(f"{label}: pie and doughnut need one series")
    if kind in LABELLED and not isinstance(panel.get("labels"), list):
        raise ValueError(f"{label}: labels array is required")
    if kind in PIE and len(panel["labels"]) > 3:
        raise ValueError(f"{label}: pie supports 3 categories; aggregate the rest into Other")
    names: set[str] = set()
    for item in series:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("name"), str)
            or not isinstance(item.get("values"), list)
        ):
            raise ValueError(f"{label}: each series needs name and values")
        if item["name"] in names:
            raise ValueError(f"{label}: series names must be unique")
        names.add(item["name"])
        if kind in LABELLED and len(item["values"]) != len(panel["labels"]):
            raise ValueError(f"{label}: values must match labels length")
        points(item["values"], kind, label)


def panel_data(panel: dict[str, Any], label: str) -> None:
    kind = panel.get("type")
    if kind not in TYPES:
        raise ValueError(f"{label}: unknown type {kind!r}; choose {', '.join(sorted(TYPES))}")
    if not isinstance(panel.get("title"), str) or not panel["title"].strip():
        raise ValueError(f"{label}: title is required")
    if kind == "table":
        table(panel, label)
    elif kind == "heatmap":
        heatmap(panel, label)
    elif kind == "stat":
        if not isinstance(panel.get("value"), (str, int, float)):
            raise ValueError(f"{label}: stat needs a value")
        if not isinstance(panel["value"], str):
            number(panel["value"], f"{label} stat value")
    else:
        chart(panel, label)


def validate(spec: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("Specification must be an object")
    for key in ("title", "conclusion"):
        if not isinstance(spec.get(key), str) or not spec[key].strip():
            raise ValueError(f"Field '{key}' must be nonempty text")
    panels = spec.get("panels")
    if not isinstance(panels, list) or not panels:
        raise ValueError("Field 'panels' must be a nonempty array")
    for index, panel in enumerate(panels):
        if not isinstance(panel, dict):
            raise ValueError(f"Panel {index + 1} must be an object")
        panel_data(panel, f"Panel {index + 1}")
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
