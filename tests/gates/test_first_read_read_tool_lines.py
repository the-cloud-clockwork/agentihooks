"""The Claude Read tool splits a file on newlines, so a saved brief that ends with one has one more, empty line."""

import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import seat_brief
from scripts.gates import first_read
from scripts.gates.base import Call, Who
from tests.gates.test_first_read_executor import run_hook

TRUNCATION = "Warning: truncated output (original token count: 51981)\nTotal output lines: 740\n\n"
BRIEF = "\n".join(["Seat eng-1@proof.", "Culture:", "Ship small.", "", "Handoff:", *(f"note {n}" for n in range(1, 8))])


@pytest.fixture(autouse=True)
def seated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "agentihooks"))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "proof")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@123-456")
    monkeypatch.delenv("AGENTIHOOKS_QUICK_SEAT", raising=False)


def harness_read(side: Path, content: str, first: int = 1, limit: int | None = None) -> dict[str, Any]:
    """The Read result the Claude Read tool sends for the saved file: every newline separated piece is a line, and
    a carriage return before a newline is dropped."""
    counted = content.replace("\r\n", "\n").split("\n")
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


@pytest.mark.feature("first-read-read-tool-lines")
@pytest.mark.parametrize(
    "line",
    ["Ship\x0csmall.", "Ship\u2028small.", "Ship\x85small.", "Ship\rsmall.", "Ship\x1csmall.", "Ship " + "x" * 2500],
)
def test_a_line_the_read_tool_keeps_whole_counts_as_one_line(tmp_path: Path, line: str) -> None:
    content = BRIEF.replace("Ship small.", line) + "\n"
    side = _saved(tmp_path, content)
    assert not _read(side, harness_read(side, content, 1, 3), 1, 3)
    assert _read(side, harness_read(side, content, 4, 10), 4, 10)


@pytest.mark.feature("first-read-read-tool-lines")
def test_a_carriage_return_before_a_newline_is_not_part_of_the_line(tmp_path: Path) -> None:
    content = BRIEF.replace("Culture:\n", "Culture:\r\n").replace("note 3\n", "note 3\r\n") + "\n"
    side = _saved(tmp_path, content)
    file = {"filePath": str(side), "content": BRIEF + "\n", "numLines": 13, "startLine": 1, "totalLines": 13}
    assert _read(side, {"type": "text", "file": file})


@pytest.mark.feature("first-read-read-tool-lines")
@pytest.mark.parametrize("ending", ["\n", ""])
def test_sed_pages_of_a_gate_saved_brief_count_newline_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    quoted = ["Process exited with code 1", "Output:", *(f"note {n}" for n in range(3, 7))]
    pieces = ["Seat eng-1@proof.", "Culture:", "Ship\x0csmall.\r", "", "Handoff:", "note 1", *quoted]
    content = "\n".join(pieces) + ending

    def render(argv: list[str], environ: Any = None) -> int:
        sys.stdout.write(content)
        return 0

    monkeypatch.setattr(seat_brief, "main", render)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    cut = f"{TRUNCATION}{content[:30]}\n…9 tokens truncated…\n{content[-10:]}"
    command = {"tool_name": "Bash", "tool_input": {"command": "agentihooks seat brief"}}
    first_read.mark({"session_id": "one", **command, "tool_response": cut})
    saved = first_read.marker_path("one").parent / ".briefs" / "one"
    assert saved.read_bytes() == content.encode()
    who = Who(name="engineer@123-456", swarm="proof")
    for first, last in ((1, 6), (7, 12)):
        assert not first_read.marker_path("one").exists()
        page = {"command": f"sed -n '{first},{last}p' {saved}"}
        assert first_read.FirstRead().decide(Call(tool="Bash", tool_input=page, session="one"), who, None).allowed
        body = "\n".join(pieces[first - 1 : last]) + ("\n" if last < 12 else ending)
        first_read.mark({"session_id": "one", "tool_name": "Bash", "tool_input": page, "tool_response": body})
    assert first_read.marker_path("one").read_text() == "1"
