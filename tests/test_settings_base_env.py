import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_mcp_tool_schemas_always_load_on_demand():
    env = json.loads((ROOT / "profiles/_base/settings.base.json").read_text())["env"]
    assert env["ENABLE_TOOL_SEARCH"] == "true"


def test_auto_compact_fires_at_600k_tokens_for_every_profile_and_never_while_idle() -> None:
    base = json.loads((ROOT / "profiles/_base/settings.base.json").read_text())
    window = 600_000 + 33_000
    assert base["env"]["DISABLE_AUTO_COMPACT"] == "0"
    assert "DISABLE_COMPACT" not in base["env"]
    assert base["autoCompactWindow"] == window
    assert base["env"]["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == str(window)
    assert base["idleCompaction"] is False
