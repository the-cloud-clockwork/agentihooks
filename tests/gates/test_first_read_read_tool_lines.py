"""The Claude Read tool splits a file on newlines, so a saved brief that ends with one has one more, empty line."""

from pathlib import Path
from typing import Any

import pytest

from scripts.gates import first_read
from scripts.gates.base import Call, Who
from tests.gates.test_first_read_executor import run_hook

BRIEF = "\n".join(["Seat eng-1@proof.", "Culture:", "Ship small.", "", "Handoff:", *(f"note {n}" for n in range(1, 8))])


@pytest.fixture(autouse=True)
def seated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "agentihooks"))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "proof")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@123-456")
    monkeypatch.delenv("AGENTIHOOKS_QUICK_SEAT", raising=False)


def harness_read(side: Path, content: str, first: int = 1, limit: int | None = None) -> dict[str, Any]:
    """The Read result the Claude Read tool sends for the saved file: every newline separated piece is a line."""
    counted = content.split("\n")
    page = counted[first - 1 :] if limit is None else counted[first - 1 : first - 1 + limit]
    file = {
        "filePath": str(side),
        "content": "\n".join(page),
        "numLines": len(page),
        "startLine": first,
        "totalLines": len(counted),
    }
    return {"type": "text", "file": file}


def _saved(tmp_path: Path, content: str) -> Path:
    side = tmp_path / "tool-results" / "brief.txt"
    side.parent.mkdir()
    side.write_text(content)
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": {
                "stdout": content[:40],
                "stderr": "",
                "interrupted": False,
                "persistedOutputPath": str(side),
            },
        }
    )
    assert not first_read.marker_path("one").exists()
    return side


def _read(side: Path, response: dict[str, Any], first: int | None = None, limit: int | None = None) -> bool:
    args = (
        {"file_path": str(side)}
        | ({} if first is None else {"offset": first})
        | ({} if limit is None else {"limit": limit})
    )
    call = Call(tool="Read", tool_input=args, session="one")
    assert first_read.FirstRead().decide(call, Who(name="engineer@123-456", swarm="proof"), None).allowed
    first_read.mark({"session_id": "one", "tool_name": "Read", "tool_input": args, "tool_response": response})
    return first_read.marker_path("one").exists()


@pytest.mark.feature("first-read-read-tool-lines")
def test_a_whole_read_that_counts_the_line_after_the_final_newline_unlocks(tmp_path: Path) -> None:
    content = BRIEF + "\n"
    side = tmp_path / "tool-results" / "bfoaw7xx5.txt"
    side.parent.mkdir()
    side.write_text(content)
    saved = {"stdout": content[:40], "stderr": "", "interrupted": False, "persistedOutputPath": str(side)}
    command = {"tool_name": "Bash", "tool_input": {"command": "agentihooks seat brief"}}
    other = {"tool_name": "Bash", "tool_input": {"command": "echo gate-probe"}}
    run_hook(tmp_path, "claude", "post", {**command, "tool_response": saved})
    marker = tmp_path / "ahome" / "first-read" / "proof-session"
    assert run_hook(tmp_path, "claude", "pre", other)["block"]
    read = {"tool_name": "Read", "tool_input": {"file_path": str(side)}}
    assert run_hook(tmp_path, "claude", "pre", read)["block"] is None
    file = {"filePath": str(side), "content": content, "numLines": 13, "startLine": 1, "totalLines": 13}
    assert len(content.splitlines()) == 12
    run_hook(tmp_path, "claude", "post", {**read, "tool_response": {"type": "text", "file": file}})
    assert marker.read_text() == "1"
    assert run_hook(tmp_path, "claude", "pre", other)["block"] is None


@pytest.mark.feature("first-read-read-tool-lines")
@pytest.mark.parametrize("pages", [[(1, 4), (5, 20)], [(5, 9), (1, 4)], [(1, 6), (7, 6)], [(1, 12)]])
def test_pages_in_the_read_tools_counting_unlock_once_they_cover_every_line(
    tmp_path: Path, pages: list[tuple[int, int]]
) -> None:
    content = BRIEF + "\n"
    side = _saved(tmp_path, content)
    for number, (first, limit) in enumerate(pages, 1):
        response = harness_read(side, content, first, limit)
        assert _read(side, response, first, limit) is (number == len(pages))


@pytest.mark.feature("first-read-read-tool-lines")
def test_the_empty_line_after_the_final_newline_alone_covers_no_brief_line(tmp_path: Path) -> None:
    content = BRIEF + "\n"
    side = _saved(tmp_path, content)
    file = {"filePath": str(side), "content": "", "numLines": 1, "startLine": 13, "totalLines": 13}
    assert not _read(side, {"type": "text", "file": file}, 13, 1)
    assert not _read(side, harness_read(side, content, 1, 11), 1, 11)
    assert _read(side, harness_read(side, content, 12, 1), 12, 1)


@pytest.mark.feature("first-read-read-tool-lines")
def test_a_read_that_delivers_no_line_records_no_page(tmp_path: Path) -> None:
    side = _saved(tmp_path, BRIEF)
    file = {"filePath": str(side), "content": "", "numLines": 0, "startLine": 1, "totalLines": 12}
    assert not _read(side, {"type": "text", "file": file}, 1, 0)
    assert not (first_read.marker_path("one").parent / ".ranges" / "one").exists()
    assert _read(side, harness_read(side, BRIEF))


@pytest.mark.feature("first-read-read-tool-lines")
@pytest.mark.parametrize(
    ("ending", "change"),
    [
        ("", {"totalLines": 13, "numLines": 13, "content": BRIEF + "\n"}),
        ("\n", {"totalLines": 14, "numLines": 14, "content": BRIEF + "\n\n"}),
        ("\n", {"content": BRIEF.replace("note 7", "note 8") + "\n"}),
        ("\n", {"numLines": 14}),
        ("\n", {"numLines": 12}),
        ("\n", {"content": BRIEF}),
    ],
)
def test_a_read_that_does_not_match_the_saved_brief_in_the_read_tools_counting_does_not_count(
    tmp_path: Path, ending: str, change: dict[str, Any]
) -> None:
    content = BRIEF + ending
    side = _saved(tmp_path, content)
    response = harness_read(side, content)
    response["file"] |= change
    assert not _read(side, response)


@pytest.mark.feature("first-read-read-tool-lines")
def test_a_brief_with_no_final_newline_counts_its_lines_alone(tmp_path: Path) -> None:
    side = _saved(tmp_path, BRIEF)
    response = harness_read(side, BRIEF)
    assert (response["file"]["numLines"], response["file"]["totalLines"]) == (12, 12)
    assert _read(side, response)
