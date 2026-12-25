import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_mcp_tool_schemas_always_load_on_demand():
    env = json.loads((ROOT / "profiles/_base/settings.base.json").read_text())["env"]
    assert env["ENABLE_TOOL_SEARCH"] == "true"


def test_auto_compact_fires_at_900k_tokens_for_every_profile() -> None:
    base = json.loads((ROOT / "profiles/_base/settings.base.json").read_text())
    window = 900_000 + 20_000 + 13_000
    assert base["env"]["DISABLE_AUTO_COMPACT"] == "0"
    assert "DISABLE_COMPACT" not in base["env"]
    assert base["autoCompactWindow"] == window
    assert base["env"]["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == str(window)
