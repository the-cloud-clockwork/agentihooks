import json
import re
from datetime import datetime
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


@pytest.mark.feature("instruction-load-logger")
@pytest.mark.parametrize("reason", ["session_start", "nested_traversal", "path_glob_match", "include", "compact"])
def test_loaded_files_append_exact_metadata_for_every_reason(tmp_path: Path, state_home: Path, reason: str) -> None:
    rule = tmp_path / "CLAUDE.md"
    rule.write_text("é猫", encoding="utf-8")
    load(rule, reason)
    load(rule, reason, "session-two")

    rows = [json.loads(line) for line in (state_home / "logs/instructions.jsonl").read_text().splitlines()]
    assert len(rows) == 2
    for row, session in zip(rows, ["session-one", "session-two"], strict=True):
        assert set(row) == {"session", "reason", "path", "chars", "at"}
        assert (row["session"], row["reason"], row["path"], row["chars"]) == (session, reason, str(rule), 2)
        assert datetime.fromisoformat(row["at"]).tzinfo is not None
    assert instructions_loaded.totals("session-one") == {reason: (1, 2)}


@pytest.mark.feature("instruction-load-logger")
def test_unreadable_instruction_still_has_a_load_record(tmp_path: Path, state_home: Path) -> None:
    load(tmp_path / "absent.md", "session_start")
    [row] = [json.loads(line) for line in (state_home / "logs/instructions.jsonl").read_text().splitlines()]
    assert row["chars"] is None
    assert instructions_loaded.totals("session-one") == {"session_start": (1, 0)}


@pytest.mark.feature("instruction-load-logger")
def test_base_settings_deliver_startup_loads() -> None:
    settings = json.loads((ROOT / "profiles/_base/settings.base.json").read_text())
    [registration] = settings["hooks"]["InstructionsLoaded"]
    assert re.fullmatch(registration.get("matcher", ".*"), "session_start")


@pytest.mark.feature("instruction-load-logger")
def test_profile_loaded_summarizes_only_the_requested_session(
    state_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.profiles import loaded
    from scripts.select_profile import dispatch

    path = state_home / "logs/instructions.jsonl"
    path.parent.mkdir(parents=True)
    rows = [
        {"session": session, "reason": reason, "path": "rule.md", "chars": chars, "at": "2026-12-28T22:00:00+00:00"}
        for session, reason, chars in [
            ("session-one", "include", 2),
            ("session-one", "include", 5),
            ("session-one", "session_start", 2),
            ("session-one", "compact", None),
            ("session-two", "include", 99),
        ]
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    assert loaded.totals("session-one") == {"compact": (1, 0), "include": (2, 7), "session_start": (1, 2)}
    assert dispatch(["profile", "loaded", "session-one"]) == 0
    assert capsys.readouterr().out == "Reason\tFiles\tChars\ncompact\t1\t0\ninclude\t2\t7\nsession_start\t1\t2\n"


@pytest.mark.feature("instruction-load-logger")
def test_profile_loaded_without_records_reports_an_empty_summary(capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.select_profile import dispatch

    assert dispatch(["profile", "loaded", "unknown-session"]) == 0
    assert capsys.readouterr().out == "Reason\tFiles\tChars\n"
