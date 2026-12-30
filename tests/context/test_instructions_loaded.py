"""Each instruction file the harness loads during a session is one counted row of its injection trace."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import injection_trace, instructions_loaded

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path / "state")


def _load(path: Path, reason: str) -> None:
    event: dict[str, Any] = {"session_id": "s1", "hook_event_name": "InstructionsLoaded"}
    hook_manager.EVENT_HANDLERS["InstructionsLoaded"](
        {**event, "file_path": str(path), "memory_type": "Project", "load_reason": reason}
    )


@pytest.mark.feature("session-injection-measure")
def test_loads_are_counted_by_reason_with_their_characters(tmp_path: Path) -> None:
    rule = tmp_path / "rule.md"
    rule.write_text("é" * 30)
    for reason in ("path_glob_match", "path_glob_match", "compact"):
        _load(rule, reason)
    assert instructions_loaded.totals("s1") == {"path_glob_match": (2, 60), "compact": (1, 30)}
    row = injection_trace.trace("s1")[0]
    assert (row["layer"], row["source"], row["text"]) == (
        "instructions",
        str(rule),
        "Project loaded by path_glob_match",
    )


@pytest.mark.feature("session-injection-measure")
def test_the_start_load_is_recorded(tmp_path: Path) -> None:
    _load(tmp_path / "CLAUDE.md", "session_start")
    assert instructions_loaded.totals("s1") == {"session_start": (1, 0)}


@pytest.mark.feature("session-injection-measure")
def test_a_file_that_cannot_be_read_is_counted_without_characters(tmp_path: Path) -> None:
    _load(tmp_path / "gone.md", "include")
    assert instructions_loaded.totals("s1") == {"include": (1, 0)}


@pytest.mark.feature("session-injection-measure")
def test_the_base_settings_wire_every_reason() -> None:
    settings = json.loads((ROOT / "profiles" / "_base" / "settings.base.json").read_text())
    [group] = settings["hooks"]["InstructionsLoaded"]
    assert sorted(group["matcher"].split("|")) == [
        "compact",
        "include",
        "nested_traversal",
        "path_glob_match",
        "session_start",
    ]
    assert group["hooks"] == settings["hooks"]["PreCompact"][0]["hooks"]
