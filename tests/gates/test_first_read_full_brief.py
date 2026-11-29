from pathlib import Path
from typing import Any

import pytest

from scripts.gates import first_read
from scripts.gates.base import Call


@pytest.fixture(autouse=True)
def seated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "agentihooks"))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "proof")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@123-456")
    monkeypatch.delenv("AGENTIHOOKS_QUICK_SEAT", raising=False)


@pytest.mark.feature("first-read-full-brief")
@pytest.mark.parametrize("shape", ["metadata", "wrapper", "nested", "truncated", "nested-truncated"])
def test_incomplete_brief_keeps_session_unread(tmp_path: Path, shape: str) -> None:
    side = tmp_path / "tool-results" / "brief.txt"
    side.parent.mkdir()
    side.write_text("Seat eng-1@proof.\nHandoff:\nnone\nCulture:\nnone\n")
    warning = "Warning: truncated output (original token count: 51981)\nTotal output lines: 740\n\n"
    wrapper = (
        f"<persisted-output>\nOutput too large. Full output saved to: {side}\n\nPreview (first 2KB):\nSeat eng-1@proof."
    )
    responses: dict[str, Any] = {
        "metadata": {"exit_code": 0, "persistedOutputPath": str(side), "stdout": "Seat eng-1@proof."},
        "wrapper": {"stdout": wrapper, "interrupted": False},
        "nested": {
            "content": [{"type": "text", "text": '{"exit_code": 0, "persistedOutputPath": ' + f'"{side}"' + "}"}]
        },
        "truncated": warning + side.read_text(),
        "nested-truncated": {"exit_code": 0, "output": warning + side.read_text()},
    }
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": responses[shape],
        }
    )
    assert not first_read.marker_path("one").exists()
    assert first_read.FirstRead().matches(Call(tool="Write", session="one"))
