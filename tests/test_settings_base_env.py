import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_mcp_tool_schemas_always_load_on_demand():
    env = json.loads((ROOT / "profiles/_base/settings.base.json").read_text())["env"]
    assert env["ENABLE_TOOL_SEARCH"] == "true"


def test_auto_compact_is_disabled_for_every_profile():
    base = json.loads((ROOT / "profiles/_base/settings.base.json").read_text())
    assert base["autoCompactWindow"] == 1000000
    assert base["env"]["DISABLE_AUTO_COMPACT"] == "1"
