"""Each refusal of the page specification says what is wrong, and data at its limits is accepted."""

import math
from typing import Any

import pytest

from scripts.lifecycle.html_spec import validate

P = "Panel 1"
TABLE = "Panel 1: table needs columns and rows arrays"
COLUMNS = "Panel 1: columns need text key and label"
DECIMALS = "Panel 1: decimals must be an integer from 0 to 6"
HEATMAP = "Panel 1: heatmap needs x, y and matching values matrix"
WIDTH = "Panel 1: heatmap row width must match x"
CHART = "Panel 1: chart needs 1 to 3 series; facet additional series"
SERIES = "Panel 1: each series needs name and values"
SOURCE = "Sources need label and https URL"
LISTS = "Sources and notes must be arrays"
CANDLE = "Panel 1: candle must satisfy low <= open/close <= high"
TOTAL = "Panel 1: pie total must be positive"


def page(*panels: Any, **changes: Any) -> dict[str, Any]:
    return {"title": "Report", "conclusion": "Kept", "panels": [*panels], **changes}


def table(rows: Any, **column: Any) -> dict[str, Any]:
    return {"type": "table", "title": "T", "columns": [{"key": "a", "label": "A", **column}], "rows": rows}


def heatmap(values: Any, x: Any = ("a", "b"), y: Any = ("c",)) -> dict[str, Any]:
    return {"type": "heatmap", "title": "H", "x": [*x], "y": [*y], "values": values}


def chart(kind: str, *values: Any, **changes: Any) -> dict[str, Any]:
    series = [{"name": f"s{place}", "values": found} for place, found in enumerate(values)]
    return {"type": kind, "title": "C", "labels": ["a", "b"], "series": series, **changes}


def candle(**changes: Any) -> dict[str, Any]:
    return chart("candlestick", [{"x": 1, "o": 2, "h": 4, "l": 1, "c": 3, **changes}])


@pytest.mark.parametrize(
    "panel",
    [
        table([{"a": "text"}, {}]),
        table([{"a": 1.5}, {"a": None}, {}], format="number", decimals=0),
        table([], format="money", decimals=6),
        table([], format="percent"),
        heatmap([[0, 1.5]]),
        *(chart(kind, [1, -2]) for kind in ("bar", "line", "area")),
        chart("line", [1, 2], [3, 4], [5, 6]),
        *(chart(kind, [0, 1]) for kind in ("pie", "doughnut")),
        chart("pie", [1, 2, 3], labels=["a", "b", "c"]),
        chart("scatter", [{"x": 1, "y": -2}, {"x": 0, "y": 0}], labels=None),
        candle(),
        candle(o=1, c=1, h=1),
        {"type": "stat", "title": "S", "value": "ok"},
        {"type": "stat", "title": "S", "value": 3},
        {"type": "stat", "title": "S", "value": 0.5},
    ],
)
@pytest.mark.feature("durable-html-pages")
def test_valid_data_is_returned_unchanged(panel: dict[str, Any]) -> None:
    spec = page(panel, notes=["n"], sources=[{"label": "l", "url": "https://a.b"}])
    assert validate(spec) is spec


@pytest.mark.parametrize(
    "panel,message",
    [
        ("text", "Panel 1 must be an object"),
        (
            {"type": "radar", "title": "R"},
            "Panel 1: unknown type 'radar'; choose area, bar, candlestick, doughnut, heatmap, line, pie, scatter, stat, table",
        ),
        ({"type": "stat", "value": 1}, f"{P}: title is required"),
        ({"type": "stat", "title": "  ", "value": 1}, f"{P}: title is required"),
        ({"type": "stat", "title": "S"}, f"{P}: stat needs a value"),
        ({"type": "stat", "title": "S", "value": math.nan}, f"{P} stat value must be a finite number"),
        ({"type": "stat", "title": "S", "value": True}, f"{P} stat value must be a finite number"),
        ({"type": "table", "title": "T", "rows": []}, TABLE),
        ({"type": "table", "title": "T", "columns": [], "rows": []}, TABLE),
        (table(None), TABLE),
        ({"type": "table", "title": "T", "columns": ["a"], "rows": []}, COLUMNS),
        (table([], key=1), COLUMNS),
        (table([], label=1), COLUMNS),
        (
            {"type": "table", "title": "T", "columns": [{"key": "a", "label": "A"}] * 2, "rows": []},
            f"{P}: duplicate column key a",
        ),
        (table([], format="date"), f"{P}: unknown column format"),
        (table([], decimals=-1), DECIMALS),
        (table([], decimals=7), DECIMALS),
        (table([], decimals=1.0), DECIMALS),
        (table(["row"]), f"{P}: each row must be an object"),
        (table([{"a": "1"}], format="number"), f"{P} column a must be a finite number"),
        (heatmap(None), HEATMAP),
        (heatmap([], y=()), HEATMAP),
        (heatmap([[]], x=()), HEATMAP),
        (heatmap([[1, 2], [3, 4]]), HEATMAP),
        (heatmap(["ab"]), WIDTH),
        (heatmap([[1]]), WIDTH),
        (heatmap([[1, "2"]]), f"{P} heatmap value must be a finite number"),
        (heatmap([[1, -1]]), f"{P}: sequential heatmap values must be nonnegative"),
        (chart("line", series=None), CHART),
        (chart("line"), CHART),
        (chart("line", [1, 2], [1, 2], [1, 2], [1, 2]), CHART),
        (chart("pie", [1, 2], [1, 2]), f"{P}: pie and doughnut need one series"),
        (chart("doughnut", [1, 2], [1, 2]), f"{P}: pie and doughnut need one series"),
        (chart("bar", [1, 2], labels=None), f"{P}: labels array is required"),
        (
            chart("pie", [1, 2, 3, 4], labels=["a", "b", "c", "d"]),
            f"{P}: pie supports 3 categories; aggregate the rest into Other",
        ),
        (chart("line", series=["s"]), SERIES),
        (chart("line", series=[{"values": [1, 2]}]), SERIES),
        (chart("line", series=[{"name": "s"}]), SERIES),
        (chart("line", series=[{"name": "s", "values": [1, 2]}] * 2), f"{P}: series names must be unique"),
        (chart("area", [1]), f"{P}: values must match labels length"),
        (chart("line", [1, math.inf]), f"{P} series value must be a finite number"),
        (chart("pie", [3, -1]), f"{P}: pie values must be nonnegative"),
        (chart("pie", [0, 0]), TOTAL),
        (chart("doughnut", [0, 0]), TOTAL),
        (chart("scatter", [1]), f"{P}: points must be objects"),
        (chart("scatter", [{"y": 1}]), f"{P} point x must be a finite number"),
        (chart("scatter", [{"x": 1}]), f"{P} point y must be a finite number"),
        *((candle(**{key: None}), f"{P} point {key} must be a finite number") for key in "xohlc"),
        (candle(l=2.5), CANDLE),
        (candle(h=2.5), CANDLE),
    ],
)
@pytest.mark.feature("durable-html-pages")
def test_a_wrong_panel_is_refused_with_its_reason(panel: Any, message: str) -> None:
    with pytest.raises(ValueError) as refused:
        validate(page(panel))
    assert str(refused.value) == message


@pytest.mark.parametrize(
    "spec,message",
    [
        ([], "Specification must be an object"),
        (page(title=1), "Field 'title' must be nonempty text"),
        (page(title=" "), "Field 'title' must be nonempty text"),
        (page(conclusion=None), "Field 'conclusion' must be nonempty text"),
        (page(conclusion=""), "Field 'conclusion' must be nonempty text"),
        (page(), "Field 'panels' must be a nonempty array"),
        (page(panels={}), "Field 'panels' must be a nonempty array"),
        (page({"type": "stat", "title": "S", "value": 1}, "second"), "Panel 2 must be an object"),
        (page({"type": "stat", "title": "S", "value": 1}, {"type": "stat"}), "Panel 2: title is required"),
        (page({"type": "stat", "title": "S", "value": 1}, notes="n"), LISTS),
        (page({"type": "stat", "title": "S", "value": 1}, sources="s"), LISTS),
        (page({"type": "stat", "title": "S", "value": 1}, notes=["n", 1]), "Each note must be text"),
        (page({"type": "stat", "title": "S", "value": 1}, sources=["s"]), SOURCE),
        (page({"type": "stat", "title": "S", "value": 1}, sources=[{"url": "https://a.b"}]), SOURCE),
        (page({"type": "stat", "title": "S", "value": 1}, sources=[{"label": "l"}]), SOURCE),
        (page({"type": "stat", "title": "S", "value": 1}, sources=[{"label": "l", "url": "http://a.b"}]), SOURCE),
    ],
)
@pytest.mark.feature("durable-html-pages")
def test_a_wrong_page_is_refused_with_its_reason(spec: Any, message: str) -> None:
    with pytest.raises(ValueError) as refused:
        validate(spec)
    assert str(refused.value) == message


@pytest.mark.feature("durable-html-pages")
def test_notes_and_sources_may_be_left_out() -> None:
    spec = page({"type": "stat", "title": "S", "value": 1})
    assert validate(spec) is spec
