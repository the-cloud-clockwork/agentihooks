import importlib.util
import json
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
