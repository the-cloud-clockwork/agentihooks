"""The Stop hook still keeps the digest of a session in the memory store."""

from pathlib import Path
from typing import Any

import pytest

from hooks.memory.store import MemoryStore
from tests.test_hook_manager import brain_dispatch as brain_dispatch
from tests.test_transcript_records import CLAUDE, CODEX

pytestmark = pytest.mark.unit


@pytest.mark.feature("memory-stop-auto-save")
@pytest.mark.parametrize("transcript", [CLAUDE, CODEX], ids=["claude", "codex"])
def test_a_stop_saves_the_session_digest(
    brain_dispatch: Any, transcript: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks import config
    from hooks.hook_manager import EVENT_HANDLERS

    monkeypatch.setattr(config, "MEMORY_AUTO_SAVE", True)
    monkeypatch.setattr("hooks.memory.store.AGENTIHOOKS_HOME", tmp_path / "memories")

    EVENT_HANDLERS["Stop"]({"session_id": "kept", "transcript_path": str(transcript), "last_assistant_message": ""})
    jobs = [call for call in brain_dispatch.call_args_list if call.kwargs.get("task_name") == "auto_save"]
    assert len(jobs) == 1
    save, *arguments = jobs[0].args
    save(*arguments)

    [memory] = MemoryStore().recall(session_id="kept")
    assert (memory.source, memory.tags) == ("auto", ["auto", "session-summary"])
    assert memory.content.startswith("[Task] ") and "session: kept" in memory.content
