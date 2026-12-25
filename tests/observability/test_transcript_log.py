"""A tool call logs what its session's transcript gained since the call before."""

import json
from pathlib import Path

import pytest

from hooks import hook_manager
from hooks.observability import transcript

pytestmark = pytest.mark.unit


def _said(kind: str, text: str) -> str:
    return json.dumps({"type": kind, "message": {"content": [{"type": "text", "text": text}]}}) + "\n"


@pytest.fixture
def logged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    entries = list[tuple[str, str, str]]()
    monkeypatch.setattr(transcript, "LOG_TRANSCRIPT", True)
    monkeypatch.setattr(transcript, "POSITION_DIR", tmp_path / "positions")
    monkeypatch.setattr("hooks.common.log_transcript", lambda *entry: entries.append(entry))
    return entries


def _call(path: Path) -> None:
    hook_manager.on_post_tool_use(
        {
            "hook_event_name": "PostToolUse",
            "session_id": "transcript-log",
            "transcript_path": str(path),
            "tool_name": "Glob",
            "tool_input": {"pattern": "*.md"},
            "tool_response": {},
            "cwd": str(path.parent),
        }
    )


@pytest.mark.feature("transcript-log")
def test_a_tool_call_logs_each_new_transcript_entry_once(tmp_path: Path, logged: list[tuple[str, str, str]]) -> None:
    path = tmp_path / "session.jsonl"
    path.write_text(_said("user", "fix it") + _said("system", "hidden") + _said("assistant", "done"))
    _call(path)
    assert logged == [("transcript-log", "user", "fix it"), ("transcript-log", "assistant", "done")]
    with path.open("a") as grown:
        grown.write(_said("user", "thanks"))
    _call(path)
    assert logged[2:] == [("transcript-log", "user", "thanks")]


@pytest.mark.feature("transcript-log")
def test_a_tool_call_whose_transcript_is_not_written_yet_logs_nothing_and_misses_nothing_later(
    tmp_path: Path, logged: list[tuple[str, str, str]]
) -> None:
    path = tmp_path / "session.jsonl"
    _call(path)
    assert logged == []
    path.write_text(_said("user", "fix it"))
    _call(path)
    assert logged == [("transcript-log", "user", "fix it")]
