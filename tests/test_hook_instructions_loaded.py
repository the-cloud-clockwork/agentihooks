import json
from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import injection_trace, instructions_loaded

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def state_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "state"
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", home)
    return home


def load(path: Path, reason: str, session: str = "session-one") -> None:
    payload: dict[str, Any] = {
        "hook_event_name": "InstructionsLoaded",
        "session_id": session,
        "file_path": str(path),
        "load_reason": reason,
        "memory_type": "Project",
    }
    hook_manager.EVENT_HANDLERS["InstructionsLoaded"](payload)


@pytest.mark.feature("instruction-load-logger")
def test_later_loads_keep_the_existing_trace_and_character_totals(tmp_path: Path) -> None:
    rule = tmp_path / "rule.md"
    rule.write_text("é猫", encoding="utf-8")
    load(rule, "include")
    load(rule, "include")
    load(rule, "compact", "session-two")

    assert instructions_loaded.totals("session-one") == {"include": (2, 4)}
    assert instructions_loaded.totals("session-two") == {"compact": (1, 2)}
    [first, second] = injection_trace.trace("session-one")
    assert first["locator"] == second["locator"] == {"path": str(rule), "reason": "include", "characters": 2}


@pytest.mark.feature("instruction-load-logger")
def test_registered_event_uses_the_hook_dispatcher() -> None:
    settings = json.loads((ROOT / "profiles/_base/settings.base.json").read_text())
    [registration] = settings["hooks"]["InstructionsLoaded"]
    assert registration["hooks"] == settings["hooks"]["PreCompact"][0]["hooks"]
