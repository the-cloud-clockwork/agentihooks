import importlib.util
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.feature("durable-html-pages")
SKILL = Path(__file__).resolve().parents[2] / "profiles/package/skills/create-html-artifact"


def renderer() -> Any:
    spec = importlib.util.spec_from_file_location("artifact_render", SKILL / "scripts/render.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.feature("durable-html-pages")
def test_table_rendering_preserves_escaping_and_grid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HTML_HOME", str(tmp_path / "permanent"))
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    spec = {
        "title": "Report",
        "conclusion": "Kept",
        "panels": [
            {
                "type": "table",
                "title": "Rows",
                "columns": [{"key": "name", "label": "Name"}],
                "rows": [{"name": "</script><script>alert(1)</script>"}],
            }
        ],
    }
    page = renderer().render(spec, tmp_path / "index.html", repository=tmp_path).read_text()
    payload = page.split('<script id="spec" type="application/json">')[1].split("</script>")[0]
    assert json.loads(payload) == spec
    assert "</script>" not in payload
    assert "grid-template-columns:repeat(2,minmax(0,1fr))" in page


TABLE = {"type": "table", "title": "Rows", "columns": [{"key": "name", "label": "Name"}], "rows": []}
LINE = {"type": "line", "title": "Trend", "labels": ["A"], "series": [{"name": "Trend", "values": [1]}]}
CANDLES = {
    "type": "candlestick",
    "title": "Price",
    "series": [{"name": "Price", "values": [{"x": 1, "o": 2, "h": 4, "l": 1, "c": 3}]}],
}
CHART_FILE = "chart.js@4.4.8/dist/chart.umd.js"
FINANCIAL_FILE = "chartjs-chart-financial@0.2.1/dist/chartjs-chart-financial.min.js"


@pytest.mark.parametrize("panel,files", [(TABLE, []), (LINE, [CHART_FILE]), (CANDLES, [CHART_FILE, FINANCIAL_FILE])])
@pytest.mark.feature("durable-html-pages")
def test_a_page_applies_its_palette_and_loads_only_the_pinned_scripts_it_needs(
    panel: dict[str, Any], files: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HTML_HOME", str(tmp_path / "permanent"))
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    spec = {"title": "Report", "conclusion": "Kept", "panels": [panel]}
    page = renderer().render(spec, tmp_path / "index.html", repository=tmp_path).read_text()
    style = re.sub(r"/\*.*?\*/", "", page.split("<style>")[1].split("</style>")[0], flags=re.S)
    assert (SKILL / "assets/palette.css").read_text() in style
    assert "__PALETTE__" not in page
    tags = re.findall(r'<script src="https://cdn\.jsdelivr\.net/npm/([^"]+)"([^>]*)>', page)
    assert [file for file, _ in tags] == files
    assert all(re.fullmatch(r' integrity="sha384-[\w+/]{64}" crossorigin="anonymous"', rest) for _, rest in tags)
    assert page.count("cdn.jsdelivr.net") == len(files)


@pytest.mark.parametrize(
    "panel,match",
    [
        (
            {
                "type": "candlestick",
                "title": "Price",
                "series": [{"name": "Price", "values": [{"x": 1, "o": 5, "h": 4, "l": 1, "c": 3}]}],
            },
            "candle",
        ),
        (
            {"type": "line", "title": "Trend", "labels": ["A"], "series": [{"name": "Trend", "values": [1, 2]}]},
            "length",
        ),
        (
            {
                "type": "table",
                "title": "Costs",
                "columns": [{"key": "cost", "label": "Cost", "format": "money"}],
                "rows": [{"cost": "1"}],
            },
            "finite",
        ),
    ],
)
@pytest.mark.feature("durable-html-pages")
def test_renderer_preserves_invalid_data_refusal(panel: dict[str, Any], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        renderer().validate({"title": "Report", "conclusion": "Kept", "panels": [panel]})


@pytest.mark.feature("durable-html-pages")
def test_skill_reference_uses_the_permanent_service_contract() -> None:
    reference = (SKILL / "reference/specification.md").read_text()
    assert "http://127.0.0.1:8767" in reference
    assert "agentihooks-html-pages.service" in reference
    assert "Default port zero" not in reference
    assert "saved identity matches" not in reference
