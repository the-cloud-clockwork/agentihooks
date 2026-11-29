from pathlib import Path
from typing import Any

import pytest

from scripts.gates import first_read
from scripts.gates.base import Call, Who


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


def _saved_brief(tmp_path: Path, session: str = "one") -> Path:
    side = tmp_path / "tool-results" / f"{session}.txt"
    side.parent.mkdir(exist_ok=True)
    side.write_text("Seat eng-1@proof.\nHandoff:\nnone\nCulture:\nnone\n")
    first_read.mark(
        {
            "session_id": session,
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": {"exit_code": 0, "persistedOutputPath": str(side)},
        }
    )
    return side


def _decision(tool: str, args: dict[str, Any], session: str = "one") -> Any:
    return first_read.FirstRead().decide(
        Call(tool=tool, tool_input=args, session=session),
        Who(name="engineer@123-456", swarm="proof"),
        None,
    )


@pytest.mark.feature("first-read-full-brief")
def test_only_pending_brief_read_is_authorized(tmp_path: Path) -> None:
    side = _saved_brief(tmp_path)
    assert _decision("Read", {"file_path": str(side)}).allowed
    assert not _decision("Read", {"file_path": str(side)}, "two").allowed
    assert not _decision("Read", {"file_path": str(side.with_name("foreign.txt"))}).allowed
    assert not _decision("Bash", {"command": f"cat {side}"}).allowed
    refusal = _decision("Write", {})
    assert not refusal.allowed
    assert refusal.reason == f"Read the full saved seat brief at {side} before using other tools."


@pytest.mark.feature("first-read-full-brief")
@pytest.mark.parametrize("shape", ["structured", "numbered"])
def test_complete_saved_brief_read_unlocks_only_its_session(tmp_path: Path, shape: str) -> None:
    side = _saved_brief(tmp_path)
    content = side.read_text()
    response: Any = {
        "file": {
            "filePath": str(side),
            "content": content,
            "startLine": 1,
            "numLines": 5,
            "totalLines": 5,
        }
    }
    if shape == "numbered":
        response = "\n".join(f"{number}→{line}" for number, line in enumerate(content.splitlines(), 1))
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Read",
            "tool_input": {"file_path": str(side)},
            "tool_response": response,
        }
    )
    assert first_read.marker_path("one").read_text() == "1"
    assert not first_read.marker_path("two").exists()
    assert not _decision("Write", {}, "two").allowed
    assert _decision("Write", {}).allowed
