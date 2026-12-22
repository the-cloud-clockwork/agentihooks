import math
from typing import Any, cast

TYPES = {"table", "bar", "line", "area", "pie", "doughnut", "scatter", "candlestick", "heatmap", "stat"}
LABELLED = {"bar", "line", "area", "pie", "doughnut"}
PIE = {"pie", "doughnut"}


def number(value: object, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")


def array(value: object, message: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(message)
    return cast(list[Any], value)


def object_data(value: object, message: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(message)
    return cast(dict[str, Any], value)


def table(panel: dict[str, Any], label: str) -> None:
    message = f"{label}: table needs columns and rows arrays"
    columns, rows = array(panel.get("columns"), message), array(panel.get("rows"), message)
    if not columns:
        raise ValueError(message)
    keys: set[str] = set()
    checked: list[dict[str, Any]] = []
    for raw in columns:
        column = object_data(raw, f"{label}: columns need text key and label")
        if not isinstance(column.get("key"), str) or not isinstance(column.get("label"), str):
            raise ValueError(f"{label}: columns need text key and label")
        if column["key"] in keys:
            raise ValueError(f"{label}: duplicate column key {column['key']}")
        keys.add(column["key"])
        if column.get("format", "text") not in {"text", "number", "money", "percent"}:
            raise ValueError(f"{label}: unknown column format")
        if not isinstance(column.get("decimals", 2), int) or not 0 <= column.get("decimals", 2) <= 6:
            raise ValueError(f"{label}: decimals must be an integer from 0 to 6")
        checked.append(column)
    for raw in rows:
        row = object_data(raw, f"{label}: each row must be an object")
        for column in checked:
            value = row.get(column["key"])
            if column.get("format", "text") != "text" and value is not None:
                number(value, f"{label} column {column['key']}")


def heatmap(panel: dict[str, Any], label: str) -> None:
    message = f"{label}: heatmap needs x, y and matching values matrix"
    xs, ys, values = (array(panel.get(key), message) for key in ("x", "y", "values"))
    if not xs or not ys or len(values) != len(ys):
        raise ValueError(message)
    for raw in values:
        row = array(raw, f"{label}: heatmap row width must match x")
        if len(row) != len(xs):
            raise ValueError(f"{label}: heatmap row width must match x")
        for value in row:
            number(value, f"{label} heatmap value")
            if value < 0:
                raise ValueError(f"{label}: sequential heatmap values must be nonnegative")


def points(values: list[Any], kind: str, label: str) -> None:
    for value in values:
        if kind in {"scatter", "candlestick"}:
            point = object_data(value, f"{label}: points must be objects")
            for key in ("x", "y") if kind == "scatter" else ("x", "o", "h", "l", "c"):
                number(point.get(key), f"{label} point {key}")
            if (
                kind == "candlestick"
                and not point["l"] <= min(point["o"], point["c"]) <= max(point["o"], point["c"]) <= point["h"]
            ):
                raise ValueError(f"{label}: candle must satisfy low <= open/close <= high")
        else:
            number(value, f"{label} series value")
            if kind in PIE and value < 0:
                raise ValueError(f"{label}: pie values must be nonnegative")
    if kind in PIE and sum(values) <= 0:
        raise ValueError(f"{label}: pie total must be positive")


def chart(panel: dict[str, Any], label: str) -> None:
    kind = panel["type"]
    message = f"{label}: chart needs 1 to 3 series; facet additional series"
    series = array(panel.get("series"), message)
    if not series or len(series) > 3:
        raise ValueError(message)
    if kind in PIE and len(series) != 1:
        raise ValueError(f"{label}: pie and doughnut need one series")
    if kind in LABELLED:
        array(panel.get("labels"), f"{label}: labels array is required")
    if kind in PIE and len(panel["labels"]) > 3:
        raise ValueError(f"{label}: pie supports 3 categories; aggregate the rest into Other")
    names: set[str] = set()
    for raw in series:
        message = f"{label}: each series needs name and values"
        item = object_data(raw, message)
        if not isinstance(item.get("name"), str):
            raise ValueError(message)
        values = array(item.get("values"), message)
        if item["name"] in names:
            raise ValueError(f"{label}: series names must be unique")
        names.add(item["name"])
        if kind in LABELLED and len(values) != len(panel["labels"]):
            raise ValueError(f"{label}: values must match labels length")
        points(values, kind, label)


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


def validate(spec: object) -> dict[str, Any]:
    data = object_data(spec, "Specification must be an object")
    for key in ("title", "conclusion"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(f"Field '{key}' must be nonempty text")
    message = "Field 'panels' must be a nonempty array"
    panels = array(data.get("panels"), message)
    if not panels:
        raise ValueError(message)
    for index, raw in enumerate(panels):
        panel_data(object_data(raw, f"Panel {index + 1} must be an object"), f"Panel {index + 1}")
    notes = array(data.get("notes", []), "Sources and notes must be arrays")
    sources = array(data.get("sources", []), "Sources and notes must be arrays")
    if any(not isinstance(note, str) for note in notes):
        raise ValueError("Each note must be text")
    for raw in sources:
        message = "Sources need label and https URL"
        source = object_data(raw, message)
        if not isinstance(source.get("label"), str) or not str(source.get("url", "")).startswith("https://"):
            raise ValueError(message)
    return data
